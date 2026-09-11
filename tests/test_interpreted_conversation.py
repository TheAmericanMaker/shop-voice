"""Real runtime binding/model adapter/SQLite integration; SDK doubles, no AWS."""

import json
import sqlite3

import pytest
from test_conversation_service import canonical, create, send
from test_provider_contract import TextModel, wire

from shop_voice import provider, runtime_provider
from shop_voice.conversation import DraftUpdate, Interpretation, new_conversation
from shop_voice.conversation_service import (
    ConversationService,
    OperationConflict,
    StaleConversationError,
)
from shop_voice.domain import initial_state
from shop_voice.store import ShopStore


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = ShopStore(tmp_path / "shop.db")
    store.initialize(initial_state())
    runtime_provider.bind_runtime_provider(tmp_path, provider.ProviderConfig(mode="bedrock"))
    model = TextModel(
        wire(intent="inquiry", product_code="CAP-EMB", quantity=12, requested_day="Friday")
    )
    factories = []
    monkeypatch.setattr(provider, "build_model", lambda config: factories.append(config) or model)
    interpreter = runtime_provider.runtime_interpreter(tmp_path)
    return store, ConversationService(store, interpreter=interpreter), model, factories


def test_real_adapter_result_not_overridden_by_offline_reparse(env):
    store, service, model, factories = env
    first = create(service)
    before = canonical(store)
    model.output = json.dumps(
        {"action": "unsupported", "update": {}, "issues": ["needs_clarification"]}
    )
    result = send(service, first, "Can we do 12 caps by Friday")
    assert result.conversation.status == "needs_clarification"
    assert result.conversation.draft.quantity is None
    assert result.preview is None
    assert canonical(store) == before
    assert len(model.calls) == len(factories) == 1


def test_historical_retry_and_collision_before_model_or_credentials(env):
    _store, service, model, factories = env
    first = create(service)
    result = send(service, first, "Can we do 12 caps by Friday")
    model.output = wire(quantity=10)
    newer = send(service, result, "Actually make that 10", "edit")
    assert send(service, first, "Can we do 12 caps by Friday") == result
    assert service.get(first.conversation.request_id) == newer
    with pytest.raises(OperationConflict):
        send(service, first, "Can we do 13 caps by Friday")
    with pytest.raises(StaleConversationError):
        send(service, first, "Can we do 12 caps by Friday", "stale")
    assert len(model.calls) == len(factories) == 2


def test_model_runs_without_sqlite_transaction_and_stale_result_refused(env):
    store, service, model, _factories = env
    first = create(service)
    competing = ConversationService(store)
    newer = []

    def change_during_stream(data):
        # A separate writer must be able to commit while model I/O is in flight.
        with sqlite3.connect(store.path, timeout=0.05) as connection:
            connection.execute("BEGIN IMMEDIATE")
        newer.append(send(competing, first, "Can we do 10 polos by Tuesday", "race"))
        return wire(intent="inquiry", product_code="CAP-EMB", quantity=12, requested_day="Friday")

    model.output = change_during_stream
    before = canonical(store)
    with pytest.raises(StaleConversationError):
        send(service, first, "Can we do 12 caps by Friday")
    assert service.get(first.conversation.request_id) == newer[0]
    assert canonical(store) == before
    assert len(model.calls) == 1


@pytest.mark.parametrize(
    "output", [RuntimeError("private AWS diagnostic"), "{}", wire(quantity=True)]
)
def test_provider_failures_preserve_snapshot_and_canonical_state(env, output):
    store, service, model, _factories = env
    first = create(service)
    before = canonical(store)
    model.output = output
    with pytest.raises(provider.InterpretationError):
        send(service, first, "Can we do 12 caps by Friday")
    assert service.get(first.conversation.request_id) == first
    assert canonical(store) == before
    assert len(model.calls) == 1


def test_readonly_clarification_correction_cancel(env):
    store, service, model, _factories = env
    before = canonical(store)
    first = create(service)
    model.output = wire(intent="inquiry", product_code="CAP-EMB")
    partial = send(service, first, "Can we do caps", "partial")
    assert partial.conversation.status == "needs_clarification"
    model.output = wire(quantity=12, requested_day="Friday")
    ready = send(service, partial, "12 by Friday", "complete")
    assert ready.preview.feasible and ready.preview.read_only
    model.output = wire(quantity=10)
    corrected = send(service, ready, "Actually make that 10", "correct")
    assert corrected.conversation.draft.quantity == 10
    model.output = json.dumps({"action": "cancel", "update": {}, "issues": []})
    cancelled = send(service, corrected, "cancel", "cancel")
    assert cancelled.conversation.status == "cancelled"
    assert canonical(store) == before


@pytest.mark.parametrize(
    "result",
    [
        None,
        {"action": "cancel"},
        Interpretation("execute"),
        Interpretation("cancel", DraftUpdate(quantity=3)),
        Interpretation("update", issues=("bad",)),
        Interpretation("unsupported"),
    ],
)
def test_shared_reducer_rejects_malformed_interpretation(result):
    from shop_voice.conversation import reduce_interpretation

    with pytest.raises(ValueError):
        reduce_interpretation(new_conversation(request_id="r"), result)


def test_runtime_interpreter_missing_binding_refuses_without_factory(tmp_path, monkeypatch):
    monkeypatch.setattr(provider, "build_model", lambda config: pytest.fail("credential discovery"))
    with pytest.raises(ValueError, match="Missing"):
        runtime_provider.runtime_interpreter(tmp_path)

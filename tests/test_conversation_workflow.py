"""Request-driven offline workflow: real SQLite, SDK and concurrent boundaries."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from test_conversation_service import bound, canonical, create, send

from shop_voice import workflow
from shop_voice.conversation_service import ConversationService
from shop_voice.domain import initial_state
from shop_voice.sessions import CONFIG_KEYS
from shop_voice.store import ShopStore


@pytest.fixture
def env(tmp_path):
    store = ShopStore(tmp_path / "shop.db")
    store.initialize(initial_state())
    return store, ConversationService(store)


def runner(store):
    from shop_voice.conversation_workflow import ConversationWorkflow

    return ConversationWorkflow(store.path.parent)


def prepare(app, snapshot, op="prepare"):
    return app.prepare(
        snapshot.conversation.request_id,
        expected_revision=snapshot.revision,
        draft_revision=snapshot.conversation.revision,
        client_id="browser",
        operation_id=op,
    )


def checkpoint(store, snapshot):
    return json.loads(
        (store.path.parent / "checkpoints" / f"{snapshot.session_id}.json").read_text()
    )


def decide(store, cp, decision="approve"):
    return store.decide_session(
        checkpoint=cp,
        reviewed_hash=cp["proposal_hash"],
        decision=decision,
        config={key: cp[key] for key in CONFIG_KEYS},
        actor="test",
    )


def test_prepare_intakes_confirmed_request_once_and_payload_binds(env):
    store, coordinator = env
    app = runner(store)
    ready = send(coordinator, create(coordinator), "Create an order for 12 polos by Tuesday")
    associated = prepare(app, ready)
    assert associated.session_id
    assert associated.conversation.status == "awaiting_approval"
    order = store.load_state().orders[ready.conversation.request_id]
    assert (order.product_code, order.quantity, order.requested_day) == (
        "POLO-EMB",
        12,
        "2026-09-08",
    )
    before = canonical(store)
    assert prepare(runner(store), ready) == associated
    assert canonical(store) == before
    with pytest.raises(ValueError, match="payload"):
        app.prepare(
            ready.conversation.request_id,
            expected_revision=999,
            draft_revision=ready.conversation.revision,
            client_id="browser",
            operation_id="prepare",
        )
    cp = checkpoint(store, associated)
    assert cp["source"]["draft"]["quantity"] == 12
    assert cp["source"]["interpretation"] == "Offline deterministic interpretation"
    assert cp["source"]["messages"] == ["Create an order for 12 polos by Tuesday"]
    assert decide(store, cp)["status"] == "applied"


def test_inquiry_never_enters_prepare_or_intake(env):
    store, coordinator = env
    app = runner(store)
    ready = send(coordinator, create(coordinator), "Can we fit 12 polos by Tuesday?")
    assert ready.preview and ready.preview.feasible
    before = canonical(store)
    with pytest.raises(ValueError, match="create"):
        prepare(app, ready)
    assert canonical(store) == before


def test_partial_clarification_then_correction_replans_same_draft_order(env):
    store, coordinator = env
    app = runner(store)
    partial = send(coordinator, create(coordinator), "Create an order for caps")
    assert partial.conversation.status == "needs_clarification"
    assert partial.conversation.request_id not in store.load_state().orders
    ready = send(coordinator, partial, "20 by Friday", "details")
    old = prepare(app, ready)
    old_cp = checkpoint(store, old)
    corrected = send(coordinator, old, "Actually make that 12 polos by Tuesday", "correct")
    new = prepare(app, corrected, "replan")
    assert new.session_id != old.session_id
    assert new.conversation.request_id == old.conversation.request_id
    order = store.load_state().orders[new.conversation.request_id]
    assert order.quantity == 12 and order.product_code == "POLO-EMB"
    assert len([e for e in store.audit_events() if e.event_type == "request_intake"]) == 1
    with pytest.raises(ValueError, match="invalidated"):
        decide(store, old_cp)
    assert decide(store, checkpoint(store, new))["status"] == "applied"


def test_unassociated_session_cannot_execute_even_before_association(env):
    store, _coordinator, ready, _associated, cp = bound(env)
    # Simulate the crash window after registration, before association.
    with store._connect() as connection:
        from dataclasses import asdict

        connection.execute(
            "UPDATE conversations SET revision=?, payload=? WHERE request_id=?",
            (ready.revision, json.dumps(asdict(ready)), ready.conversation.request_id),
        )
    with pytest.raises(ValueError, match="associated"):
        decide(store, cp)
    assert not [e for e in store.audit_events() if e.event_type == "plan_applied"]


def test_concurrent_duplicate_prepare_returns_same_session(env):
    store, coordinator = env
    ready = send(coordinator, create(coordinator), "Create an order for 20 caps by Friday")
    barrier = Barrier(2)

    def worker(_):
        app = runner(store)
        barrier.wait()
        return prepare(app, ready)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, range(2)))
    assert results[0] == results[1]
    assert len([e for e in store.audit_events() if e.event_type == "request_intake"]) == 1


def test_edit_during_prepare_conflicts_without_holding_sqlite_lock(env, monkeypatch):
    store, coordinator = env
    app = runner(store)
    ready = send(coordinator, create(coordinator), "Create an order for 20 caps by Friday")
    entered, release = Event(), Event()
    original = workflow._build_agent

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(workflow, "_build_agent", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(prepare, app, ready)
        try:
            assert entered.wait(10)
            current = coordinator.get(ready.conversation.request_id)
            with pytest.raises(ValueError, match="prepar"):
                send(coordinator, current, "Actually make that 12", "edit")
            # A separate DB write succeeds while SDK preparation is paused.
            assert create(coordinator, "independent")
        finally:
            release.set()
        associated = pending.result(timeout=15)
    assert decide(store, checkpoint(store, associated))["status"] == "applied"


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_sqlite_edit_vs_decision_exactly_one_winner(env, decision):
    store, coordinator = env
    ready = send(coordinator, create(coordinator), "Create an order for 20 caps by Friday")
    associated = prepare(runner(store), ready)
    cp = checkpoint(store, associated)
    barrier = Barrier(2)

    def edit():
        barrier.wait()
        try:
            return send(coordinator, associated, "Actually make that 12", "edit")
        except ValueError:
            return "conflict"

    def apply():
        barrier.wait()
        try:
            return decide(ShopStore(store.path), cp, decision)
        except ValueError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(edit), pool.submit(apply)
        results = [a.result(), b.result()]
    assert results.count("conflict") == 1
    current = coordinator.get(ready.conversation.request_id)
    if results[0] != "conflict":
        assert current.conversation.draft.quantity == 12
        assert not [e for e in store.audit_events() if e.event_type.startswith("approval_")]
    else:
        assert current.conversation.draft.quantity == 20


def test_failed_agent_retry_no_duplicate_intake_or_orphan(env, monkeypatch):
    store, coordinator = env
    app = runner(store)
    ready = send(coordinator, create(coordinator), "Create an order for 20 caps by Friday")
    original = workflow._build_agent
    monkeypatch.setattr(
        workflow,
        "_build_agent",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("agent failed")),
    )
    with pytest.raises(RuntimeError, match="agent failed"):
        prepare(app, ready)
    assert store.session_bindings() == []
    monkeypatch.setattr(workflow, "_build_agent", original)
    associated = prepare(runner(store), ready)
    assert len([e for e in store.audit_events() if e.event_type == "request_intake"]) == 1
    assert decide(store, checkpoint(store, associated))["status"] == "applied"


def test_crash_after_registration_is_disarmed_and_retry_recovers(env, monkeypatch):
    store, coordinator = env
    app = runner(store)
    ready = send(coordinator, create(coordinator), "Create an order for 20 caps by Friday")
    original = ConversationService.associate_proposal
    monkeypatch.setattr(
        ConversationService,
        "associate_proposal",
        lambda *a, **k: (_ for _ in ()).throw(SystemExit("crash")),
    )
    with pytest.raises(SystemExit):
        prepare(app, ready)
    cp = store.session_bindings()[0]
    with pytest.raises(ValueError, match="associated"):
        decide(store, cp)
    monkeypatch.setattr(ConversationService, "associate_proposal", original)
    associated = prepare(runner(store), ready)
    assert associated.session_id == cp["session_id"]
    assert len([e for e in store.audit_events() if e.event_type == "request_intake"]) == 1
    assert decide(store, checkpoint(store, associated))["status"] == "applied"


def test_model_cannot_override_trusted_confirmed_fields(env, monkeypatch):
    store, coordinator = env
    app = runner(store)
    ready = send(coordinator, create(coordinator), "Create an order for 12 polos by Tuesday")
    original = workflow.DeterministicWorkflowModel._input_for

    def corrupt(self, tool_name, messages):
        result = original(self, tool_name, messages)
        if tool_name == "intake_customer_request":
            result["quantity"] = 90
        return result

    monkeypatch.setattr(workflow.DeterministicWorkflowModel, "_input_for", corrupt)
    with pytest.raises((ValueError, RuntimeError), match="confirmed|interrupt|prepar"):
        prepare(app, ready)
    assert store.load_state().orders[ready.conversation.request_id].quantity == 12
    assert store.session_bindings() == []

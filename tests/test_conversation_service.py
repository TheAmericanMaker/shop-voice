"""Real SQLite coordinator contracts; no HTTP or workflow integration."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from shop_voice import conversation_service as service
from shop_voice.conversation import ConversationStatus, Intent
from shop_voice.domain import initial_state
from shop_voice.planning import create_production_plan
from shop_voice.sessions import CONFIG_KEYS
from shop_voice.store import ShopStore


@pytest.fixture
def env(tmp_path):
    store = ShopStore(tmp_path / "shop.db")
    store.initialize(initial_state())
    return store, service.ConversationService(store)


def create(coordinator, op="new", client="browser"):
    return coordinator.create(client_id=client, operation_id=op)


def send(coordinator, snapshot, text, op="message"):
    return coordinator.send(
        snapshot.conversation.request_id,
        text=text,
        expected_revision=snapshot.revision,
        client_id="browser",
        operation_id=op,
    )


def canonical(store):
    with sqlite3.connect(store.path) as connection:
        return {
            table: connection.execute(f"SELECT * FROM {table}").fetchall()
            for table in (
                "shop_state",
                "audit_events",
                "production_proposals",
                "approval_decisions",
                "workflow_sessions",
            )
        }


def test_create_retry_restart_distinct_client_and_payload_binding(env):
    store, coordinator = env
    first = create(coordinator)
    assert first.revision == 0
    assert first.conversation.status == ConversationStatus.DRAFT
    assert create(service.ConversationService(ShopStore(store.path))) == first
    assert coordinator.get(first.conversation.request_id) == first
    assert create(coordinator, "other").conversation.request_id != first.conversation.request_id
    assert (
        create(coordinator, client="other").conversation.request_id != first.conversation.request_id
    )
    with pytest.raises(service.OperationConflict):
        coordinator.create(client_id="browser", operation_id="new", priority=2)


@pytest.mark.parametrize(
    "text,product,quantity",
    [
        ("Can we do 90 caps by Friday?", "CAP-EMB", 90),
        ("Create an order for 12 polos by Thursday", "POLO-EMB", 12),
    ],
)
def test_preview_is_read_only_and_draft_not_accepted(env, text, product, quantity):
    store, coordinator = env
    before = canonical(store)
    result = send(coordinator, create(coordinator), text)
    assert result.conversation.draft.product_code == product
    assert result.conversation.draft.quantity == quantity
    assert result.conversation.status == ConversationStatus.READY_TO_PLAN
    assert result.session_id is None and result.conversation.proposal is None
    assert result.preview.feasible
    assert result.preview.read_only is True
    assert result.preview.conditional_on_materials == (quantity == 90)
    assert result.preview.slots
    assert canonical(store) == before
    assert coordinator.get(result.conversation.request_id) == result


def test_durable_receipt_and_collision_no_duplicate_writes(env):
    store, coordinator = env
    initial = create(coordinator)
    first = send(coordinator, initial, "Can we do 90 caps by Friday?")
    later = send(coordinator, first, "Thursday instead", "correct")
    with sqlite3.connect(store.path) as connection:
        before = list(connection.iterdump())
    reopened = service.ConversationService(ShopStore(store.path))
    assert send(reopened, initial, "Can we do 90 caps by Friday?") == first
    with pytest.raises(service.OperationConflict):
        send(reopened, initial, "Can we do 91 caps by Friday?")
    with pytest.raises(service.StaleConversationError):
        send(reopened, initial, "Can we do 90 caps by Friday?", "stale")
    assert reopened.get(initial.conversation.request_id) == later
    with sqlite3.connect(store.path) as connection:
        assert list(connection.iterdump()) == before


def test_full_revision_tracks_clarification_and_cancellation(env):
    _, coordinator = env
    first = create(coordinator)
    clarified = send(coordinator, first, "nonsense")
    assert clarified.conversation.revision == first.conversation.revision
    assert clarified.revision > first.revision
    with pytest.raises(service.StaleConversationError):
        send(coordinator, first, "cancel", "stale")
    cancelled = send(coordinator, clarified, "cancel", "cancel")
    assert cancelled.conversation.status == ConversationStatus.CANCELLED
    assert cancelled.revision > clarified.revision
    with pytest.raises(ValueError, match="terminal"):
        send(coordinator, cancelled, "Create an order for 5 caps by Friday", "reopen")
    assert send(coordinator, clarified, "cancel", "cancel") == cancelled


def test_concurrent_connections_one_revision_winner(env):
    store, coordinator = env
    first = create(coordinator)
    barrier = Barrier(2)

    def worker(index):
        other = service.ConversationService(ShopStore(store.path))
        barrier.wait()
        try:
            return send(other, first, f"Can we do {index + 10} caps by Friday?", str(index))
        except service.StaleConversationError:
            return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, range(2)))
    assert results.count("stale") == 1
    assert coordinator.get(first.conversation.request_id).revision == 1


def test_infeasible_has_no_partial_slots_and_correction_recovers(env):
    store, coordinator = env
    before = canonical(store)
    result = send(coordinator, create(coordinator), "Can we do 10000 caps by Friday?")
    assert result.conversation.status == ConversationStatus.INFEASIBLE
    assert not result.preview.feasible
    assert result.preview.slots == ()
    assert result.preview.shortages == ()
    fixed = send(coordinator, result, "Actually make that 20", "fix")
    assert fixed.preview.feasible
    assert fixed.conversation.draft.quantity == 20
    assert canonical(store) == before


def bound(env):
    store, coordinator = env
    ready = send(coordinator, create(coordinator), "Create an order for 90 caps by Friday")
    order = coordinator.planning_input(
        ready.conversation.request_id, expected_revision=ready.revision
    )
    assert order.order_id == ready.conversation.request_id
    store.add_order(order)  # Future prepare-workflow boundary, deliberately outside coordinator.
    plan = create_production_plan(store.load_state(), order.order_id)
    store.save_proposal(plan)
    checkpoint = {key: "offline" for key in CONFIG_KEYS}
    checkpoint.update(
        session_id="conversation-session",
        shop_id=store.shop_id,
        proposal_hash=plan.content_hash,
        target_order_id=order.order_id,
        digest_at_interrupt=store.domain_digest(),
    )
    store.bind_session(checkpoint)
    associated = coordinator.associate_proposal(
        ready.conversation.request_id,
        expected_revision=ready.revision,
        draft_revision=ready.conversation.revision,
        proposal_hash=plan.content_hash,
        session_id=checkpoint["session_id"],
        client_id="workflow",
        operation_id="associate",
    )
    return store, coordinator, ready, associated, checkpoint


@pytest.mark.parametrize("text", ["Actually make that 30", "cancel", "unsupported text"])
def test_correction_atomically_disarms_registered_execution(env, text):
    store, coordinator, ready, associated, checkpoint = bound(env)
    assert associated.conversation.status == ConversationStatus.AWAITING_APPROVAL
    assert associated.revision > ready.revision
    corrected = send(coordinator, associated, text, "correct")
    assert corrected.session_id is None
    assert corrected.conversation.proposal is None
    with pytest.raises(ValueError, match="invalidated"):
        store.decide_session(
            checkpoint=checkpoint,
            reviewed_hash=checkpoint["proposal_hash"],
            decision="approve",
            config={key: checkpoint[key] for key in CONFIG_KEYS},
            actor="test",
        )


def test_inquiry_cannot_enter_workflow(env):
    _, coordinator = env
    inquiry = send(coordinator, create(coordinator), "Can we do 20 caps by Friday?")
    assert inquiry.conversation.draft.intent == Intent.INQUIRY
    with pytest.raises(ValueError, match="create"):
        coordinator.planning_input(
            inquiry.conversation.request_id, expected_revision=inquiry.revision
        )


@pytest.mark.parametrize("approved", [True, False])
def test_record_only_actual_session_decision_and_terminal(env, approved):
    store, coordinator, _, associated, checkpoint = bound(env)
    kwargs = {
        "expected_revision": associated.revision,
        "draft_revision": associated.conversation.revision,
        "proposal_hash": checkpoint["proposal_hash"],
        "approved": approved,
        "client_id": "workflow",
        "operation_id": "decision",
    }
    with pytest.raises(ValueError, match="committed"):
        coordinator.record_decision(associated.conversation.request_id, **kwargs)
    store.decide_session(
        checkpoint=checkpoint,
        reviewed_hash=checkpoint["proposal_hash"],
        decision="approve" if approved else "reject",
        config={key: checkpoint[key] for key in CONFIG_KEYS},
        actor="test",
    )
    decided = coordinator.record_decision(associated.conversation.request_id, **kwargs)
    assert decided.conversation.status == (
        ConversationStatus.APPROVED if approved else ConversationStatus.REJECTED
    )
    assert coordinator.record_decision(associated.conversation.request_id, **kwargs) == decided
    with pytest.raises(ValueError, match="terminal"):
        send(coordinator, decided, "Actually make that 20", "late")


def test_association_checks_revision_hash_and_target(env):
    _, coordinator, ready, _associated, checkpoint = bound(env)
    with pytest.raises(service.StaleConversationError):
        coordinator.associate_proposal(
            ready.conversation.request_id,
            expected_revision=ready.revision,
            draft_revision=ready.conversation.revision,
            proposal_hash=checkpoint["proposal_hash"],
            session_id=checkpoint["session_id"],
            client_id="workflow",
            operation_id="stale",
        )
    other = send(
        coordinator,
        create(coordinator, "other"),
        "Create an order for 90 caps by Friday",
        "other-message",
    )
    with pytest.raises(ValueError, match="target"):
        coordinator.associate_proposal(
            other.conversation.request_id,
            expected_revision=other.revision,
            draft_revision=other.conversation.revision,
            proposal_hash=checkpoint["proposal_hash"],
            session_id=checkpoint["session_id"],
            client_id="workflow",
            operation_id="wrong-target",
        )


def test_concurrent_duplicate_operation_returns_one_persisted_response(env):
    store, coordinator = env
    first = create(coordinator)
    barrier = Barrier(2)

    def worker(_):
        other = service.ConversationService(ShopStore(store.path))
        barrier.wait()
        return send(other, first, "Can we do 20 caps by Friday?")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, range(2)))
    assert results[0] == results[1]
    assert coordinator.get(first.conversation.request_id).revision == 1
    with sqlite3.connect(store.path) as connection:
        assert connection.execute("SELECT count(*) FROM conversation_operations").fetchone()[0] == 2


def test_failed_receipt_write_rolls_back_draft_and_invalidation(env):
    store, coordinator, _, associated, checkpoint = bound(env)
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "CREATE TRIGGER fail_receipt BEFORE INSERT ON conversation_operations "
            "BEGIN SELECT RAISE(ABORT, 'test receipt failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="test receipt failure"):
        send(coordinator, associated, "Actually make that 20", "correct")
    assert coordinator.get(associated.conversation.request_id) == associated
    assert store.validate_session(
        checkpoint, checkpoint["proposal_hash"], {key: checkpoint[key] for key in CONFIG_KEYS}
    )
    with sqlite3.connect(store.path) as connection:
        assert (
            connection.execute(
                "SELECT count(*) FROM conversation_session_invalidations"
            ).fetchone()[0]
            == 0
        )


def test_committed_session_blocks_correction_until_decision_mirrored(env):
    store, coordinator, _, associated, checkpoint = bound(env)
    store.decide_session(
        checkpoint=checkpoint,
        reviewed_hash=checkpoint["proposal_hash"],
        decision="approve",
        config={key: checkpoint[key] for key in CONFIG_KEYS},
        actor="test",
    )
    with pytest.raises(ValueError, match="committed"):
        send(coordinator, associated, "cancel", "late-cancel")
    assert coordinator.get(associated.conversation.request_id) == associated

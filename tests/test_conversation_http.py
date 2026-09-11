"""Real HTTP request/retry/restore integration, offline SDK and SQLite."""

import json
from http.client import HTTPConnection
from urllib.parse import urlencode

import pytest
from test_approval_contract import post
from test_conversation_service import canonical
from test_web_contract import running_shop

from shop_voice import web
from shop_voice.conversation_service import ConversationService


def get(address, path, params):
    connection = HTTPConnection(*address, timeout=30)
    try:
        connection.request("GET", path + "?" + urlencode(params))
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def message(address, text, op, current=None):
    payload = {"text": text, "client_id": "browser", "operation_id": op}
    if current:
        payload.update(conversation_id=current["conversation_id"], revision=current["revision"])
    return post(address, "/api/start", payload)


def identity(body):
    return {"session_id": body["session_id"], "proposal_hash": body["proposal"]["proposal_hash"]}


def test_two_distinct_creates_in_same_shop_and_inquiry_has_zero_canonical_writes(tmp_path):
    with running_shop(tmp_path / "shop") as (address, store):
        before = canonical(store)
        status, inquiry = message(address, "Can we fit 12 polos by Tuesday?", "inquiry")
        assert status == 200, inquiry
        assert inquiry["interpretation"] == "Offline deterministic interpretation"
        assert inquiry["preview"]["feasible"] and inquiry["preview"]["read_only"]
        assert inquiry["proposal"] is None and inquiry["session_id"] is None
        assert canonical(store) == before
        ids = []
        for i, text in enumerate(
            ("Create an order for 90 caps by Friday", "Create an order for 12 polos by Tuesday")
        ):
            status, body = message(address, text, f"create-{i}")
            assert status == 200 and body["proposal"], body
            ids.append(body["conversation_id"])
        assert ids[0] != ids[1] and "RUSH-200" not in ids
        assert [store.load_state().orders[oid].quantity for oid in ids] == [90, 12]


def test_clarify_correct_cancel_and_restore(tmp_path):
    with running_shop(tmp_path / "shop") as (address, store):
        status, partial = message(address, "Create an order for caps", "partial")
        assert status == 200 and partial["conversation"]["status"] == "needs_clarification", partial
        assert partial["proposal"] is None
        status, ready = message(address, "20 by Friday", "details", partial)
        assert status == 200 and ready["proposal"], ready
        status, corrected = message(
            address, "Actually make that 12 polos by Tuesday", "correct", ready
        )
        assert status == 200 and corrected["proposal"], corrected
        assert identity(corrected) != identity(ready)
        assert post(address, "/api/decide", {**identity(ready), "decision": "approve"})[0] == 409
        status, restored = get(
            address, "/api/conversation", {"conversation_id": corrected["conversation_id"]}
        )
        assert status == 200 and restored == corrected
        status, cancelled = message(address, "cancel", "cancel", corrected)
        assert status == 200 and cancelled["conversation"]["status"] == "cancelled"
        assert cancelled["proposal"] is None
        assert (
            post(address, "/api/decide", {**identity(corrected), "decision": "approve"})[0] == 409
        )
        assert not [e for e in store.audit_events() if e.event_type == "plan_applied"]


def test_http_operation_replay_payload_collision_and_stale_tab(tmp_path):
    with running_shop(tmp_path / "shop") as (address, store):
        status, first = message(address, "Create an order for 20 caps by Friday", "first")
        assert status == 200, first
        before = canonical(store)
        assert message(address, "Create an order for 20 caps by Friday", "first") == (200, first)
        assert message(address, "Create an order for 21 caps by Friday", "first")[0] == 409
        assert canonical(store) == before
        status, newer = message(address, "Actually make that 12", "edit", first)
        assert status == 200, newer
        before = canonical(store)
        assert message(address, "Actually make that 10", "stale-tab", first)[0] == 409
        assert canonical(store) == before


def test_failed_mirror_cannot_hide_durable_outcome_and_get_reconciles(tmp_path, monkeypatch):
    with running_shop(tmp_path / "shop") as (address, store):
        status, review = message(address, "Create an order for 20 caps by Friday", "first")
        assert status == 200, review
        original = ConversationService.record_decision

        def fail(*args, **kwargs):
            raise RuntimeError("mirror unavailable")

        monkeypatch.setattr(ConversationService, "record_decision", fail)
        status, result = post(address, "/api/decide", {**identity(review), "decision": "approve"})
        assert status == 200 and result["status"] == "applied", result
        assert "mirror" in result["conversation_warning"]
        assert get(address, "/api/result", identity(review))[1]["status"] == "applied"
        monkeypatch.setattr(ConversationService, "record_decision", original)
        status, restored = get(
            address, "/api/conversation", {"conversation_id": review["conversation_id"]}
        )
        assert status == 200 and restored["conversation"]["status"] == "approved", restored
        assert restored["proposal"] is None
        assert len([e for e in store.audit_events() if e.event_type == "plan_applied"]) == 1


def test_ui_persists_identity_operations_and_restores_without_inventing_review():
    html = web.INDEX_HTML
    assert "Offline deterministic interpretation" in html
    assert "localStorage" in html and "operation_id" in html and "conversation_id" in html
    assert "/api/conversation" in html
    assert "r.proposal" in html and "r.preview" in html
    assert "pendingOperation" in html


@pytest.mark.parametrize("path", ["/api/start", "/api/decide"])
@pytest.mark.parametrize("payload", [None, [], "create", 12, True])
def test_nonobject_json_is_client_error_without_writes(tmp_path, path, payload):
    with running_shop(tmp_path / "shop") as (address, store):
        before = canonical(store)
        status, body = post(address, path, payload)
        assert status == 400 and body.get("error"), body
        assert canonical(store) == before


@pytest.mark.parametrize("decision", [[], {}, None, True, 12])
def test_invalid_decision_type_is_client_error_without_writes(tmp_path, decision):
    with running_shop(tmp_path / "shop") as (address, store):
        before = canonical(store)
        status, body = post(
            address,
            "/api/decide",
            {
                "session_id": "valid-session",
                "proposal_hash": "0" * 64,
                "decision": decision,
            },
        )
        assert status == 400 and body.get("error"), body
        assert canonical(store) == before

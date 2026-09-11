"""Private worker transport validation, independent of untrusted narration."""

import json

import pytest
from test_approval_contract import post, server_at

from shop_voice import web, workflow


@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.parametrize("damage", ["missing", "malformed", "shape", "mismatch"])
def test_damaged_result_recovers_only_exact_committed_receipt(
    tmp_path, monkeypatch, decision, damage
):
    cp = workflow.run_workflow(tmp_path)
    actual = web.supervise
    calls = []

    def damaged(args, **kwargs):
        completed = actual(args, **kwargs)
        calls.append(completed)
        if damage == "mismatch":
            envelope = json.loads(completed.worker_result)
            envelope["result"]["decision"] = "reject" if decision == "approve" else "approve"
            envelope["result"]["sentinel"] = "not a receipt"
            completed.worker_result = json.dumps(envelope)
        else:
            completed.worker_result = {"missing": "", "malformed": "{", "shape": "[]"}[damage]
        return completed

    monkeypatch.setattr(web, "supervise", damaged)
    payload = {
        "decision": decision,
        "session_id": cp["session_id"],
        "proposal_hash": cp["proposal_hash"],
    }
    with server_at(tmp_path) as address:
        status, body = post(address, "/api/decide", payload)
        assert status == 200, body
        receipt = workflow.workflow_result(
            tmp_path, session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
        )
        assert all(body[key] == value for key, value in receipt.items())
        assert body["narration_warning"]
        assert "sentinel" not in body
        status, replay = post(address, "/api/decide", payload)
        assert status == 409, replay
        assert len(calls) == 1


@pytest.mark.parametrize("result", [None, [], {}, {"proposal": {"proposal_hash": "f" * 64}}])
def test_preparation_invalid_trusted_shape_fails_closed(tmp_path, monkeypatch, result):
    actual = web.supervise

    def damaged(args, **kwargs):
        completed = actual(args, **kwargs)
        completed.worker_result = json.dumps({"result": result, "error": None})
        return completed

    monkeypatch.setattr(web, "supervise", damaged)
    with server_at(tmp_path) as address:
        status, body = post(
            address, "/api/start", {"text": "Create an order for 12 polos by Tuesday"}
        )
    assert status == 500, body
    assert "proposal" not in body


def test_stdout_success_without_durable_decision_is_not_success(tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    cp = workflow.run_workflow(tmp_path)
    completed = CompletedProcess([], 0, 'RESULT_JSON={"status":"applied"}', "")
    monkeypatch.setattr(web, "supervise", lambda *a, **kw: completed)
    with server_at(tmp_path) as address:
        status, body = post(
            address,
            "/api/decide",
            {
                "decision": "approve",
                "session_id": cp["session_id"],
                "proposal_hash": cp["proposal_hash"],
            },
        )
    assert status == 500, body
    with pytest.raises(ValueError):
        workflow.workflow_result(
            tmp_path, session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
        )

"""Explicit HTTP cancellation uses a server-issued, payload-bound capability."""

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection

import pytest
from test_approval_contract import post, server_at

from shop_voice import web, workflow


def request(address, path, payload, token):
    connection = HTTPConnection(*address)
    connection.request(
        "POST",
        path,
        json.dumps(payload),
        {
            "Content-Type": "application/json",
            "X-Shop-Operation": token,
        },
    )
    response = connection.getresponse()
    result = response.status, json.loads(response.read())
    connection.close()
    return result


def reserve(address, path, payload):
    status, body = post(address, "/api/operations", {"path": path, "payload": payload})
    assert status == 200, body
    return body["operation_id"]


def test_stop_before_launch_and_binding_restart(tmp_path):
    payload = {"text": "12 caps", "client_id": "stop", "operation_id": "same"}
    with server_at(tmp_path) as address:
        token = reserve(address, "/api/start", payload)
        assert request(address, "/api/start", {**payload, "text": "different"}, token)[0] == 409
        status, body = post(address, "/api/stop", {"operation_id": token})
        assert status == 200 and body["status"] == "stopped"
        assert body["operation_id"] == token
        assert request(address, "/api/start", payload, token)[0] == 409
        assert post(address, "/api/stop", {"operation_id": token})[0] == 409
    with server_at(tmp_path) as address:
        assert post(address, "/api/stop", {"operation_id": token})[0] == 409


@pytest.mark.parametrize("invalidation", ["stopped", "expired"])
def test_launch_control_classification_and_fresh_retry(tmp_path, monkeypatch, invalidation):
    clock = [0.0]
    monkeypatch.setattr(web, "monotonic", lambda: clock[0])
    payload = {"text": "12 caps", "client_id": "retry", "operation_id": "exact"}
    with server_at(tmp_path) as address:
        token = reserve(address, "/api/start", payload)
        if invalidation == "stopped":
            status, body = post(address, "/api/stop", {"operation_id": token})
            assert status == 200 and body["response"] is None
        else:
            clock[0] = web.Handler.reservation_ttl + 1
        status, body = request(address, "/api/start", payload, token)
        assert status == 409
        assert body.get("error_kind") == "operation_control"
        fresh = reserve(address, "/api/start", payload)
        assert fresh != token
        status, receipt = request(address, "/api/start", payload, fresh)
        assert status == 200, receipt
        conflict = {**payload, "text": "20 polos"}
        cap = reserve(address, "/api/start", conflict)
        status, body = request(address, "/api/start", conflict, cap)
        assert status == 409
        assert body.get("error_kind") != "operation_control"
        status, body = post(address, "/api/operations", {"path": "/invalid", "payload": {}})
        assert status == 409 and body.get("error_kind") == "operation_control"


def test_operation_binding_preserves_json_types(tmp_path):
    with server_at(tmp_path) as address:
        payload = {"text": "caps", "conversation_id": "draft", "revision": 1}
        token = reserve(address, "/api/start", payload)
        status, body = request(address, "/api/start", {**payload, "revision": True}, token)
        assert status == 409 and "mismatched" in body["error"]
        assert post(address, "/api/stop", {"operation_id": token})[0] == 200


def test_response_write_failure_preserves_first_receipt():
    handler = object.__new__(web.Handler)
    handler.operation = {"response": None}
    handler.send_response = lambda status: None
    handler.send_header = lambda *args: None
    handler.end_headers = lambda: None

    class Disconnected:
        def write(self, body):
            raise BrokenPipeError("disconnected")

    handler.wfile = Disconnected()
    receipt = {"status": "applied", "proposal_hash": "exact"}
    with pytest.raises(BrokenPipeError):
        handler._json(receipt)
    with pytest.raises(BrokenPipeError):
        handler._json({"error": "disconnected"}, 500)
    assert handler.operation["response"] == {"status": 200, "body": receipt}


def wait_file(path):
    deadline = time.monotonic() + 5
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists()


@pytest.mark.parametrize("committed", [False, True])
def test_http_stop_reaps_worker_and_preserves_receipt(tmp_path, monkeypatch, committed):
    pidfile = tmp_path / "pid"
    late = tmp_path / "late"
    payload = {"text": "12 caps", "client_id": "stop", "operation_id": "same"}
    path = "/api/start"
    if committed:
        cp = workflow.run_workflow(tmp_path)
        payload = {
            "decision": "approve",
            "session_id": cp["session_id"],
            "proposal_hash": cp["proposal_hash"],
        }
        path = "/api/decide"
    script = f"""
import os, signal, time
from pathlib import Path
from shop_voice import workflow, resume_cli
def hang(*a, **kw):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path({str(pidfile)!r}).write_text(str(os.getpid()))
    time.sleep(2)
    Path({str(late)!r}).write_text('late')
workflow.Agent.__call__ = hang
{"resume_cli.main()" if committed else "hang()"}
"""
    actual = web.supervise

    def hung(args, **kwargs):
        return actual([sys.executable, "-c", script, *args[3:]], **kwargs)

    monkeypatch.setattr(web, "supervise", hung)
    with server_at(tmp_path) as address, ThreadPoolExecutor() as pool:
        token = reserve(address, path, payload)
        other = reserve(address, "/api/start", {"text": "other"})
        pending = pool.submit(request, address, path, payload, token)
        wait_file(pidfile)
        assert post(address, "/api/stop", {"operation_id": other})[0] == 200
        os.kill(int(pidfile.read_text()), 0)
        status, stopped = post(address, "/api/stop", {"operation_id": token})
        assert status == 200, stopped
        outcome = pending.result(timeout=3)
        assert stopped["response"] == {"status": outcome[0], "body": outcome[1]}
        with pytest.raises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)
        if committed:
            assert stopped["status"] == "completed"
            receipt = workflow.workflow_result(
                tmp_path, session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
            )
            assert all(outcome[1][key] == value for key, value in receipt.items())
        else:
            assert stopped["status"] == "stopped"
        assert post(address, "/api/stop", {"operation_id": token})[0] == 409
    time.sleep(2)
    assert not late.exists()

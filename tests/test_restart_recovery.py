"""Restart/retry completion gates, offline with real persistence and launchers."""

import json
import os
import queue
import shutil
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from http.client import HTTPConnection, RemoteDisconnected
from threading import Thread
from urllib.parse import urlencode

import pytest
from test_approval_contract import checkpoint_path, decide, post, server_at, snapshot, store_at

from shop_voice import workflow
from shop_voice.conversation_service import ConversationService


def get_result(address, identity):
    conn = HTTPConnection(*address, timeout=60)
    try:
        conn.request("GET", "/api/result?" + urlencode(identity))
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_receipt_survives_lost_response_later_intake_and_sdk_deletion(tmp_path, decision):
    cp = workflow.run_workflow(tmp_path)
    # Kill a real fresh interpreter after domain commit, before SDK narration.
    store = store_at(tmp_path)
    commit_revision = store.load_state().revision + int(decision == "approve")
    script = """
import os, sys
from pathlib import Path
from shop_voice import workflow
workflow.Agent.__call__ = lambda *args, **kwargs: os._exit(73)
workflow.resume_workflow(Path(sys.argv[1]), sys.argv[2],
                         session_id=sys.argv[3], proposal_hash=sys.argv[4])
"""
    died = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(tmp_path),
            decision,
            cp["session_id"],
            cp["proposal_hash"],
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert died.returncode == 73, died.stdout + died.stderr
    store.add_order(replace(store.load_state().orders["RUSH-200"], order_id="LATER"))
    shutil.rmtree(tmp_path / f"session_{cp['session_id']}")
    checkpoint_path(tmp_path, cp).unlink()
    unchanged = snapshot(tmp_path)
    identity = {k: cp[k] for k in ("session_id", "proposal_hash")}
    with server_at(tmp_path) as address:
        status, result = get_result(address, identity)
        assert status == 200, result
        assert result["status"] == ("applied" if decision == "approve" else "rejected")
        assert result["decision"] == decision
        assert result["commit_revision"] == commit_revision
        for bad in (
            {**identity, "session_id": "other"},
            {**identity, "proposal_hash": "0" * 64},
            {**identity, "session_id": "../bad"},
            {**identity, "proposal_hash": "BAD"},
        ):
            status, body = get_result(address, bad)
            assert 400 <= status < 500, body
        for replay in ("approve", "reject"):
            status, body = post(address, "/api/decide", {**identity, "decision": replay})
            assert status == 409, body
            assert "result" in body["error"].lower()
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "shop_voice.resume_cli",
            str(tmp_path),
            "result",
            "--session-id",
            cp["session_id"],
            "--proposal-hash",
            cp["proposal_hash"],
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    cli_result = json.loads(completed.stdout.split("RESULT_JSON=")[1])
    assert cli_result == result
    assert snapshot(tmp_path) == unchanged


@contextmanager
def launcher(runtime, *, use_env=False, crash_after_registration=False, extra_args=()):
    env = {**os.environ, "SHOP_VOICE_PORT": "0", "PYTHONUNBUFFERED": "1"}
    args = [sys.executable, "-m", "shop_voice.web"]
    if crash_after_registration:
        # Keep the real HTTP handler and SDK; kill the whole serving interpreter
        # after the SQLite registration commits, before conversation association.
        script = """
import os, sys
from shop_voice import web
supervise = web.supervise
child_script = '''
import os
from shop_voice import prepare_cli
from shop_voice.store import ShopStore
bind = ShopStore.bind_session
def die(self, checkpoint):
    bind(self, checkpoint)
    os._exit(74)
ShopStore.bind_session = die
prepare_cli.main()
'''
def die_after_worker(args, **kwargs):
    result = supervise([sys.executable, '-c', child_script, *args[3:]], **kwargs)
    assert result.returncode == 74
    os._exit(74)  # Child already reaped; now simulate lost HTTP connection.
web.supervise = die_after_worker
web.main()
"""
        args = [sys.executable, "-c", script]
    if use_env:
        env["SHOP_VOICE_RUNTIME_DIR"] = str(runtime)
    else:
        env.pop("SHOP_VOICE_RUNTIME_DIR", None)
        args += ["--runtime-dir", str(runtime)]
    args += list(extra_args)
    process = subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env
    )
    lines = queue.Queue()

    def collect():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    thread = Thread(target=collect, daemon=True)
    thread.start()
    try:
        line = lines.get(timeout=20)
        assert line and "http://127.0.0.1:" in line, line
        port = int(line.strip().rsplit(":", 1)[1])
        assert port > 0, "Launcher must report actual ephemeral port"
        yield ("127.0.0.1", port)
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        thread.join(timeout=5)
        process.stdout.close()
        assert process.poll() is not None
        if crash_after_registration:
            assert process.returncode == 74


def test_real_launcher_three_process_restart(tmp_path):
    with launcher(tmp_path) as address:
        status, body = post(
            address, "/api/start", {"text": "Create an order for 90 caps by Friday"}
        )
        assert status == 200, body
        identity = {
            "session_id": body["session_id"],
            "proposal_hash": body["proposal"]["proposal_hash"],
        }
        assert (tmp_path / "shop.db").is_file()
    with launcher(tmp_path, use_env=True) as address:
        status, body = post(address, "/api/decide", {**identity, "decision": "approve"})
        assert status == 200, body
        assert body["status"] == "applied"
        assert body["plan_applied_count"] == 1
        revision = body["commit_revision"]
    with launcher(tmp_path) as address:
        status, body = get_result(address, identity)
        assert status == 200, body
        assert body["status"] == "applied"
        assert body["commit_revision"] == revision
        unchanged = snapshot(tmp_path)
        for decision in ("approve", "reject"):
            status, body = post(address, "/api/decide", {**identity, "decision": decision})
            assert status == 409, body
        assert snapshot(tmp_path) == unchanged
    assert sum(e.event_type == "plan_applied" for e in store_at(tmp_path).audit_events()) == 1


def test_missing_checkpoint_recovered_by_start_without_duplicate_intake(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    checkpoint_path(tmp_path, cp).unlink()
    unchanged = snapshot(tmp_path)
    recovered = workflow.run_workflow(tmp_path)
    assert recovered == cp
    assert json.loads(checkpoint_path(tmp_path, cp).read_text()) == cp
    assert snapshot(tmp_path) == unchanged
    assert decide(tmp_path, cp)["status"] == "applied"


def test_publication_failure_recoverable_and_atomic(tmp_path, monkeypatch):
    original = workflow.os.replace
    calls = []

    def fail(source, target):
        from pathlib import Path

        if Path(target).parent.name != "checkpoints":
            return original(source, target)
        calls.append((source, target))
        assert json.loads(Path(source).read_text())["session_id"] == "original-review"
        raise OSError("injected publication interruption")

    monkeypatch.setattr(workflow.os, "replace", fail)
    with pytest.raises(OSError, match="original-review.*[a-f0-9]{64}"):
        workflow.run_workflow(tmp_path, session_id="original-review")
    assert calls, "Checkpoint must publish via atomic replace"
    unchanged = snapshot(tmp_path)
    monkeypatch.setattr(workflow.os, "replace", original)
    # A partial *unpublished* file can only be recovered explicitly.
    path = tmp_path / "checkpoints" / "original-review.json"
    path.write_text('{"partial":')
    with pytest.raises(ValueError):
        workflow.run_workflow(tmp_path)
    recovered = workflow.run_workflow(tmp_path, recover_checkpoint=True)
    assert recovered["session_id"] == "original-review"
    assert json.loads(path.read_text()) == recovered
    assert snapshot(tmp_path) == unchanged
    assert decide(tmp_path, recovered)["status"] == "applied"


def test_published_malformed_checkpoint_is_not_silently_repaired(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    checkpoint_path(tmp_path, cp).write_text('{"partial":')
    unchanged = snapshot(tmp_path)
    with pytest.raises(ValueError):
        decide(tmp_path, cp)
    with pytest.raises(ValueError):
        workflow.run_workflow(tmp_path, recover_checkpoint=True)
    assert snapshot(tmp_path) == unchanged


def test_fixture_process_dies_after_registration_explicit_recovery_restores_review(tmp_path):
    script = """
import os, sys
from pathlib import Path
from shop_voice import workflow
from shop_voice.store import ShopStore
bind = ShopStore.bind_session
def die(self, checkpoint):
    bind(self, checkpoint)
    os._exit(74)
ShopStore.bind_session = die
workflow.run_workflow(Path(sys.argv[1]), session_id="registered-before-death")
"""
    died = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert died.returncode == 74, died.stdout + died.stderr
    before = snapshot(tmp_path)
    original = store_at(tmp_path).session_bindings()[0]
    assert not checkpoint_path(tmp_path, original).exists()
    # Operator fixture recovery is separate from a new conversational request.
    recovered = workflow.run_workflow(tmp_path, session_id=original["session_id"])
    assert recovered == original
    assert json.loads(checkpoint_path(tmp_path, original).read_text()) == original
    assert snapshot(tmp_path) == before


def test_conversation_start_retry_after_process_death_reuses_original_registration(tmp_path):
    payload = {
        "text": "Create an order for 12 polos by Tuesday",
        "client_id": "browser-before-death",
        "operation_id": "create-before-death",
    }
    with (
        launcher(tmp_path, crash_after_registration=True) as address,
        pytest.raises(RemoteDisconnected),
    ):
        post(address, "/api/start", payload)
    store = store_at(tmp_path)
    bindings = store.session_bindings()
    assert len(bindings) == 1
    original = bindings[0]
    request_id = original["target_order_id"]
    assert request_id != "RUSH-200" and original["preparation_id"]
    order = store.load_state().orders[request_id]
    assert (order.product_code, order.quantity, order.requested_day) == (
        "POLO-EMB",
        12,
        "2026-09-08",
    )
    coordinator = ConversationService(store)
    assert coordinator.get(request_id).session_id is None
    assert not checkpoint_path(tmp_path, original).exists()
    before = snapshot(tmp_path)
    with launcher(tmp_path) as address:
        status, body = post(address, "/api/start", payload)
        assert status == 200, body
        assert body["conversation_id"] == request_id
        assert body["session_id"] == original["session_id"]
        assert body["proposal"]["proposal_hash"] == original["proposal_hash"]
        assert body["proposal"]["target_order_id"] == request_id
        assert post(address, "/api/start", payload) == (200, body)
    assert coordinator.get(request_id).session_id == original["session_id"]
    assert store.load_state().orders[request_id] == order
    assert store.session_bindings() == bindings
    assert json.loads(checkpoint_path(tmp_path, original).read_text()) == original
    assert snapshot(tmp_path) == before
    assert sum(e.event_type == "request_intake" for e in store.audit_events()) == 1
    with store._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1


def test_new_conversation_does_not_hijack_unpublished_fixture(tmp_path):
    fixture = workflow.run_workflow(tmp_path)
    checkpoint_path(tmp_path, fixture).unlink()
    with server_at(tmp_path) as address:
        status, body = post(
            address, "/api/start", {"text": "Create an order for 12 polos by Tuesday"}
        )
        assert status == 200, body
        assert body["session_id"] != fixture["session_id"]
        assert body["conversation_id"] != fixture["target_order_id"]
        assert body["proposal"]["proposal_hash"] != fixture["proposal_hash"]
    store = store_at(tmp_path)
    assert store.load_state().orders[fixture["target_order_id"]].quantity == 90
    assert store.load_state().orders[body["conversation_id"]].quantity == 12
    assert not checkpoint_path(tmp_path, fixture).exists()
    assert len(store.session_bindings()) == 2


def test_missing_checkpoint_recovery_verifies_sdk_pending(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    checkpoint_path(tmp_path, cp).unlink()
    agent_path = next((tmp_path / f"session_{cp['session_id']}").rglob("agent.json"))
    agent_path.write_text(agent_path.read_text().replace(cp["proposal_hash"], "0" * 64))
    unchanged = snapshot(tmp_path)
    with pytest.raises(ValueError, match="pending|interrupt"):
        workflow.run_workflow(tmp_path)
    assert not checkpoint_path(tmp_path, cp).exists()
    assert snapshot(tmp_path) == unchanged

"""Real child termination, reaping and durable SQLite recovery."""

import os
import sys
import threading
import time

import pytest

from shop_voice import workflow


def test_supervisor_api():
    from shop_voice import web

    assert hasattr(web, "supervise")


@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.parametrize("crash", [None, 0, 1, 74])
def test_http_timeout_after_commit_uses_exact_receipt(tmp_path, monkeypatch, decision, crash):
    from test_approval_contract import post, server_at

    from shop_voice import web

    cp = workflow.run_workflow(tmp_path)
    actual = web.supervise
    script = """
import time
from shop_voice import workflow, resume_cli
workflow.Agent.__call__ = lambda *a, **kw: time.sleep(30)
resume_cli.main()
"""
    if crash is not None:
        script = script.replace("time.sleep(30)", f"__import__('os')._exit({crash})")

    def hung(args, **kwargs):
        return actual([sys.executable, "-c", script, *args[3:]], timeout=1.5)

    monkeypatch.setattr(web, "supervise", hung)
    with server_at(tmp_path) as address:
        status, body = post(
            address,
            "/api/decide",
            {
                "decision": decision,
                "session_id": cp["session_id"],
                "proposal_hash": cp["proposal_hash"],
            },
        )
    assert status == 200, body
    receipt = workflow.workflow_result(
        tmp_path, session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
    )
    assert all(body[k] == v for k, v in receipt.items())
    assert ("worker exited" if crash is not None else "deadline") in body["narration_warning"]


def test_http_preparation_killed_after_registration_retries_safely(tmp_path, monkeypatch):
    from test_approval_contract import post, server_at

    from shop_voice import web
    from shop_voice.conversation_workflow import ConversationWorkflow

    actual = web.supervise
    script = """
import time
from shop_voice import workflow, prepare_cli
original = workflow._run_workflow
def hang(*a, **kw):
    cp = original(*a, **kw)
    time.sleep(30)
    return cp
workflow._run_workflow = hang
prepare_cli.main()
"""

    def hung(args, **kwargs):
        return actual([sys.executable, "-c", script, *args[3:]], timeout=1.5)

    payload = {
        "text": "Create an order for 12 polos by Tuesday",
        "client_id": "test",
        "operation_id": "same",
    }
    monkeypatch.setattr(web, "supervise", hung)
    with server_at(tmp_path) as address:
        status, body = post(address, "/api/start", payload)
        assert status == 500, body
        app = ConversationWorkflow(tmp_path)
        bindings = app.store.session_bindings()
        assert len(bindings) == 1
        cp = bindings[0]
        with pytest.raises(ValueError):
            workflow.resume_workflow(
                tmp_path, "approve", session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
            )
        before = app.store.domain_digest()
        time.sleep(0.1)
        assert app.store.domain_digest() == before
        monkeypatch.setattr(web, "supervise", actual)
        status, body = post(address, "/api/start", payload)
        assert status == 200, body
        assert body["session_id"] == cp["session_id"]
        assert len([e for e in app.store.audit_events() if e.event_type == "request_intake"]) == 1


@pytest.mark.parametrize("cancel", [False, True])
def test_hung_child_reaped_without_late_sqlite_write(tmp_path, cancel):
    from shop_voice.supervision import ExecutionStopped, supervise

    pidfile = tmp_path / "pid"
    database = tmp_path / "late.db"
    code = f"""
import os, signal, sqlite3, time
from pathlib import Path
from shop_voice.sessions import runtime_lock
with runtime_lock(Path({str(tmp_path)!r})):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path({str(pidfile)!r}).write_text(str(os.getpid()))
    time.sleep(2)
    sqlite3.connect({str(database)!r}).execute('CREATE TABLE late(x)')
"""
    event = threading.Event()
    timer = threading.Timer(0.7, event.set)
    if cancel:
        timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(ExecutionStopped, match="cancelled" if cancel else "deadline"):
            supervise([sys.executable, "-c", code], timeout=0.9, cancel=event)
    finally:
        timer.cancel()
    assert time.monotonic() - started < 2
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    from shop_voice.sessions import runtime_lock

    with runtime_lock(tmp_path):
        pass
    time.sleep(1.3)
    assert not database.exists()
    assert supervise([sys.executable, "-c", "print('fresh')"], timeout=2).stdout.strip() == "fresh"


def test_prepared_cooperative_exhaustion_retries_same_intake(tmp_path, monkeypatch):
    from test_conversation_service import create, send
    from test_conversation_workflow import prepare
    from test_execution_budget import RepeatingModel

    from shop_voice.conversation_workflow import ConversationWorkflow

    app = ConversationWorkflow(tmp_path)
    ready = send(
        app.coordinator, create(app.coordinator), "Create an order for 12 polos by Tuesday"
    )
    original = workflow._configured_model
    monkeypatch.setattr(workflow, "_configured_model", lambda **kwargs: RepeatingModel())
    monkeypatch.setattr(workflow, "EXECUTION_BUDGET", workflow.ExecutionBudget(max_iterations=2))
    with pytest.raises(workflow.ExecutionBudgetExceeded):
        prepare(app, ready)
    assert app.store.session_bindings() == []
    assert len([e for e in app.store.audit_events() if e.event_type == "request_intake"]) == 1
    monkeypatch.setattr(workflow, "_configured_model", original)
    monkeypatch.setattr(workflow, "EXECUTION_BUDGET", workflow.ExecutionBudget())
    result = prepare(app, ready)
    assert result.session_id
    assert len([e for e in app.store.audit_events() if e.event_type == "request_intake"]) == 1

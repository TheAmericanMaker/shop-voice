"""Offline approval/session safety; real SQLite, SDK persistence and loopback HTTP."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Barrier, Thread

import pytest

from shop_voice import workflow
from shop_voice.store import ShopStore
from shop_voice.web import INDEX_HTML, Handler


def store_at(path):
    return ShopStore(path / "shop.db")


def snapshot(path):
    store = store_at(path)
    return store.domain_digest(), store.audit_events()


def decide(path, cp, decision="approve", **overrides):
    args = {"session_id": cp["session_id"], "proposal_hash": cp["proposal_hash"]}
    args.update(overrides)
    return workflow.resume_workflow(path, decision, **args)


def checkpoint_path(path, cp):
    return path / "checkpoints" / f"{cp['session_id']}.json"


@pytest.mark.parametrize("fields", [{}, {"session_id": "tab"}, {"proposal_hash": "0" * 64}])
def test_review_identity_required_before_writes(tmp_path, fields):
    workflow.run_workflow(tmp_path)
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="(?i)session|hash"):
        workflow.resume_workflow(tmp_path, "approve", **fields)
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "identity", ["../escape", "/tmp/escape", "a/b", "a\\b", "..", "", "x" * 129]
)
def test_session_identifier_is_not_a_path(tmp_path, identity):
    with pytest.raises(ValueError, match="(?i)session"):
        workflow.run_workflow(tmp_path / "runtime", session_id=identity)
    assert not (tmp_path / "runtime").exists()


def test_inprocess_resume_is_supported(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    assert checkpoint_path(tmp_path, cp).is_file()
    assert cp["session_id"] != cp["shop_id"]
    before = store_at(tmp_path).load_state()
    result = decide(tmp_path, cp)
    assert result["plan_applied_count"] == 1
    assert result["final_state_revision"] == before.revision + 1


@pytest.mark.parametrize("overrides", [{"proposal_hash": "0" * 64}, {"session_id": "other-tab"}])
def test_wrong_hash_or_cross_session_refuses_without_writes(tmp_path, overrides):
    cp = workflow.run_workflow(tmp_path)
    before = snapshot(tmp_path)
    with pytest.raises(ValueError):
        decide(tmp_path, cp, **overrides)
    assert snapshot(tmp_path) == before


def test_duplicate_fixture_refuses_without_mixing_tabs(tmp_path):
    cp = workflow.run_workflow(tmp_path, session_id="tab-one")
    before = snapshot(tmp_path)
    checkpoint = checkpoint_path(tmp_path, cp).read_bytes()
    with pytest.raises(ValueError, match="(?i)duplicate|already exists"):
        workflow.run_workflow(tmp_path, session_id="tab-two")
    assert snapshot(tmp_path) == before
    assert checkpoint_path(tmp_path, cp).read_bytes() == checkpoint
    assert not (tmp_path / "checkpoints" / "tab-two.json").exists()
    assert decide(tmp_path, cp)["plan_applied_count"] == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_id", "another"),
        ("target_order_id", "JERSEY-310"),
        ("provider", "bedrock-workflow"),
        ("model_id", "changed"),
        ("agent_id", "other-agent"),
        ("proposal_hash", "0" * 64),
        ("digest_at_interrupt", "0" * 64),
        ("shop_id", "another-shop"),
    ],
)
def test_checkpoint_binding_tamper_refuses(tmp_path, field, value):
    cp = workflow.run_workflow(tmp_path)
    tampered = {**cp, field: value}
    checkpoint_path(tmp_path, cp).write_text(json.dumps(tampered))
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="(?i)checkpoint|binding"):
        decide(tmp_path, cp)
    assert snapshot(tmp_path) == before


def test_canonical_payload_tamper_refuses_before_decision(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    store = store_at(tmp_path)
    with store._connect() as conn:
        payload = json.loads(conn.execute("SELECT payload FROM production_proposals").fetchone()[0])
        payload["communication_drafts"][0]["body"] = "Unreviewed content"
        conn.execute("UPDATE production_proposals SET payload = ?", (json.dumps(payload),))
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="(?i)canonical|integrity|hash"):
        decide(tmp_path, cp)
    assert snapshot(tmp_path) == before


def test_pending_interrupt_hash_tamper_refuses(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    agent_path = next((tmp_path / f"session_{cp['session_id']}").rglob("agent.json"))
    original = agent_path.read_text()
    assert cp["proposal_hash"] in original
    agent_path.write_text(original.replace(cp["proposal_hash"], "0" * 64))
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="(?i)pending|interrupt"):
        decide(tmp_path, cp)
    assert snapshot(tmp_path) == before


def test_changed_trusted_server_config_refuses(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="(?i)config|binding"):
        decide(tmp_path, cp, model_id="different-server-model")
    assert snapshot(tmp_path) == before


def test_intake_advances_freshness_and_stale_tab_refuses(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    store = store_at(tmp_path)
    before = store.load_state()
    store.add_order(replace(before.orders["RUSH-200"], order_id="NEW-INTAKE"))
    assert store.load_state().revision == before.revision + 1
    unchanged = snapshot(tmp_path)
    with pytest.raises(ValueError, match="(?i)state changed|stale"):
        decide(tmp_path, cp)
    assert snapshot(tmp_path) == unchanged


@pytest.mark.parametrize("replay", ["approve", "reject"])
def test_rejection_is_terminal_and_intake_is_retained(tmp_path, replay):
    cp = workflow.run_workflow(tmp_path)
    before_state = store_at(tmp_path).load_state()
    assert decide(tmp_path, cp, "reject")["plan_applied_count"] == 0
    assert store_at(tmp_path).load_state() == before_state
    assert "RUSH-200" in before_state.orders
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="(?i)terminal|decided|rejected"):
        decide(tmp_path, cp, replay)
    assert snapshot(tmp_path) == before
    assert len([e for e in before[1] if e.event_type == "approval_rejected"]) == 1


def atomic_decide(path, cp, decision):
    return store_at(path).decide_session(
        checkpoint=cp,
        reviewed_hash=cp["proposal_hash"],
        decision=decision,
        config={key: cp[key] for key in ("provider", "model_id", "aws_profile", "aws_region")},
        actor="test-owner",
    )


@pytest.mark.parametrize("decisions", [("approve", "approve"), ("approve", "reject")])
def test_sqlite_serializes_concurrent_decisions_exactly_once(tmp_path, decisions):
    cp = workflow.run_workflow(tmp_path)
    barrier = Barrier(2)

    def submit(decision):
        barrier.wait(timeout=10)
        try:
            return atomic_decide(tmp_path, cp, decision)
        except ValueError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, decisions))
    assert sum(isinstance(r, dict) for r in results) == 1
    assert sum(isinstance(r, ValueError) for r in results) == 1
    events = store_at(tmp_path).audit_events()
    accepted = [e for e in events if e.event_type in {"approval_granted", "approval_rejected"}]
    applied = [e for e in events if e.event_type == "plan_applied"]
    assert len(accepted) == 1
    assert len(applied) == (accepted[0].event_type == "approval_granted")


def test_state_change_between_resume_validation_and_apply_refuses(tmp_path, monkeypatch):
    cp = workflow.run_workflow(tmp_path)
    real = ShopStore.decide_session
    captured = []

    def change_then_decide(self, **kwargs):
        self.add_order(replace(self.load_state().orders["RUSH-200"], order_id="RACING-INTAKE"))
        captured.append(snapshot(tmp_path))
        return real(self, **kwargs)

    monkeypatch.setattr(ShopStore, "decide_session", change_then_decide)
    with pytest.raises(ValueError, match="(?i)state changed|stale"):
        decide(tmp_path, cp)
    assert snapshot(tmp_path) == captured[0]


def test_fresh_interpreter_explicit_review_contract(tmp_path):
    cp = workflow.run_workflow(tmp_path)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "shop_voice.resume_cli",
            str(tmp_path),
            "approve",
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
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"plan_applied_count": 1' in result.stdout
    assert (
        len([e for e in store_at(tmp_path).audit_events() if e.event_type == "plan_applied"]) == 1
    )


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_sdk_failure_after_commit_keeps_terminal_decision(tmp_path, monkeypatch, decision):
    """A narration failure must not misreport an already committed decision."""
    cp = workflow.run_workflow(tmp_path)
    store = store_at(tmp_path)
    before = store.load_state()

    def fail_resume(self, *args, **kwargs):
        raise RuntimeError("injected SDK failure after domain commit")

    monkeypatch.setattr(workflow.Agent, "__call__", fail_resume)
    result = decide(tmp_path, cp, decision)
    assert result["status"] == ("applied" if decision == "approve" else "rejected")
    assert result["decision"] == decision
    assert result["commit_revision"] == before.revision + int(decision == "approve")
    assert result["narration_warning"] == "Decision committed; SDK narration failed"
    approved = decision == "approve"
    assert store.load_state().revision == before.revision + int(approved)
    if not approved:
        assert store.load_state() == before
    with store._connect() as connection:
        row = connection.execute(
            "SELECT status FROM workflow_sessions WHERE session_id = ?", (cp["session_id"],)
        ).fetchone()
        assert row["status"] == ("applied" if approved else "rejected")
        assert connection.execute("SELECT COUNT(*) FROM approval_decisions").fetchone()[0] == 1
    events = store.audit_events()
    assert sum(e.event_type == "plan_applied" for e in events) == int(approved)
    unchanged = snapshot(tmp_path)
    for replay in ("approve", "reject"):
        with pytest.raises(ValueError, match="terminal|decided"):
            decide(tmp_path, cp, replay)
        assert snapshot(tmp_path) == unchanged


@contextmanager
def server_at(path):
    from shop_voice.provider import ProviderConfig
    from shop_voice.runtime_provider import bind_runtime_provider

    if not (path / "provider.json").exists():
        bind_runtime_provider(path, ProviderConfig())
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.runtime_dir = str(path)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server.server_address
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def post(address, path, payload):
    connection = HTTPConnection(*address, timeout=60)
    try:
        connection.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def test_server_restart_restores_exact_review(tmp_path):
    with server_at(tmp_path) as address:
        status, body = post(
            address, "/api/start", {"text": "Create an order for 90 caps by Friday"}
        )
        assert status == 200, body
        assert body.get("session_id"), body
        reviewed = {
            "session_id": body["session_id"],
            "proposal_hash": body["proposal"]["proposal_hash"],
        }
        assert all("source" in c for c in body["proposal"]["schedule_changes"])
    with server_at(tmp_path) as address:
        before = snapshot(tmp_path)
        for payload in (
            {"decision": "approve"},
            {"decision": "approve", **reviewed, "proposal_hash": "0" * 64},
            {"decision": "approve", **reviewed, "provider": "bedrock-workflow"},
        ):
            status, refused = post(address, "/api/decide", payload)
            assert 400 <= status < 500, refused
            assert snapshot(tmp_path) == before
        status, accepted = post(address, "/api/decide", {"decision": "approve", **reviewed})
        assert status == 200, accepted
        assert accepted["plan_applied_count"] == 1


def test_browser_sends_displayed_identity_and_exposes_sources():
    assert "session_id: reviewed.session_id" in INDEX_HTML
    assert "proposal_hash: reviewed.proposal_hash" in INDEX_HTML
    assert "c.source" in INDEX_HTML

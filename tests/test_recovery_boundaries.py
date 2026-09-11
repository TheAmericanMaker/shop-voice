"""Public boundary checks for durable outcomes and fail-closed checkpoints."""

import json
import subprocess
import sys

import pytest
from test_approval_contract import checkpoint_path, decide, post, server_at, snapshot

from shop_voice import web, workflow


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_http_and_real_cli_sdk_failure_report_committed_outcome(tmp_path, monkeypatch, decision):
    cp = workflow.run_workflow(tmp_path)
    run = subprocess.run
    script = """
import sys
from shop_voice import workflow, resume_cli

def fail(*args, **kwargs):
    raise RuntimeError("injected narration failure")
workflow.Agent.__call__ = fail
resume_cli.main()
"""
    completed = []

    def injected_run(args, **kwargs):
        # Keep the actual CLI/parser/store/SDK restoration in a fresh interpreter.
        result = run([sys.executable, "-c", script, *args[3:]], **kwargs)
        completed.append(result)
        return result

    monkeypatch.setattr(web.subprocess, "run", injected_run)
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
    assert completed[0].returncode == 0, completed[0].stdout
    assert "RESUME_REFUSED" not in completed[0].stdout
    assert status == 200, body
    assert body["status"] == ("applied" if decision == "approve" else "rejected")
    assert body["decision"] == decision
    assert "injected narration failure" in body["narration_warning"]


@pytest.mark.parametrize("payload", [[], None, "checkpoint", 3])
def test_nonobject_checkpoint_refuses_as_validation_error(tmp_path, payload):
    cp = workflow.run_workflow(tmp_path)
    checkpoint_path(tmp_path, cp).write_text(json.dumps(payload))
    before = snapshot(tmp_path)
    with pytest.raises(ValueError, match="checkpoint|Checkpoint"):
        decide(tmp_path, cp)
    assert snapshot(tmp_path) == before


def test_ui_exposes_narration_warning_separately():
    assert "r.narration_warning" in web.INDEX_HTML
    assert "r.status === 'applied'" in web.INDEX_HTML

"""Offline CLI wiring and report checks; temp reports identify the offline provider."""

import json
import sys

import pytest

from shop_voice import bedrock_evidence, resume_cli, workflow


class WiringVerified(Exception):
    """Stop at an external boundary after checking its arguments."""


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_evidence_resume_passes_review_identity_and_operator_config(
    tmp_path, monkeypatch, decision
):
    runtime = tmp_path / "runtime"
    output = tmp_path / "not-live-evidence.json"
    checkpoint = {"session_id": "reviewed-session", "proposal_hash": "a" * 64}
    config = {
        "provider": bedrock_evidence.BEDROCK_WORKFLOW_PROVIDER,
        "model_id": bedrock_evidence.BEDROCK_MODEL_ID,
        "aws_profile": "offline-test-profile",
        "aws_region": "us-west-2",
    }

    def start(path, **kwargs):
        assert path == runtime
        assert kwargs == config
        return checkpoint

    def resume(command, **kwargs):
        assert command[:5] == [
            sys.executable,
            "-m",
            "shop_voice.resume_cli",
            str(runtime),
            decision,
        ]
        options = dict(zip(command[5::2], command[6::2], strict=True))
        assert options == {
            "--session-id": checkpoint["session_id"],
            "--proposal-hash": checkpoint["proposal_hash"],
            "--provider": config["provider"],
            "--model-id": config["model_id"],
            "--aws-profile": config["aws_profile"],
            "--aws-region": config["aws_region"],
        }
        assert kwargs == {"capture_output": True, "text": True, "timeout": 600, "check": False}
        raise WiringVerified

    monkeypatch.setenv("SHOP_VOICE_AWS_PROFILE", config["aws_profile"])
    monkeypatch.setenv("SHOP_VOICE_AWS_REGION", config["aws_region"])
    monkeypatch.setattr(sys, "argv", ["bedrock_evidence", decision, str(output)])
    monkeypatch.setattr(bedrock_evidence.tempfile, "mkdtemp", lambda **_: str(runtime))
    monkeypatch.setattr(bedrock_evidence, "run_workflow", start)
    monkeypatch.setattr(bedrock_evidence.subprocess, "run", resume)
    with pytest.raises(WiringVerified):
        bedrock_evidence.main()
    assert not output.exists()


def test_resume_cli_forwards_explicit_trusted_config(tmp_path, monkeypatch, capsys):
    options = {
        "session_id": "reviewed-session",
        "proposal_hash": "b" * 64,
        "provider": "bedrock-workflow",
        "model_id": "amazon.nova-lite-v1:0",
        "aws_profile": "offline-test-profile",
        "aws_region": "us-west-2",
    }
    argv = ["resume_cli", str(tmp_path), "reject"]
    for key, value in options.items():
        argv.extend(["--" + key.replace("_", "-"), value])
    captured = []

    def resume(path, decision, **kwargs):
        captured.append((path, decision, kwargs))
        raise WiringVerified("offline boundary reached")

    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(resume_cli, "resume_workflow", resume)
    with pytest.raises(SystemExit) as error:
        resume_cli.main()
    assert error.value.code == 1
    assert captured == [(tmp_path, "reject", options)]
    assert "offline boundary reached" in capsys.readouterr().out


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_report_uses_current_intake_revision_offline(tmp_path, monkeypatch, decision):
    """Run the actual CLI subprocess and SQLite, substituting only provider constants."""
    output = tmp_path / "offline-report.json"
    monkeypatch.setattr(bedrock_evidence, "BEDROCK_WORKFLOW_PROVIDER", workflow.WORKFLOW_PROVIDER)
    monkeypatch.setattr(bedrock_evidence, "BEDROCK_MODEL_ID", workflow.WORKFLOW_MODEL_ID)
    monkeypatch.setenv("SHOP_VOICE_AWS_PROFILE", "offline-unused-profile")
    monkeypatch.setenv("SHOP_VOICE_AWS_REGION", "us-west-2")
    monkeypatch.setattr(bedrock_evidence.tempfile, "mkdtemp", lambda **_: str(tmp_path / "runtime"))
    monkeypatch.setattr(sys, "argv", ["bedrock_evidence", decision, str(output)])
    bedrock_evidence.main()
    report = json.loads(output.read_text())
    assert report["provider"] == workflow.WORKFLOW_PROVIDER
    assert report["model_id"] == workflow.WORKFLOW_MODEL_ID
    assert report["final_state_revision"] == (3 if decision == "approve" else 2)
    assert report["process_boundary_proven"] is True
    assert report["workflow_passed"] is True

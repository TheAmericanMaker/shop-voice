"""Evidence schema tests: the committed Bedrock reports must stay sanitized."""

from __future__ import annotations

import json
import re
from pathlib import Path

EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence"

REQUIRED_KEYS = {
    "provider",
    "model_id",
    "aws_region",
    "decision",
    "proposal_hash",
    "interrupt_name",
    "start_process_id",
    "resume_process_id",
    "process_boundary_proven",
    "final_state_revision",
    "plan_applied_count",
    "final_stop_reason",
    "audit_event_types",
    "workflow_passed",
    "recorded_at",
}

SENSITIVE_PATTERNS = [
    r"arn:aws",
    r"\b\d{12}\b",
    r"AKIA",
    r"ASIA",
    r"/home/",
    r"aws_profile",
    r"session_id",
    r"\b[\w-]+-bedrock\b",  # named AWS CLI profiles
]


def test_bedrock_evidence_reports_are_sanitized_and_complete() -> None:
    reports = sorted(EVIDENCE_DIR.glob("bedrock-*.json"))
    assert len(reports) == 2, reports
    for path in reports:
        raw = path.read_text()
        for pattern in SENSITIVE_PATTERNS:
            assert not re.search(pattern, raw), f"{path.name} matched {pattern}"
        data = json.loads(raw)
        assert REQUIRED_KEYS <= set(data), f"{path.name} missing keys"
        assert data["provider"] == "bedrock-workflow"
        assert data["model_id"] == "amazon.nova-lite-v1:0"
        assert data["process_boundary_proven"] is True
        assert data["workflow_passed"] is True
        if data["decision"] == "reject":
            assert data["final_state_revision"] == 1
            assert data["plan_applied_count"] == 0
        else:
            assert data["final_state_revision"] == 2
            assert data["plan_applied_count"] == 1


def test_bedrock_reports_share_the_canonical_proposal_hash() -> None:
    hashes = {
        json.loads(path.read_text())["proposal_hash"]
        for path in EVIDENCE_DIR.glob("bedrock-*.json")
    }
    assert len(hashes) == 1, hashes

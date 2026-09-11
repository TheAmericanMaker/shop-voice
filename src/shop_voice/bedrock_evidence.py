"""Bedrock evidence CLI: run the judged live workflow and write evidence.

Runs the complete eight-tool workflow on Amazon Bedrock (Nova Lite) for one
decision path, then writes a sanitized evidence report. The report carries
only observed facts: provider, model id, region, decision, proposal hash,
revision, application count, process ids, and audit event types. No account
ids, ARNs, credentials, profiles, session ids, or private paths.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from shop_voice.sessions import validate_review_hash, validate_session_id
from shop_voice.store import ShopStore
from shop_voice.workflow import (
    BEDROCK_MODEL_ID,
    BEDROCK_WORKFLOW_PROVIDER,
    DEFAULT_AWS_REGION,
    run_workflow,
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] not in {"reject", "approve"}:
        print("usage: python -m shop_voice.bedrock_evidence <reject|approve> <output.json>")
        raise SystemExit(2)
    decision = sys.argv[1]
    output_path = Path(sys.argv[2])
    aws_profile = os.environ.get("SHOP_VOICE_AWS_PROFILE")
    aws_region = os.environ.get("SHOP_VOICE_AWS_REGION", DEFAULT_AWS_REGION)
    if not aws_profile:
        print("SHOP_VOICE_AWS_PROFILE is required")
        raise SystemExit(2)

    runtime_dir = Path(tempfile.mkdtemp(prefix="shop-voice-bedrock-"))
    checkpoint = run_workflow(
        runtime_dir,
        provider=BEDROCK_WORKFLOW_PROVIDER,
        model_id=BEDROCK_MODEL_ID,
        aws_profile=aws_profile,
        aws_region=aws_region,
    )

    # The resume path must cross a real process boundary.
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "shop_voice.resume_cli",
            str(runtime_dir),
            decision,
            "--session-id",
            validate_session_id(checkpoint["session_id"]),
            "--proposal-hash",
            validate_review_hash(checkpoint["proposal_hash"]),
            "--provider",
            BEDROCK_WORKFLOW_PROVIDER,
            "--model-id",
            BEDROCK_MODEL_ID,
            "--aws-profile",
            aws_profile,
            "--aws-region",
            aws_region,
        ],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if completed.returncode != 0:
        print(completed.stdout)
        print(completed.stderr)
        raise SystemExit(1)
    result = None
    for line in completed.stdout.splitlines():
        marker = "RESULT_JSON="
        if marker in line:
            result = json.loads(line[line.index(marker) + len(marker) :])
            break
    if result is None:
        print("resume produced no result")
        raise SystemExit(1)

    store = ShopStore(runtime_dir / "shop.db")
    proposal = store.load_proposal(validate_review_hash(checkpoint["proposal_hash"]))
    if proposal is None:
        raise RuntimeError("Reviewed proposal is missing from evidence store")
    audit_event_types = [event.event_type for event in store.audit_events()]
    report = {
        "provider": BEDROCK_WORKFLOW_PROVIDER,
        "model_id": BEDROCK_MODEL_ID,
        "aws_region": aws_region,
        "decision": decision,
        "proposal_hash": checkpoint["proposal_hash"],
        "interrupt_name": checkpoint["interrupt_name"],
        "start_process_id": checkpoint["start_process_id"],
        "resume_process_id": result.get("resume_process_id"),
        "process_boundary_proven": (
            result.get("resume_process_id") is not None
            and result["resume_process_id"] != checkpoint["start_process_id"]
        ),
        "final_state_revision": result["final_state_revision"],
        "plan_applied_count": result["plan_applied_count"],
        "final_stop_reason": result["stop_reason"],
        "audit_event_types": audit_event_types,
        "workflow_passed": (
            result["final_state_revision"] == proposal.base_revision + 1
            and result["plan_applied_count"] == 1
            if decision == "approve"
            else result["final_state_revision"] == proposal.base_revision
            and result["plan_applied_count"] == 0
        ),
        "recorded_at": utc_now(),
    }
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(f"evidence written: {output_path}")
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

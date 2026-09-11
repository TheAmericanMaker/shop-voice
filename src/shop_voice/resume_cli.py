"""Explicit reviewed-session CLI, also used to prove fresh-process resume."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from shop_voice.workflow import (
    WORKFLOW_MODEL_ID,
    WORKFLOW_PROVIDER,
    resume_workflow,
    workflow_result,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime_dir", type=Path)
    parser.add_argument("decision", choices=("approve", "reject", "result"))
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--proposal-hash", required=True)
    # CLI arguments are operator-owned configuration, never forwarded from HTTP.
    parser.add_argument("--provider", default=WORKFLOW_PROVIDER)
    parser.add_argument("--model-id", default=WORKFLOW_MODEL_ID)
    parser.add_argument("--aws-profile")
    parser.add_argument("--aws-region")
    args = parser.parse_args()
    try:
        if args.decision == "result":
            result = workflow_result(
                args.runtime_dir, session_id=args.session_id, proposal_hash=args.proposal_hash
            )
        else:
            result = resume_workflow(
                args.runtime_dir,
                args.decision,
                session_id=args.session_id,
                proposal_hash=args.proposal_hash,
                provider=args.provider,
                model_id=args.model_id,
                aws_profile=args.aws_profile,
                aws_region=args.aws_region,
            )
    except Exception as error:  # noqa: BLE001 — the CLI reports the refusal
        print(f"RESUME_REFUSED: {error}")
        raise SystemExit(1)
    print(f"\nRESULT_JSON={json.dumps(result, sort_keys=True)}")


if __name__ == "__main__":
    main()

"""Resume CLI: run the resume path in a genuinely fresh process.

The process boundary is the product. This entry point exists so the resume
path can be exercised from a separate interpreter, which is the only honest
way to prove restart-safe approval.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from shop_voice.workflow import resume_workflow


def main() -> None:
    if len(sys.argv) != 3:
        print("usage: python -m shop_voice.resume_cli <runtime_dir> <approve|reject>")
        raise SystemExit(2)
    runtime_dir = Path(sys.argv[1])
    decision = sys.argv[2]
    if decision not in {"approve", "reject"}:
        print("decision must be approve or reject")
        raise SystemExit(2)
    try:
        result = resume_workflow(runtime_dir, decision)
    except Exception as error:  # noqa: BLE001 — the CLI reports the refusal
        print(f"RESUME_REFUSED: {error}")
        raise SystemExit(1)
    # Strands logs tool calls and the model's final text to stdout; emit the
    # result on a marker line so callers can parse it deterministically.
    print(f"\nRESULT_JSON={json.dumps(result, sort_keys=True)}")


if __name__ == "__main__":
    main()

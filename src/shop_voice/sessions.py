"""Local session identifiers and cooperative SDK-file serialization.

SQLite remains the authority for decisions. The file lock only keeps cooperating
workflow processes from overwriting Strands session files during run/resume.
"""

import fcntl
import re
from contextlib import contextmanager
from pathlib import Path

CONFIG_KEYS = ("provider", "model_id", "aws_profile", "aws_region")


def validate_session_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value):
        raise ValueError("Invalid or missing session_id")
    return value


def validate_review_hash(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Invalid or missing proposal_hash")
    return value


@contextmanager
def runtime_lock(runtime_dir: Path):
    with (runtime_dir / ".workflow.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)

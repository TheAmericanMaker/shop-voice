"""Operator-owned hard lifecycle for HTTP CLI workers, not direct SDK calls.

Only the owned Popen child is signalled; no fork-from-handler or abandoned
threads. Deadline/cancellation includes waiting for locks and blocking SDK I/O.
Termination adds at most a short grace period before kill; always reap before
returning. Direct fixture/operator SDK CLIs retain cooperative budgets only.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
import time


class ExecutionStopped(RuntimeError):
    """The worker has been stopped and reaped; durable receipts remain truth."""


class WorkerCompletedProcess(subprocess.CompletedProcess):
    worker_result: str


def publish_result(result=None, *, error=None):
    """Trusted CLI code publishes independently of SDK/model output."""
    descriptor = os.environ.get("SHOP_VOICE_RESULT_FD")
    if descriptor is not None:
        with os.fdopen(os.dup(int(descriptor)), "w") as channel:
            json.dump({"result": result, "error": error}, channel)
            channel.flush()


def worker_result(completed):
    """Fail closed on missing/malformed transport, never inspect narration."""
    try:
        envelope = json.loads(getattr(completed, "worker_result", ""))
        if not isinstance(envelope, dict) or set(envelope) != {"result", "error"}:
            raise ValueError("Invalid envelope")
        result, error = envelope["result"], envelope["error"]
        if error is not None:
            if not isinstance(error, str) or result is not None:
                raise ValueError("Invalid refusal")
        elif not isinstance(result, dict):
            raise ValueError("Invalid result")
        return envelope
    except (ValueError, TypeError) as error:
        raise ExecutionStopped("Execution worker exited without a valid trusted result") from error


def supervise(args, *, timeout=60.0, cancel=None):
    if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Execution timeout must be finite and positive")
    deadline = time.monotonic() + timeout
    if cancel is not None and cancel.is_set():
        raise ExecutionStopped("Execution cancelled before launch")
    # Anonymous parent-owned file: model narration only reaches stdout/stderr.
    # Unlike a pipe, large results cannot deadlock while communicate drains logs.
    with (
        tempfile.TemporaryFile() as channel,
        subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            pass_fds=(channel.fileno(),),
            env={**os.environ, "SHOP_VOICE_RESULT_FD": str(channel.fileno())},
        ) as child,
    ):
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise ExecutionStopped("Execution cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ExecutionStopped("Execution deadline exceeded")
                try:
                    out, err = child.communicate(timeout=min(remaining, 0.05))
                    completed = WorkerCompletedProcess(args, child.returncode, out, err)
                    channel.seek(0)
                    completed.worker_result = channel.read().decode("utf-8", errors="replace")
                    return completed
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    child.kill()
            child.wait()

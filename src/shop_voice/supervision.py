"""Operator-owned hard lifecycle for HTTP CLI workers, not direct SDK calls.

Only the owned Popen child is signalled; no fork-from-handler or abandoned
threads. Deadline/cancellation includes waiting for locks and blocking SDK I/O.
Termination adds at most a short grace period before kill; always reap before
returning. Direct fixture/operator SDK CLIs retain cooperative budgets only.
"""

from __future__ import annotations

import math
import subprocess
import time


class ExecutionStopped(RuntimeError):
    """The worker has been stopped and reaped; durable receipts remain truth."""


def supervise(args, *, timeout=60.0, cancel=None):
    if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Execution timeout must be finite and positive")
    deadline = time.monotonic() + timeout
    if cancel is not None and cancel.is_set():
        raise ExecutionStopped("Execution cancelled before launch")
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise ExecutionStopped("Execution cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ExecutionStopped("Execution deadline exceeded")
                try:
                    out, err = child.communicate(timeout=min(remaining, 0.05))
                    return subprocess.CompletedProcess(args, child.returncode, out, err)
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

"""Operator-owned cooperative execution bounds for the synchronous SDK boundary.

Deadline checks run before/after model and tool calls, not while blocking I/O
is in flight. A slow call may exceed the deadline; we wait for it to finish,
then refuse further work. This deliberately does NOT abandon timeout threads.
Use sequential tool execution so no sibling write survives budget exhaustion.
HTTP workers add hard timeout supervision in supervision.py. Direct SDK/operator
CLI invocations remain cooperative-only. Explicit browser Stop uses the HTTP
worker supervisor; New/disconnect do not implicitly cancel execution.
"""

from dataclasses import dataclass
from math import isfinite
from time import monotonic

from strands.hooks import (
    AfterModelCallEvent,
    AfterToolCallEvent,
    BeforeInvocationEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookProvider,
)
from strands.types.exceptions import EventLoopException


class ExecutionBudgetExceeded(RuntimeError):
    """Execution stopped at a safe SDK boundary; not a human review interrupt."""


def invoke_bounded(agent, prompt):
    """Keep SDK failures honest while exposing our typed budget failure."""
    try:
        return agent(prompt)
    except EventLoopException as error:
        cause = error.__cause__
        while isinstance(cause, EventLoopException):
            cause = cause.__cause__
        if isinstance(cause, ExecutionBudgetExceeded):
            raise cause from error
        raise


@dataclass(frozen=True)
class ExecutionBudget:
    """Trusted configuration only; never populated from prompts or HTTP fields."""

    max_tool_calls: int = 16
    max_iterations: int = 16
    max_invalid_tool_calls: int = 3
    wall_seconds: float = 60.0

    def __post_init__(self):
        for name in ("max_tool_calls", "max_iterations", "max_invalid_tool_calls"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if (
            type(self.wall_seconds) not in (int, float)
            or not isfinite(self.wall_seconds)
            or self.wall_seconds <= 0
        ):
            raise ValueError("wall_seconds must be finite and positive")


class ExecutionBudgetHook(HookProvider):
    """Raise out of the SDK loop, rather than feeding cancellation back as text.

    Failed, unknown, and approval-cancelled calls count against the invalid-call
    budget; all attempts (including hook-requested retries) count as tool calls.
    Each invocation starts fresh, so human review idle time is never charged.
    """

    def __init__(self, budget: ExecutionBudget):
        self.budget = budget

    def register_hooks(self, registry, **kwargs):
        registry.add_callback(BeforeInvocationEvent, self.start)
        registry.add_callback(BeforeModelCallEvent, self.before_model)
        registry.add_callback(AfterModelCallEvent, self.check_deadline)
        registry.add_callback(BeforeToolCallEvent, self.before_tool)
        registry.add_callback(AfterToolCallEvent, self.after_tool)

    def start(self, event):
        self.deadline = monotonic() + self.budget.wall_seconds
        self.tool_calls = 0
        self.iterations = 0
        self.invalid_calls = 0

    def check_deadline(self, event):
        if monotonic() >= self.deadline:
            raise ExecutionBudgetExceeded("Execution budget exhausted: deadline")

    def before_model(self, event):
        self.check_deadline(event)
        if self.iterations >= self.budget.max_iterations:
            raise ExecutionBudgetExceeded("Execution budget exhausted: model iterations")
        self.iterations += 1

    def before_tool(self, event):
        self.check_deadline(event)
        if self.invalid_calls >= self.budget.max_invalid_tool_calls:
            raise ExecutionBudgetExceeded("Execution budget exhausted: invalid tool calls")
        if self.tool_calls >= self.budget.max_tool_calls:
            raise ExecutionBudgetExceeded("Execution budget exhausted: tool calls")
        self.tool_calls += 1

    def after_tool(self, event):
        self.check_deadline(event)
        if event.result.get("status") == "error":
            self.invalid_calls += 1
            if self.invalid_calls >= self.budget.max_invalid_tool_calls:
                raise ExecutionBudgetExceeded("Execution budget exhausted: invalid tool calls")

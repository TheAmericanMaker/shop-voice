"""Offline real-SDK budget enforcement; no network inference or timeout threads."""

import asyncio
import time

import pytest
from strands import Agent, tool
from strands.hooks import AfterToolCallEvent, HookProvider
from strands.tools.executors import SequentialToolExecutor

from shop_voice import workflow
from shop_voice.domain import initial_state, rush_order_extraction
from shop_voice.sessions import runtime_lock
from shop_voice.store import ShopStore


class RepeatingModel(workflow.DeterministicWorkflowModel):
    def __init__(self, name="get_inventory", delay=0):
        super().__init__(rush_order_extraction())
        self.SEQUENCE = (name,)
        self.calls = 0
        self.delay = delay
        self.finished = False

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        self.calls += 1
        if self.calls > 12:
            raise RuntimeError("test safety fuse: SDK loop did not stop")
        await asyncio.sleep(self.delay)
        async for event in super().stream([], **kwargs):
            yield event
        self.finished = True


def test_budget_api_is_present():
    assert hasattr(workflow, "ExecutionBudget")


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_tool_calls", 0),
        ("max_iterations", True),
        ("max_invalid_tool_calls", -1),
        ("wall_seconds", float("inf")),
        ("wall_seconds", float("nan")),
        ("wall_seconds", 0),
    ],
)
def test_budget_rejects_unbounded_or_invalid_configuration(field, value):
    with pytest.raises(ValueError):
        workflow.ExecutionBudget(**{field: value})


@pytest.mark.parametrize(
    "name,limits,expected",
    [
        ("get_inventory", {"max_tool_calls": 2}, 3),
        ("get_inventory", {"max_iterations": 2}, 2),
        ("nonexistent_tool", {"max_invalid_tool_calls": 2}, 2),
    ],
)
def test_real_sdk_loop_stops_and_releases_shop_lock(tmp_path, monkeypatch, name, limits, expected):
    model = RepeatingModel(name)
    monkeypatch.setattr(workflow, "EXECUTION_BUDGET", workflow.ExecutionBudget(**limits))
    monkeypatch.setattr(workflow, "_configured_model", lambda **kwargs: model)
    with pytest.raises(workflow.ExecutionBudgetExceeded):
        workflow.run_workflow(tmp_path)
    assert model.calls == expected
    store = ShopStore(tmp_path / "shop.db")
    assert store.load_state() == initial_state()
    assert store.session_bindings() == []
    with runtime_lock(tmp_path):
        assert not list((tmp_path / "checkpoints").glob("*.json"))


def test_delayed_stream_finishes_before_deadline_refusal_and_cannot_write(tmp_path, monkeypatch):
    model = RepeatingModel("intake_customer_request", delay=0.04)
    monkeypatch.setattr(workflow, "EXECUTION_BUDGET", workflow.ExecutionBudget(wall_seconds=0.01))
    monkeypatch.setattr(workflow, "_configured_model", lambda **kwargs: model)
    with pytest.raises(workflow.ExecutionBudgetExceeded, match="deadline"):
        workflow.run_workflow(tmp_path)
    assert model.finished  # Cooperative: wait for stream, never abandon a worker.
    store = ShopStore(tmp_path / "shop.db")
    assert rush_order_extraction().order_id not in store.load_state().orders
    before = store.domain_digest()
    time.sleep(0.05)
    assert store.domain_digest() == before
    with runtime_lock(tmp_path):
        pass


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_budget_failure_after_commit_preserves_durable_decision(tmp_path, monkeypatch, decision):
    cp = workflow.run_workflow(tmp_path)
    model = RepeatingModel(delay=0.04)
    monkeypatch.setattr(workflow, "EXECUTION_BUDGET", workflow.ExecutionBudget(wall_seconds=0.01))
    monkeypatch.setattr(workflow, "_configured_model", lambda **kwargs: model)
    result = workflow.resume_workflow(
        tmp_path, decision, session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
    )
    assert result["status"] == ("applied" if decision == "approve" else "rejected")
    assert "deadline" in result["narration_warning"]
    receipt = workflow.workflow_result(
        tmp_path, session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
    )
    assert receipt["status"] == result["status"]
    assert result["plan_applied_count"] == (1 if decision == "approve" else 0)


def test_sdk_tool_hook_retry_is_bounded():
    calls = []

    @tool
    def fail():
        """Always return an invalid result."""
        calls.append(1)
        raise ValueError("invalid")

    class Retry(HookProvider):
        def register_hooks(self, registry, **kwargs):
            registry.add_callback(AfterToolCallEvent, lambda event: setattr(event, "retry", True))

    agent = Agent(
        model=RepeatingModel("fail"),
        tools=[fail],
        callback_handler=None,
        tool_executor=SequentialToolExecutor(),
        hooks=[
            workflow.ExecutionBudgetHook(workflow.ExecutionBudget(max_invalid_tool_calls=2)),
            Retry(),
        ],
    )
    with pytest.raises(workflow.ExecutionBudgetExceeded):
        workflow.invoke_bounded(agent, "repeat")
    assert len(calls) == 2


def test_idle_review_does_not_consume_resume_budget(tmp_path, monkeypatch):
    cp = workflow.run_workflow(tmp_path)
    time.sleep(0.04)
    monkeypatch.setattr(workflow, "EXECUTION_BUDGET", workflow.ExecutionBudget(wall_seconds=1))
    result = workflow.resume_workflow(
        tmp_path, "approve", session_id=cp["session_id"], proposal_hash=cp["proposal_hash"]
    )
    assert result["status"] == "applied"
    assert result["narration_warning"] is None

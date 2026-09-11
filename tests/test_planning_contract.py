"""Independent product invariants missing from the fixed-scenario spike tests.

Approval uses the real hash/decision boundary and persisted state; no in-test
schedule transformation. Moves use explicit reviewed source/destination facts.
"""

import re
from collections import defaultdict
from dataclasses import replace

import pytest

from shop_voice.domain import (
    CATALOG,
    ProductionPlan,
    RequestExtraction,
    ScheduleChange,
    initial_state,
    rush_order_extraction,
)
from shop_voice.planning import (
    analyze_blockers,
    calculate_production_plan_hash,
    create_production_plan,
    validate_extraction,
)
from shop_voice.store import ShopStore
from shop_voice.workflow import apply_production_plan


def shop_with_order(tmp_path, extraction, state=None):
    state = initial_state() if state is None else state
    store = ShopStore(tmp_path / "shop.db")
    store.initialize(state)
    order = validate_extraction(
        extraction,
        catalog=CATALOG,
        valid_days={day for machine in state.machines.values() for day in machine.days},
    )
    store.add_order(order)
    return store, order


def approve_and_apply(store, plan):
    store.save_proposal(plan)
    store.record_decision(
        proposal_hash=plan.content_hash,
        reviewed_hash=plan.content_hash,
        approved=True,
        actor="contract-test-operator",
        reason="Apply the exact reviewed proposal in an isolated test shop",
    )
    apply_production_plan(store, plan)
    return store.load_state()


def test_no_conflict_order_is_fully_allocated(tmp_path):
    store, order = shop_with_order(
        tmp_path, RequestExtraction("SMALL-1", "POLO-EMB", 12, "Tuesday", 1)
    )
    state = store.load_state()
    assert analyze_blockers(state, order.order_id) == []
    plan = create_production_plan(state, order.order_id)
    after = approve_and_apply(store, plan)
    allocated = sum(entry.hours for entry in after.schedule if entry.order_id == order.order_id)
    assert allocated == pytest.approx(order.duration_hours)


def test_standard_approved_schedule_respects_each_machine_capacity(tmp_path):
    store, order = shop_with_order(tmp_path, rush_order_extraction())
    plan = create_production_plan(store.load_state(), order.order_id)
    after = approve_and_apply(store, plan)
    loads = defaultdict(float)
    for entry in after.schedule:
        loads[entry.machine_id, entry.day] += entry.hours
    for (machine_id, day), hours in loads.items():
        machine = after.machines[machine_id]
        assert day in machine.days
        assert hours <= machine.daily_capacity_hours, (
            f"{machine_id} on {day}: {hours}h exceeds {machine.daily_capacity_hours}h"
        )


def test_impossible_order_reports_explicit_infeasibility(tmp_path):
    # Even the entire modeled calendar cannot hold this order. Material stock
    # is ample so this test isolates machine-hours, not supplier assumptions.
    state = replace(initial_state(), inventory={"RED-THREAD": 10000})
    store, order = shop_with_order(
        tmp_path, RequestExtraction("TOO-LARGE", "CAP-EMB", 10000, "Friday", 1), state
    )
    state = store.load_state()
    total_capacity = sum(m.daily_capacity_hours * len(m.days) for m in state.machines.values())
    assert order.duration_hours > total_capacity
    # Current API returns a ProductionPlan or raises ValueError. Require an
    # explicit domain refusal, not a partial executable plan or a setup error.
    with pytest.raises(ValueError, match="(?i)infeasible"):
        create_production_plan(state, order.order_id)


def test_moved_work_is_removed_from_origin(tmp_path):
    initial = initial_state()
    existing = replace(initial.orders["JERSEY-310"], requested_day="Wednesday")
    origin = replace(initial.schedule[0], day="Wednesday", hours=existing.duration_hours)
    state = replace(
        initial,
        machines={"M1": initial.machines["M1"]},
        inventory={"RED-THREAD": 1000, "WHITE-THREAD": 1000},
        orders={existing.order_id: existing},
        schedule=[origin],
    )
    store, order = shop_with_order(
        tmp_path, RequestExtraction("MOVE-1", "CAP-EMB", 60, "Wednesday", 1), state
    )
    # Moves are an explicit reviewed operation, not a required planner strategy.
    assert hasattr(ScheduleChange, "source"), "Moves need an explicit source booking"
    plan = ProductionPlan(
        proposal_id="",
        content_hash="",
        base_revision=store.load_state().revision,
        target_order_id=order.order_id,
        evidence=(),
        procurement_actions=(),
        communication_drafts=(),
        schedule_changes=(
            ScheduleChange("Tuesday", "M1", existing.order_id, origin.hours, source=origin),
            ScheduleChange("Wednesday", "M1", order.order_id, order.duration_hours),
        ),
    )
    digest = calculate_production_plan_hash(plan)
    plan = replace(plan, content_hash=digest, proposal_id=f"plan-{digest[:12]}")
    after = approve_and_apply(store, plan)
    assert origin not in after.schedule, "A reschedule must remove the original booking"
    retained_hours = sum(e.hours for e in after.schedule if e.order_id == existing.order_id)
    assert retained_hours == pytest.approx(existing.duration_hours)


def test_procurement_approval_does_not_receive_on_hand_stock(tmp_path):
    store, order = shop_with_order(tmp_path, rush_order_extraction())
    before = store.load_state()
    plan = create_production_plan(before, order.order_id)
    assert plan.procurement_actions, "Scenario must require procurement"
    after = approve_and_apply(store, plan)
    assert after.inventory == before.inventory, "Approval is not a physical goods receipt"


def test_operator_draft_matches_target_allocation(tmp_path):
    store, order = shop_with_order(tmp_path, rush_order_extraction())
    plan = create_production_plan(store.load_state(), order.order_id)
    body = "\n".join(d.body for d in plan.communication_drafts if d.audience == "operator")
    # Read the current public draft grammar into tuples, rather than comparing
    # a snapshot/hash. If copy changes, preserve the allocation-parity oracle.
    claims = re.findall(rf"run {re.escape(order.order_id)} on (\w+) on (\w+) for ([\d.]+)h", body)
    assert claims, f"Operator instructions must identify runnable allocations: {body}"
    claimed = sorted((machine, day, float(hours)) for machine, day, hours in claims)
    after = approve_and_apply(store, plan)
    allocated = sorted(
        (entry.machine_id, entry.day, entry.hours)
        for entry in after.schedule
        if entry.order_id == order.order_id
    )
    assert claimed == allocated, body

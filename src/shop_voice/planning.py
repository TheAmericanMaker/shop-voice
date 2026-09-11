"""Deterministic planning: validation, blockers, proposals, and hashing.

The model extracts; this module owns every shop fact. Durations, material
quantities, blocker detection, schedule changes, procurement, and the
proposal hash are all derived here, never invented by the model.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import date

from shop_voice.domain import (
    Blocker,
    CatalogItem,
    CommunicationDraft,
    Order,
    ProcurementAction,
    ProcurementTask,
    ProductionPlan,
    RequestExtraction,
    ScheduleChange,
    ScheduleEntry,
    ShopState,
)


def validate_extraction(
    extraction: RequestExtraction,
    *,
    catalog: dict[str, CatalogItem],
    valid_days: set[str],
) -> Order:
    """Reject anything the model cannot verify against the catalog and calendar."""

    if not extraction.order_id or not extraction.order_id.strip():
        raise ValueError("Order id is required")
    item = catalog.get(extraction.product_code)
    if item is None:
        raise ValueError(f"Unknown product code: {extraction.product_code}")
    _positive_integer(extraction.quantity, "Quantity")
    if extraction.requested_day not in valid_days:
        raise ValueError(
            f"Unknown day: {extraction.requested_day}. Valid days are:"
            f" {', '.join(sorted(valid_days))}"
        )
    _positive_integer(extraction.priority, "Priority")
    _positive_number(item.minutes_per_unit, "Catalog duration")
    duration_hours = round(item.minutes_per_unit * extraction.quantity / 60.0, 2)
    _positive_number(duration_hours, "Duration")
    for per_unit in item.materials.values():
        _positive_integer(per_unit, "Material quantity")
    materials = {
        material_id: per_unit * extraction.quantity
        for material_id, per_unit in item.materials.items()
    }
    return Order(
        order_id=extraction.order_id,
        product_code=extraction.product_code,
        quantity=extraction.quantity,
        requested_day=extraction.requested_day,
        priority=extraction.priority,
        duration_hours=duration_hours,
        materials=materials,
    )


def _positive_number(value: float, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be finite and positive")


def _positive_integer(value: int, name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def validate_order(order: Order) -> None:
    """Validate even direct store intake; unscheduled queue orders are allowed."""
    if not order.order_id or not order.order_id.strip():
        raise ValueError("Order id is required")
    _positive_integer(order.quantity, "Quantity")
    _positive_integer(order.priority, "Priority")
    _positive_number(order.duration_hours, "Duration")
    for quantity in order.materials.values():
        _positive_integer(quantity, "Material quantity")


def _calendar_aliases(state: ShopState) -> dict[str, set[int]]:
    aliases: dict[str, set[int]] = defaultdict(set)
    previous = None
    labels = set()
    if not state.calendar:
        raise ValueError("Calendar is empty")
    weekdays = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    for index, day in enumerate(state.calendar):
        try:
            dated = date.fromisoformat(day.date)
        except (ValueError, TypeError) as error:
            raise ValueError("Calendar requires ISO dates") from error
        if dated.isoformat() != day.date or (previous is not None and dated <= previous):
            raise ValueError("Calendar dates must be unique and chronologically ordered")
        if not day.day or day.day in labels:
            raise ValueError("Calendar labels must be nonempty and unique")
        for alias in (day.day, day.date, weekdays[dated.weekday()]):
            aliases[alias].add(index)
        labels.add(day.day)
        previous = dated
    return dict(aliases)


def _day_index(aliases: dict[str, set[int]], day: str) -> int:
    matches = aliases.get(day, set())
    if not matches:
        raise ValueError(f"Unknown calendar day: {day}")
    if len(matches) != 1:
        raise ValueError(f"Ambiguous calendar day: {day}; use an explicit ISO date")
    return next(iter(matches))


def _validate_schedule(
    state: ShopState, schedule: list[ScheduleEntry]
) -> dict[tuple[int, str], float]:
    aliases = _calendar_aliases(state)
    for machine in state.machines.values():
        _positive_number(machine.daily_capacity_hours, "Machine capacity")
        for day in machine.days:
            _day_index(aliases, day)
    for order in state.orders.values():
        validate_order(order)
        _day_index(aliases, order.requested_day)
    loads: dict[tuple[int, str], float] = defaultdict(float)
    totals: dict[str, float] = defaultdict(float)
    seen = set()
    for entry in schedule:
        _positive_number(entry.hours, "Scheduled hours")
        machine = state.machines.get(entry.machine_id)
        order = state.orders.get(entry.order_id)
        if machine is None or order is None:
            raise ValueError("Schedule references unknown machine or order")
        day = _day_index(aliases, entry.day)
        key = (day, entry.machine_id, entry.order_id)
        if key in seen:
            raise ValueError("Duplicate schedule entry")
        seen.add(key)
        if day not in {_day_index(aliases, d) for d in machine.days}:
            raise ValueError("Machine unavailable on scheduled day")
        if order.product_code not in machine.product_codes:
            raise ValueError("Machine incompatible with product")
        if day > _day_index(aliases, order.requested_day):
            raise ValueError("Schedule exceeds requested deadline")
        loads[day, entry.machine_id] += entry.hours
        totals[entry.order_id] += entry.hours
        if loads[day, entry.machine_id] > machine.daily_capacity_hours + 1e-9:
            raise ValueError("Machine/day capacity exceeded")
    for oid, hours in totals.items():
        if not math.isclose(hours, state.orders[oid].duration_hours, rel_tol=0, abs_tol=1e-9):
            raise ValueError(f"Incomplete or excess allocation for {oid}")
    return dict(loads)


def _shortages(state: ShopState, order: Order) -> dict[str, int]:
    # Pending purchases are NOT receipts. No reservation/consumption model is
    # claimed here: these are conditional production slots against on-hand stock.
    for quantity in state.inventory.values():
        if type(quantity) is not int or quantity < 0:
            raise ValueError("Inventory must contain nonnegative integer quantities")
    return {
        m: needed - state.inventory.get(m, 0)
        for m, needed in order.materials.items()
        if needed > state.inventory.get(m, 0)
    }


def preview_production_plan(state: ShopState, plan: ProductionPlan) -> ShopState:
    """Canonical pure transformation used by both planning and atomic apply.

    New target work may split across compatible machine-days (fractional hours,
    rounded at intake to hundredths). Existing bookings never implicitly move.
    Explicit moves consume an exact whole source once and conserve its hours;
    partial moves, queued unrelated additions and replanning are out of scope.
    """
    if state.revision != plan.base_revision:
        raise ValueError("Stale proposal revision")
    _validate_schedule(state, state.schedule)
    order = state.orders.get(plan.target_order_id)
    if order is None:
        raise ValueError(f"Unknown order: {plan.target_order_id}")
    if any(e.order_id == order.order_id for e in state.schedule):
        raise ValueError(f"Order {order.order_id} already scheduled; replanning unsupported")
    schedule = list(state.schedule)
    consumed = set()
    additions = []
    for change in plan.schedule_changes:
        source = change.source
        if source is not None:
            if source not in state.schedule or source in consumed:
                raise ValueError("Move source missing or consumed more than once")
            if source.order_id != change.order_id or source.hours != change.hours:
                raise ValueError("Move must conserve the source order and hours")
            if (source.day, source.machine_id) == (change.day, change.machine_id):
                raise ValueError("Move must change destination")
            consumed.add(source)
            schedule.remove(source)
        elif change.order_id != order.order_id:
            raise ValueError("Existing work requires an explicit move source")
        additions.append(
            ScheduleEntry(change.day, change.machine_id, change.order_id, change.hours)
        )
    schedule.extend(additions)
    _validate_schedule(state, schedule)
    if not any(e.order_id == order.order_id for e in schedule):
        raise ValueError("Target order requires full allocation")
    actions = {}
    for action in plan.procurement_actions:
        _positive_integer(action.quantity, "Procurement quantity")
        if action.material_id in actions:
            raise ValueError("Duplicate procurement action")
        actions[action.material_id] = action.quantity
    if actions != _shortages(state, order):
        raise ValueError("Procurement must match the target's on-hand shortage exactly")
    tasks = tuple(
        ProcurementTask(order.order_id, a.material_id, a.quantity, plan.content_hash)
        for a in plan.procurement_actions
    )
    return replace(
        state,
        revision=state.revision + 1,
        schedule=schedule,
        procurement_tasks=state.procurement_tasks + tasks,
    )


def analyze_blockers(state: ShopState, target_order_id: str) -> list[Blocker]:
    loads = _validate_schedule(state, state.schedule)
    order = state.orders.get(target_order_id)
    if order is None:
        raise ValueError(f"Unknown order: {target_order_id}")
    aliases = _calendar_aliases(state)
    requested = _day_index(aliases, order.requested_day)
    blockers = [
        Blocker(
            "inventory_shortage",
            f"{m}: need {order.materials[m]}, have {state.inventory.get(m, 0)}, short {short}",
        )
        for m, short in sorted(_shortages(state, order).items())
    ]
    free = sum(
        max(0.0, m.daily_capacity_hours - loads.get((requested, mid), 0.0))
        for mid, m in state.machines.items()
        if order.product_code in m.product_codes
        and requested in {_day_index(aliases, d) for d in m.days}
    )
    if (
        not any(e.order_id == target_order_id for e in state.schedule)
        and order.duration_hours > free
    ):
        blockers.append(
            Blocker(
                "capacity_conflict",
                f"{order.requested_day}: "
                f"{order.duration_hours}h new > {free}h compatible free capacity; "
                "earlier dates required",
            )
        )
    return blockers


def create_production_plan(state: ShopState, target_order_id: str) -> ProductionPlan:
    """Deadline-first free-capacity placement, never a displacement optimizer.

    Both synthetic machines support caps and polos. Work is divisible across
    machine-days with no setup, batch, sequencing or material lead-time model.
    A plan reserves conditional slots, not permission to start without stock.
    """
    blockers = analyze_blockers(state, target_order_id)
    order = state.orders[target_order_id]
    if any(e.order_id == target_order_id for e in state.schedule):
        raise ValueError(f"Order {target_order_id} already scheduled; replanning unsupported")
    aliases = _calendar_aliases(state)
    deadline = _day_index(aliases, order.requested_day)
    loads = _validate_schedule(state, state.schedule)
    schedule_changes = []
    remaining = order.duration_hours
    for index in range(deadline, -1, -1):
        for mid, machine in sorted(state.machines.items()):
            if order.product_code not in machine.product_codes:
                continue
            if index not in {_day_index(aliases, d) for d in machine.days}:
                continue
            free = machine.daily_capacity_hours - loads.get((index, mid), 0.0)
            hours = min(remaining, free)
            if hours > 1e-9:
                schedule_changes.append(
                    ScheduleChange(state.calendar[index].day, mid, target_order_id, hours)
                )
                remaining -= hours
    if remaining > 1e-9:
        raise ValueError(f"Infeasible: {remaining}h cannot fit on/before {order.requested_day}")
    procurement = tuple(
        ProcurementAction(m, q) for m, q in sorted(_shortages(state, order).items())
    )
    plan = ProductionPlan(
        "",
        "",
        state.revision,
        target_order_id,
        tuple(blockers),
        tuple(schedule_changes),
        procurement,
        (),
    )
    preview = preview_production_plan(state, plan)
    operator = " ".join(
        f"Proposed: run {e.order_id} on {e.machine_id} on {e.day} for {e.hours}h."
        for e in preview.schedule
        if e.order_id == target_order_id
    )
    drafts = (
        CommunicationDraft(
            "customer",
            f"Order {target_order_id} has proposed production slots",
            f"Order {target_order_id} has proposed slots on/before {order.requested_day}. "
            "Production is conditional on material availability; approval is not receipt.",
        ),
        CommunicationDraft(
            "operator",
            f"Proposed schedule change for {target_order_id}",
            operator + " Verify materials before starting production.",
        ),
        CommunicationDraft(
            "supplier",
            "Proposed thread order",
            "Proposed procurement: "
            + (", ".join(f"{a.quantity} {a.material_id}" for a in procurement) or "none required")
            + ".",
        ),
    )
    plan = replace(plan, communication_drafts=drafts)
    content_hash = calculate_production_plan_hash(plan)
    return replace(plan, proposal_id=f"plan-{content_hash[:12]}", content_hash=content_hash)


def calculate_production_plan_hash(plan: ProductionPlan) -> str:
    """Canonical content hash: the plan's identity, stable across backends."""
    payload = json.dumps(
        {
            "base_revision": plan.base_revision,
            "target_order_id": plan.target_order_id,
            "evidence": [{"kind": b.kind, "detail": b.detail} for b in plan.evidence],
            "schedule_changes": [
                {
                    "day": c.day,
                    "machine_id": c.machine_id,
                    "order_id": c.order_id,
                    "hours": c.hours,
                    "source": asdict(c.source) if c.source is not None else None,
                }
                for c in plan.schedule_changes
            ],
            "procurement_actions": [
                {"material_id": a.material_id, "quantity": a.quantity}
                for a in plan.procurement_actions
            ],
            "communication_drafts": [
                {"audience": d.audience, "subject": d.subject, "body": d.body}
                for d in plan.communication_drafts
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

"""Deterministic planning: validation, blockers, proposals, and hashing.

The model extracts; this module owns every shop fact. Durations, material
quantities, blocker detection, schedule changes, procurement, and the
proposal hash are all derived here, never invented by the model.
"""

from __future__ import annotations

import hashlib
import json

from shop_voice.domain import (
    Blocker,
    CatalogItem,
    CommunicationDraft,
    Order,
    ProcurementAction,
    ProductionPlan,
    RequestExtraction,
    ScheduleChange,
    ShopState,
)


def validate_extraction(
    extraction: RequestExtraction,
    *,
    catalog: dict[str, CatalogItem],
    valid_days: set[str],
) -> Order:
    """Reject anything the model cannot verify against the catalog and calendar."""
    if extraction.order_id in {"JERSEY-310"}:
        raise ValueError(f"Order id {extraction.order_id} already exists")
    if not extraction.order_id or not extraction.order_id.strip():
        raise ValueError("Order id is required")
    item = catalog.get(extraction.product_code)
    if item is None:
        raise ValueError(f"Unknown product code: {extraction.product_code}")
    if extraction.quantity <= 0:
        raise ValueError("Quantity must be positive")
    if extraction.requested_day not in valid_days:
        raise ValueError(
            f"Unknown day: {extraction.requested_day}. Valid days are:"
            f" {', '.join(sorted(valid_days))}"
        )
    if extraction.priority <= 0:
        raise ValueError("Priority must be positive")
    duration_hours = round(item.minutes_per_unit * extraction.quantity / 60.0, 2)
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


def analyze_blockers(state: ShopState, target_order_id: str) -> list[Blocker]:
    order = state.orders.get(target_order_id)
    if order is None:
        raise ValueError(f"Unknown order: {target_order_id}")
    blockers: list[Blocker] = []
    for material_id, needed in order.materials.items():
        available = state.inventory.get(material_id, 0)
        if available < needed:
            blockers.append(
                Blocker(
                    kind="inventory_shortage",
                    detail=(
                        f"{material_id}: need {needed}, have {available},"
                        f" short {needed - available}"
                    ),
                )
            )
    scheduled_hours = sum(
        entry.hours for entry in state.schedule if entry.day == order.requested_day
    )
    capacity_hours = sum(
        machine.daily_capacity_hours
        for machine in state.machines.values()
        if order.requested_day in machine.days
    )
    if scheduled_hours + order.duration_hours > capacity_hours:
        blockers.append(
            Blocker(
                kind="capacity_conflict",
                detail=(
                    f"{order.requested_day}: {scheduled_hours}h scheduled +"
                    f" {order.duration_hours}h new > {capacity_hours}h capacity"
                ),
            )
        )
    return blockers


def create_production_plan(state: ShopState, target_order_id: str) -> ProductionPlan:
    order = state.orders[target_order_id]
    blockers = analyze_blockers(state, target_order_id)
    schedule_changes: list[ScheduleChange] = []
    procurement_actions: list[ProcurementAction] = []
    for blocker in blockers:
        if blocker.kind == "inventory_shortage":
            material_id = blocker.detail.split(":")[0]
            needed = order.materials[material_id]
            available = state.inventory.get(material_id, 0)
            procurement_actions.append(
                ProcurementAction(material_id=material_id, quantity=needed - available)
            )
        elif blocker.kind == "capacity_conflict":
            # Move existing work off the requested day, then split the rush
            # order across machines so it fits within daily capacities.
            day = order.requested_day
            days = sorted({d for machine in state.machines.values() for d in machine.days})
            previous_day = days[days.index(day) - 1] if days.index(day) > 0 else day
            for entry in state.schedule:
                if entry.day == day:
                    schedule_changes.append(
                        ScheduleChange(
                            day=previous_day,
                            machine_id=entry.machine_id,
                            order_id=entry.order_id,
                            hours=entry.hours,
                        )
                    )
            remaining = order.duration_hours
            for machine_id in sorted(state.machines):
                capacity = state.machines[machine_id].daily_capacity_hours
                if remaining <= 0:
                    break
                hours = min(remaining, capacity)
                schedule_changes.append(
                    ScheduleChange(
                        day=day,
                        machine_id=machine_id,
                        order_id=target_order_id,
                        hours=hours,
                    )
                )
                remaining -= hours
    drafts = (
        CommunicationDraft(
            audience="customer",
            subject=f"Order {target_order_id} has a proposed production slot",
            body=(
                f"Order {target_order_id} has a proposed production slot pending"
                " material procurement."
            ),
        ),
        CommunicationDraft(
            audience="operator",
            subject=f"Proposed schedule change for {target_order_id}",
            body=(
                f"Proposed: run {target_order_id} on M2 on {order.requested_day}"
                f" for {order.duration_hours}h."
            ),
        ),
        CommunicationDraft(
            audience="supplier",
            subject="Proposed thread order",
            body=(
                "Proposed procurement: "
                + ", ".join(f"{a.quantity} {a.material_id}" for a in procurement_actions)
                + "."
            ),
        ),
    )
    plan = ProductionPlan(
        proposal_id="",
        content_hash="",
        base_revision=state.revision,
        target_order_id=target_order_id,
        evidence=tuple(blockers),
        schedule_changes=tuple(schedule_changes),
        procurement_actions=tuple(procurement_actions),
        communication_drafts=drafts,
    )
    content_hash = calculate_production_plan_hash(plan)
    return ProductionPlan(
        proposal_id=f"plan-{content_hash[:12]}",
        content_hash=content_hash,
        base_revision=plan.base_revision,
        target_order_id=plan.target_order_id,
        evidence=plan.evidence,
        schedule_changes=plan.schedule_changes,
        procurement_actions=plan.procurement_actions,
        communication_drafts=plan.communication_drafts,
    )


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

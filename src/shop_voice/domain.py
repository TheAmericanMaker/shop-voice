"""Domain model for Shop Voice: a small decorated-apparel production shop.

All data is synthetic. The domain is deliberately small: machines, thread
inventory, customer orders, and a schedule. Everything the agent reads comes
from the store; everything it proposes is derived deterministically.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Machine:
    machine_id: str
    name: str
    daily_capacity_hours: float
    days: tuple[str, ...]


@dataclass(frozen=True)
class Order:
    order_id: str
    product_code: str
    quantity: int
    requested_day: str
    priority: int
    duration_hours: float
    materials: dict[str, int]


@dataclass(frozen=True)
class ScheduleEntry:
    day: str
    machine_id: str
    order_id: str
    hours: float


@dataclass(frozen=True)
class ShopState:
    revision: int
    machines: dict[str, Machine]
    inventory: dict[str, int]
    orders: dict[str, Order]
    schedule: list[ScheduleEntry]


@dataclass(frozen=True)
class Blocker:
    kind: str
    detail: str


@dataclass(frozen=True)
class ScheduleChange:
    day: str
    machine_id: str
    order_id: str
    hours: float


@dataclass(frozen=True)
class ProcurementAction:
    material_id: str
    quantity: int


@dataclass(frozen=True)
class CommunicationDraft:
    audience: str
    subject: str
    body: str


@dataclass(frozen=True)
class ProductionPlan:
    proposal_id: str
    content_hash: str
    base_revision: int
    target_order_id: str
    evidence: tuple[Blocker, ...]
    schedule_changes: tuple[ScheduleChange, ...]
    procurement_actions: tuple[ProcurementAction, ...]
    communication_drafts: tuple[CommunicationDraft, ...]


@dataclass(frozen=True)
class CatalogItem:
    product_code: str
    name: str
    minutes_per_unit: float
    materials: dict[str, int]


@dataclass(frozen=True)
class RequestExtraction:
    order_id: str
    product_code: str
    quantity: int
    requested_day: str
    priority: int


@dataclass(frozen=True)
class ApprovalDecision:
    proposal_hash: str
    reviewed_hash: str
    approved: bool
    actor: str
    reason: str
    created_at: str


@dataclass(frozen=True)
class AuditEvent:
    sequence: int
    event_type: str
    proposal_hash: str | None
    details: dict[str, object]
    created_at: str


# Synthetic scenario: a rush order that collides with an existing job and
# needs thread that is not in stock.
CATALOG: dict[str, CatalogItem] = {
    "POLO-EMB": CatalogItem(
        product_code="POLO-EMB",
        name="Embroidered polo",
        minutes_per_unit=12.0,
        materials={"RED-THREAD": 2, "WHITE-THREAD": 1},
    ),
    "CAP-EMB": CatalogItem(
        product_code="CAP-EMB",
        name="Embroidered cap",
        minutes_per_unit=8.0,
        materials={"RED-THREAD": 1},
    ),
}

MACHINES: dict[str, Machine] = {
    "M1": Machine(
        machine_id="M1",
        name="Single-head embroidery machine",
        daily_capacity_hours=8.0,
        days=("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"),
    ),
    "M2": Machine(
        machine_id="M2",
        name="Multi-head embroidery machine",
        daily_capacity_hours=8.0,
        days=("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"),
    ),
}

INITIAL_INVENTORY: dict[str, int] = {
    "RED-THREAD": 40,
    "WHITE-THREAD": 60,
}

INITIAL_ORDERS: dict[str, Order] = {
    "JERSEY-310": Order(
        order_id="JERSEY-310",
        product_code="POLO-EMB",
        quantity=20,
        requested_day="Friday",
        priority=2,
        duration_hours=4.0,
        materials={"RED-THREAD": 40, "WHITE-THREAD": 20},
    ),
}

INITIAL_SCHEDULE: list[ScheduleEntry] = [
    ScheduleEntry(day="Friday", machine_id="M1", order_id="JERSEY-310", hours=4.0),
    ScheduleEntry(day="Friday", machine_id="M2", order_id="JERSEY-310", hours=2.0),
]


def initial_state() -> ShopState:
    return ShopState(
        revision=1,
        machines=dict(MACHINES),
        inventory=dict(INITIAL_INVENTORY),
        orders=dict(INITIAL_ORDERS),
        schedule=list(INITIAL_SCHEDULE),
    )


def rush_order_extraction() -> RequestExtraction:
    """The synthetic voice request: 90 caps by Friday, rush priority.

    90 caps need 90 RED-THREAD units (40 in stock) and 12 machine-hours.
    Friday has 10 free hours (16h capacity minus 6h scheduled), so the order
    cannot fit without moving existing work. Both blocker kinds are real.
    """
    return RequestExtraction(
        order_id="RUSH-200",
        product_code="CAP-EMB",
        quantity=90,
        requested_day="Friday",
        priority=1,
    )

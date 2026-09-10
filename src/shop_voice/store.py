"""SQLite store: shop state, immutable proposals, decisions, and audit chain.

The store is the single source of shop truth. Every mutation is atomic and
audited. Proposals are addressed by the hash of their canonical content and
never change once persisted.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from shop_voice.domain import (
    ApprovalDecision,
    AuditEvent,
    Blocker,
    CommunicationDraft,
    Machine,
    Order,
    ProcurementAction,
    ProductionPlan,
    ScheduleChange,
    ScheduleEntry,
    ShopState,
)


class StaleStateError(RuntimeError):
    """Raised when the shop revision moved between proposal and apply."""


def _encode_state(state: ShopState) -> str:
    return json.dumps(
        {
            "revision": state.revision,
            "machines": {
                mid: {
                    "machine_id": m.machine_id,
                    "name": m.name,
                    "daily_capacity_hours": m.daily_capacity_hours,
                    "days": list(m.days),
                }
                for mid, m in state.machines.items()
            },
            "inventory": dict(state.inventory),
            "orders": {
                oid: {
                    "order_id": o.order_id,
                    "product_code": o.product_code,
                    "quantity": o.quantity,
                    "requested_day": o.requested_day,
                    "priority": o.priority,
                    "duration_hours": o.duration_hours,
                    "materials": dict(o.materials),
                }
                for oid, o in state.orders.items()
            },
            "schedule": [
                {
                    "day": e.day,
                    "machine_id": e.machine_id,
                    "order_id": e.order_id,
                    "hours": e.hours,
                }
                for e in state.schedule
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _decode_state(payload: str) -> ShopState:
    data = json.loads(payload)
    return ShopState(
        revision=data["revision"],
        machines={
            mid: Machine(
                machine_id=m["machine_id"],
                name=m["name"],
                daily_capacity_hours=m["daily_capacity_hours"],
                days=tuple(m["days"]),
            )
            for mid, m in data["machines"].items()
        },
        inventory=dict(data["inventory"]),
        orders={
            oid: Order(
                order_id=o["order_id"],
                product_code=o["product_code"],
                quantity=o["quantity"],
                requested_day=o["requested_day"],
                priority=o["priority"],
                duration_hours=o["duration_hours"],
                materials=dict(o["materials"]),
            )
            for oid, o in data["orders"].items()
        },
        schedule=[
            ScheduleEntry(
                day=e["day"],
                machine_id=e["machine_id"],
                order_id=e["order_id"],
                hours=e["hours"],
            )
            for e in data["schedule"]
        ],
    )


def _encode_proposal(plan: ProductionPlan) -> str:
    return json.dumps(
        {
            "proposal_id": plan.proposal_id,
            "content_hash": plan.content_hash,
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


def _decode_proposal(payload: str) -> ProductionPlan:
    data = json.loads(payload)
    return ProductionPlan(
        proposal_id=data["proposal_id"],
        content_hash=data["content_hash"],
        base_revision=data["base_revision"],
        target_order_id=data["target_order_id"],
        evidence=tuple(Blocker(kind=b["kind"], detail=b["detail"]) for b in data["evidence"]),
        schedule_changes=tuple(
            ScheduleChange(
                day=c["day"],
                machine_id=c["machine_id"],
                order_id=c["order_id"],
                hours=c["hours"],
            )
            for c in data["schedule_changes"]
        ),
        procurement_actions=tuple(
            ProcurementAction(material_id=a["material_id"], quantity=a["quantity"])
            for a in data["procurement_actions"]
        ),
        communication_drafts=tuple(
            CommunicationDraft(audience=d["audience"], subject=d["subject"], body=d["body"])
            for d in data["communication_drafts"]
        ),
    )


class ShopStore:
    """Atomic, audited persistence for the shop."""

    def __init__(self, path: Path, clock=None) -> None:
        self.path = path
        self.clock = clock or (lambda: "2026-09-10T00:00:00Z")
        self._connect().close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self, state: ShopState) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS shop_state (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    payload TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS production_proposals (
                    content_hash TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS approval_decisions (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    proposal_hash TEXT NOT NULL,
                    reviewed_hash TEXT NOT NULL,
                    approved INTEGER NOT NULL,
                    actor TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    proposal_hash TEXT,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            if connection.execute("SELECT 1 FROM shop_state WHERE singleton = 1").fetchone():
                raise RuntimeError("Shop state is already initialized")
            connection.execute(
                "INSERT INTO shop_state(singleton, payload) VALUES (1, ?)",
                (_encode_state(state),),
            )
            self._append_audit(
                connection,
                event_type="scenario_initialized",
                proposal_hash=None,
                details={"revision": state.revision},
            )

    def _append_audit(
        self,
        connection: sqlite3.Connection,
        *,
        event_type: str,
        proposal_hash: str | None,
        details: dict[str, Any],
    ) -> None:
        connection.execute(
            "INSERT INTO audit_events(event_type, proposal_hash, details, created_at)"
            " VALUES (?, ?, ?, ?)",
            (event_type, proposal_hash, json.dumps(details, sort_keys=True), self.clock()),
        )

    def load_state(self) -> ShopState:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM shop_state WHERE singleton = 1"
            ).fetchone()
        if row is None:
            raise RuntimeError("Shop state is not initialized")
        return _decode_state(row["payload"])

    def domain_digest(self) -> str:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM shop_state WHERE singleton = 1"
            ).fetchone()
        if row is None:
            raise RuntimeError("Shop state is not initialized")
        return hashlib.sha256(row["payload"].encode("utf-8")).hexdigest()

    def add_order(self, order: Order) -> None:
        """Insert a validated intake order and its audit event atomically.

        Intake is the one sanctioned pre-proposal mutation: it only adds a new
        order to the queue. Revision is unchanged; consequential mutations
        (schedule, procurement) remain approval-gated.
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM shop_state WHERE singleton = 1"
            ).fetchone()
            if row is None:
                raise RuntimeError("Shop state is not initialized")
            state = _decode_state(row["payload"])
            if order.order_id in state.orders:
                raise ValueError(f"Order {order.order_id} already exists")
            new_state = ShopState(
                revision=state.revision,
                machines=state.machines,
                inventory=state.inventory,
                orders={**state.orders, order.order_id: order},
                schedule=state.schedule,
            )
            payload = _encode_state(new_state)
            connection.execute("UPDATE shop_state SET payload = ? WHERE singleton = 1", (payload,))
            self._append_audit(
                connection,
                event_type="request_intake",
                proposal_hash=None,
                details={
                    "order_id": order.order_id,
                    "requested_day": order.requested_day,
                    "duration_hours": order.duration_hours,
                    "materials": dict(order.materials),
                    "priority": order.priority,
                    "domain_digest_after": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                },
            )

    def save_proposal(self, plan: ProductionPlan) -> None:
        payload = _encode_proposal(plan)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO production_proposals(content_hash, payload, created_at)"
                " VALUES (?, ?, ?) ON CONFLICT(content_hash) DO NOTHING",
                (plan.content_hash, payload, self.clock()),
            )
            self._append_audit(
                connection,
                event_type="proposal_created",
                proposal_hash=plan.content_hash,
                details={
                    "proposal_id": plan.proposal_id,
                    "base_revision": plan.base_revision,
                    "target_order_id": plan.target_order_id,
                    "blocker_kinds": [b.kind for b in plan.evidence],
                },
            )

    def load_proposal(self, content_hash: str) -> ProductionPlan | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM production_proposals WHERE content_hash = ?",
                (content_hash,),
            ).fetchone()
        if row is None:
            return None
        return _decode_proposal(row["payload"])

    def record_decision(
        self,
        *,
        proposal_hash: str,
        reviewed_hash: str,
        approved: bool,
        actor: str,
        reason: str,
    ) -> None:
        event_type = "approval_granted" if approved else "approval_rejected"
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO approval_decisions"
                "(proposal_hash, reviewed_hash, approved, actor, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (proposal_hash, reviewed_hash, int(approved), actor, reason, self.clock()),
            )
            self._append_audit(
                connection,
                event_type=event_type,
                proposal_hash=proposal_hash,
                details={"actor": actor, "reason": reason, "reviewed_hash": reviewed_hash},
            )

    def latest_decision(self, proposal_hash: str) -> ApprovalDecision | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT proposal_hash, reviewed_hash, approved, actor, reason, created_at"
                " FROM approval_decisions WHERE proposal_hash = ?"
                " ORDER BY sequence DESC LIMIT 1",
                (proposal_hash,),
            ).fetchone()
        if row is None:
            return None
        return ApprovalDecision(
            proposal_hash=row["proposal_hash"],
            reviewed_hash=row["reviewed_hash"],
            approved=bool(row["approved"]),
            actor=row["actor"],
            reason=row["reason"],
            created_at=row["created_at"],
        )

    def apply_approved_plan(self, plan: ProductionPlan) -> int:
        """Apply the approved plan atomically, or raise StaleStateError."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM shop_state WHERE singleton = 1"
            ).fetchone()
            if row is None:
                raise RuntimeError("Shop state is not initialized")
            state = _decode_state(row["payload"])
            if state.revision != plan.base_revision:
                raise StaleStateError(
                    f"Shop revision {state.revision} != proposal base {plan.base_revision}"
                )
            schedule = list(state.schedule)
            for change in plan.schedule_changes:
                schedule = [
                    entry
                    for entry in schedule
                    if not (
                        entry.day == change.day
                        and entry.machine_id == change.machine_id
                        and entry.order_id == change.order_id
                    )
                ]
                schedule.append(
                    ScheduleEntry(
                        day=change.day,
                        machine_id=change.machine_id,
                        order_id=change.order_id,
                        hours=change.hours,
                    )
                )
            inventory = dict(state.inventory)
            for action in plan.procurement_actions:
                inventory[action.material_id] = (
                    inventory.get(action.material_id, 0) + action.quantity
                )
            new_state = ShopState(
                revision=state.revision + 1,
                machines=state.machines,
                inventory=inventory,
                orders=state.orders,
                schedule=schedule,
            )
            payload = _encode_state(new_state)
            connection.execute("UPDATE shop_state SET payload = ? WHERE singleton = 1", (payload,))
            self._append_audit(
                connection,
                event_type="plan_applied",
                proposal_hash=plan.content_hash,
                details={
                    "applied_revision": new_state.revision,
                    "schedule_changes": len(plan.schedule_changes),
                    "procurement_actions": len(plan.procurement_actions),
                },
            )
            return new_state.revision

    def audit_events(self) -> list[AuditEvent]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT sequence, event_type, proposal_hash, details, created_at"
                " FROM audit_events ORDER BY sequence"
            ).fetchall()
        return [
            AuditEvent(
                sequence=row["sequence"],
                event_type=row["event_type"],
                proposal_hash=row["proposal_hash"],
                details=json.loads(row["details"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]

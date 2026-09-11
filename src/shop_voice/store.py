"""SQLite store: shop state, immutable proposals, decisions, and audit chain.

The store is the single source of shop truth. Every mutation is atomic and
audited. Proposals are addressed by the hash of their canonical content and
never change once persisted.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from shop_voice.domain import (
    DEFAULT_CALENDAR,
    SYNTHETIC_PRODUCTS,
    AuditEvent,
    Blocker,
    CalendarDay,
    CommunicationDraft,
    Machine,
    Order,
    ProcurementAction,
    ProcurementTask,
    ProductionPlan,
    ScheduleChange,
    ScheduleEntry,
    ShopState,
)
from shop_voice.planning import (
    calculate_production_plan_hash,
    preview_production_plan,
    validate_order,
)
from shop_voice.sessions import CONFIG_KEYS, validate_review_hash, validate_session_id


class StaleStateError(ValueError):
    """Raised when the shop revision moved between proposal and apply."""


def _encode_state(state: ShopState) -> str:
    return json.dumps(
        {
            "revision": state.revision,
            "calendar": [asdict(day) for day in state.calendar],
            "procurement_tasks": [asdict(task) for task in state.procurement_tasks],
            "machines": {
                mid: {
                    "machine_id": m.machine_id,
                    "name": m.name,
                    "daily_capacity_hours": m.daily_capacity_hours,
                    "days": list(m.days),
                    "product_codes": list(m.product_codes),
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
        calendar=tuple(CalendarDay(**d) for d in data["calendar"])
        if "calendar" in data
        else DEFAULT_CALENDAR,
        procurement_tasks=tuple(ProcurementTask(**t) for t in data.get("procurement_tasks", [])),
        machines={
            mid: Machine(
                machine_id=m["machine_id"],
                name=m["name"],
                daily_capacity_hours=m["daily_capacity_hours"],
                days=tuple(m["days"]),
                product_codes=tuple(m.get("product_codes", SYNTHETIC_PRODUCTS)),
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
                source=ScheduleEntry(**c["source"]) if c.get("source") is not None else None,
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
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS shop_identity (shop_id TEXT PRIMARY KEY)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS workflow_sessions ("
                "session_id TEXT PRIMARY KEY, binding TEXT NOT NULL, "
                "status TEXT NOT NULL CHECK(status IN ('pending', 'applied', 'rejected')))"
            )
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
            connection.execute("INSERT INTO shop_identity VALUES (?)", (uuid.uuid4().hex,))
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
        order to the queue and advances revision; consequential mutations
        (schedule, procurement) remain approval-gated.
        """
        validate_order(order)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT payload FROM shop_state WHERE singleton = 1"
            ).fetchone()
            if row is None:
                raise RuntimeError("Shop state is not initialized")
            state = _decode_state(row["payload"])
            if order.order_id in state.orders:
                raise ValueError(f"Order {order.order_id} already exists")
            new_state = replace(
                state, orders={**state.orders, order.order_id: order}, revision=state.revision + 1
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

    @property
    def shop_id(self) -> str:
        with self._connect() as connection:
            return connection.execute("SELECT shop_id FROM shop_identity").fetchone()[0]

    def bind_session(self, checkpoint: dict) -> None:
        """Trusted server registration, never exposed as a client endpoint.

        The DB binding is independent of the editable SDK/checkpoint files.
        Registration can only occur once per session, at the pending interrupt.
        """
        session_id = validate_session_id(checkpoint.get("session_id"))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._validate_binding(
                connection,
                checkpoint,
                checkpoint["proposal_hash"],
                {key: checkpoint[key] for key in CONFIG_KEYS},
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS checkpoint_publications "
                "(session_id TEXT PRIMARY KEY, published INTEGER NOT NULL)"
            )
            connection.execute("INSERT INTO checkpoint_publications VALUES (?, 0)", (session_id,))
            connection.execute(
                "INSERT INTO workflow_sessions(session_id, binding, status) VALUES (?, ?, 'pending')",
                (session_id, json.dumps(checkpoint, sort_keys=True)),
            )

    def session_bindings(self):
        """Authoritative registered identities; no freshness or SDK dependency."""
        with self._connect() as connection:
            return [
                json.loads(row[0])
                for row in connection.execute(
                    "SELECT binding FROM workflow_sessions WHERE status = 'pending'"
                )
            ]

    def checkpoint_published(self, session_id):
        with self._connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'checkpoint_publications'"
            ).fetchone()
            if not exists:
                return True  # Legacy checkpoints are not eligible for partial-file repair.
            row = connection.execute(
                "SELECT published FROM checkpoint_publications WHERE session_id = ?", (session_id,)
            ).fetchone()
            return row is None or bool(row[0])

    def mark_checkpoint_published(self, session_id):
        with self._connect() as connection:
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'checkpoint_publications'"
            ).fetchone():
                connection.execute(
                    "UPDATE checkpoint_publications SET published = 1 WHERE session_id = ?",
                    (session_id,),
                )

    def session_result(self, session_id, reviewed_hash):
        """Reconstruct the immutable domain receipt, never from current shop state."""
        validate_session_id(session_id)
        validate_review_hash(reviewed_hash)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT binding, status FROM workflow_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is None or json.loads(row["binding"])["proposal_hash"] != reviewed_hash:
                raise ValueError("Unknown session/result or reviewed hash mismatch")
            if row["status"] == "pending":
                raise ValueError("Session is pending; no committed result")
            events = connection.execute(
                "SELECT event_type, details FROM audit_events WHERE proposal_hash = ?",
                (reviewed_hash,),
            ).fetchall()
            accepted = [
                json.loads(e["details"])
                for e in events
                if e["event_type"] in {"approval_granted", "approval_rejected"}
                and json.loads(e["details"]).get("session_id") == session_id
            ]
            if len(accepted) != 1:
                raise ValueError("Committed session receipt is inconsistent")
            revision = accepted[0].get("commit_revision")
            if revision is None:  # Reconstruct receipts written by the prior Task3 tree.
                plan = connection.execute(
                    "SELECT payload FROM production_proposals WHERE content_hash = ?",
                    (reviewed_hash,),
                ).fetchone()
                revision = _decode_proposal(plan[0]).base_revision + int(row["status"] == "applied")
            return {
                "session_id": session_id,
                "proposal_hash": reviewed_hash,
                "status": row["status"],
                "decision": "approve" if row["status"] == "applied" else "reject",
                "commit_revision": revision,
                "applied_revision": revision,
            }

    def _validate_binding(self, connection, checkpoint, reviewed_hash, config):
        validate_review_hash(reviewed_hash)
        if checkpoint.get("proposal_hash") != reviewed_hash:
            raise ValueError("Checkpoint proposal hash differs from reviewed hash")
        if {key: checkpoint.get(key) for key in CONFIG_KEYS} != config:
            raise ValueError("Trusted server configuration differs from session binding")
        shop_id = connection.execute("SELECT shop_id FROM shop_identity").fetchone()[0]
        if checkpoint.get("shop_id") != shop_id:
            raise ValueError("Checkpoint shop binding mismatch")
        row = connection.execute(
            "SELECT payload FROM production_proposals WHERE content_hash = ?", (reviewed_hash,)
        ).fetchone()
        if row is None:
            raise ValueError("Canonical proposal not found")
        plan = _decode_proposal(row["payload"])
        if (
            calculate_production_plan_hash(plan) != reviewed_hash
            or plan.content_hash != reviewed_hash
            or plan.proposal_id != f"plan-{reviewed_hash[:12]}"
        ):
            raise ValueError("Canonical proposal integrity/hash mismatch")
        if plan.target_order_id != checkpoint.get("target_order_id"):
            raise ValueError("Checkpoint target binding mismatch")
        payload = connection.execute(
            "SELECT payload FROM shop_state WHERE singleton = 1"
        ).fetchone()[0]
        state = _decode_state(payload)
        if state.revision != plan.base_revision or hashlib.sha256(
            payload.encode()
        ).hexdigest() != checkpoint.get("digest_at_interrupt"):
            raise StaleStateError("Domain state changed after the interrupt checkpoint")
        return plan, state

    def _validate_session(
        self, connection, checkpoint, reviewed_hash, config, *, require_association=True
    ):
        session_id = validate_session_id(checkpoint.get("session_id"))
        # Conversation corrections disarm pending execution under the same DB
        # write lock as the draft CAS. Older stores need no schema migration.
        if (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                "AND name = 'conversation_session_invalidations'"
            ).fetchone()
            and connection.execute(
                "SELECT 1 FROM conversation_session_invalidations WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        ):
            raise ValueError("Approval session invalidated by conversation correction")
        row = connection.execute(
            "SELECT binding, status FROM workflow_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if row is None or json.loads(row["binding"]) != checkpoint:
            raise ValueError("Checkpoint binding differs from trusted registered session")
        if row["status"] != "pending":
            raise ValueError(
                f"Session already decided: terminal {row['status']}; read result with session_id and proposal_hash"
            )
        if (
            require_association
            and connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'conversations'"
            ).fetchone()
        ):
            live = connection.execute(
                "SELECT payload FROM conversations WHERE request_id=?",
                (checkpoint.get("target_order_id"),),
            ).fetchone()
            if live is not None:
                snapshot = json.loads(live[0])
                conversation = snapshot["conversation"]
                proposal = conversation.get("proposal") or {}
                if (
                    snapshot.get("session_id") != session_id
                    or conversation["status"] != "awaiting_approval"
                    or proposal.get("proposal_hash") != reviewed_hash
                    or proposal.get("draft_revision") != conversation["revision"]
                    or (
                        checkpoint.get("preparation_id") is not None
                        and snapshot.get("preparation_id") != checkpoint["preparation_id"]
                    )
                ):
                    raise ValueError(
                        "Session is not associated with the matching live conversation"
                    )
        return self._validate_binding(connection, checkpoint, reviewed_hash, config)

    def validate_session(self, checkpoint, reviewed_hash, config):
        """Read-only early refusal; decide_session repeats this under the write lock."""
        with self._connect() as connection:
            return self._validate_session(connection, checkpoint, reviewed_hash, config)[0]

    def decide_session(self, *, checkpoint, reviewed_hash, decision, config, actor):
        """The only production mutation boundary: accept + apply/reject atomically.

        Callers are trusted server code that already verified the restored SDK
        interrupt. No client can register bindings or supply server config.
        All freshness, canonical integrity and terminal checks are repeated in
        this transaction; there is no standalone approval capable of later apply.
        """
        if decision not in {"approve", "reject"}:
            raise ValueError("decision must be approve or reject")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            plan, state = self._validate_session(connection, checkpoint, reviewed_hash, config)
            approved = decision == "approve"
            # Validate and transform before inserting a decision. Any failure
            # rolls back decision, status, domain state and audit together.
            new_state = preview_production_plan(state, plan) if approved else state
            reason = "Approved reviewed plan" if approved else "Rejected plan; intake retained"
            connection.execute(
                "INSERT INTO approval_decisions"
                "(proposal_hash, reviewed_hash, approved, actor, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (plan.content_hash, reviewed_hash, int(approved), actor, reason, self.clock()),
            )
            self._append_audit(
                connection,
                event_type="approval_granted" if approved else "approval_rejected",
                proposal_hash=reviewed_hash,
                details={
                    "actor": actor,
                    "reason": reason,
                    "reviewed_hash": reviewed_hash,
                    "session_id": checkpoint["session_id"],
                    "commit_revision": new_state.revision,
                },
            )
            if approved:
                connection.execute(
                    "UPDATE shop_state SET payload = ? WHERE singleton = 1",
                    (_encode_state(new_state),),
                )
                self._append_audit(
                    connection,
                    event_type="plan_applied",
                    proposal_hash=reviewed_hash,
                    details={
                        "applied_revision": new_state.revision,
                        "session_id": checkpoint["session_id"],
                        "schedule_changes": len(plan.schedule_changes),
                        "procurement_actions": len(plan.procurement_actions),
                    },
                )
            status = "applied" if approved else "rejected"
            connection.execute(
                "UPDATE workflow_sessions SET status = ? WHERE session_id = ?",
                (status, checkpoint["session_id"]),
            )
            return {
                "status": status,
                "proposal_hash": reviewed_hash,
                "session_id": checkpoint["session_id"],
                "applied_revision": new_state.revision,
                "commit_revision": new_state.revision,
                "decision": decision,
            }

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

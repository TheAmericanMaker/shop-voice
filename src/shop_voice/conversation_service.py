"""Durable drafts and read-only feasibility, independent of HTTP/SDK.

Public handoff: create(client_id, operation_id) -> ConversationSnapshot;
get(request_id); send(request_id, text, expected_revision, client_id, operation_id).
All parameters except request_id are keyword-only. Snapshot.revision is the
full-state CAS token; conversation.revision is ONLY the reducer draft revision.
Receipts bind (client_id, operation_id) to the exact operation payload, including
expected_revision, and replay the historical response before checking freshness.

planning_input is a read-only create-intent gate, NOT an intake reservation.
Task4c must atomically reserve/intake its request_id-derived order and bind the
workflow under a fresh conversation CAS; do not run a model under this lock.
associate_proposal registers an already trusted pending ShopStore session against
the exact draft/order, hash and revisions. Corrections invalidate that session in
the SAME SQLite transaction; ShopStore refuses invalidated sessions at apply.
record_decision mirrors a committed store decision, never authorizes execution.
Preview slots/shortages are informational and never persisted as executable plans.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace

from shop_voice.conversation import (
    Conversation,
    ConversationStatus,
    Intent,
    ProposalReference,
    RequestDraft,
    interpret_offline,
    new_conversation,
    record_decision,
    record_infeasible,
    record_proposal,
    reduce_interpretation,
    validated_extraction,
)
from shop_voice.domain import CATALOG, Order, ProcurementAction, ScheduleChange
from shop_voice.planning import create_production_plan, validate_extraction
from shop_voice.sessions import CONFIG_KEYS, validate_review_hash, validate_session_id
from shop_voice.store import ShopStore, _decode_state


class OperationConflict(ValueError):
    """An operation ID was reused with a different payload."""


class StaleConversationError(ValueError):
    """The full conversation changed after the supplied revision."""


@dataclass(frozen=True)
class FeasibilityPreview:
    feasible: bool
    shop_revision: int
    slots: tuple[ScheduleChange, ...] = ()
    shortages: tuple[ProcurementAction, ...] = ()
    reason: str | None = None
    conditional_on_materials: bool = False
    read_only: bool = True


@dataclass(frozen=True)
class ConversationSnapshot:
    conversation: Conversation
    revision: int = 0
    preview: FeasibilityPreview | None = None
    session_id: str | None = None
    preparation_id: str | None = None


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _decode(payload: str) -> ConversationSnapshot:
    data = json.loads(payload)
    conv = data["conversation"]
    draft = conv["draft"]
    draft["intent"] = Intent(draft["intent"]) if draft["intent"] else None
    conv["draft"] = RequestDraft(**draft)
    conv["status"] = ConversationStatus(conv["status"])
    conv["issues"] = tuple(conv["issues"])
    conv["proposal"] = ProposalReference(**conv["proposal"]) if conv["proposal"] else None
    data["conversation"] = Conversation(**conv)
    if data["preview"] is not None:
        preview = data["preview"]
        preview["slots"] = tuple(ScheduleChange(**slot) for slot in preview["slots"])
        preview["shortages"] = tuple(ProcurementAction(**item) for item in preview["shortages"])
        data["preview"] = FeasibilityPreview(**preview)
    return ConversationSnapshot(**data)


class ConversationService:
    def __init__(
        self, store: ShopStore, *, interpreter: Callable | None = None, mode: str = "offline"
    ) -> None:
        self.store = store
        # Trusted in-process dependency, never populated from a request payload.
        self.interpreter = interpreter
        if mode not in {"offline", "bedrock"}:
            raise ValueError("Invalid interpretation mode")
        self.mode = mode
        with self._connection() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS conversations (
                    request_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                    payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS conversation_operations (
                    client_id TEXT NOT NULL, operation_id TEXT NOT NULL,
                    payload TEXT NOT NULL, response TEXT NOT NULL,
                    PRIMARY KEY (client_id, operation_id));
                CREATE TABLE IF NOT EXISTS conversation_preparations (
                    preparation_id TEXT PRIMARY KEY, request_id TEXT NOT NULL,
                    status TEXT NOT NULL, response TEXT);
                CREATE TABLE IF NOT EXISTS conversation_session_invalidations (
                    session_id TEXT PRIMARY KEY, request_id TEXT NOT NULL,
                    reason TEXT NOT NULL);
            """)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self.store._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _get(connection: sqlite3.Connection, request_id: str) -> ConversationSnapshot:
        row = connection.execute(
            "SELECT payload FROM conversations WHERE request_id = ?", (request_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Unknown conversation")
        return _decode(row[0])

    @staticmethod
    def _revision(snapshot: ConversationSnapshot, expected_revision: int) -> None:
        if type(expected_revision) is not int or expected_revision != snapshot.revision:
            raise StaleConversationError("Stale conversation revision")

    def get(self, request_id: str) -> ConversationSnapshot:
        with self._connection() as connection:
            return self._get(connection, request_id)

    def _operation(
        self,
        *,
        client_id: str,
        operation_id: str,
        payload: dict,
        action: Callable[[sqlite3.Connection], ConversationSnapshot],
    ) -> ConversationSnapshot:
        for value in (client_id, operation_id):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Client and operation IDs must be nonempty strings")
        encoded = _json(payload)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            receipt = connection.execute(
                "SELECT payload, response FROM conversation_operations "
                "WHERE client_id = ? AND operation_id = ?",
                (client_id, operation_id),
            ).fetchone()
            if receipt is not None:
                if receipt[0] != encoded:
                    raise OperationConflict("Operation ID is already bound to a different payload")
                return _decode(receipt[1])
            snapshot = action(connection)
            response = _json(asdict(snapshot))
            connection.execute(
                "INSERT INTO conversations VALUES (?, ?, ?) ON CONFLICT(request_id) "
                "DO UPDATE SET revision=excluded.revision, payload=excluded.payload",
                (snapshot.conversation.request_id, snapshot.revision, response),
            )
            connection.execute(
                "INSERT INTO conversation_operations VALUES (?, ?, ?, ?)",
                (client_id, operation_id, encoded, response),
            )
            return snapshot

    def create(
        self,
        *,
        client_id: str,
        operation_id: str,
        priority: int = 1,
        initial_text: str | None = None,
    ) -> ConversationSnapshot:
        return self._operation(
            client_id=client_id,
            operation_id=operation_id,
            payload={"action": "create", "priority": priority, "initial_text": initial_text},
            action=lambda connection: ConversationSnapshot(
                replace(
                    new_conversation(request_id="request-" + uuid.uuid4().hex, priority=priority),
                    mode=self.mode,
                )
            ),
        )

    def _change(
        self,
        request_id: str,
        *,
        expected_revision: int,
        client_id: str,
        operation_id: str,
        payload: dict,
        transform: Callable[[sqlite3.Connection, ConversationSnapshot], ConversationSnapshot],
    ) -> ConversationSnapshot:
        def action(connection: sqlite3.Connection) -> ConversationSnapshot:
            previous = self._get(connection, request_id)
            self._revision(previous, expected_revision)
            result = transform(connection, previous)
            return replace(result, revision=previous.revision + 1)

        return self._operation(
            client_id=client_id,
            operation_id=operation_id,
            payload={**payload, "request_id": request_id, "expected_revision": expected_revision},
            action=action,
        )

    def send(
        self,
        request_id: str,
        *,
        text: str,
        expected_revision: int,
        client_id: str,
        operation_id: str,
    ) -> ConversationSnapshot:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Text must be a nonempty string")

        payload = {
            "action": "send",
            "text": text,
            "request_id": request_id,
            "expected_revision": expected_revision,
        }
        for value in (client_id, operation_id):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Client and operation IDs must be nonempty strings")
        # Read historical receipts before any model construction/credential discovery.
        # The read snapshot ends BEFORE interpretation; _change repeats receipt/CAS
        # checks under its write transaction after the model returns.
        with self._connection() as connection:
            connection.execute("BEGIN")
            receipt = connection.execute(
                "SELECT payload, response FROM conversation_operations "
                "WHERE client_id=? AND operation_id=?",
                (client_id, operation_id),
            ).fetchone()
            if receipt is not None:
                if receipt[0] != _json(payload):
                    raise OperationConflict("Operation ID is already bound to a different payload")
                return _decode(receipt[1])
            current = self._get(connection, request_id)
            self._revision(current, expected_revision)
            calendar = _decode_state(
                connection.execute("SELECT payload FROM shop_state WHERE singleton=1").fetchone()[0]
            ).calendar
        interpretation = (
            self.interpreter(current.conversation, text, calendar=calendar)
            if self.interpreter is not None
            else interpret_offline(text)
        )

        def transform(
            connection: sqlite3.Connection, previous: ConversationSnapshot
        ) -> ConversationSnapshot:
            if (
                previous.preparation_id
                and connection.execute(
                    "SELECT 1 FROM conversation_preparations WHERE preparation_id=? AND status='preparing'",
                    (previous.preparation_id,),
                ).fetchone()
            ):
                raise StaleConversationError(
                    "Workflow preparation in progress; retry after preparation"
                )
            shop = _decode_state(
                connection.execute("SELECT payload FROM shop_state WHERE singleton = 1").fetchone()[
                    0
                ]
            )
            conversation = reduce_interpretation(
                previous.conversation, interpretation, calendar=shop.calendar
            )
            if previous.session_id and conversation.proposal != previous.conversation.proposal:
                row = connection.execute(
                    "SELECT status FROM workflow_sessions WHERE session_id = ?",
                    (previous.session_id,),
                ).fetchone()
                if row is None or row[0] != "pending":
                    raise ValueError("Session already committed; record decision before editing")
                connection.execute(
                    "INSERT INTO conversation_session_invalidations VALUES (?, ?, ?)",
                    (previous.session_id, request_id, "Conversation draft changed"),
                )
            session_id = previous.session_id if conversation.proposal else None
            preview = previous.preview if conversation == previous.conversation else None
            if conversation.status == ConversationStatus.READY_TO_PLAN:
                extraction = validated_extraction(conversation, calendar=shop.calendar)
                order = validate_extraction(
                    extraction, catalog=CATALOG, valid_days={d.date for d in shop.calendar}
                )
                # load/decode already copies all state; replace only this hypothetical draft.
                candidate = replace(shop, orders={**shop.orders, order.order_id: order})
                try:
                    plan = create_production_plan(candidate, order.order_id)
                except ValueError as error:
                    conversation = record_infeasible(
                        conversation, draft_revision=conversation.revision, reason=str(error)
                    )
                    preview = FeasibilityPreview(False, shop.revision, reason=str(error))
                else:
                    preview = FeasibilityPreview(
                        True,
                        shop.revision,
                        plan.schedule_changes,
                        plan.procurement_actions,
                        conditional_on_materials=bool(plan.procurement_actions),
                    )
            return ConversationSnapshot(
                conversation,
                preview=preview,
                session_id=session_id,
                preparation_id=previous.preparation_id
                if conversation == previous.conversation
                else None,
            )

        return self._change(
            request_id,
            expected_revision=expected_revision,
            client_id=client_id,
            operation_id=operation_id,
            payload={"action": "send", "text": text},
            transform=transform,
        )

    def planning_input(self, request_id: str, *, expected_revision: int) -> Order:
        """Read-only validated candidate; caller must still atomically reserve/intake."""
        with self._connection() as connection:
            connection.execute("BEGIN")
            snapshot = self._get(connection, request_id)
            self._revision(snapshot, expected_revision)
            shop = _decode_state(
                connection.execute("SELECT payload FROM shop_state WHERE singleton = 1").fetchone()[
                    0
                ]
            )
            extraction = validated_extraction(
                snapshot.conversation, require_create=True, calendar=shop.calendar
            )
            return validate_extraction(
                extraction, catalog=CATALOG, valid_days={d.date for d in shop.calendar}
            )

    def associate_proposal(
        self,
        request_id: str,
        *,
        expected_revision: int,
        draft_revision: int,
        proposal_hash: str,
        session_id: str,
        client_id: str,
        operation_id: str,
    ) -> ConversationSnapshot:
        validate_session_id(session_id)
        validate_review_hash(proposal_hash)

        def transform(
            connection: sqlite3.Connection, previous: ConversationSnapshot
        ) -> ConversationSnapshot:
            conversation = record_proposal(
                previous.conversation, proposal_hash=proposal_hash, draft_revision=draft_revision
            )
            row = connection.execute(
                "SELECT binding FROM workflow_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Unknown approval session")
            checkpoint = json.loads(row[0])
            plan, shop = self.store._validate_session(
                connection,
                checkpoint,
                proposal_hash,
                {key: checkpoint[key] for key in CONFIG_KEYS},
                require_association=False,
            )
            if plan.target_order_id != request_id:
                raise ValueError("Approval session target differs from conversation")
            extraction = validated_extraction(
                previous.conversation, require_create=True, calendar=shop.calendar
            )
            order = validate_extraction(
                extraction, catalog=CATALOG, valid_days={d.date for d in shop.calendar}
            )
            if shop.orders.get(request_id) != order:
                raise ValueError("Canonical order differs from current draft")
            associated = replace(
                previous, conversation=conversation, session_id=session_id, preview=None
            )
            if checkpoint.get("preparation_id") is not None:
                if (
                    checkpoint["preparation_id"] != previous.preparation_id
                    or checkpoint["source"]["draft_revision"] != draft_revision
                ):
                    raise ValueError("Session preparation differs from current draft authorization")
                connection.execute(
                    "UPDATE conversation_preparations SET status='ready', response=? WHERE preparation_id=?",
                    (
                        _json(asdict(replace(associated, revision=previous.revision + 1))),
                        previous.preparation_id,
                    ),
                )
            return associated

        return self._change(
            request_id,
            expected_revision=expected_revision,
            client_id=client_id,
            operation_id=operation_id,
            payload={
                "action": "associate_proposal",
                "draft_revision": draft_revision,
                "proposal_hash": proposal_hash,
                "session_id": session_id,
            },
            transform=transform,
        )

    def record_decision(
        self,
        request_id: str,
        *,
        expected_revision: int,
        draft_revision: int,
        proposal_hash: str,
        approved: bool,
        client_id: str,
        operation_id: str,
    ) -> ConversationSnapshot:
        def transform(
            connection: sqlite3.Connection, previous: ConversationSnapshot
        ) -> ConversationSnapshot:
            conversation = record_decision(
                previous.conversation,
                proposal_hash=proposal_hash,
                draft_revision=draft_revision,
                approved=approved,
            )
            row = connection.execute(
                "SELECT status, binding FROM workflow_sessions WHERE session_id = ?",
                (previous.session_id,),
            ).fetchone()
            if (
                row is None
                or row[0] != ("applied" if approved else "rejected")
                or json.loads(row[1])["proposal_hash"] != proposal_hash
            ):
                raise ValueError("No matching committed session decision")
            return replace(previous, conversation=conversation, preview=None)

        return self._change(
            request_id,
            expected_revision=expected_revision,
            client_id=client_id,
            operation_id=operation_id,
            payload={
                "action": "record_decision",
                "draft_revision": draft_revision,
                "proposal_hash": proposal_hash,
                "approved": approved,
            },
            transform=transform,
        )

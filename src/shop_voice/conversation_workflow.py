"""Atomic request-driven OFFLINE preparation, outside-lock SDK execution.

SQLite reserves a validated draft and intake in one full-state CAS transaction.
The cooperative runtime file lock serializes SDK preparation/recovery, not text
edits. Edits during preparation explicitly conflict; after failure they may
supersede the reservation. A crashed attempt can be retried using its original
payload-bound operation. No unassociated SDK session can execute at the store.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, replace
from pathlib import Path

from shop_voice import workflow
from shop_voice.conversation import validated_extraction
from shop_voice.conversation_service import (
    ConversationService,
    ConversationSnapshot,
    StaleConversationError,
    _decode,
)
from shop_voice.domain import CATALOG, initial_state
from shop_voice.planning import validate_extraction
from shop_voice.provider import ProviderConfig
from shop_voice.runtime_provider import load_runtime_provider, runtime_interpreter, workflow_config
from shop_voice.sessions import CONFIG_KEYS, runtime_lock
from shop_voice.store import ShopStore, _decode_state, _encode_state

INTERPRETATION = "Offline deterministic interpretation"


class ConversationWorkflow:
    def __init__(self, runtime_dir: Path) -> None:
        self.runtime_dir = runtime_dir
        runtime_dir.mkdir(parents=True, exist_ok=True)
        # Only initialization needs the file lock. Existing-store reads/edits must
        # not wait behind an agent invocation.
        if not (runtime_dir / "shop.db").exists():
            with runtime_lock(runtime_dir):
                if not (runtime_dir / "shop.db").exists():
                    ShopStore(runtime_dir / "shop.db").initialize(initial_state())
        self.store = ShopStore(runtime_dir / "shop.db")
        self.config = (
            load_runtime_provider(runtime_dir)
            if (runtime_dir / "provider.json").exists()
            else ProviderConfig()
        )
        self.interpretation = (
            "Live Bedrock interpretation (configured)"
            if self.config.mode == "bedrock"
            else INTERPRETATION
        )
        self.coordinator = ConversationService(
            self.store,
            interpreter=runtime_interpreter(runtime_dir)
            if (runtime_dir / "provider.json").exists()
            else None,
            mode=self.config.mode,
        )

    def _reserve(self, request_id, *, expected_revision, draft_revision, client_id, operation_id):
        def reserve(connection, previous):
            conversation = previous.conversation
            if type(draft_revision) is not int or conversation.revision != draft_revision:
                raise StaleConversationError("Stale draft revision")
            if previous.preparation_id:
                row = connection.execute(
                    "SELECT status FROM conversation_preparations WHERE preparation_id=?",
                    (previous.preparation_id,),
                ).fetchone()
                if row and row[0] == "preparing":
                    raise StaleConversationError(
                        "Preparation already in progress; retry original operation"
                    )
            state = _decode_state(
                connection.execute("SELECT payload FROM shop_state WHERE singleton=1").fetchone()[0]
            )
            extraction = validated_extraction(
                conversation, require_create=True, calendar=state.calendar
            )
            order = validate_extraction(
                extraction, catalog=CATALOG, valid_days={day.date for day in state.calendar}
            )
            prior_order = state.orders.get(request_id)
            if prior_order is not None:
                # Existing accepted commitments must never be overwritten by a draft.
                if (
                    any(entry.order_id == request_id for entry in state.schedule)
                    or connection.execute(
                        "SELECT 1 FROM workflow_sessions WHERE status='applied' "
                        "AND json_extract(binding, '$.target_order_id')=?",
                        (request_id,),
                    ).fetchone()
                ):
                    raise ValueError("Accepted job cannot be replaced by a draft")
                if not connection.execute(
                    "SELECT 1 FROM conversation_preparations WHERE request_id=?", (request_id,)
                ).fetchone():
                    raise ValueError("Existing order was not reserved by this conversation")
            if prior_order != order:
                state = replace(
                    state, orders={**state.orders, request_id: order}, revision=state.revision + 1
                )
                payload = _encode_state(state)
                connection.execute("UPDATE shop_state SET payload=? WHERE singleton=1", (payload,))
                self.store._append_audit(
                    connection,
                    event_type="request_intake" if prior_order is None else "draft_intake_revised",
                    proposal_hash=None,
                    details={
                        **asdict(order),
                        "draft_revision": draft_revision,
                        "request_id": request_id,
                        "semantics": "draft intake; not an accepted job",
                        "interpretation": self.interpretation,
                        "domain_digest_after": hashlib.sha256(payload.encode()).hexdigest(),
                    },
                )
            preparation_id = uuid.uuid4().hex
            connection.execute(
                "INSERT INTO conversation_preparations VALUES (?, ?, 'preparing', NULL)",
                (preparation_id, request_id),
            )
            return replace(previous, preparation_id=preparation_id)

        return self.coordinator._change(
            request_id,
            expected_revision=expected_revision,
            client_id=client_id,
            operation_id=operation_id,
            payload={"action": "prepare", "draft_revision": draft_revision},
            transform=reserve,
        )

    def prepare(
        self,
        request_id: str,
        *,
        expected_revision: int,
        draft_revision: int,
        client_id: str,
        operation_id: str,
    ) -> ConversationSnapshot:
        with runtime_lock(self.runtime_dir):
            reserved = self._reserve(
                request_id,
                expected_revision=expected_revision,
                draft_revision=draft_revision,
                client_id=client_id,
                operation_id=operation_id,
            )
            preparation_id = reserved.preparation_id
            with self.coordinator._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT status, response FROM conversation_preparations WHERE preparation_id=?",
                    (preparation_id,),
                ).fetchone()
                if row[1] is not None:
                    associated = _decode(row[1])
                else:
                    live = self.coordinator._get(connection, request_id)
                    self.coordinator._revision(live, reserved.revision)
                    if live.preparation_id != preparation_id:
                        raise StaleConversationError(
                            "Preparation superseded by a newer conversation"
                        )
                    connection.execute(
                        "UPDATE conversation_preparations SET status='preparing' WHERE preparation_id=?",
                        (preparation_id,),
                    )
                    associated = None
            if associated is not None:
                self._publish_associated(associated)
                return associated  # Historical idempotent response, not a new authorization.
            try:
                extraction = validated_extraction(
                    reserved.conversation,
                    require_create=True,
                    calendar=self.store.load_state().calendar,
                )
                candidates = [
                    cp
                    for cp in self.store.session_bindings()
                    if cp.get("preparation_id") == preparation_id
                ]
                if len(candidates) > 1:
                    raise ValueError("Ambiguous preparation registration")
                if candidates:
                    cp = candidates[0]
                else:
                    with self.coordinator._connection() as connection:
                        messages = [
                            json.loads(row[0])["text"]
                            for row in connection.execute(
                                "SELECT payload FROM conversation_operations "
                                "WHERE json_extract(payload, '$.request_id')=? "
                                "AND json_extract(payload, '$.action')='send' ORDER BY rowid",
                                (request_id,),
                            )
                        ]
                    cp = workflow._run_workflow(
                        self.runtime_dir,
                        session_id=uuid.uuid4().hex,
                        **workflow_config(self.config),
                        extraction=extraction,
                        preparation_id=preparation_id,
                        source={
                            "interpretation": self.interpretation,
                            "provider": self.config.public_metadata(),
                            "messages": messages,
                            "draft": asdict(reserved.conversation.draft),
                            "draft_revision": draft_revision,
                            "conversation_revision": reserved.revision,
                        },
                    )
                associated = self.coordinator.associate_proposal(
                    request_id,
                    expected_revision=reserved.revision,
                    draft_revision=draft_revision,
                    proposal_hash=cp["proposal_hash"],
                    session_id=cp["session_id"],
                    client_id="preparation:" + preparation_id,
                    operation_id="associate",
                )
                self._publish_associated(associated)
                return associated
            except Exception:
                # A failed attempt leaves only a labelled draft intake. No matching
                # live association => store refuses even a registered orphan.
                with self.coordinator._connection() as connection:
                    connection.execute(
                        "UPDATE conversation_preparations SET status='failed' "
                        "WHERE preparation_id=? AND response IS NULL",
                        (preparation_id,),
                    )
                raise

    def _publish_associated(self, snapshot):
        with self.coordinator._connection() as connection:
            cp = json.loads(
                connection.execute(
                    "SELECT binding FROM workflow_sessions WHERE session_id=?",
                    (snapshot.session_id,),
                ).fetchone()[0]
            )
        path = self.runtime_dir / "checkpoints" / f"{snapshot.session_id}.json"
        if path.exists() and json.loads(path.read_text()) != cp:
            raise ValueError("Checkpoint binding tamper; refusing repair")
        if not path.exists() or not self.store.checkpoint_published(snapshot.session_id):
            workflow._restore_pending(
                self.runtime_dir,
                self.store,
                cp,
                cp["proposal_hash"],
                {key: cp[key] for key in CONFIG_KEYS},
            )
            workflow._publish_checkpoint(self.runtime_dir, self.store, cp)

    def get(self, request_id: str) -> ConversationSnapshot:
        """Recover only the conversation mirror from an immutable durable decision."""
        snapshot = self.coordinator.get(request_id)
        reference = snapshot.conversation.proposal
        if snapshot.session_id and reference:
            try:
                result = self.store.session_result(snapshot.session_id, reference.proposal_hash)
            except ValueError:
                return snapshot
            return self.coordinator.record_decision(
                request_id,
                expected_revision=snapshot.revision,
                draft_revision=reference.draft_revision,
                proposal_hash=reference.proposal_hash,
                approved=result["status"] == "applied",
                client_id="decision-mirror:" + snapshot.session_id,
                operation_id="mirror",
            )
        return snapshot

"""Strands workflow: the agent loop, the approval hook, and the resume path.

The agent reads real shop state through tools and drafts freely. Exactly one
action can change schedule or procurement state — `apply_production_plan` —
and it cannot execute until a human approves the specific, immutable proposal
they reviewed. The approval survives process death: a fresh process restores
the persisted session, re-verifies the checkpoint, and submits the official
`interruptResponse`.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config
from strands import Agent, tool
from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry
from strands.models import BedrockModel, Model
from strands.session import FileSessionManager
from strands.tools.executors import SequentialToolExecutor

from shop_voice.domain import (
    CATALOG,
    RequestExtraction,
    initial_state,
    rush_order_extraction,
)
from shop_voice.execution_budget import (
    ExecutionBudget,
    ExecutionBudgetExceeded,
    ExecutionBudgetHook,
    invoke_bounded,
)
from shop_voice.planning import (
    analyze_blockers,
    calculate_production_plan_hash,
    create_production_plan,
    validate_extraction,
)
from shop_voice.sessions import runtime_lock, validate_review_hash, validate_session_id
from shop_voice.store import ShopStore

AGENT_ID_PREFIX = "shop-voice"
WORKFLOW_PROVIDER = "deterministic-workflow"
WORKFLOW_MODEL_ID = "deterministic-workflow-model"
BEDROCK_WORKFLOW_PROVIDER = "bedrock-workflow"
BEDROCK_MODEL_ID = "amazon.nova-lite-v1:0"
DEFAULT_AWS_REGION = "us-east-1"

# Trusted operator policy, never read from request, checkpoint, or model input.
EXECUTION_BUDGET = ExecutionBudget()

_WORKFLOW_PROVIDERS = frozenset({WORKFLOW_PROVIDER, BEDROCK_WORKFLOW_PROVIDER})

WORKFLOW_SYSTEM_PROMPT = """You are Shop Voice, a voice assistant for a small production shop.
Use tools for every factual claim. Do not calculate or invent shop facts yourself.
Extract only what the customer message states; the intake tool validates it.
Call these tools exactly once and in this order:
1. intake_customer_request with the fields extracted from the customer message
2. list_active_orders
3. get_inventory
4. get_machine_capacity
5. analyze_shop_blockers
6. propose_schedule
7. draft_communications using the exact content_hash from propose_schedule
8. apply_production_plan using that same exact content_hash
Do not ask for approval in prose; the apply tool has a human interrupt.
If the tool is rejected, do not retry it. Report the rejection and stop.
"""


class WorkflowProviderError(RuntimeError):
    """Retryable provider failure with no operator or SDK diagnostics."""


class _ProviderModel(Model):
    """Sanitize only model I/O, never domain tools, hooks or validation."""

    def __init__(self, model):
        self.model = model

    def get_config(self):
        try:
            return self.model.get_config()
        except Exception:  # noqa: BLE001 — SDK-only diagnostic boundary
            raise WorkflowProviderError("Workflow model configuration failed") from None

    def update_config(self, **kwargs):
        try:
            return self.model.update_config(**kwargs)
        except Exception:  # noqa: BLE001 — SDK-only diagnostic boundary
            raise WorkflowProviderError("Workflow model configuration failed") from None

    async def stream(self, *args, **kwargs):
        try:
            async for event in self.model.stream(*args, **kwargs):
                yield event
        except Exception:  # noqa: BLE001 — SDK-only diagnostic boundary
            raise WorkflowProviderError("Workflow model execution failed") from None

    async def structured_output(self, *args, **kwargs):
        try:
            async for event in self.model.structured_output(*args, **kwargs):
                yield event
        except Exception:  # noqa: BLE001 — SDK-only diagnostic boundary
            raise WorkflowProviderError("Workflow model execution failed") from None


class ApprovalRequired(RuntimeError):
    """Raised when no human decision exists for the exact proposal."""


class ApprovalRejected(RuntimeError):
    """Raised when the human rejected the exact proposal."""


class ProposalIntegrityError(ValueError):
    """Raised when proposal content differs from its claimed or reviewed hash."""


class StaleProposal(RuntimeError):
    """Raised when shop state changed after proposal generation."""


class ShopService:
    """Narrow deterministic boundary exposed to the Strands agent."""

    def __init__(
        self,
        store: ShopStore,
        *,
        session_id: str | None = None,
        resuming: bool = False,
        extraction: RequestExtraction | None = None,
        reserved: bool = False,
    ) -> None:
        self.store = store
        self.session_id = session_id
        self.resuming = resuming
        self.extraction = extraction
        self.reserved = reserved
        self.preparation_error: str | None = None
        self.accepted_result: dict | None = None
        self._proposals: dict[str, Any] = {}

    def intake_customer_request(
        self,
        *,
        order_id: str,
        product_code: str,
        quantity: int,
        requested_day: str,
        priority: int,
    ) -> dict[str, object]:
        if self.resuming:
            raise ValueError("Intake is disabled while resuming a reviewed decision")
        state = self.store.load_state()
        valid_days = sorted({day for machine in state.machines.values() for day in machine.days})
        order = validate_extraction(
            RequestExtraction(
                order_id=order_id,
                product_code=product_code,
                quantity=quantity,
                requested_day=requested_day,
                priority=priority,
            ),
            catalog=CATALOG,
            valid_days=set(valid_days) | {day.date for day in state.calendar},
        )
        if self.reserved:
            supplied = RequestExtraction(order_id, product_code, quantity, requested_day, priority)
            if supplied != self.extraction or state.orders.get(order_id) != order:
                self.preparation_error = "Model extraction differs from trusted confirmed request"
                raise ValueError(self.preparation_error)
        else:
            self.store.add_order(order)
        return {
            "order_id": order.order_id,
            "requested_day": order.requested_day,
            "duration_hours": order.duration_hours,
            "materials": dict(order.materials),
            "priority": order.priority,
        }

    def list_active_orders(self) -> dict[str, object]:
        state = self.store.load_state()
        return {
            "state_revision": state.revision,
            "orders": [asdict(state.orders[oid]) for oid in sorted(state.orders)],
        }

    def get_inventory(self) -> dict[str, object]:
        state = self.store.load_state()
        return {
            "state_revision": state.revision,
            "inventory": dict(sorted(state.inventory.items())),
        }

    def get_machine_capacity(self) -> dict[str, object]:
        state = self.store.load_state()
        return {
            "state_revision": state.revision,
            "machines": [asdict(state.machines[mid]) for mid in sorted(state.machines)],
            "schedule": [
                asdict(entry)
                for entry in sorted(
                    state.schedule,
                    key=lambda e: (e.day, e.machine_id, e.order_id),
                )
            ],
        }

    def analyze_shop_blockers(self, target_order_id: str) -> dict[str, object]:
        state = self.store.load_state()
        blockers = analyze_blockers(state, target_order_id)
        return {
            "state_revision": state.revision,
            "target_order_id": target_order_id,
            "blockers": [asdict(b) for b in blockers],
        }

    def propose_schedule(self, target_order_id: str) -> dict[str, object]:
        if self.resuming:
            raise ValueError("New proposals are disabled while resuming a reviewed decision")
        proposal = create_production_plan(self.store.load_state(), target_order_id)
        self.store.save_proposal(proposal)
        self._proposals[proposal.content_hash] = proposal
        return asdict(proposal)

    def draft_communications(self, proposal_hash: str) -> dict[str, object]:
        proposal = self.get_proposal(proposal_hash)
        return {
            "proposal_hash": proposal.content_hash,
            "drafts": [asdict(d) for d in proposal.communication_drafts],
        }

    def get_proposal(self, proposal_hash: str):
        if proposal_hash in self._proposals:
            return self._proposals[proposal_hash]
        proposal = self.store.load_proposal(proposal_hash)
        if proposal is None:
            raise ValueError(f"Unknown proposal hash: {proposal_hash}")
        self._proposals[proposal_hash] = proposal
        return proposal

    def proposal_summary(self, proposal_hash: str) -> dict[str, object]:
        proposal = self.get_proposal(proposal_hash)
        return {
            "proposal_id": proposal.proposal_id,
            "proposal_hash": proposal.content_hash,
            "base_revision": proposal.base_revision,
            "target_order_id": proposal.target_order_id,
            "schedule_changes": [asdict(c) for c in proposal.schedule_changes],
            "procurement_actions": [asdict(a) for a in proposal.procurement_actions],
        }

    def apply_plan(self, proposal_hash: str) -> dict[str, object]:
        result = self.accepted_result
        if (
            result is None
            or result["proposal_hash"] != proposal_hash
            or result["status"] != "applied"
        ):
            raise ApprovalRequired("No session-bound atomic approval receipt")
        return dict(result)


def apply_production_plan(
    store: ShopStore, proposal, *, checkpoint=None, reviewed_hash=None, config=None
) -> dict[str, object]:
    """Trusted server/test entry point; no separate decision or deferred apply."""
    validate_review_hash(reviewed_hash)
    if (
        calculate_production_plan_hash(proposal) != reviewed_hash
        or proposal.content_hash != reviewed_hash
    ):
        raise ProposalIntegrityError("Proposal content differs from reviewed hash")
    if checkpoint is None or config is None:
        raise ValueError("A registered session and trusted configuration are required")
    return store.decide_session(
        checkpoint=checkpoint,
        reviewed_hash=reviewed_hash,
        decision="approve",
        config=config,
        actor="shop-owner",
    )


class ProductionPlanApprovalHook(HookProvider):
    """Intercept `apply_production_plan` and raise a real Strands interrupt."""

    def __init__(self, service: ShopService, *, actor: str) -> None:
        self.service = service
        self.actor = actor

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.approve)

    def approve(self, event: BeforeToolCallEvent) -> None:
        if event.tool_use["name"] != "apply_production_plan":
            return
        proposal_hash = event.tool_use["input"].get("proposal_hash")
        if not isinstance(proposal_hash, str):
            event.cancel_tool = "Missing exact proposal hash"
            return
        try:
            summary = self.service.proposal_summary(proposal_hash)
        except ValueError:
            event.cancel_tool = "Unknown proposal hash"
            return
        response = event.interrupt(
            "shop-voice-apply-plan",
            reason=summary,
        )
        approved = isinstance(response, str) and response.strip().lower() in {
            "y",
            "yes",
            "approve",
            "approved",
        }
        receipt = self.service.accepted_result
        if receipt is None or receipt["proposal_hash"] != proposal_hash:
            event.cancel_tool = "No session-bound atomic decision was accepted"
            return
        if not approved or receipt["status"] != "applied":
            event.cancel_tool = "Human rejected the production plan"


def build_strands_tools(service: ShopService) -> list[Any]:
    @tool
    def intake_customer_request(
        order_id: str,
        product_code: str,
        quantity: int,
        requested_day: str,
        priority: int,
    ) -> dict[str, object]:
        """Validate a spoken customer request against the catalog and calendar."""
        return service.intake_customer_request(
            order_id=order_id,
            product_code=product_code,
            quantity=quantity,
            requested_day=requested_day,
            priority=priority,
        )

    @tool
    def list_active_orders() -> dict[str, object]:
        """List active orders with exact priorities, due dates, and durations."""
        return service.list_active_orders()

    @tool
    def get_inventory() -> dict[str, object]:
        """Return exact synthetic material availability for the current revision."""
        return service.get_inventory()

    @tool
    def get_machine_capacity() -> dict[str, object]:
        """Return exact machine capabilities, capacities, and scheduled commitments."""
        return service.get_machine_capacity()

    @tool
    def analyze_shop_blockers(target_order_id: str) -> dict[str, object]:
        """Deterministically identify inventory and machine-capacity blockers."""
        return service.analyze_shop_blockers(target_order_id)

    @tool
    def propose_schedule(target_order_id: str) -> dict[str, object]:
        """Create a deterministic, versioned production proposal with an immutable hash."""
        return service.propose_schedule(target_order_id)

    @tool
    def draft_communications(proposal_hash: str) -> dict[str, object]:
        """Draft unsent customer, operator, and supplier messages for a proposal."""
        return service.draft_communications(proposal_hash)

    @tool
    def apply_production_plan(proposal_hash: str) -> dict[str, object]:
        """Apply the exact approved production plan once. Requires human approval."""
        return service.apply_plan(proposal_hash)

    return [
        intake_customer_request,
        list_active_orders,
        get_inventory,
        get_machine_capacity,
        analyze_shop_blockers,
        propose_schedule,
        draft_communications,
        apply_production_plan,
    ]


class DeterministicWorkflowModel(Model):
    """Drive the complete eight-tool Strands loop without network inference.

    The scripted sequence mirrors the judged Bedrock workflow: every shop fact
    still comes from a real tool call, the proposal hash is read from the
    propose_schedule tool result, and the apply step stops at the real
    Strands interrupt.
    """

    SEQUENCE = (
        "intake_customer_request",
        "list_active_orders",
        "get_inventory",
        "get_machine_capacity",
        "analyze_shop_blockers",
        "propose_schedule",
        "draft_communications",
        "apply_production_plan",
    )

    def __init__(self, extraction: RequestExtraction) -> None:
        self.extraction = extraction
        self.config: dict[str, Any] = {"model_id": WORKFLOW_MODEL_ID}

    def update_config(self, **model_config: Any) -> None:
        self.config.update(model_config)

    def get_config(self) -> dict[str, Any]:
        return dict(self.config)

    async def structured_output(self, *args: Any, **kwargs: Any):
        raise NotImplementedError
        yield  # pragma: no cover

    def _proposal_hash_from(self, messages: Any) -> str:
        for message in messages:
            for block in message.get("content", ()):
                if "toolResult" not in block:
                    continue
                result = block["toolResult"]
                if not isinstance(result, dict):
                    continue
                # Strands wraps tool results as JSON text blocks.
                for item in result.get("content", ()):
                    text = item.get("text") if isinstance(item, dict) else None
                    if not isinstance(text, str):
                        continue
                    try:
                        parsed = json.loads(text)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(parsed, dict) and isinstance(parsed.get("content_hash"), str):
                        return parsed["content_hash"]
        raise RuntimeError("Proposal hash is not available from the propose_schedule result")

    def _input_for(self, tool_name: str, messages: Any) -> dict[str, Any]:
        if tool_name == "intake_customer_request":
            return asdict(self.extraction)
        if tool_name in {"analyze_shop_blockers", "propose_schedule"}:
            return {"target_order_id": self.extraction.order_id}
        if tool_name in {"draft_communications", "apply_production_plan"}:
            return {"proposal_hash": self._proposal_hash_from(messages)}
        return {}

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        seen = [
            block["toolUse"]["name"]
            for message in messages
            for block in message["content"]
            if "toolUse" in block
        ]
        next_tool = next((name for name in self.SEQUENCE if name not in seen), None)
        yield {"messageStart": {"role": "assistant"}}
        if next_tool is None:
            yield {"contentBlockStart": {"start": {}}}
            yield {
                "contentBlockDelta": {
                    "delta": {"text": "Workflow complete. The reviewed decision was recorded."}
                }
            }
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        else:
            yield {
                "contentBlockStart": {
                    "start": {
                        "toolUse": {
                            "name": next_tool,
                            "toolUseId": f"workflow-{len(seen) + 1}-{next_tool}",
                        }
                    }
                }
            }
            yield {
                "contentBlockDelta": {
                    "delta": {
                        "toolUse": {"input": json.dumps(self._input_for(next_tool, messages))}
                    }
                }
            }
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        yield {
            "metadata": {
                "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                "metrics": {"latencyMs": 0},
            }
        }


def _agent_id_for(
    *,
    provider: str,
    model_id: str,
    proposal_hash: str,
    scenario: str,
    aws_profile: str | None = None,
    aws_region: str | None = None,
) -> str:
    configuration = json.dumps(
        {
            "provider": provider,
            "model_id": model_id,
            "proposal_hash": proposal_hash,
            "scenario": scenario,
            "aws_profile": aws_profile,
            "aws_region": aws_region,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(configuration.encode()).hexdigest()[:16]
    return f"{AGENT_ID_PREFIX}-{digest}"


def _configured_model(
    *,
    provider: str,
    model_id: str,
    aws_profile: str | None,
    aws_region: str | None,
    extraction: RequestExtraction | None = None,
) -> Model:
    """Build the explicitly configured workflow model for a provider.

    The deterministic model drives the judge-facing demo without credentials;
    the Bedrock model runs the judged live evidence path. The provider is
    always explicit, never inferred from what happens to be available.
    """
    if provider == WORKFLOW_PROVIDER:
        if model_id != WORKFLOW_MODEL_ID:
            raise ValueError("Deterministic workflow requires deterministic-workflow-model")
        return DeterministicWorkflowModel(
            extraction if extraction is not None else rush_order_extraction()
        )
    if provider == BEDROCK_WORKFLOW_PROVIDER:
        # Local import avoids the interpretation module's workflow constants cycle.
        from shop_voice.provider import ProviderConfig

        if not aws_region:
            raise ValueError("Bedrock requires an explicit AWS region")
        ProviderConfig(
            mode="bedrock", model_id=model_id, aws_region=aws_region, aws_profile=aws_profile
        )
        session_args = {"region_name": aws_region}
        if aws_profile is not None:
            session_args["profile_name"] = aws_profile
        session = boto3.Session(**session_args)
        return BedrockModel(
            boto_session=session,
            boto_client_config=Config(
                connect_timeout=5,
                read_timeout=30,
                retries={"mode": "standard", "total_max_attempts": 1},
            ),
            model_id=model_id,
            max_tokens=4096,
            temperature=0,
        )
    raise ValueError(f"Unsupported workflow provider: {provider}")


def _build_agent(
    runtime_dir: Path,
    service: ShopService,
    proposal_hash: str,
    *,
    provider: str,
    model_id: str,
    aws_profile: str | None,
    aws_region: str | None,
    agent_id: str,
    target_order_id: str,
    scenario: str,
) -> Agent:
    try:
        model = _configured_model(
            provider=provider,
            model_id=model_id,
            aws_profile=aws_profile,
            aws_region=aws_region,
            extraction=service.extraction,
        )
    except Exception:
        if provider != BEDROCK_WORKFLOW_PROVIDER:
            raise
        raise WorkflowProviderError("Workflow model initialization failed") from None
    if provider == BEDROCK_WORKFLOW_PROVIDER:
        model = _ProviderModel(model)
    session_manager = FileSessionManager(
        validate_session_id(service.session_id), storage_dir=str(runtime_dir)
    )
    return Agent(
        model=model,
        tools=build_strands_tools(service),
        system_prompt=(
            WORKFLOW_SYSTEM_PROMPT
            if provider in _WORKFLOW_PROVIDERS
            else "Apply only the supplied persisted production proposal."
        ),
        agent_id=agent_id,
        session_manager=session_manager,
        hooks=[
            ExecutionBudgetHook(EXECUTION_BUDGET),
            ProductionPlanApprovalHook(service, actor="shop-owner"),
        ],
        # No concurrent tool worker may outlive a budget failure response.
        tool_executor=SequentialToolExecutor(),
        # Provider retries can sleep within a model call outside hook checks.
        retry_strategy=None,
    )


def run_workflow(
    runtime_dir: Path,
    *,
    session_id: str | None = None,
    recover_checkpoint: bool = False,
    extraction: RequestExtraction | None = None,
    provider: str = WORKFLOW_PROVIDER,
    model_id: str = WORKFLOW_MODEL_ID,
    aws_profile: str | None = None,
    aws_region: str | None = None,
) -> dict[str, object]:
    """Start or recover interrupted publication without repeating intake."""
    requested_session = session_id
    session_id = validate_session_id(uuid.uuid4().hex if session_id is None else session_id)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with runtime_lock(runtime_dir):
        if (runtime_dir / "shop.db").is_file():
            store = ShopStore(runtime_dir / "shop.db")
            candidates = [
                cp
                for cp in store.session_bindings()
                if (requested_session is None or cp["session_id"] == requested_session)
                and cp.get("preparation_id") is None
                and (extraction is None or cp.get("extraction") == asdict(extraction))
            ]
            for cp in candidates:
                path = runtime_dir / "checkpoints" / f"{cp['session_id']}.json"
                if (
                    not path.exists()
                    or not store.checkpoint_published(cp["session_id"])
                    or recover_checkpoint
                ):
                    config = {
                        "provider": provider,
                        "model_id": model_id,
                        "aws_profile": aws_profile,
                        "aws_region": aws_region,
                    }
                    if path.exists():
                        try:
                            saved = json.loads(path.read_text())
                        except ValueError:
                            if not recover_checkpoint or store.checkpoint_published(
                                cp["session_id"]
                            ):
                                raise ValueError(
                                    "Malformed checkpoint; refusing automatic repair"
                                ) from None
                        else:
                            if saved != cp:
                                raise ValueError("Checkpoint binding tamper; refusing repair")
                    _restore_pending(runtime_dir, store, cp, cp["proposal_hash"], config)
                    _publish_checkpoint(runtime_dir, store, cp)
                    return cp
        return _run_workflow(
            runtime_dir,
            session_id=session_id,
            provider=provider,
            model_id=model_id,
            aws_profile=aws_profile,
            aws_region=aws_region,
            extraction=extraction,
        )


def _pending_digest(pending: dict) -> str:
    return hashlib.sha256(json.dumps(pending, sort_keys=True).encode()).hexdigest()


def _run_workflow(
    runtime_dir: Path,
    *,
    session_id: str,
    provider: str,
    model_id: str,
    aws_profile: str | None,
    aws_region: str | None,
    extraction: RequestExtraction | None = None,
    preparation_id: str | None = None,
    source: dict | None = None,
) -> dict[str, object]:
    runtime_dir.mkdir(parents=True, exist_ok=True)
    db_path = runtime_dir / "shop.db"
    fresh = not db_path.exists()
    store = ShopStore(db_path)
    if fresh:
        store.initialize(initial_state())
    fixture = extraction is None
    extraction = extraction if extraction is not None else rush_order_extraction()
    service = ShopService(
        store, session_id=session_id, extraction=extraction, reserved=preparation_id is not None
    )
    if preparation_id is None and extraction.order_id in store.load_state().orders:
        raise ValueError("Duplicate fixed-fixture request: order already exists; use a fresh shop")
    if (runtime_dir / f"session_{session_id}").exists():
        raise ValueError("Session already exists")
    agent_id = _agent_id_for(
        provider=provider,
        model_id=model_id,
        proposal_hash="pending",
        scenario="rush-order",
        aws_profile=aws_profile,
        aws_region=aws_region,
    )
    agent = _build_agent(
        runtime_dir,
        service,
        "pending",
        provider=provider,
        model_id=model_id,
        aws_profile=aws_profile,
        aws_region=aws_region,
        agent_id=agent_id,
        target_order_id=extraction.order_id,
        scenario="rush-order",
    )
    prompt = (
        "A customer called in a rush order: 90 embroidered caps by Friday,"
        " rush priority."
        f" Assign it order id {extraction.order_id}."
        " Available catalog product codes: CAP-EMB, POLO-EMB."
        " The shop calendar uses weekday names only: Monday, Tuesday,"
        " Wednesday, Thursday, Friday."
        " Extract the product code, quantity, requested completion day as a"
        " weekday name (here: Friday), and a 1-100 rush priority from the"
        " message, then call intake_customer_request with exactly those"
        " fields. Then execute the complete workflow for the new order"
        " through the remaining tools, ending with apply_production_plan."
    )
    if not fixture:
        prompt = (
            "Offline deterministic interpretation. Confirmed request fields: "
            + json.dumps(asdict(extraction), sort_keys=True)
            + ". Use these exact trusted fields; do not reinterpret or change them. "
            "Run the eight-tool workflow and stop at human review. Intake is a draft, not an accepted job."
        )
    result = invoke_bounded(agent, prompt)
    if service.preparation_error:
        raise ValueError(service.preparation_error)
    interrupts = list(result.interrupts or [])
    if result.stop_reason != "interrupt" or len(interrupts) != 1:
        raise RuntimeError("Expected exactly one real Strands interrupt")
    interrupt = interrupts[0]
    reason = interrupt.reason
    if not isinstance(reason, dict) or not isinstance(reason.get("proposal_hash"), str):
        raise TypeError("Interrupt did not bind a persisted proposal hash")
    proposal_hash = reason["proposal_hash"]
    if store.load_proposal(proposal_hash) is None:
        raise RuntimeError("Interrupted proposal is not persisted")
    digest_at_interrupt = store.domain_digest()
    checkpoint: dict[str, object] = {
        "agent_id": agent_id,
        "first_stop_reason": result.stop_reason,
        "interrupt_id": interrupt.id,
        "interrupt_name": interrupt.name,
        "proposal_hash": proposal_hash,
        "scenario": "rush-order",
        "target_order_id": extraction.order_id,
        "session_id": session_id,
        "shop_id": store.shop_id,
        "pending_state_hash": _pending_digest(agent._interrupt_state.to_dict()),
        "start_process_id": os.getpid(),
        "digest_at_interrupt": digest_at_interrupt,
        "provider": provider,
        "model_id": model_id,
        "aws_profile": aws_profile,
        "aws_region": aws_region,
    }
    if not fixture:
        checkpoint["extraction"] = asdict(extraction)
    if preparation_id is not None:
        checkpoint["preparation_id"] = preparation_id
        checkpoint["source"] = source
    store.bind_session(checkpoint)
    # Conversational sessions remain disarmed until live association. The caller
    # publishes only after association and can recover this registration window.
    if preparation_id is None:
        _publish_checkpoint(runtime_dir, store, checkpoint)
    return checkpoint


def _publish_checkpoint(runtime_dir, store, checkpoint):
    path = runtime_dir / "checkpoints" / f"{checkpoint['session_id']}.json"
    temporary = None
    try:
        path.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(checkpoint, indent=2, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        store.mark_checkpoint_published(checkpoint["session_id"])
    except OSError as error:
        raise OSError(
            f"Checkpoint publication interrupted: session {checkpoint['session_id']} "
            f"hash {checkpoint['proposal_hash']}; retry start to recover: {error}"
        ) from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def workflow_result(runtime_dir, *, session_id, proposal_hash):
    """Read-only durable domain receipt, independent of SDK and shop freshness."""
    validate_session_id(session_id)
    validate_review_hash(proposal_hash)
    if not (runtime_dir / "shop.db").is_file():
        raise ValueError("Unknown shop/session result")
    return ShopStore(runtime_dir / "shop.db").session_result(session_id, proposal_hash)


def _restore_pending(runtime_dir, store, checkpoint, proposal_hash, config):
    store.validate_session(checkpoint, proposal_hash, config)
    service = ShopService(
        store,
        session_id=checkpoint["session_id"],
        resuming=True,
        extraction=RequestExtraction(**checkpoint["extraction"])
        if "extraction" in checkpoint
        else None,
    )
    agent = _build_agent(
        runtime_dir,
        service,
        proposal_hash,
        **config,
        agent_id=checkpoint["agent_id"],
        target_order_id=checkpoint["target_order_id"],
        scenario=checkpoint["scenario"],
    )
    pending = agent._interrupt_state.to_dict()
    if not pending["activated"] or _pending_digest(pending) != checkpoint["pending_state_hash"]:
        raise ValueError("Restored pending interrupt differs from registered review")
    interrupts = pending["interrupts"]
    if len(interrupts) != 1 or checkpoint["interrupt_id"] not in interrupts:
        raise ValueError("Restored pending interrupt identity mismatch")
    reason = interrupts[checkpoint["interrupt_id"]]["reason"]
    if reason != service.proposal_summary(proposal_hash):
        raise ValueError("Pending interrupt differs from canonical proposal")
    return service, agent


def resume_workflow(
    runtime_dir: Path,
    decision: str,
    *,
    session_id: str | None = None,
    proposal_hash: str | None = None,
    provider: str = WORKFLOW_PROVIDER,
    model_id: str = WORKFLOW_MODEL_ID,
    aws_profile: str | None = None,
    aws_region: str | None = None,
) -> dict[str, object]:
    """Restore the exact review; PID differences are evidence, not authorization."""
    session_id = validate_session_id(session_id)
    proposal_hash = validate_review_hash(proposal_hash)
    if decision not in {"approve", "reject"}:
        raise ValueError("decision must be approve or reject")
    if not (runtime_dir / "shop.db").is_file():
        raise ValueError("Unknown shop/session")
    config = {
        "provider": provider,
        "model_id": model_id,
        "aws_profile": aws_profile,
        "aws_region": aws_region,
    }
    # Cooperative SDK file safety. SQLite independently serializes domain writes.
    with runtime_lock(runtime_dir):
        store = ShopStore(runtime_dir / "shop.db")
        try:
            receipt = store.session_result(session_id, proposal_hash)
        except ValueError:
            receipt = None
        if receipt is not None:
            raise ValueError(
                f"Session already decided: terminal {receipt['status']}; "
                "read result with session_id and proposal_hash"
            )
        path = runtime_dir / "checkpoints" / f"{session_id}.json"
        if not path.is_file():
            raise ValueError("Missing session checkpoint; retry start for publication recovery")
        checkpoint = json.loads(path.read_text())
        if not isinstance(checkpoint, dict) or checkpoint.get("session_id") != session_id:
            raise ValueError("Checkpoint session binding mismatch")
        service, agent = _restore_pending(runtime_dir, store, checkpoint, proposal_hash, config)
        # Acceptance and domain mutation are one transaction, before resuming
        # SDK narration. The tool only returns the resulting immutable receipt.
        service.accepted_result = store.decide_session(
            checkpoint=checkpoint,
            reviewed_hash=proposal_hash,
            decision=decision,
            config=config,
            actor="shop-owner",
        )
        warning = None
        stop_reason = "narration_failed"
        try:
            result = invoke_bounded(
                agent,
                [
                    {
                        "interruptResponse": {
                            "interruptId": checkpoint["interrupt_id"],
                            "response": "y" if decision == "approve" else "n",
                        }
                    }
                ],
            )
            stop_reason = result.stop_reason
        except ExecutionBudgetExceeded:
            warning = "Decision committed; SDK narration budget/deadline exhausted"
        except Exception:  # noqa: BLE001 — domain outcome already committed
            warning = "Decision committed; SDK narration failed"

        state = store.load_state()
        applied = [event for event in store.audit_events() if event.event_type == "plan_applied"]
        return {
            **service.accepted_result,
            "stop_reason": stop_reason,
            "narration_warning": warning,
            "session_id": session_id,
            "proposal_hash": proposal_hash,
            "status": service.accepted_result["status"],
            "final_state_revision": state.revision,
            "plan_applied_count": len(applied),
            "decision": decision,
            "resume_process_id": os.getpid(),
        }

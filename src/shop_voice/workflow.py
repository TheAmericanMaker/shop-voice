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
from dataclasses import asdict
from pathlib import Path
from typing import Any

import boto3
from strands import Agent, tool
from strands.hooks import BeforeToolCallEvent, HookProvider, HookRegistry
from strands.models import BedrockModel, Model
from strands.session import FileSessionManager

from shop_voice.domain import (
    CATALOG,
    RequestExtraction,
    initial_state,
    rush_order_extraction,
)
from shop_voice.planning import (
    analyze_blockers,
    calculate_production_plan_hash,
    create_production_plan,
    validate_extraction,
)
from shop_voice.store import ShopStore, StaleStateError

SESSION_ID = "shop-voice-session"
AGENT_ID_PREFIX = "shop-voice"
WORKFLOW_PROVIDER = "deterministic-workflow"
WORKFLOW_MODEL_ID = "deterministic-workflow-model"
BEDROCK_WORKFLOW_PROVIDER = "bedrock-workflow"
BEDROCK_MODEL_ID = "amazon.nova-lite-v1:0"
DEFAULT_AWS_REGION = "us-east-1"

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


class ApprovalRequired(RuntimeError):
    """Raised when no human decision exists for the exact proposal."""


class ApprovalRejected(RuntimeError):
    """Raised when the human rejected the exact proposal."""


class ProposalIntegrityError(RuntimeError):
    """Raised when proposal content differs from its claimed or reviewed hash."""


class StaleProposal(RuntimeError):
    """Raised when shop state changed after proposal generation."""


class ShopService:
    """Narrow deterministic boundary exposed to the Strands agent."""

    def __init__(self, store: ShopStore) -> None:
        self.store = store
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
            valid_days=set(valid_days),
        )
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
        proposal = self.get_proposal(proposal_hash)
        result = apply_production_plan(self.store, proposal)
        return {
            "status": "applied",
            "proposal_hash": result["proposal_hash"],
            "applied_revision": result["applied_revision"],
        }


def apply_production_plan(store: ShopStore, proposal) -> dict[str, object]:
    """Apply the approved plan exactly once, or refuse."""
    calculated_hash = calculate_production_plan_hash(proposal)
    expected_id = f"plan-{calculated_hash[:12]}"
    if calculated_hash != proposal.content_hash or proposal.proposal_id != expected_id:
        raise ProposalIntegrityError("Proposal content does not match its immutable identity")
    decision = store.latest_decision(proposal.content_hash)
    if decision is None:
        raise ApprovalRequired(f"No decision for {proposal.content_hash}")
    if decision.reviewed_hash != proposal.content_hash:
        raise ProposalIntegrityError("Approval does not bind to the exact proposal hash")
    if not decision.approved:
        raise ApprovalRejected(f"Proposal {proposal.content_hash} was rejected")
    try:
        applied_revision = store.apply_approved_plan(proposal)
    except StaleStateError as error:
        raise StaleProposal(str(error)) from error
    return {
        "proposal_hash": proposal.content_hash,
        "applied_revision": applied_revision,
    }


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
        self.service.store.record_decision(
            proposal_hash=proposal_hash,
            reviewed_hash=proposal_hash,
            approved=approved,
            actor=self.actor,
            reason=(
                "Approved through Strands interrupt"
                if approved
                else "Rejected through Strands interrupt"
            ),
        )
        if not approved:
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
) -> Model:
    """Build the explicitly configured workflow model for a provider.

    The deterministic model drives the judge-facing demo without credentials;
    the Bedrock model runs the judged live evidence path. The provider is
    always explicit, never inferred from what happens to be available.
    """
    if provider == WORKFLOW_PROVIDER:
        if model_id != WORKFLOW_MODEL_ID:
            raise ValueError("Deterministic workflow requires deterministic-workflow-model")
        return DeterministicWorkflowModel(rush_order_extraction())
    if provider == BEDROCK_WORKFLOW_PROVIDER:
        if not aws_profile:
            raise ValueError("Bedrock requires an explicit AWS profile")
        if not aws_region:
            raise ValueError("Bedrock requires an explicit AWS region")
        session = boto3.Session(profile_name=aws_profile, region_name=aws_region)
        return BedrockModel(
            boto_session=session,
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
    model = _configured_model(
        provider=provider,
        model_id=model_id,
        aws_profile=aws_profile,
        aws_region=aws_region,
    )
    session_manager = FileSessionManager(SESSION_ID, storage_dir=str(runtime_dir))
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
        hooks=[ProductionPlanApprovalHook(service, actor="shop-owner")],
    )


def run_workflow(
    runtime_dir: Path,
    *,
    provider: str = WORKFLOW_PROVIDER,
    model_id: str = WORKFLOW_MODEL_ID,
    aws_profile: str | None = None,
    aws_region: str | None = None,
) -> dict[str, object]:
    """Start: run the eight-tool loop to the interrupt, persist the checkpoint."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    db_path = runtime_dir / "shop.db"
    fresh = not db_path.exists()
    store = ShopStore(db_path)
    if fresh:
        store.initialize(initial_state())
    service = ShopService(store)
    extraction = rush_order_extraction()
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
    result = agent(prompt)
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
        "session_id": SESSION_ID,
        "start_process_id": os.getpid(),
        "digest_at_interrupt": digest_at_interrupt,
        "provider": provider,
        "model_id": model_id,
        "aws_profile": aws_profile,
        "aws_region": aws_region,
    }
    checkpoint_path = runtime_dir / "checkpoint.json"
    checkpoint_path.write_text(json.dumps(checkpoint, indent=2, sort_keys=True) + "\n")
    return checkpoint


def resume_workflow(runtime_dir: Path, decision: str) -> dict[str, object]:
    """Resume: restore the session in a fresh process, verify, and decide."""
    checkpoint_path = runtime_dir / "checkpoint.json"
    checkpoint = json.loads(checkpoint_path.read_text())
    store = ShopStore(runtime_dir / "shop.db")
    service = ShopService(store)
    proposal_hash = str(checkpoint["proposal_hash"])
    proposal = store.load_proposal(proposal_hash)
    if proposal is None:
        raise ValueError("Checkpoint proposal does not match canonical persisted evidence")
    if store.domain_digest() != checkpoint["digest_at_interrupt"]:
        raise ValueError("Domain state changed after the interrupt checkpoint")
    if os.getpid() == checkpoint["start_process_id"]:
        raise RuntimeError("Resume did not cross a process boundary")
    provider = str(checkpoint["provider"])
    model_id = str(checkpoint["model_id"])
    aws_profile = checkpoint.get("aws_profile")
    aws_region = checkpoint.get("aws_region")
    agent = _build_agent(
        runtime_dir,
        service,
        proposal_hash,
        provider=provider,
        model_id=model_id,
        aws_profile=aws_profile if isinstance(aws_profile, str) else None,
        aws_region=aws_region if isinstance(aws_region, str) else None,
        agent_id=str(checkpoint["agent_id"]),
        target_order_id=str(checkpoint["target_order_id"]),
        scenario=str(checkpoint["scenario"]),
    )
    response = "y" if decision == "approve" else "n"
    result = agent(
        [
            {
                "interruptResponse": {
                    "interruptId": checkpoint["interrupt_id"],
                    "response": response,
                }
            }
        ]
    )
    state = store.load_state()
    applied = [event for event in store.audit_events() if event.event_type == "plan_applied"]
    return {
        "stop_reason": result.stop_reason,
        "final_state_revision": state.revision,
        "plan_applied_count": len(applied),
        "decision": decision,
        "resume_process_id": os.getpid(),
    }

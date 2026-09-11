"""Pure, explicitly OFFLINE synthetic conversation core; not an LLM.

Grammar (case-insensitive, optional terminal punctuation):
  Can we do <quantity> <caps|polos> by <weekday|YYYY-MM-DD>?
  Create an order for <quantity> <caps|polos> by <weekday|YYYY-MM-DD>
Fields may be omitted for clarification. Bare fields are partial answers, NOT
implicit create intent. Corrections: '[Actually] make that <fields>' or
'<weekday|YYYY-MM-DD> instead'. Spaces around numbers, 'for', 'do', and 'by'
are optional. Only cap/caps/polo/polos aliases are supported. Whole utterances
must match: no substring extraction, relative dates, multiple products,
multiple quantities, arbitrary instructions, or text-based approval.

Integration contract:
* The trusted caller generates a unique request_id once (e.g. uuid4().hex),
  persists it and this immutable state per conversation, and reuses the ID on
  retries. This module has no randomness, store, network, model or side effects.
* interpret_offline -> DraftUpdate -> merge_update separates the synthetic
  parser from shared field validation. A future live adapter must schema-check
  its structured output and use merge_update, never claim this parser is live.
* Revision counts actual draft changes, NOT messages or shop-store revisions.
  Same-field retries are no-ops. Caller must serialize turns / compare-and-swap
  the full state and persist event IDs/results for durable retry deduplication;
  revision alone cannot detect cancellation or clarification races. Budgeting
  model iterations/time belongs at that future workflow boundary.
* validated_extraction is READ-ONLY planning input. For canonical intake the
  caller must request require_create=True AND enforce workflow idempotency.
  This module never creates orders or executable proposals.
* record_* accepts trusted workflow feedback, not user/model intent. Proposal
  references bind to draft revisions, not upstream shop revisions. 'approved'
  records a decision, NOT successful application; upstream interrupted/applied/
  failed/recovery statuses must be kept separately by the integrating caller.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import Enum
from typing import Literal

from shop_voice.domain import (
    CATALOG,
    DEFAULT_CALENDAR,
    CalendarDay,
    CatalogItem,
    RequestExtraction,
    ShopState,
)
from shop_voice.planning import (
    _calendar_aliases,
    _day_index,
    _positive_integer,
    _positive_number,
    validate_extraction,
)

# Reuse existing planning validators (including internal calendar helpers)
# rather than duplicating shop policy in this bounded two-file implementation.


class Intent(str, Enum):
    INQUIRY = "inquiry"
    CREATE = "create"


class ConversationStatus(str, Enum):
    DRAFT = "draft"
    NEEDS_CLARIFICATION = "needs_clarification"
    READY_TO_PLAN = "ready_to_plan"
    INFEASIBLE = "infeasible"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class RequestDraft:
    intent: Intent | None = None
    product_code: str | None = None
    quantity: int | None = None
    requested_day: str | None = None  # canonical ISO date, never inferred from today


@dataclass(frozen=True)
class DraftUpdate:
    """Structured patch: None means omitted/preserve, not clear or invent.

    Runtime validation rejects incorrect field types, including float/bool
    quantities. Intent must be an Intent enum; adapters decode explicitly.
    """

    intent: Intent | None = None
    product_code: str | None = None
    quantity: int | None = None
    requested_day: str | None = None


@dataclass(frozen=True)
class Interpretation:
    action: Literal["update", "cancel", "unsupported"]
    update: DraftUpdate = DraftUpdate()
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProposalReference:
    proposal_hash: str
    draft_revision: int


@dataclass(frozen=True)
class Conversation:
    request_id: str
    priority: int = 1  # trusted caller policy, not interpreted from speech
    draft: RequestDraft = RequestDraft()
    revision: int = 0
    status: ConversationStatus = ConversationStatus.DRAFT
    issues: tuple[str, ...] = ()
    proposal: ProposalReference | None = None
    mode: Literal["offline"] = "offline"


_TERMINAL = frozenset(
    {
        ConversationStatus.APPROVED,
        ConversationStatus.REJECTED,
        ConversationStatus.CANCELLED,
    }
)
_WEEKDAY = r"monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_DAY = rf"(?:{_WEEKDAY}|[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})"
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?(?:e[+-]?[0-9]+)?|nan|inf(?:inity)?)"
_FIELDS = re.compile(
    rf"(?:(?P<quantity>{_NUMBER})\s*)?"
    rf"(?P<product>caps?|polos?)?\s*(?:by\s*(?P<deadline>{_DAY}))?"
)
_PRODUCTS = {"cap": "CAP-EMB", "caps": "CAP-EMB", "polo": "POLO-EMB", "polos": "POLO-EMB"}
_GRAMMAR_HELP = (
    "Unsupported or ambiguous offline request. Use one integer quantity, one product "
    "(caps or polos), and one weekday or ISO deadline; specify 'Can we do' for inquiry "
    "or 'Create an order for' to create."
)


def new_conversation(*, request_id: str, priority: int = 1) -> Conversation:
    """Accept a caller-generated identity; never reuse a fixed scenario order ID."""
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("Request id is required")
    _positive_integer(priority, "Priority")
    return Conversation(request_id=request_id, priority=priority)


def interpret_offline(text: str) -> Interpretation:
    """Full-match synthetic grammar only. No domain/store lookups or model call."""
    if not isinstance(text, str) or not text.strip():
        return Interpretation("unsupported", issues=("Enter a nonempty offline request.",))
    body = " ".join(text.lower().split())
    # A period immediately after a quantity may be decimal syntax, not prose.
    # Keep it (fail closed), except after an unambiguous complete ISO date.
    numeric_period = re.search(r"[0-9]\.$", body) and not re.search(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.$", body
    )
    if not numeric_period:
        body = re.sub(r"[.!?]$", "", body).strip()
    if body in {"cancel", "cancel that request", "cancel that request. do not create an order"}:
        return Interpretation("cancel")
    intent = None
    if match := re.match(r"can we (?:do|fit)\s*", body):
        intent, body = Intent.INQUIRY, body[match.end() :]
    elif match := re.match(r"create an order(?: for\s*|$)", body):
        intent, body = Intent.CREATE, body[match.end() :]
    elif match := re.match(r"(?:actually )?make that\s*", body):
        body = body[match.end() :]
    else:
        body = re.sub(r" instead$", "", body)
    if re.fullmatch(_DAY, body):
        return Interpretation("update", DraftUpdate(intent=intent, requested_day=body))
    match = _FIELDS.fullmatch(body)
    if match is None or (not body and intent is None):
        return Interpretation("unsupported", issues=(_GRAMMAR_HELP,))
    number = match["quantity"]
    try:
        # int(string) rejects decimal/exponent syntax; never use int(float(...)),
        # strip signs, or split on date digits. Positivity stays in the domain.
        quantity = None if number is None else int(number)
        if quantity is not None:
            _positive_integer(quantity, "Quantity")
    except ValueError as error:
        return Interpretation("unsupported", issues=(str(error),))
    return Interpretation(
        "update",
        DraftUpdate(
            intent,
            _PRODUCTS.get(match["product"]),
            quantity,
            match["deadline"],
        ),
    )


def _active(state: Conversation) -> None:
    if state.status in _TERMINAL:
        raise ValueError("Conversation is terminal; start a new conversation with a new request id")


def _clarify(state: Conversation, issues: tuple[str, ...]) -> Conversation:
    return replace(
        state, status=ConversationStatus.NEEDS_CLARIFICATION, issues=issues, proposal=None
    )


def _validate_draft(
    state: Conversation,
    draft: RequestDraft,
    *,
    catalog: dict[str, CatalogItem],
    calendar: tuple[CalendarDay, ...],
) -> tuple[RequestDraft, tuple[str, ...]]:
    """Validate explicit fields even when incomplete; normalize only valid dates."""
    if draft.intent is not None and not isinstance(draft.intent, Intent):
        raise ValueError("Intent must be inquiry or create")
    if draft.product_code is not None and (
        not isinstance(draft.product_code, str) or draft.product_code not in catalog
    ):
        raise ValueError("Unknown product code")
    if draft.quantity is not None:
        _positive_integer(draft.quantity, "Quantity")
        _positive_number(draft.quantity, "Quantity")
    aliases = _calendar_aliases(ShopState(0, {}, {}, {}, [], calendar))
    if draft.requested_day is not None:
        if not isinstance(draft.requested_day, str):
            raise ValueError("Deadline must be a weekday or ISO date")
        token = draft.requested_day
        if re.fullmatch(_WEEKDAY, token, re.IGNORECASE):
            token = token.title()
        elif not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", token):
            raise ValueError("Deadline must be a weekday or ISO date")
        day = calendar[_day_index(aliases, token)].date
        draft = replace(draft, requested_day=day)
    missing = tuple(
        f"Missing {label}."
        for label, value in (
            ("intent (inquiry or create)", draft.intent),
            ("product", draft.product_code),
            ("quantity", draft.quantity),
            ("deadline", draft.requested_day),
        )
        if value is None
    )
    # Intent is separate from domain validity; validate complete fields even if
    # intent is still missing. Derived duration/material bounds stay in planning.
    if (
        draft.product_code is not None
        and draft.quantity is not None
        and draft.requested_day is not None
    ):
        validate_extraction(
            RequestExtraction(
                state.request_id,
                draft.product_code,
                draft.quantity,
                draft.requested_day,
                state.priority,
            ),
            catalog=catalog,
            valid_days={d.date for d in calendar},
        )
    return draft, missing


def merge_update(
    state: Conversation,
    update: DraftUpdate,
    *,
    catalog: dict[str, CatalogItem] = CATALOG,
    calendar: tuple[CalendarDay, ...] = DEFAULT_CALENDAR,
) -> Conversation:
    """Atomically merge validated explicit fields; never mutate canonical state.

    Invalid updates preserve the entire previous draft but disarm any proposal.
    Valid changes increment revision once and invalidate the reviewed identity.
    """
    _active(state)
    if update == DraftUpdate():
        return state
    draft = RequestDraft(
        **{
            field: getattr(update, field)
            if getattr(update, field) is not None
            else getattr(state.draft, field)
            for field in ("intent", "product_code", "quantity", "requested_day")
        }
    )
    try:
        draft, missing = _validate_draft(state, draft, catalog=catalog, calendar=calendar)
    except (ValueError, OverflowError) as error:
        return _clarify(state, (str(error),))
    changed = draft != state.draft
    if not changed and state.status != ConversationStatus.NEEDS_CLARIFICATION:
        return state
    return replace(
        state,
        draft=draft,
        revision=state.revision + int(changed),
        status=ConversationStatus.NEEDS_CLARIFICATION
        if missing
        else ConversationStatus.READY_TO_PLAN,
        issues=missing,
        proposal=None,
    )


def reduce_offline(
    state: Conversation,
    text: str,
    *,
    catalog: dict[str, CatalogItem] = CATALOG,
    calendar: tuple[CalendarDay, ...] = DEFAULT_CALENDAR,
) -> Conversation:
    """Interpret an offline turn and return a new immutable conversation."""
    return reduce_interpretation(state, interpret_offline(text), catalog=catalog, calendar=calendar)


def reduce_interpretation(
    state: Conversation,
    interpretation: Interpretation,
    *,
    catalog: dict[str, CatalogItem] = CATALOG,
    calendar: tuple[CalendarDay, ...] = DEFAULT_CALENDAR,
) -> Conversation:
    """Apply only a validated draft patch, never model-provided execution data."""
    if (
        type(interpretation) is not Interpretation
        or interpretation.action not in ("update", "cancel", "unsupported")
        or type(interpretation.update) is not DraftUpdate
        or type(interpretation.issues) is not tuple
        or any(type(issue) is not str or not issue.strip() for issue in interpretation.issues)
        or (interpretation.action != "update" and interpretation.update != DraftUpdate())
        or (interpretation.action != "unsupported" and interpretation.issues)
        or (interpretation.action == "unsupported" and not interpretation.issues)
    ):
        raise ValueError("Invalid interpretation")
    if interpretation.action == "cancel" and state.status == ConversationStatus.CANCELLED:
        return state
    _active(state)
    if interpretation.action == "cancel":
        return replace(state, status=ConversationStatus.CANCELLED, issues=(), proposal=None)
    if interpretation.action == "unsupported":
        return _clarify(state, interpretation.issues)
    return merge_update(state, interpretation.update, catalog=catalog, calendar=calendar)


def validated_extraction(
    state: Conversation,
    *,
    require_create: bool = False,
    catalog: dict[str, CatalogItem] = CATALOG,
    calendar: tuple[CalendarDay, ...] = DEFAULT_CALENDAR,
) -> RequestExtraction:
    """Return validated read-only planning input, never authorization to apply.

    Only READY_TO_PLAN is eligible: awaiting/terminal/infeasible/clarification
    states cannot accidentally re-enter intake through this API.
    """
    _active(state)
    if state.status != ConversationStatus.READY_TO_PLAN:
        raise ValueError("Conversation is not ready to plan")
    if require_create and state.draft.intent != Intent.CREATE:
        raise ValueError("Explicit create intent is required")
    try:
        draft, missing = _validate_draft(state, state.draft, catalog=catalog, calendar=calendar)
    except OverflowError as error:
        raise ValueError("Quantity exceeds domain numeric bounds") from error
    if missing:
        raise ValueError(" ".join(missing))
    assert draft.product_code is not None
    assert draft.quantity is not None
    assert draft.requested_day is not None
    return RequestExtraction(
        state.request_id, draft.product_code, draft.quantity, draft.requested_day, state.priority
    )


def _check_revision(state: Conversation, draft_revision: int) -> None:
    _active(state)
    if type(draft_revision) is not int or draft_revision != state.revision:
        raise ValueError("Stale draft revision")


def record_proposal(
    state: Conversation,
    *,
    proposal_hash: str,
    draft_revision: int,
) -> Conversation:
    """Bind a trusted reviewed proposal identity; no plan payload is retained.

    Caller must validate the actual plan/target/hash/store revision upstream.
    This notification does not perform planning or authorize applying the plan.
    """
    _check_revision(state, draft_revision)
    if state.draft.intent != Intent.CREATE:
        raise ValueError("Explicit create intent is required")
    if state.status != ConversationStatus.READY_TO_PLAN:
        raise ValueError("Conversation is not ready to plan")
    if not isinstance(proposal_hash, str) or not proposal_hash.strip():
        raise ValueError("Proposal hash is required")
    return replace(
        state,
        status=ConversationStatus.AWAITING_APPROVAL,
        issues=(),
        proposal=ProposalReference(proposal_hash, draft_revision),
    )


def record_infeasible(
    state: Conversation,
    *,
    draft_revision: int,
    reason: str,
) -> Conversation:
    """Record trusted planner infeasibility; do not invent capacity constraints."""
    _check_revision(state, draft_revision)
    if state.status != ConversationStatus.READY_TO_PLAN:
        raise ValueError("Conversation is not ready to plan")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Infeasibility reason is required")
    return replace(state, status=ConversationStatus.INFEASIBLE, issues=(reason,), proposal=None)


def record_decision(
    state: Conversation,
    *,
    proposal_hash: str,
    draft_revision: int,
    approved: bool,
) -> Conversation:
    """Mirror a trusted upstream approval decision, NOT apply or execution success.

    Terminal decision retries must be served from the caller's durable event
    receipt. A second decision or later draft edit is refused, never reexecuted.
    """
    _check_revision(state, draft_revision)
    if type(approved) is not bool:
        raise ValueError("Approval decision must be boolean")
    if state.status != ConversationStatus.AWAITING_APPROVAL or state.proposal != ProposalReference(
        proposal_hash, draft_revision
    ):
        raise ValueError("No matching reviewed proposal")
    return replace(
        state,
        status=ConversationStatus.APPROVED if approved else ConversationStatus.REJECTED,
        issues=(),
        proposal=None,
    )

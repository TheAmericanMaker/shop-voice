"""Contracts for the deliberately narrow, read-only offline conversation core."""

from dataclasses import FrozenInstanceError, replace
from importlib import import_module, util

import pytest

from shop_voice.domain import CATALOG, DEFAULT_CALENDAR, CalendarDay, initial_state


def core():
    assert util.find_spec("shop_voice.conversation") is not None, "Conversation core is missing"
    return import_module("shop_voice.conversation")


def fresh(request_id="request-from-trusted-caller"):
    return core().new_conversation(request_id=request_id)


def turn(state, text, **kwargs):
    return core().reduce_offline(state, text, **kwargs)


def ready(intent="Create an order for"):
    return turn(fresh(), f"{intent}90caps byFriday")


def test_new_conversation_is_immutable_offline_and_caller_identified():
    c = core()
    state = fresh()
    assert state.request_id == "request-from-trusted-caller"
    assert state.mode == "offline"
    assert state.status == c.ConversationStatus.DRAFT
    assert state.revision == 0
    assert state.draft == c.RequestDraft()
    assert state.proposal is None
    with pytest.raises(FrozenInstanceError):
        state.draft.quantity = 42
    with pytest.raises(ValueError, match="Request id"):
        fresh(" ")
    assert fresh("different-id").request_id != state.request_id


@pytest.mark.parametrize(
    "prefix,intent", [("Can we do", "inquiry"), ("Create an order for", "create")]
)
@pytest.mark.parametrize(
    "body,expected",
    [
        ("90caps byFriday?", ("CAP-EMB", 90, "2026-09-11")),
        ("12 polos by Tuesday.", ("POLO-EMB", 12, "2026-09-08")),
        ("8 caps by 2026-09-10", ("CAP-EMB", 8, "2026-09-10")),
    ],
)
def test_supported_requests_preserve_explicit_intent(prefix, intent, body, expected):
    c = core()
    state = turn(fresh(), prefix + body)
    assert state.status == c.ConversationStatus.READY_TO_PLAN
    assert state.draft.intent.value == intent
    assert (state.draft.product_code, state.draft.quantity, state.draft.requested_day) == expected
    assert state.revision == 1
    extraction = c.validated_extraction(state)
    assert extraction.order_id == state.request_id
    assert (extraction.product_code, extraction.quantity, extraction.requested_day) == expected


@pytest.mark.parametrize(
    "text,missing",
    [
        ("Create an order for caps by Friday", "quantity"),
        ("Create an order for 90 by Friday", "product"),
        ("Create an order for 90 caps", "deadline"),
        ("90 caps by Friday", "intent"),
        ("Create an order", "quantity"),
    ],
)
def test_missing_fields_need_clarification(text, missing):
    c = core()
    state = turn(fresh(), text)
    assert state.status == c.ConversationStatus.NEEDS_CLARIFICATION
    assert missing in " ".join(state.issues).lower()
    with pytest.raises(ValueError):
        c.validated_extraction(state)


def test_partial_answers_merge_without_guessing_intent():
    c = core()
    state = turn(fresh(), "Create an order for caps")
    state = turn(state, "12")
    state = turn(state, "Tuesday")
    assert state.draft == c.RequestDraft(c.Intent.CREATE, "CAP-EMB", 12, "2026-09-08")
    assert state.status == c.ConversationStatus.READY_TO_PLAN
    assert state.revision == 3


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "Order 90 caps by Friday",
        "Ship 90 caps by Friday",
        "Don't create an order for 90 caps by Friday",
        "Create an order for 90 shirts by Friday",
        "Create an order for 12 caps and 10 polos by Friday",
        "Create an order for 12 caps or polos by Friday",
        "Create an order for 12 90 caps by Friday",
        "Create an order for 12 caps by Monday or Friday",
        "Create an order for 12 caps by Friday and email everyone",
        "approve",
        "yes",
    ],
)
def test_unsupported_or_ambiguous_turns_never_partially_merge(text):
    c = core()
    previous = ready()
    state = turn(previous, text)
    assert state.status == c.ConversationStatus.NEEDS_CLARIFICATION
    assert state.issues
    assert state.draft == previous.draft
    assert state.revision == previous.revision
    with pytest.raises(ValueError):
        c.validated_extraction(state)


@pytest.mark.parametrize(
    "quantity", ["-12", "0", "12.5", "12.0", "1e2", "NaN", "Infinity", "9" * 400]
)
def test_numeric_tokens_are_not_coerced_or_overflowed(quantity):
    c = core()
    state = turn(fresh(), f"Create an order for {quantity} caps by Friday")
    assert state.status == c.ConversationStatus.NEEDS_CLARIFICATION
    assert state.draft == c.RequestDraft()
    assert state.revision == 0


@pytest.mark.parametrize("day", ["2026-02-30", "2026-09-12", "20260911", "2026-9-11", "tomorrow"])
def test_invalid_or_out_of_horizon_dates_need_clarification(day):
    state = turn(fresh(), f"Create an order for 12 caps by {day}")
    assert state.status == core().ConversationStatus.NEEDS_CLARIFICATION
    assert state.revision == 0


def test_iso_date_digits_are_never_quantity():
    state = turn(fresh(), "Create an order for caps by 2026-09-11")
    assert state.draft.quantity is None
    assert state.draft.requested_day == "2026-09-11"
    corrected = turn(ready(), "2026-09-08 instead")
    assert corrected.draft.quantity == 90
    assert corrected.draft.requested_day == "2026-09-08"


def test_calendar_weekdays_must_identify_one_explicit_date():
    calendar = (CalendarDay("first", "2026-09-07"), CalendarDay("second", "2026-09-14"))
    ambiguous = turn(fresh(), "Create an order for 12 caps by Monday", calendar=calendar)
    assert ambiguous.status == core().ConversationStatus.NEEDS_CLARIFICATION
    assert "ambiguous" in " ".join(ambiguous.issues).lower()
    explicit = turn(fresh(), "Create an order for 12 caps by 2026-09-14", calendar=calendar)
    assert explicit.status == core().ConversationStatus.READY_TO_PLAN
    assert core().validated_extraction(explicit, calendar=calendar).requested_day == "2026-09-14"


@pytest.mark.parametrize(
    "text,product,quantity,day",
    [
        ("Actually make that60", "CAP-EMB", 60, "2026-09-11"),
        ("Monday instead", "CAP-EMB", 90, "2026-09-07"),
        ("make that12polos", "POLO-EMB", 12, "2026-09-11"),
    ],
)
def test_corrections_change_only_explicit_fields(text, product, quantity, day):
    state = turn(ready("Can we do"), text)
    assert state.draft.intent == core().Intent.INQUIRY
    assert (state.draft.product_code, state.draft.quantity, state.draft.requested_day) == (
        product,
        quantity,
        day,
    )
    assert state.revision == 2


def test_noop_retries_do_not_increment_revision():
    previous = ready()
    state = turn(previous, "Actually make that90")
    assert state == previous
    assert turn(previous, "Create an order for90caps byFriday") == previous


def test_inquiry_never_authorizes_creation_or_approval_and_never_mutates_shop():
    c = core()
    shop = initial_state()
    snapshot = replace(shop, orders=dict(shop.orders), schedule=list(shop.schedule))
    inquiry = ready("Can we do")
    assert c.validated_extraction(inquiry).quantity == 90  # read-only planning input
    with pytest.raises(ValueError, match="create"):
        c.validated_extraction(inquiry, require_create=True)
    with pytest.raises(ValueError, match="create"):
        c.record_proposal(inquiry, proposal_hash="reviewed-hash", draft_revision=inquiry.revision)
    assert shop == snapshot
    explicit = turn(inquiry, "Create an order for90caps byFriday")
    assert explicit.draft.intent == c.Intent.CREATE
    assert c.validated_extraction(explicit, require_create=True).order_id == inquiry.request_id


def test_structured_merge_uses_domain_validation_without_text_parsing():
    c = core()
    patch = c.DraftUpdate(
        intent=c.Intent.CREATE, product_code="POLO-EMB", quantity=12, requested_day="Tuesday"
    )
    state = c.merge_update(fresh(), patch)
    assert state.draft.requested_day == "2026-09-08"
    extraction = c.validated_extraction(state)
    from shop_voice.planning import validate_extraction

    order = validate_extraction(
        extraction, catalog=CATALOG, valid_days={d.date for d in DEFAULT_CALENDAR}
    )
    assert order.duration_hours == CATALOG["POLO-EMB"].minutes_per_unit * 12 / 60


@pytest.mark.parametrize("quantity", [-1, 0, 1.5, True, float("nan"), float("inf"), 10**400])
def test_structured_numeric_validation_cannot_bypass_domain(quantity):
    c = core()
    state = c.merge_update(ready(), c.DraftUpdate(quantity=quantity))
    assert state.status == c.ConversationStatus.NEEDS_CLARIFICATION
    assert state.draft.quantity == 90
    assert state.revision == 1


def test_catalog_validation_uses_supplied_catalog():
    c = core()
    state = turn(fresh(), "Create an order for12 caps byFriday", catalog={})
    assert state.status == c.ConversationStatus.NEEDS_CLARIFICATION
    assert state.draft.product_code is None
    custom = dict(CATALOG)
    custom["CAP-EMB"] = replace(CATALOG["CAP-EMB"], minutes_per_unit=float("inf"))
    state = turn(fresh(), "Create an order for12 caps byFriday", catalog=custom)
    assert state.status == c.ConversationStatus.NEEDS_CLARIFICATION


def proposed():
    c = core()
    state = ready()
    return c.record_proposal(state, proposal_hash="reviewed-hash", draft_revision=state.revision)


def test_proposal_reference_is_revision_bound_and_corrections_invalidate_it():
    c = core()
    state = proposed()
    assert state.status == c.ConversationStatus.AWAITING_APPROVAL
    assert state.proposal == c.ProposalReference("reviewed-hash", 1)
    assert turn(state, "make that90") == state
    changed = turn(state, "make that60")
    assert changed.status == c.ConversationStatus.READY_TO_PLAN
    assert changed.proposal is None
    with pytest.raises(ValueError, match="revision"):
        c.record_proposal(changed, proposal_hash="reviewed-hash", draft_revision=1)
    with pytest.raises(ValueError):
        c.record_decision(changed, proposal_hash="reviewed-hash", draft_revision=1, approved=True)


def test_invalid_correction_disarms_pending_proposal():
    state = turn(proposed(), "make that-12")
    assert state.status == core().ConversationStatus.NEEDS_CLARIFICATION
    assert state.proposal is None
    assert state.revision == 1


@pytest.mark.parametrize(
    "text", ["cancel", "Cancel that request.", "Cancel that request. Do not create an order."]
)
def test_cancel_is_terminal_and_clears_proposal(text):
    c = core()
    state = turn(proposed(), text)
    assert state.status == c.ConversationStatus.CANCELLED
    assert state.proposal is None
    assert turn(state, text) == state
    with pytest.raises(ValueError, match="terminal"):
        turn(state, "make that60")
    with pytest.raises(ValueError):
        c.validated_extraction(state)


@pytest.mark.parametrize("approved,status", [(True, "approved"), (False, "rejected")])
def test_trusted_decision_is_bound_terminal_and_not_execution(approved, status):
    c = core()
    state = proposed()
    for proposal_hash, revision in [("other", 1), ("reviewed-hash", 0)]:
        with pytest.raises(ValueError):
            c.record_decision(
                state, proposal_hash=proposal_hash, draft_revision=revision, approved=approved
            )
    terminal = c.record_decision(
        state, proposal_hash="reviewed-hash", draft_revision=1, approved=approved
    )
    assert terminal.status.value == status
    assert terminal.proposal is None
    assert terminal.revision == state.revision
    with pytest.raises(ValueError, match="terminal"):
        turn(terminal, "Create an order for90 caps by Friday")
    with pytest.raises(ValueError):
        c.validated_extraction(terminal)
    with pytest.raises(ValueError):
        c.record_proposal(terminal, proposal_hash="new", draft_revision=1)


@pytest.mark.parametrize("text", ["make that12.", "12.", "Create an order for12."])
def test_trailing_decimal_point_cannot_be_stripped_into_integer(text):
    previous = ready()
    state = turn(previous, text)
    assert state.status == core().ConversationStatus.NEEDS_CLARIFICATION
    assert state.draft == previous.draft


def test_empty_structured_patch_cannot_rearm_an_invalid_correction():
    c = core()
    blocked = turn(proposed(), "make that-12")
    assert c.merge_update(blocked, c.DraftUpdate()) == blocked


def test_interpretation_is_structured_without_domain_fact_invention():
    c = core()
    interpreted = c.interpret_offline("Can we do90caps byFriday?")
    assert interpreted.action == "update"
    assert interpreted.update == c.DraftUpdate(c.Intent.INQUIRY, "CAP-EMB", 90, "friday")
    assert interpreted.issues == ()
    assert c.interpret_offline("cancel").action == "cancel"
    assert c.interpret_offline("send an email").action == "unsupported"


@pytest.mark.parametrize(
    "field,value",
    [
        ("intent", "create"),
        ("intent", []),
        ("product_code", []),
        ("quantity", "12"),
        ("requested_day", 20260911),
    ],
)
def test_structured_wrong_types_fail_closed(field, value):
    c = core()
    previous = ready()
    state = c.merge_update(previous, c.DraftUpdate(**{field: value}))
    assert state.status == c.ConversationStatus.NEEDS_CLARIFICATION
    assert state.draft == previous.draft


def test_decision_feedback_rejects_truthy_non_boolean_and_empty_hash():
    c = core()
    with pytest.raises(ValueError, match="boolean"):
        c.record_decision(
            proposed(), proposal_hash="reviewed-hash", draft_revision=1, approved="no"
        )
    with pytest.raises(ValueError, match="hash"):
        c.record_proposal(ready(), proposal_hash=" ", draft_revision=1)
    with pytest.raises(ValueError, match="reason"):
        c.record_infeasible(ready(), draft_revision=1, reason=" ")


def test_infeasible_is_trusted_planner_feedback_not_an_intake_validation_error():
    c = core()
    state = ready()
    infeasible = c.record_infeasible(state, draft_revision=state.revision, reason="No slots")
    assert infeasible.status == c.ConversationStatus.INFEASIBLE
    assert infeasible.issues == ("No slots",)
    assert infeasible.revision == state.revision
    assert infeasible.proposal is None
    with pytest.raises(ValueError):
        c.validated_extraction(infeasible)
    with pytest.raises(ValueError):
        c.record_infeasible(state, draft_revision=0, reason="Old result")
    changed = turn(infeasible, "make that12polos")
    assert changed.status == c.ConversationStatus.READY_TO_PLAN
    assert changed.revision == 2

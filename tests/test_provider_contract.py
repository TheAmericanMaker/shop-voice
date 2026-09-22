"""Offline SDK model doubles exercise the real adapter, NOT live evidence."""

import asyncio
import json
from dataclasses import FrozenInstanceError

import pytest
from strands.models import Model

from shop_voice import provider
from shop_voice.conversation import (
    ConversationStatus,
    DraftUpdate,
    Intent,
    merge_update,
    new_conversation,
    record_infeasible,
    reduce_interpretation,
    reduce_offline,
)

AMBIGUOUS = "Specify whether this is an inquiry or an explicit create request."
# Asserted verbatim: the refusal text is a user-facing contract, so a silent
# rename inside the provider must fail these tests rather than pass them.
RESTATE = (
    "I could not validate that interpretation. No draft changes were accepted. "
    "Please restate the full request: inquiry or create, product, quantity, and deadline."
)
CLARIFY = json.dumps({"action": "unsupported", "update": {}, "issues": ["ambiguous_intent"]})


class TextModel(Model):
    def __init__(self, output):
        self.output = output
        self.calls = []
        self.closed = False

    def get_config(self):
        return {}

    def update_config(self, **kwargs):
        pass

    def structured_output(self, *args, **kwargs):
        raise NotImplementedError
        yield

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        self.calls.append((messages, tool_specs, system_prompt))
        try:
            data = json.loads(messages[0]["content"][0]["text"])
            output = self.output(data) if callable(self.output) else self.output
            if isinstance(output, Exception):
                raise output
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockDelta": {"delta": {"text": output}}}
            yield {"messageStop": {"stopReason": "end_turn"}}
        finally:
            self.closed = True


def wire(**update):
    return json.dumps({"action": "update", "update": update, "issues": []})


def run(model, text, state=None):
    return asyncio.run(
        provider.ModelInterpreter(provider.ProviderConfig(mode="bedrock"), model=model).interpret(
            state or new_conversation(request_id="private-request"), text
        )
    )


def test_raw_json_format_instruction_reaches_sdk_without_relaxing_parser():
    model = TextModel(
        wire(intent="inquiry", product_code="POLO-EMB", quantity=12, requested_day="Tuesday")
    )
    run(model, "Can we do 12 polos by Tuesday")
    prompt = model.calls[0][2]
    assert (
        "Your first output character must be { and your last must be }. "
        "Output raw JSON only. Do not use triple backticks, code fences, or a json language label."
    ) in prompt
    fenced = TextModel("```json\n" + model.output + "\n```")
    with pytest.raises(provider.InterpretationError, match="Invalid model interpretation"):
        run(fenced, "Can we do 12 polos by Tuesday")
    assert len(fenced.calls) == 1 and fenced.closed


def test_provider_is_immutable_and_offline_by_default():
    config = provider.ProviderConfig()
    assert config.mode == "offline"
    with pytest.raises(FrozenInstanceError):
        config.mode = "bedrock"
    assert config.public_metadata() == {"mode": "offline"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"mode": "other"},
        {"mode": "offline", "aws_profile": "private"},
        {"mode": "bedrock", "aws_region": ""},
        {"mode": "bedrock", "model_id": "https://evil"},
        {"max_iterations": 999},
        {"wall_seconds": float("inf")},
        {"aws_secret_access_key": "x"},
    ],
)
def test_configuration_rejects_invalid_or_budget_overrides(kwargs):
    with pytest.raises((ValueError, TypeError)):
        provider.ProviderConfig(**kwargs)


def test_bedrock_factory_bounds_and_credential_chain(monkeypatch):
    calls = []
    monkeypatch.setattr(provider, "BedrockModel", lambda **kw: calls.append(kw) or object())
    monkeypatch.setattr(provider.boto3, "Session", lambda **kw: ("session", kw))
    for profile in (None, "operator-private"):
        config = provider.ProviderConfig(mode="bedrock", aws_profile=profile)
        provider.build_model(config)
        kw = calls[-1]
        assert kw["boto_session"] == (
            "session",
            {"region_name": "us-east-1", **({"profile_name": profile} if profile else {})},
        )
        assert kw["boto_client_config"].retries["total_max_attempts"] == 1
        assert kw["boto_client_config"].read_timeout <= 30
        assert kw["max_tokens"] <= 1024
        assert "operator-private" not in json.dumps(config.public_metadata())
    with pytest.raises(ValueError):
        provider.build_model(provider.ProviderConfig())


@pytest.mark.parametrize(
    "quantity,product,day", [(12, "CAP-EMB", "Friday"), (75, "POLO-EMB", "Thursday")]
)
def test_input_dependent_model_drafts(quantity, product, day):
    text = f"Can we do {quantity} {'caps' if product == 'CAP-EMB' else 'polos'} by {day}?"

    def extraction(data):
        assert data["text"] == text
        assert "private-request" not in json.dumps(data)
        assert data["catalog"] and data["calendar"]
        words = data["text"].split()
        return wire(
            intent="inquiry",
            quantity=int(words[3]),
            product_code={"caps": "CAP-EMB", "polos": "POLO-EMB"}[words[4]],
            requested_day=words[-1].removesuffix("?"),
        )

    model = TextModel(extraction)
    interpreted = run(model, text)
    draft = merge_update(new_conversation(request_id="r"), interpreted.update).draft
    assert (draft.quantity, draft.product_code, draft.intent) == (quantity, product, Intent.INQUIRY)
    assert draft.requested_day.startswith("2026-")
    assert len(model.calls) == 1 and model.calls[0][1] is None and model.closed


def test_contextual_correction_keeps_explicit_create():
    state = reduce_offline(
        new_conversation(request_id="r"), "Create an order for 12 caps by Friday"
    )

    def output(data):
        assert data["draft"]["quantity"] == 12
        return wire(quantity=18)

    result = run(TextModel(output), "Actually make that 18", state)
    assert merge_update(state, result.update).draft.quantity == 18
    assert merge_update(state, result.update).draft.intent == Intent.CREATE


@pytest.mark.parametrize(
    "text",
    [
        "Can we do 12 caps by Friday?",
        "What capacity is available?",
        "Do not create an order; just check capacity",
    ],
)
def test_model_cannot_promote_inquiry_to_creation(text):
    result = run(
        TextModel(
            wire(intent="create", quantity=12, product_code="CAP-EMB", requested_day="Friday")
        ),
        text,
    )
    assert result.action == "unsupported"
    assert result.update.intent is None


def test_ambiguous_turn_cannot_inherit_create():
    state = reduce_offline(
        new_conversation(request_id="r"), "Create an order for 12 caps by Friday"
    )
    result = run(TextModel(wire(quantity=19)), "What capacity is available?", state)
    assert result.action == "unsupported"


@pytest.mark.parametrize(
    "output",
    [
        '{"action":"approve","update":{},"issues":[]}',
        '{"action":"update","update":{},"issues":[],"session_id":"x"}',
        '{"action":"update","update":{"plan":{}},"issues":[]}',
        '{"action":"update","update":{},"issues":["invented"]}',
        '{"action":"cancel","update":{"quantity":3},"issues":[]}',
        '{"action":"update","action":"cancel","update":{},"issues":[]}',
        wire(quantity=True),
        wire(quantity=1.5),
        wire(quantity="12"),
        wire(quantity=-1),
        wire(product_code="UNKNOWN"),
        wire(requested_day="2026-02-30"),
        wire(requested_day="tomorrow"),
        "```json\n{}\n```",
        "NaN",
        "[]",
        "x" * 17000,
    ],
)
def test_invalid_output_fails_closed(output):
    with pytest.raises(provider.InterpretationError):
        run(TextModel(output), "Actually make that 12")


def test_cancellation_requires_unambiguous_user_cancellation():
    output = json.dumps({"action": "cancel", "update": {}, "issues": []})
    assert run(TextModel(output), "cancel that request").action == "cancel"
    assert run(TextModel(output), "do not cancel; make that 20").action == "unsupported"


def test_explicit_cancel_cannot_be_reinterpreted_as_update():
    result = run(TextModel(wire(quantity=20)), "cancel that request")
    assert result.action == "unsupported"


def test_clarification_is_finite_and_preserves_draft():
    result = run(
        TextModel(
            json.dumps({"action": "unsupported", "update": {}, "issues": ["ambiguous_intent"]})
        ),
        "maybe",
    )
    assert result.action == "unsupported" and result.issues


@pytest.mark.parametrize(
    "text,patch",
    [
        (
            "Create an order for 12 caps by Friday",
            {
                "intent": "create",
                "quantity": 75,
                "product_code": "POLO-EMB",
                "requested_day": "Thursday",
            },
        ),
        (
            "Create an order",
            {
                "intent": "create",
                "quantity": 12,
                "product_code": "CAP-EMB",
                "requested_day": "Friday",
            },
        ),
        ("Create an order for 12 caps by Friday", {"intent": "create", "quantity": 12}),
        (
            "Create an order for 12 caps by 2026-02-30",
            {
                "intent": "create",
                "quantity": 12,
                "product_code": "CAP-EMB",
                "requested_day": "Friday",
            },
        ),
        (
            "Can we do 1.5 caps by Friday?",
            {
                "intent": "inquiry",
                "quantity": 1,
                "product_code": "CAP-EMB",
                "requested_day": "Friday",
            },
        ),
        (
            "Could you arrange a dozen hats next week?",
            {
                "intent": "inquiry",
                "quantity": 12,
                "product_code": "CAP-EMB",
                "requested_day": "Friday",
            },
        ),
    ],
)
def test_source_reconciliation_refuses_changed_invented_or_invalid_fields(text, patch):
    state = new_conversation(request_id="source-check")
    before = state
    result = run(TextModel(wire(**patch)), text, state)
    assert result.action == "unsupported"
    assert result.issues
    assert merge_update(state, result.update) == before


@pytest.mark.parametrize("intent", ["create", "inquiry"])
def test_unrelated_inquiry_cannot_rewrite_existing_create_draft(intent):
    state = reduce_offline(
        new_conversation(request_id="r"), "Create an order for 12 caps by Friday"
    )
    result = run(TextModel(wire(intent=intent, quantity=19)), "What capacity is available?", state)
    assert result.action == "unsupported"
    assert merge_update(state, result.update) == state


def test_field_correction_cannot_demote_prior_create_intent():
    state = reduce_offline(
        new_conversation(request_id="r"), "Create an order for 12 caps by Friday"
    )
    result = run(TextModel(wire(intent="inquiry", quantity=18)), "Actually make that 18", state)
    assert result.action == "unsupported"
    assert merge_update(state, result.update) == state


def test_valid_source_calendar_normalization_and_explicit_inquiry_remain_allowed():
    state = reduce_offline(
        new_conversation(request_id="r"), "Create an order for 12 caps by Friday"
    )
    result = run(
        TextModel(
            wire(
                intent="inquiry",
                quantity=12,
                product_code="CAP-EMB",
                requested_day=state.draft.requested_day,
            )
        ),
        "Can we do 12 caps by Friday?",
        state,
    )
    assert result.action == "update"
    assert result.update.requested_day == state.draft.requested_day
    assert merge_update(state, result.update).draft.intent == Intent.INQUIRY


def test_missing_source_fields_stay_missing():
    result = run(TextModel(wire(intent="create")), "Create an order")
    draft = merge_update(new_conversation(request_id="r"), result.update).draft
    assert result.action == "update"
    assert draft.intent == Intent.CREATE
    assert draft.product_code is draft.quantity is draft.requested_day is None


def test_model_cannot_claim_intent_ambiguity_for_explicit_create():
    """Live-observed: 'Create an order for caps' drew ambiguous_intent from Nova.

    The bounded grammar independently establishes CREATE and the caps product,
    so an intent-ambiguity claim is ungrounded. The turn still refuses and the
    draft is untouched, but the report is honest about what happened: the
    provider's interpretation could not be validated. It must not read as a
    short list of fields to supply, because nothing the user says was accepted
    — answering only those fields would not advance the draft.
    """
    state = new_conversation(request_id="r")
    result = run(TextModel(CLARIFY), "Create an order for caps", state)
    assert result.action == "unsupported"
    assert result.update == DraftUpdate()
    assert AMBIGUOUS not in result.issues
    assert result.issues == (RESTATE,)
    assert merge_update(state, result.update) == state


def test_refused_intent_promotion_reports_grounded_clarification():
    """Live-observed: Nova promoted a caps capacity question to create intent.

    Refusal stays mandatory — the grammar is evidence, not a fallback extractor.
    The source inquiry is complete and unambiguous, so neither an intent
    question nor a missing-field question is a true statement about the user's
    text. The disagreement is the provider's, and the refusal says so.
    """
    state = new_conversation(request_id="r")
    result = run(
        TextModel(
            wire(intent="create", quantity=1000, product_code="CAP-EMB", requested_day="2026-09-07")
        ),
        "Can we do 1000 caps by Monday?",
        state,
    )
    assert result.action == "unsupported"
    assert result.update.intent is None
    assert AMBIGUOUS not in result.issues
    assert result.issues == (RESTATE,)
    assert merge_update(state, result.update) == state


def test_refused_first_turn_recovers_only_through_full_restatement():
    """A refusal accepts nothing, so the guidance must ask for everything.

    Drives the real adapter across three turns against the persisted reducer
    state. After the refusal the draft is still empty, so a bare follow-up that
    answers only the fields a missing-field message would have named leaves the
    request incomplete; a full restatement is what actually recovers.
    """
    s0 = new_conversation(request_id="r")
    first = run(TextModel(CLARIFY), "Create an order for caps", s0)
    s1 = reduce_interpretation(s0, first)
    assert first.issues == (RESTATE,)
    assert s1.draft == s0.draft
    assert s1.status == ConversationStatus.NEEDS_CLARIFICATION

    bare = run(TextModel(wire(quantity=20, requested_day="2026-09-11")), "20 by Friday", s1)
    s2 = reduce_interpretation(s1, bare)
    assert bare.action == "update"
    assert s2.status == ConversationStatus.NEEDS_CLARIFICATION
    assert s2.issues == ("Missing intent (inquiry or create).", "Missing product.")

    full = run(
        TextModel(
            wire(intent="create", product_code="CAP-EMB", quantity=20, requested_day="Friday")
        ),
        "Create an order for 20 caps by Friday",
        s2,
    )
    s3 = reduce_interpretation(s2, full)
    assert s3.status == ConversationStatus.READY_TO_PLAN
    assert s3.issues == ()
    assert (s3.draft.intent, s3.draft.product_code, s3.draft.quantity, s3.draft.requested_day) == (
        Intent.CREATE,
        "CAP-EMB",
        20,
        "2026-09-11",
    )


def test_field_only_correction_on_create_draft_is_not_called_ambiguous():
    """'Actually make that 18' carries no intent token, but the draft does.

    Re-asking whether this is an inquiry or a create request would be false:
    the conversation already established CREATE. The refusal stands, reported
    as the provider disagreement it is.
    """
    state = reduce_offline(
        new_conversation(request_id="r"), "Create an order for 12 caps by Tuesday"
    )
    result = run(TextModel(CLARIFY), "Actually make that 18", state)
    assert result.action == "unsupported"
    assert result.update == DraftUpdate()
    assert AMBIGUOUS not in result.issues
    assert result.issues == (RESTATE,)
    assert merge_update(state, result.update) == state


def test_stale_state_issues_do_not_change_the_refusal_message():
    """A planner's infeasibility reason is not evidence about the user's text.

    The persisted draft is complete and valid; only state.issues carries an
    unrelated non-missing string. The refusal must not be re-routed by it into
    asking for product, quantity and deadline the user already supplied.
    """
    ready = reduce_offline(
        new_conversation(request_id="r"), "Create an order for 12 caps by Tuesday"
    )
    state = record_infeasible(ready, draft_revision=ready.revision, reason="Line down until Friday")
    result = run(TextModel(CLARIFY), "Create an order for caps", state)
    assert result.action == "unsupported"
    assert result.update == DraftUpdate()
    assert result.issues == (RESTATE,)
    assert provider._ISSUES["needs_clarification"] not in result.issues
    assert merge_update(state, result.update) == state


@pytest.mark.parametrize(
    "text,output",
    [
        ("What capacity is available?", CLARIFY),
        ("maybe", CLARIFY),
        ("Actually make that 18", CLARIFY),
        ("cancel that request", wire(quantity=20)),
        (
            "do not cancel; make that 20",
            json.dumps({"action": "cancel", "update": {}, "issues": []}),
        ),
    ],
)
def test_genuinely_ungrounded_intent_still_reports_ambiguity(text, output):
    result = run(TextModel(output), text)
    assert result.action == "unsupported"
    assert result.issues == (AMBIGUOUS,)


def test_caps_quantity_and_deadline_correction_from_grounded_create_draft():
    """Offline-seeded CREATE draft, NOT the state left by a refused live turn.

    reduce_offline is used to construct a draft that already holds CREATE and
    CAP-EMB, which is how the conversation looks after the grammar accepted
    'Create an order for caps'. A refusal never reaches this state — see
    test_refused_first_turn_recovers_only_through_full_restatement.
    """
    state = reduce_offline(new_conversation(request_id="r"), "Create an order for caps")
    result = run(TextModel(wire(quantity=20, requested_day="2026-09-11")), "20 by Friday", state)
    draft = merge_update(state, result.update).draft
    assert result.action == "update"
    assert (draft.intent, draft.product_code, draft.quantity, draft.requested_day) == (
        Intent.CREATE,
        "CAP-EMB",
        20,
        "2026-09-11",
    )


def test_transport_failure_no_fallback_or_retry():
    model = TextModel(RuntimeError("private transport details"))
    with pytest.raises(provider.InterpretationError, match="Model interpretation failed") as error:
        run(model, "Can we do 12 caps by Friday?")
    assert "private transport details" not in str(error.value)
    assert len(model.calls) == 1 and model.closed


class EventModel(TextModel):
    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        self.calls.append((messages, tool_specs, system_prompt))
        try:
            for event in self.output:
                yield event
        finally:
            self.closed = True


# Shapes verified against strands 1.51.0 types/streaming.py: redaction is
# top-level, with optional user/assistant replacement fields nested inside it.
_STREAM_FAILURES = [
    {"internalServerException": {"message": "private-provider-secret"}},
    {
        "modelStreamErrorException": {
            "message": "private-provider-secret",
            "originalMessage": "private-provider-secret",
            "originalStatusCode": 500,
        }
    },
    {"serviceUnavailableException": {"message": "private-provider-secret"}},
    {"throttlingException": {"message": "private-provider-secret"}},
    {"validationException": {"message": "private-provider-secret"}},
    {"redactContent": {"redactUserContentMessage": "private-provider-secret"}},
    {"redactContent": {"redactAssistantContentMessage": "private-provider-secret"}},
    {"redactContent": {}},
    {"redactContent": {"redactAssistantContentMessage": None}},
    {"futureProviderException": {"message": "private-provider-secret"}},
    {"guardrailIntervention": {"message": "private-provider-secret"}},
]


@pytest.mark.parametrize("failure", _STREAM_FAILURES)
@pytest.mark.parametrize("position", ["before_output", "before_stop", "after_stop"])
def test_stream_failure_discards_output_and_closes(failure, position, monkeypatch):
    events = [
        {"contentBlockDelta": {"delta": {"text": wire(quantity=12)}}},
        {"messageStop": {"stopReason": "end_turn"}},
    ]
    events.insert({"before_output": 0, "before_stop": 1, "after_stop": 2}[position], failure)
    model = EventModel(events)

    def forbidden(*args, **kwargs):
        pytest.fail("Failed stream must not decode, reconcile, or fall back")

    monkeypatch.setattr(provider, "_decode", forbidden)
    monkeypatch.setattr(provider, "interpret_offline", forbidden)
    with pytest.raises(
        provider.InterpretationError, match="^Model interpretation failed$"
    ) as error:
        run(model, "Actually make that 12")
    assert "private-provider-secret" not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert len(model.calls) == 1 and model.closed


@pytest.mark.parametrize("position", ["before_stop", "after_stop"])
def test_known_stream_metadata_remains_allowed(position):
    events = [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockStart": {"contentBlockIndex": 0, "start": {}}},
        {"contentBlockDelta": {"delta": {"text": wire(quantity=12)}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "end_turn", "additionalModelResponseFields": {}}},
    ]
    events.insert(
        4 if position == "before_stop" else 5,
        {"metadata": {"usage": {"inputTokens": 10, "outputTokens": 20, "totalTokens": 30}}},
    )
    model = EventModel(events)
    assert run(model, "Actually make that 12").update.quantity == 12
    assert len(model.calls) == 1 and model.closed


@pytest.mark.parametrize("limit", ["events", "bytes"])
def test_stream_limits_still_close_without_retry(limit):
    events = (
        [{"metadata": {}}] * (provider._MAX_EVENTS + 1)
        if limit == "events"
        else [{"contentBlockDelta": {"delta": {"text": "x" * (provider._MAX_BYTES + 1)}}}]
    )
    model = EventModel(events)
    with pytest.raises(provider.InterpretationError, match="limit exceeded|output too large"):
        run(model, "Actually make that 12")
    assert len(model.calls) == 1 and model.closed


def test_cooperative_budget_checks_after_stream_event(monkeypatch):
    ticks = iter([0, 0, 61])
    monkeypatch.setattr(provider, "monotonic", lambda: next(ticks))
    model = TextModel(wire(quantity=12))
    with pytest.raises(provider.ExecutionBudgetExceeded):
        run(model, "12 caps")
    assert model.closed

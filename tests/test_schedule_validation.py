"""Bounded calendar, allocation and atomic apply invariants (offline)."""

import json
from dataclasses import replace

import pytest

from shop_voice import domain, planning
from shop_voice.domain import (
    CATALOG,
    ProductionPlan,
    RequestExtraction,
    ScheduleChange,
    initial_state,
)
from shop_voice.planning import (
    calculate_production_plan_hash,
    create_production_plan,
    validate_extraction,
)
from shop_voice.store import ShopStore, _decode_state, _encode_state
from shop_voice.workflow import apply_production_plan


def queued(tmp_path, *, state=None, quantity=12, day="Tuesday"):
    state = initial_state() if state is None else state
    order = validate_extraction(
        RequestExtraction("NEW-1", "CAP-EMB", quantity, day, 1),
        catalog=CATALOG,
        valid_days={day},
    )
    store = ShopStore(tmp_path / "shop.db")
    store.initialize(state)
    store.add_order(order)
    return store, order


def proposal(state, order, changes, procurement=()):
    plan = ProductionPlan(
        "", "", state.revision, order.order_id, (), tuple(changes), procurement, ()
    )
    digest = calculate_production_plan_hash(plan)
    return replace(plan, content_hash=digest, proposal_id=f"plan-{digest[:12]}")


def approved(store, plan):
    store.save_proposal(plan)
    persisted = store.load_proposal(plan.content_hash)
    assert persisted is not None
    assert calculate_production_plan_hash(persisted) == plan.content_hash
    store.record_decision(
        proposal_hash=plan.content_hash,
        reviewed_hash=plan.content_hash,
        approved=True,
        actor="test",
        reason="reviewed",
    )


def rejected_unchanged(store, plan):
    approved(store, plan)
    before, digest, audit = store.load_state(), store.domain_digest(), store.audit_events()
    with pytest.raises(ValueError):
        apply_production_plan(store, plan)
    assert store.load_state() == before
    assert store.domain_digest() == digest
    assert store.audit_events() == audit


def test_synthetic_fixture_catalog_and_schedule_are_consistent():
    state = initial_state()
    order = state.orders["JERSEY-310"]
    item = CATALOG[order.product_code]
    assert (
        sum(e.hours for e in state.schedule if e.order_id == order.order_id) == order.duration_hours
    )
    assert order.duration_hours == item.minutes_per_unit * order.quantity / 60
    assert order.materials == {m: q * order.quantity for m, q in item.materials.items()}


@pytest.mark.parametrize("hours", [0, -1, float("nan"), float("inf"), 1.0, 9.0])
def test_invalid_allocation_apply_is_atomic(tmp_path, hours):
    store, order = queued(tmp_path)
    plan = proposal(
        store.load_state(), order, [ScheduleChange("Tuesday", "M1", order.order_id, hours)]
    )
    rejected_unchanged(store, plan)


@pytest.mark.parametrize(
    "day,machine", [("Saturday", "M1"), ("Wednesday", "M1"), ("Tuesday", "NOPE")]
)
def test_unknown_or_late_slot_is_refused(tmp_path, day, machine):
    store, order = queued(tmp_path)
    plan = proposal(
        store.load_state(),
        order,
        [ScheduleChange(day, machine, order.order_id, order.duration_hours)],
    )
    rejected_unchanged(store, plan)


def test_machine_day_unavailable_is_refused(tmp_path):
    state = initial_state()
    state = replace(
        state, machines={**state.machines, "M1": replace(state.machines["M1"], days=("Friday",))}
    )
    store, order = queued(tmp_path, state=state)
    plan = proposal(
        store.load_state(),
        order,
        [ScheduleChange("Tuesday", "M1", order.order_id, order.duration_hours)],
    )
    rejected_unchanged(store, plan)


def test_duplicate_entries_are_not_overwrites(tmp_path):
    store, order = queued(tmp_path)
    change = ScheduleChange("Tuesday", "M1", order.order_id, order.duration_hours)
    rejected_unchanged(store, proposal(store.load_state(), order, [change, change]))


def test_existing_load_counts_against_destination_capacity(tmp_path):
    store, order = queued(tmp_path, quantity=45, day="Friday")
    change = ScheduleChange("Friday", "M1", order.order_id, order.duration_hours)
    rejected_unchanged(store, proposal(store.load_state(), order, [change]))


def test_pending_tasks_survive_reopen_and_later_intake(tmp_path):
    store, order = queued(tmp_path, quantity=90, day="Friday")
    before = store.load_state()
    plan = create_production_plan(before, order.order_id)
    approved(store, plan)
    apply_production_plan(store, plan)
    after = ShopStore(store.path).load_state()
    assert hasattr(after, "procurement_tasks"), "Approval must persist pending procurement tasks"
    assert [
        (t.order_id, t.material_id, t.quantity, t.status, t.proposal_hash)
        for t in after.procurement_tasks
    ] == [(order.order_id, "RED-THREAD", 50, "pending", plan.content_hash)]
    assert after.inventory == before.inventory
    store.add_order(replace(order, order_id="NEXT-1"))
    assert store.load_state().procurement_tasks == after.procurement_tasks


def test_older_encoded_state_defaults_new_fields():
    data = json.loads(_encode_state(initial_state()))
    data.pop("procurement_tasks", None)
    data.pop("calendar", None)
    for m in data["machines"].values():
        m.pop("product_codes", None)
    restored = _decode_state(json.dumps(data))
    assert getattr(restored, "procurement_tasks", None) == ()
    assert getattr(restored, "calendar", None) == initial_state().calendar
    assert all(m.product_codes == ("CAP-EMB", "POLO-EMB") for m in restored.machines.values())


def test_preview_and_apply_share_transformation(tmp_path):
    store, order = queued(tmp_path, quantity=90, day="Friday")
    before = store.load_state()
    plan = create_production_plan(before, order.order_id)
    assert hasattr(planning, "preview_production_plan"), (
        "Preview/apply need one canonical transformation"
    )
    preview = planning.preview_production_plan(before, plan)
    assert store.load_state() == before
    approved(store, plan)
    apply_production_plan(store, plan)
    assert store.load_state() == preview
    assert all(e in preview.schedule for e in before.schedule)


def test_already_scheduled_target_requires_explicit_replanning_policy(tmp_path):
    store, order = queued(tmp_path)
    plan = create_production_plan(store.load_state(), order.order_id)
    approved(store, plan)
    apply_production_plan(store, plan)
    with pytest.raises(ValueError, match="(?i)already scheduled"):
        create_production_plan(store.load_state(), order.order_id)
    rejected_unchanged(store, proposal(store.load_state(), order, plan.schedule_changes))


def test_duplicate_intake_does_not_mutate(tmp_path):
    store, order = queued(tmp_path)
    before = store.load_state()
    with pytest.raises(ValueError, match="already exists"):
        store.add_order(order)
    assert store.load_state() == before


@pytest.mark.parametrize("quantity", [True, 1.5, float("nan"), float("inf")])
def test_extraction_requires_positive_integer_quantity(quantity):
    with pytest.raises(ValueError, match="Quantity"):
        validate_extraction(
            RequestExtraction("INVALID", "CAP-EMB", quantity, "Monday", 1),
            catalog=CATALOG,
            valid_days={"Monday"},
        )


@pytest.mark.parametrize("duration", [0, -1, float("nan"), float("inf")])
def test_direct_intake_rejects_invalid_duration(tmp_path, duration):
    store, order = queued(tmp_path)
    before = store.load_state()
    with pytest.raises(ValueError):
        store.add_order(replace(order, order_id="BAD", duration_hours=duration))
    assert store.load_state() == before


def test_both_synthetic_machines_support_caps_and_polos():
    for machine in initial_state().machines.values():
        assert getattr(machine, "product_codes", None) == ("CAP-EMB", "POLO-EMB")


def test_incompatible_machine_cannot_plan_or_apply(tmp_path):
    state = initial_state()
    assert hasattr(state.machines["M1"], "product_codes"), "Compatibility must be explicit"
    state = replace(
        state,
        machines={
            m: replace(machine, product_codes=("POLO-EMB",))
            for m, machine in state.machines.items()
        },
    )
    store, order = queued(tmp_path, state=state)
    with pytest.raises(ValueError, match="(?i)infeasible"):
        create_production_plan(store.load_state(), order.order_id)
    rejected_unchanged(
        store,
        proposal(
            store.load_state(),
            order,
            [ScheduleChange("Tuesday", "M1", order.order_id, order.duration_hours)],
        ),
    )


def test_calendar_is_dated_ordered_and_survives_persistence(tmp_path):
    state = initial_state()
    assert hasattr(state, "calendar"), "Weekday lexical order is not a production calendar"
    assert [(d.day, d.date) for d in state.calendar] == [
        ("Monday", "2026-09-07"),
        ("Tuesday", "2026-09-08"),
        ("Wednesday", "2026-09-09"),
        ("Thursday", "2026-09-10"),
        ("Friday", "2026-09-11"),
    ]
    store, order = queued(tmp_path, quantity=90, day="2026-09-11")
    plan = create_production_plan(store.load_state(), order.order_id)
    assert store.load_state().calendar == state.calendar
    # Deadline-first placement: Friday's 10 free hours, then Thursday, not
    # lexicographic predecessor or displacement of the six existing hours.
    assert [(c.day, c.machine_id, c.hours) for c in plan.schedule_changes] == [
        ("Friday", "M1", 4.0),
        ("Friday", "M2", 6.0),
        ("Thursday", "M1", 2.0),
    ]


def test_unsorted_calendar_is_rejected(tmp_path):
    state = initial_state()
    assert hasattr(state, "calendar")
    state = replace(state, calendar=tuple(reversed(state.calendar)))
    store, order = queued(tmp_path, state=state)
    with pytest.raises(ValueError, match="(?i)calendar"):
        create_production_plan(store.load_state(), order.order_id)


def test_cross_week_dates_and_ambiguous_weekday_alias(tmp_path):
    state = initial_state()
    assert hasattr(domain, "CalendarDay")
    state = replace(
        state,
        orders={},
        schedule=[],
        calendar=(
            domain.CalendarDay("2026-09-07", "2026-09-07"),
            domain.CalendarDay("2026-09-11", "2026-09-11"),
            domain.CalendarDay("2026-09-14", "2026-09-14"),
        ),
        machines={
            "M1": replace(state.machines["M1"], days=("2026-09-07", "2026-09-11", "2026-09-14"))
        },
    )
    store, order = queued(tmp_path, state=state, quantity=90, day="2026-09-14")
    plan = create_production_plan(store.load_state(), order.order_id)
    assert [(c.day, c.hours) for c in plan.schedule_changes] == [
        ("2026-09-14", 8.0),
        ("2026-09-11", 4.0),
    ]
    ambiguous = replace(
        store.load_state(), orders={order.order_id: replace(order, requested_day="Monday")}
    )
    with pytest.raises(ValueError, match="(?i)ambiguous"):
        create_production_plan(ambiguous, order.order_id)


@pytest.mark.parametrize(
    "fault", ["missing", "wrong_hours", "wrong_order", "duplicate_source", "implicit_move", "late"]
)
def test_malformed_move_is_refused_atomically(tmp_path, fault):
    store, order = queued(tmp_path)
    state = store.load_state()
    assert hasattr(ScheduleChange, "source"), "Moves need exact source identity"
    source = state.schedule[0]
    move = ScheduleChange(
        "Thursday", source.machine_id, source.order_id, source.hours, source=source
    )
    if fault == "missing":
        move = replace(move, source=replace(source, day="Monday"))
    elif fault == "wrong_hours":
        move = replace(move, hours=source.hours / 2)
    elif fault == "wrong_order":
        move = replace(move, order_id=order.order_id)
    elif fault == "implicit_move":
        move = replace(move, source=None)
    elif fault == "late":
        existing = replace(state.orders[source.order_id], requested_day="Wednesday")
        source = replace(source, day="Wednesday")
        # Use a consistent full source booking before attempting a late move.
        source = replace(source, hours=existing.duration_hours)
        state = replace(
            state, orders={**state.orders, existing.order_id: existing}, schedule=[source]
        )
        other = ShopStore(tmp_path / "late.db")
        other.initialize(state)
        store = other
        move = replace(move, source=source, hours=source.hours)
    changes = [ScheduleChange("Tuesday", "M1", order.order_id, order.duration_hours), move]
    if fault == "duplicate_source":
        changes.append(replace(move, day="Wednesday"))
    rejected_unchanged(store, proposal(state, order, changes))


@pytest.mark.parametrize("quantity", [0, -1, 1.5, float("nan"), float("inf"), 51])
def test_invalid_procurement_does_not_mutate(tmp_path, quantity):
    store, order = queued(tmp_path, quantity=90, day="Friday")
    plan = create_production_plan(store.load_state(), order.order_id)
    actions = (domain.ProcurementAction("RED-THREAD", quantity),)
    rejected_unchanged(store, proposal(store.load_state(), order, plan.schedule_changes, actions))

"""Spike tests: the load-bearing workflow end to end.

The resume path must cross a real process boundary, so resume tests run the
resume CLI in a subprocess. Everything else runs in-process.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from shop_voice.domain import (
    CATALOG,
    Order,
    RequestExtraction,
    initial_state,
    rush_order_extraction,
)
from shop_voice.planning import (
    analyze_blockers,
    create_production_plan,
    validate_extraction,
)
from shop_voice.store import ShopStore
from shop_voice.workflow import run_workflow


def _resume(runtime_dir: Path, decision: str, checkpoint: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "shop_voice.resume_cli",
            str(runtime_dir),
            decision,
            "--session-id",
            checkpoint["session_id"],
            "--proposal-hash",
            checkpoint["proposal_hash"],
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _parse_result(completed: subprocess.CompletedProcess) -> dict:
    for line in completed.stdout.splitlines():
        marker = "RESULT_JSON="
        if marker in line:
            return json.loads(line[line.index(marker) + len(marker) :])
    raise AssertionError(f"No RESULT_JSON in stdout: {completed.stdout!r}")


def test_intake_validates_against_catalog_and_calendar(tmp_path: Path) -> None:
    extraction = rush_order_extraction()
    state = initial_state()
    valid_days = {day for machine in state.machines.values() for day in machine.days}
    order = validate_extraction(extraction, catalog=CATALOG, valid_days=valid_days)
    assert order.order_id == "RUSH-200"
    assert order.duration_hours == 12.0  # 90 caps * 8 min = 720 min
    assert order.materials == {"RED-THREAD": 90}


def test_intake_rejects_unknown_product(tmp_path: Path) -> None:
    state = initial_state()
    valid_days = {day for machine in state.machines.values() for day in machine.days}
    bad = RequestExtraction(
        order_id="RUSH-201",
        product_code="NOPE",
        quantity=90,
        requested_day="Friday",
        priority=1,
    )
    with pytest.raises(ValueError, match="Unknown product code"):
        validate_extraction(bad, catalog=CATALOG, valid_days=valid_days)


def test_blockers_find_shortage_and_conflict(tmp_path: Path) -> None:
    store = ShopStore(tmp_path / "shop.db")
    store.initialize(initial_state())
    order = validate_extraction(
        rush_order_extraction(),
        catalog=CATALOG,
        valid_days={"Monday", "Tuesday", "Wednesday", "Thursday", "Friday"},
    )
    store.add_order(order)
    state = store.load_state()
    blockers = analyze_blockers(state, "RUSH-200")
    kinds = {b.kind for b in blockers}
    assert "inventory_shortage" in kinds
    assert "capacity_conflict" in kinds


def test_proposal_hash_is_stable(tmp_path: Path) -> None:
    store = ShopStore(tmp_path / "shop.db")
    store.initialize(initial_state())
    order = validate_extraction(
        rush_order_extraction(),
        catalog=CATALOG,
        valid_days={"Monday", "Tuesday", "Wednesday", "Thursday", "Friday"},
    )
    store.add_order(order)
    plan_a = create_production_plan(store.load_state(), "RUSH-200")
    plan_b = create_production_plan(store.load_state(), "RUSH-200")
    assert plan_a.content_hash == plan_b.content_hash
    assert plan_a.proposal_id == f"plan-{plan_a.content_hash[:12]}"


def test_workflow_runs_to_interrupt_and_reject_leaves_shop_unchanged(
    tmp_path: Path,
) -> None:
    checkpoint = run_workflow(tmp_path)
    assert checkpoint["first_stop_reason"] == "interrupt"
    store = ShopStore(tmp_path / "shop.db")
    state_before = store.load_state()
    result = _resume(tmp_path, "reject", checkpoint)
    assert result.returncode == 0, result.stderr
    state_after = store.load_state()
    assert state_after.revision == state_before.revision
    payload = _parse_result(result)
    assert payload["final_state_revision"] == 2
    assert payload["plan_applied_count"] == 0


def test_workflow_approval_applies_exactly_once(tmp_path: Path) -> None:
    checkpoint = run_workflow(tmp_path)
    result = _resume(tmp_path, "approve", checkpoint)
    assert result.returncode == 0, result.stderr
    payload = _parse_result(result)
    assert payload["final_state_revision"] == 3
    assert payload["plan_applied_count"] == 1
    store = ShopStore(tmp_path / "shop.db")
    applied = [e for e in store.audit_events() if e.event_type == "plan_applied"]
    assert len(applied) == 1


def test_resume_refuses_stale_state(tmp_path: Path) -> None:
    checkpoint = run_workflow(tmp_path)
    store = ShopStore(tmp_path / "shop.db")
    rogue = Order(
        order_id="ROGUE-1",
        product_code="CAP-EMB",
        quantity=1,
        requested_day="Monday",
        priority=3,
        duration_hours=0.13,
        materials={"RED-THREAD": 1},
    )
    store.add_order(rogue)
    result = _resume(tmp_path, "approve", checkpoint)
    assert result.returncode == 1
    assert "Domain state changed" in result.stdout


def test_resume_refuses_forged_proposal_hash(tmp_path: Path) -> None:
    checkpoint = run_workflow(tmp_path)
    checkpoint_path = tmp_path / "checkpoints" / f"{checkpoint['session_id']}.json"
    data = json.loads(checkpoint_path.read_text())
    data["proposal_hash"] = "0" * 64
    checkpoint_path.write_text(json.dumps(data))
    result = _resume(tmp_path, "approve", checkpoint)
    assert result.returncode == 1
    assert "Checkpoint binding" in result.stdout


def test_resume_refuses_replay(tmp_path: Path) -> None:
    checkpoint = run_workflow(tmp_path)
    first = _resume(tmp_path, "approve", checkpoint)
    assert first.returncode == 0, first.stderr
    second = _resume(tmp_path, "approve", checkpoint)
    assert second.returncode == 1
    assert "terminal applied" in second.stdout

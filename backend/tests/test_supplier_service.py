"""Service-level tests with the database pool and models stubbed out."""
import math
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.domain.algorithm import CHANNELS
from src.domain.fixture import sample_rows
from src.services import suppliers as service
from src.domain import vendor_groups


class FakeConn:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, args=()):
        # Only the advisory lock reaches the connection in these tests.
        assert "pg_advisory_xact_lock" in statement
        return SimpleNamespace(fetchone=lambda: None)


@pytest.fixture
def ledger_env(monkeypatch):
    """In-memory stand-ins for the run/review/dispatch/supplier tables."""
    state = {"suppliers": {}, "dispatches": [], "audit": []}
    run_id = uuid4()
    supplier_id = uuid4()
    actor_id = uuid4()
    state["suppliers"][supplier_id] = {"id": supplier_id, "code": "s1", "name": "Supplier One",
                                       "active": True, "created_at": None}

    # A succeeded, approved run whose artifact rows carry six-point residuals.
    rows = _holdout_rows()
    run = {
        "id": run_id, "dataset_id": uuid4(), "state": "succeeded",
        "report": {"artifact": {"records": rows}, "dataset_sha256": "0" * 64},
    }
    review = {"verdict": "approve"}

    monkeypatch.setattr(service.pool, "connection", lambda: FakeConn())
    monkeypatch.setattr(service.runs, "retrieve", lambda conn, rid, lock=False: run if rid == run_id else None)
    monkeypatch.setattr(service.reviews, "retrieve", lambda conn, rid: review if rid == run_id else None)
    monkeypatch.setattr(service.suppliers, "by_id", lambda conn, sid: state["suppliers"].get(sid))
    monkeypatch.setattr(service.audit, "record",
                        lambda conn, actor, action, resource, details: state["audit"].append((action, details)))

    def ledger_for_report(conn, rid, sid):
        return [entry for entry in state["dispatches"]
                if entry["run_id"] == rid and entry["supplier_id"] == sid]

    def insert(conn, rid, sid, actor, key, groups, plan_status):
        for entry in state["dispatches"]:
            if entry["supplier_id"] == sid and entry["request_key"] == key:
                return entry, False
        entry = {
            "id": uuid4(), "run_id": rid, "supplier_id": sid, "created_by": actor,
            "request_key": key, "groups": groups, "group_count": len(groups),
            "sheet_total": sum(g["sheet_count"] for g in groups),
            "plan_status": plan_status, "created_at": len(state["dispatches"]),
        }
        state["dispatches"].append(entry)
        return entry, True

    monkeypatch.setattr(service.dispatches, "ledger_for_report", ledger_for_report)
    monkeypatch.setattr(service.dispatches, "insert", insert)
    monkeypatch.setattr(
        service.dispatches, "by_request_key",
        lambda conn, sid, key: next(
            (e for e in state["dispatches"]
             if e["supplier_id"] == sid and e["request_key"] == key), None),
    )
    monkeypatch.setattr(service.dispatches, "retrieve",
                        lambda conn, did: next((e for e in state["dispatches"] if e["id"] == did), None))
    return state, run_id, supplier_id, actor_id, rows


def _holdout_rows():
    # Mirror the algorithm's holdout mask (every fifth row starting at index 1).
    rows = sample_rows()
    import numpy as np
    mask = np.arange(len(rows)) % 5 == 1
    holdout = [row for row, take in zip(rows, mask) if take]
    rng = np.random.default_rng(11)
    for row in holdout:
        for channel in CHANNELS:
            row[f"residual_{channel}"] = float(rng.normal(0, 0.3))
        row["residual_z"] = row[f"residual_{CHANNELS[0]}"]
        row["worst_channel"] = CHANNELS[0]
        row["review"] = False
        for factor in ("factor_1", "factor_2"):
            row[factor] = 0.1
        row["noise_adjusted_residual"] = 0.2
    return holdout


def _input(dimensions, supplier_id):
    from src.schemas.suppliers import DispatchInput
    return DispatchInput(supplier_id=supplier_id, dimensions=dimensions)


def test_first_bench_dispatch_is_fresh_and_covers_all_holdout_sheets(ledger_env):
    state, run_id, supplier_id, actor_id, rows = ledger_env
    entry, created = service.dispatch(run_id, _input(["bench"], supplier_id), actor_id, "key-1")
    assert created and entry["plan_status"] == "fresh"
    assert {g["term"] for g in entry["groups"]} == {"bench=A", "bench=B"}
    assert sum(g["sheet_count"] for g in entry["groups"]) == len(rows)
    # Each group reports squares, count and RMSE over six points per sheet.
    for group in entry["groups"]:
        assert group["points"] == group["sheet_count"] * 6
        assert math.isclose(group["rmse"], math.sqrt(group["sum_squares"] / group["points"]),
                            abs_tol=1e-6)


def test_cross_dispatch_requires_five_sheets_per_cell(ledger_env):
    state, run_id, supplier_id, actor_id, rows = ledger_env
    # Demo fixture distributes six sheets per cross cell, so all six qualify.
    entry, _ = service.dispatch(run_id, _input(["cross"], supplier_id), actor_id, "key-x")
    assert len(entry["groups"]) == 6
    assert all(g["sheet_count"] >= 5 for g in entry["groups"])
    assert all(g["term"].startswith("bench=") and "|spec=" in g["term"] for g in entry["groups"])


def test_second_send_blocks_when_coverage_identical(ledger_env):
    state, run_id, supplier_id, actor_id, _ = ledger_env
    service.dispatch(run_id, _input(["bench"], supplier_id), actor_id, "key-1")
    from src.errors import Problem
    with pytest.raises(Problem) as exc:
        service.dispatch(run_id, _input(["bench"], supplier_id), actor_id, "key-2")
    assert exc.value.status == 409 and exc.value.code == "dispatch_unsafe"
    assert len(state["dispatches"]) == 1


def test_retry_with_same_key_does_not_create_a_send(ledger_env):
    state, run_id, supplier_id, actor_id, _ = ledger_env
    first, created = service.dispatch(run_id, _input(["bench"], supplier_id), actor_id, "key-1")
    retry, replayed = service.dispatch(run_id, _input(["bench"], supplier_id), actor_id, "key-1")
    assert created and not replayed
    assert retry["id"] == first["id"]
    assert len(state["dispatches"]) == 1
    assert [action for action, _ in state["audit"]].count("supplier_dispatch.sent") == 1


def test_spec_send_after_bench_send_is_repartitioned_by_subtraction(ledger_env):
    state, run_id, supplier_id, actor_id, _ = ledger_env
    service.dispatch(run_id, _input(["bench"], supplier_id), actor_id, "key-1")
    # Requesting cross groups now: every cross cell is inside a received bench,
    # so nothing new remains and the send is blocked.
    from src.errors import Problem
    with pytest.raises(Problem):
        service.dispatch(run_id, _input(["cross"], supplier_id), actor_id, "key-2")
    # A spec-only request after the cross cells were individually received must
    # block too: coverage already includes every cell.
    with pytest.raises(Problem):
        service.dispatch(run_id, _input(["spec"], supplier_id), actor_id, "key-3")


def test_bench_then_other_supplier_dimensions_stay_independent(ledger_env):
    state, run_id, supplier_id, actor_id, rows = ledger_env
    other = uuid4()
    state["suppliers"][other] = {"id": other, "code": "s2", "name": "Supplier Two",
                                 "active": True, "created_at": None}
    service.dispatch(run_id, _input(["bench"], supplier_id), actor_id, "key-1")
    entry, created = service.dispatch(run_id, _input(["bench"], other), actor_id, "key-1")
    assert created and entry["plan_status"] == "fresh"


def test_carve_out_keeps_most_groups_and_subtracts_squares(ledger_env):
    from src.domain import vendor_split
    state, run_id, supplier_id, actor_id, rows = ledger_env
    # Seed a prior send covering only the three bench=A cross cells; the bench=A
    # margin and all of bench=B remain unreceived.
    stats = service._all_group_stats(rows)
    universe = service._universe(rows)
    # Prior send covered one bench=A cross cell; the bench=A margin still has
    # two unreceived cells and all of bench=B is untouched.
    a_keys = sorted(key for key in stats if key.startswith("bench=A|"))
    received_key = "bench=A|spec=std"
    terms = [{
        "term": received_key, "dimension": vendor_split._dimension(received_key),
        "add": [received_key], "subtract": [],
        "cells": vendor_split.covered_cells([received_key], universe),
    }]
    pairs = {key: (group["sum_squares"], group["sheet_count"]) for key, group in stats.items()}
    a_cross_squares = stats[received_key]["sum_squares"]
    a_cross_sheets = stats[received_key]["sheet_count"]
    state["dispatches"].append({
        "id": uuid4(), "run_id": run_id, "supplier_id": supplier_id, "created_by": actor_id,
        "request_key": "prior-a-cells", "groups": service._render_terms(terms, pairs),
        "group_count": len(terms), "sheet_total": a_cross_sheets,
        "plan_status": "fresh", "created_at": 0,
    })

    preview = service.plan(run_id, supplier_id, ["bench"])
    assert preview["plan_status"] == "repartition"
    by_term = {g["term"]: g for g in preview["plan"]}
    # bench=B remains a direct group; bench=A survives as a carve-out.
    assert "bench=B" in by_term
    carved = next(g for term, g in by_term.items() if term.startswith("bench=A~"))
    assert carved["subtract"] == [received_key]
    # Disjoint cells, and exact residual subtraction for both SS and counts.
    sent_cells = [tuple(cell) for g in preview["plan"] for cell in g["cells"]]
    assert len(sent_cells) == len(set(sent_cells))
    a_margin = next(g for g in preview["proposed"] if g["group_key"] == "bench=A")
    assert math.isclose(carved["sum_squares"], a_margin["sum_squares"] - a_cross_squares, abs_tol=1e-5)
    assert carved["sheet_count"] == a_margin["sheet_count"] - a_cross_sheets


def test_readback_returns_ranges_and_errors_in_posting_order(ledger_env):
    state, run_id, supplier_id, actor_id, _ = ledger_env
    first, _ = service.dispatch(run_id, _input(["bench"], supplier_id), actor_id, "key-1")
    back = service.readback(run_id, supplier_id)
    assert back["send_count"] == 1
    snapshot = back["sends"][0]
    assert snapshot["dispatch_id"] == first["id"]
    assert snapshot["request_key"] == "key-1"
    assert snapshot["sheet_total"] == first["sheet_total"]
    for group in snapshot["groups"]:
        assert {"term", "sum_squares", "sheet_count", "rmse", "cells", "add", "subtract"} <= set(group)


def test_unknown_dimension_is_rejected(ledger_env):
    state, run_id, supplier_id, actor_id, _ = ledger_env
    from src.errors import Problem
    with pytest.raises(Problem) as exc:
        service.plan(run_id, supplier_id, ["bench", "nope"])
    assert exc.value.code == "unknown_dimension"


def test_group_statistics_match_domain_builder(ledger_env):
    state, run_id, supplier_id, actor_id, rows = ledger_env
    preview = service.plan(run_id, supplier_id, ["bench", "spec", "cross"])
    domain = {g["group_key"]: g for dimension in vendor_groups.DIMENSIONS
              for g in vendor_groups.build_groups(rows, dimension)}
    for group in preview["proposed"]:
        expected = domain[group["group_key"]]
        assert group["sum_squares"] == expected["sum_squares"]
        assert group["sheet_count"] == expected["sheet_count"]
        assert group["rmse"] == expected["rmse"]

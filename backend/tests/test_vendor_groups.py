"""Unit tests for supplier residual grouping and safe-split planning.

Run from the backend directory:  python -m pytest tests -q
These tests stay inside the domain layer and need no database or Redis.
"""
import math

import pytest

from src.domain.algorithm import CHANNELS
from src.domain import vendor_groups as vg
from src.domain import vendor_split as vs


def make_rows(specs_by_cell, residual=1.0):
    """Build holdout-style rows; each cell gets the requested sheet count."""
    rows = []
    serial = 0
    for (bench, spec), count in specs_by_cell.items():
        for _ in range(count):
            serial += 1
            row = {"id": f"m-{serial}", "bench": bench, "spec": spec}
            for channel in CHANNELS:
                row[f"residual_{channel}"] = residual
            rows.append(row)
    return rows


CELLS = {("A", "std"), ("A", "firm"), ("A", "soft"),
         ("B", "std"), ("B", "firm"), ("B", "soft")}


# --------------------------------------------------------------------------- #
# Group statistics
# --------------------------------------------------------------------------- #

def test_sheet_counted_once_with_six_point_squares_and_rmse():
    rows = make_rows({("A", "std"): 6, ("B", "std"): 4}, residual=0.5)
    groups = {g["group_key"]: g for g in vg.build_groups(rows, vg.BENCH)}
    assert set(groups) == {"bench=A", "bench=B"}
    a = groups["bench=A"]
    # 6 sheets x 6 channels x 0.5^2
    assert a["sheet_count"] == 6
    assert math.isclose(a["sum_squares"], 6 * 6 * 0.25)
    assert math.isclose(a["rmse"], math.sqrt(a["sum_squares"] / (6 * 6)))


def test_cross_groups_below_five_sheets_are_withheld():
    rows = make_rows({("A", "std"): 5, ("A", "firm"): 4, ("B", "std"): 7})
    keys = {g["group_key"] for g in vg.build_groups(rows, vg.CROSS)}
    assert keys == {"bench=A|spec=std", "bench=B|spec=std"}


def test_bench_and_spec_margins_ignore_cross_threshold():
    rows = make_rows({("A", "std"): 2, ("A", "firm"): 3, ("B", "std"): 8})
    assert {g["group_key"] for g in vg.build_groups(rows, vg.BENCH)} == {"bench=A", "bench=B"}
    assert {g["group_key"] for g in vg.build_groups(rows, vg.SPEC)} == {"spec=std", "spec=firm"}


def test_rows_without_grouping_metadata_are_skipped():
    rows = make_rows({("A", "std"): 5})
    rows.append({"id": "m-orphan", **{f"residual_{c}": 1.0 for c in CHANNELS}})
    groups = vg.build_groups(rows, vg.BENCH)
    assert groups[0]["sheet_count"] == 5


def test_eligible_dimensions_report_only_sendable_ones():
    rows = make_rows({("A", "std"): 5})
    assert vg.eligible_dimensions(rows) == [vg.BENCH, vg.SPEC, vg.CROSS]
    sparse = make_rows({("A", "std"): 3})
    assert vg.CROSS not in vg.eligible_dimensions(sparse)


# --------------------------------------------------------------------------- #
# Reconciliation
# --------------------------------------------------------------------------- #

def test_fresh_send_when_supplier_has_nothing():
    proposed = ["bench=A", "bench=B"]
    status, plan = vs.reconcile(proposed, set(), sorted(CELLS))
    assert status == "fresh"
    assert [item["term"] for item in plan] == proposed


def test_identical_coverage_is_blocked():
    keys = ["bench=A", "bench=B"]
    received = vs.covered_cells(keys, sorted(CELLS))
    status, plan = vs.reconcile(keys, received, sorted(CELLS))
    assert status == "blocked" and plan == []


def test_bench_margin_then_other_bench_goes_direct():
    received = vs.covered_cells(["bench=A"], sorted(CELLS))
    status, plan = vs.reconcile(["bench=A", "bench=B"], received, sorted(CELLS))
    assert status == "repartition"
    assert [item["term"] for item in plan] == ["bench=B"]
    assert plan[0]["subtract"] == []


def test_subtract_received_cross_cell_from_bench_margin():
    received = vs.covered_cells(["bench=A|spec=std"], sorted(CELLS))
    status, plan = vs.reconcile(["bench=A"], received, sorted(CELLS))
    assert status == "repartition"
    item = plan[0]
    assert item["add"] == ["bench=A"]
    assert item["subtract"] == ["bench=A|spec=std"]
    assert item["term"] == "bench=A~bench=A|spec=std"
    assert item["cells"] == {("A", "firm"), ("A", "soft")}
    assert item["dimension"] == vg.BENCH


def test_subtract_received_spec_margin_from_cross_cells():
    proposed = ["bench=A|spec=std", "bench=B|spec=std"]
    received = vs.covered_cells(["spec=std"], sorted(CELLS))
    status, plan = vs.reconcile(proposed, received, sorted(CELLS))
    assert status == "blocked"  # every proposed cell is already covered


def test_carve_spec_margin_out_of_bench_groups():
    received = vs.covered_cells(["spec=std"], sorted(CELLS))
    status, plan = vs.reconcile(["bench=A", "bench=B"], received, sorted(CELLS))
    assert status == "repartition"
    terms = {item["term"]: item for item in plan}
    assert set(terms) == {
        "bench=A~bench=A|spec=std", "bench=B~bench=B|spec=std",
    }
    for item in plan:
        assert len(item["subtract"]) == 1
        assert item["dimension"] == vg.BENCH
    # Plan cells are disjoint and exactly the new coverage.
    all_cells = set().union(*(item["cells"] for item in plan))
    assert all_cells == CELLS - {("A", "std"), ("B", "std")}


def test_mixed_direct_and_carved_terms_keep_most_groups():
    proposed = ["bench=A", "bench=B", "spec=firm"]
    received = vs.covered_cells(["bench=A|spec=std"], sorted(CELLS))
    status, plan = vs.reconcile(proposed, received, sorted(CELLS))
    assert status == "repartition"
    terms = [item["term"] for item in plan]
    # spec=firm overlaps both bench margins; the largest disjoint partition is
    # the carved bench=A together with the untouched bench=B (two groups).
    assert terms == ["bench=A~bench=A|spec=std", "bench=B"]
    assert set().union(*(item["cells"] for item in plan)) == CELLS - {("A", "std")}


def test_apply_plan_subtracts_squares_and_counts():
    plan_terms = [{
        "term": "bench=A~bench=A|spec=std", "dimension": vg.BENCH,
        "add": ["bench=A"], "subtract": ["bench=A|spec=std"],
        "cells": {("A", "firm"), ("A", "soft")},
    }]
    stats = {"bench=A": (90.0, 10), "bench=A|spec=std": (30.0, 4)}
    resolved = vs.apply_plan(plan_terms, stats)
    assert resolved[0]["sum_squares"] == 60.0
    assert resolved[0]["sheet_count"] == 6


def test_apply_plan_blocks_when_subtraction_drains_group():
    plan_terms = [{
        "term": "g~r", "dimension": vg.BENCH, "add": ["g"], "subtract": ["r"], "cells": set(),
    }]
    stats = {"g": (10.0, 3), "r": (10.0, 3)}
    assert vs.apply_plan(plan_terms, stats) == []


def test_overlapping_unreconcilable_coverage_is_blocked():
    proposed = ["bench=A|spec=std", "bench=A|spec=firm"]
    received = vs.covered_cells(proposed, sorted(CELLS))
    status, plan = vs.reconcile(proposed, received, sorted(CELLS))
    assert status == "blocked"


def test_received_superset_leaves_nothing_new():
    received = vs.covered_cells(["bench=A", "bench=B"], sorted(CELLS))
    status, plan = vs.reconcile(["bench=A"], received, sorted(CELLS))
    assert status == "blocked"


def test_redundant_received_union_does_not_block_new_groups():
    # spec=std equals the union of the two std cross cells, all already known;
    # a fresh bench margin must still be mailable.
    received = vs.covered_cells(
        ["bench=A|spec=std", "bench=B|spec=std", "spec=std"], sorted(CELLS),
    )
    status, plan = vs.reconcile(["bench=B"], received, sorted(CELLS))
    assert status == "repartition"
    item = plan[0]
    assert item["subtract"] == ["bench=B|spec=std"]
    assert item["cells"] == {("B", "firm"), ("B", "soft")}


def test_plan_prefers_full_coverage_over_more_partial_groups():
    # Two overlapping margins plus a cross group; the disjoint partition that
    # covers every new cell wins even if another disjoint set has more terms.
    proposed = ["bench=A", "bench=B", "spec=firm"]
    received = vs.covered_cells(["bench=A|spec=std"], sorted(CELLS))
    status, plan = vs.reconcile(proposed, received, sorted(CELLS))
    assert status == "repartition"
    covered = set().union(*(item["cells"] for item in plan))
    new_cells = vs.covered_cells(proposed, sorted(CELLS)) - received
    assert covered == new_cells  # nothing new withheld


def test_reconcile_is_fast_on_realistic_universe():
    # Worst case over all three dimensions: 2 bench + 3 spec + 6 cross groups.
    import time
    proposed = ["bench=A", "bench=B", "spec=std", "spec=firm", "spec=soft"]
    proposed += [f"bench={b}|spec={s}" for b in ("A", "B") for s in ("std", "firm", "soft")]
    received = vs.covered_cells(["bench=A|spec=std", "spec=firm"], sorted(CELLS))
    start = time.perf_counter()
    status, plan = vs.reconcile(proposed, received, sorted(CELLS))
    assert time.perf_counter() - start < 1.0
    assert status in {"repartition", "blocked"}
    if status == "repartition":
        covered = set().union(*(item["cells"] for item in plan))
        assert covered.isdisjoint(received)

    # A prior dispatch sent "bench=A minus its std cell"; the remainder cells
    # count as received even though no canonical group key names them.
    first = vs.covered_cells(["bench=A"], sorted(CELLS)) - {("A", "std")}
    received = first | vs.covered_cells(["bench=B|spec=std"], sorted(CELLS))
    status, plan = vs.reconcile(["bench=A", "bench=B"], received, sorted(CELLS))
    terms = {item["term"] for item in plan}
    assert status == "repartition"
    by_term = {item["term"]: item for item in plan}
    # bench=A now only has its std cell left, carved out from the margin.
    a_term = next(term for term in by_term if term.startswith("bench=A~"))
    assert by_term[a_term]["cells"] == {("A", "std")}
    assert by_term["bench=B~bench=B|spec=std"]["cells"] == {("B", "firm"), ("B", "soft")}
    sent_cells = set().union(*(item["cells"] for item in plan))
    assert sent_cells.isdisjoint(received)

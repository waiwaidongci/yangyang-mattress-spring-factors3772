"""Safe split planning against a supplier's previously received groups.

When the same supplier has already received groups for the same factor report,
resending them would duplicate the disclosed residuals.  A group covers a set of
bench x spec cells (mattresses); cells are atomic, so whole sums of squares can
be added or subtracted without ever splitting a cell's residuals.  If the
received coverage can be carved out of the proposed groups this way, the report
is re-partitioned; the disjoint partition that keeps the most groups wins, and
only genuinely new cells are disclosed.  Otherwise nothing is sent.
"""
from itertools import combinations

from src.domain.vendor_groups import BENCH, CROSS, SPEC


def parse_key(group_key):
    """Return ``(bench, spec)`` components, with ``None`` for unused axes."""
    bench = None
    spec = None
    for part in group_key.split("|"):
        axis, value = part.split("=", 1)
        if axis == "bench":
            bench = value
        elif axis == "spec":
            spec = value
    return bench, spec


def covered_cells(group_keys, universe):
    """Expand canonical group keys into the bench/spec cells they cover."""
    cells = set()
    for key in group_keys:
        bench, spec = parse_key(key)
        for cell_bench, cell_spec in universe:
            if (bench is None or bench == cell_bench) and (spec is None or spec == cell_spec):
                cells.add((cell_bench, cell_spec))
    return cells


def _dimension(key):
    bench, spec = parse_key(key)
    if bench is not None and spec is not None:
        return CROSS
    if bench is not None:
        return BENCH
    return SPEC


def _cell_key(cell):
    return f"bench={cell[0]}|spec={cell[1]}"


def _subtraction_keys(overlap_cells):
    """Canonical groups whose union equals the overlap, finest cells last.

    A single-cell overlap is subtracted as its cross cell; a multi-cell overlap
    uses its cross cells directly so every subtraction stays atomic and exact.
    """
    return sorted(_cell_key(cell) for cell in overlap_cells)


def _candidate_terms(proposed_keys, received_cells, universe):
    """One tentative term per proposed group: direct, skipped, or carved out."""
    terms = []
    for key in sorted(proposed_keys):
        own = covered_cells([key], universe)
        overlap = own & received_cells
        fresh = own - received_cells
        if not fresh:
            continue  # whole group already disclosed
        if not overlap:
            terms.append({"term": key, "dimension": _dimension(key),
                          "add": [key], "subtract": [], "cells": fresh})
            continue
        subtract = _subtraction_keys(overlap)
        terms.append({
            "term": f"{key}~{'+'.join(subtract)}", "dimension": _dimension(key),
            "add": [key], "subtract": subtract, "cells": fresh,
        })
    return terms


def _disjoint(terms):
    seen = set()
    for item in terms:
        if seen & item["cells"]:
            return False
        seen |= item["cells"]
    return True


def reconcile(proposed_keys, received_cells, universe):
    """Plan a safe split for one report/supplier pair.

    ``received_cells`` is the set of bench/spec cells the supplier already holds
    (expanded from every prior dispatch, including custom carve-outs).

    Returns ``(status, plan)`` with plan items of
    ``{"term", "dimension", "add", "subtract", "cells"}``.
    """
    proposed_cells = covered_cells(proposed_keys, universe)
    new_cells = proposed_cells - received_cells
    if not received_cells & proposed_cells:
        return "fresh", _candidate_terms(proposed_keys, set(), universe)
    if not new_cells:
        return "blocked", []

    candidates = _candidate_terms(proposed_keys, received_cells, universe)
    if not candidates:
        return "blocked", []

    # Prefer plans that disclose every new cell, then the most groups, then the
    # fewest subtraction operations; all terms stay pairwise disjoint.
    best = None
    best_score = None
    for size in range(len(candidates), 0, -1):
        for subset in combinations(candidates, size):
            if not _disjoint(subset):
                continue
            covered = set().union(*(item["cells"] for item in subset))
            score = (
                len(covered),  # maximise disclosed cells first
                size,
                -sum(len(item["subtract"]) for item in subset),
            )
            if best_score is None or score > best_score:
                best_score, best = score, list(subset)
        # Once a subset of this size covers every new cell, smaller subsets
        # cannot beat it (they would disclose fewer cells).
        if best_score is not None and best_score[0] == len(new_cells):
            break
    if best is None:
        return "blocked", []
    return "repartition", sorted(best, key=lambda item: item["term"])


def apply_plan(plan, stats):
    """Resolve plan terms into dispatchable statistics.

    ``stats`` maps every referenced canonical key to ``(sum_squares, sheet_count)``;
    internal cell statistics are available even when a cell was not itself
    mailable as a cross group.  Returns ``[]`` when a remainder is non-positive.
    """
    resolved = []
    for item in plan:
        sum_squares = sum(stats[key][0] for key in item["add"])
        sheet_count = sum(stats[key][1] for key in item["add"])
        sum_squares -= sum(stats[key][0] for key in item["subtract"])
        sheet_count -= sum(stats[key][1] for key in item["subtract"])
        if sheet_count <= 0 or sum_squares < -1e-9:
            return []
        resolved.append({
            "term": item["term"], "dimension": item["dimension"],
            "sum_squares": max(sum_squares, 0.0), "sheet_count": sheet_count,
            "add": item["add"], "subtract": item["subtract"], "cells": item["cells"],
        })
    return resolved

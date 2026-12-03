"""Holdout residual grouping for supplier factor reports.

Each evaluated mattress contributes once.  Its six measurement-point residuals
(the standardized channels) are aggregated per group into a sum of squares, a
mattress count and a root-mean-square residual.  Groups may follow the
compression bench, the mattress specification, or their cross combination.
"""
from src.domain.algorithm import CHANNELS
from src.domain.numeric import number

# Grouping dimensions exposed to suppliers.
BENCH = "bench"
SPEC = "spec"
CROSS = "cross"
DIMENSIONS = (BENCH, SPEC, CROSS)
MIN_CROSS_SHEETS = 5


def group_label(dimension, bench, spec):
    """Stable, URL-safe key for a group within a dimension."""
    if dimension == BENCH:
        return f"bench={bench}"
    if dimension == SPEC:
        return f"spec={spec}"
    return f"bench={bench}|spec={spec}"


def _coordinates(row):
    bench = row.get("bench")
    spec = row.get("spec")
    if not bench or not spec:
        return None
    return str(bench), str(spec)


def residual_squares(row):
    """Squared six-point residual for one mattress, read from its report row."""
    return sum(float(row[f"residual_{channel}"]) ** 2 for channel in CHANNELS)


def build_groups(rows, dimension):
    """Aggregate holdout mattresses into the groups of one dimension.

    ``rows`` are the holdout residual rows stored on an approved run report.
    Mattresses missing bench/spec metadata cannot be attributed and are skipped.
    Cross groups with fewer than ``MIN_CROSS_SHEETS`` mattresses are withheld.
    """
    if dimension not in DIMENSIONS:
        raise ValueError(f"Unknown grouping dimension: {dimension}")
    accumulator = {}
    for row in rows:
        coordinates = _coordinates(row)
        if coordinates is None:
            continue
        bench, spec = coordinates
        if dimension == CROSS:
            key = group_label(CROSS, bench, spec)
        elif dimension == BENCH:
            key = group_label(BENCH, bench, None)
        else:
            key = group_label(SPEC, None, spec)
        aggregate = accumulator.setdefault(key, {
            "group_key": key, "dimension": dimension, "sum_squares": 0.0,
            "sheet_count": 0,
        })
        aggregate["sum_squares"] += residual_squares(row)
        aggregate["sheet_count"] += 1
    groups = []
    for aggregate in accumulator.values():
        if dimension == CROSS and aggregate["sheet_count"] < MIN_CROSS_SHEETS:
            continue
        points = aggregate["sheet_count"] * len(CHANNELS)
        aggregate["sum_squares"] = number(aggregate["sum_squares"])
        aggregate["rmse"] = number((aggregate["sum_squares"] / points) ** 0.5)
        groups.append(aggregate)
    groups.sort(key=lambda item: item["group_key"])
    return groups


def eligible_dimensions(rows):
    """Dimensions that yield at least one sendable group for the report."""
    return [dimension for dimension in DIMENSIONS if build_groups(rows, dimension)]

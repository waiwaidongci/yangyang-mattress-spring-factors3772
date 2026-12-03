"""Supplier residual-report planning, dispatch and read-back."""
from src.database import pool
from src.domain.algorithm import CHANNELS
from src.domain.numeric import number
from src.domain import vendor_groups, vendor_split
from src.enums import RunState, Verdict
from src.errors import Problem
from src.models import audit, dispatches, reviews, runs, suppliers


POINTS_PER_SHEET = len(CHANNELS)


def _approved_report(conn, run_id):
    run = runs.retrieve(conn, run_id)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    if run["state"] != RunState.SUCCEEDED:
        raise Problem(409, "run_not_complete", "Supplier reports require a successful run.")
    review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Supplier reports require reviewer approval.")
    rows = run["report"]["artifact"]["records"]
    if not any(row.get("bench") and row.get("spec") for row in rows):
        raise Problem(409, "grouping_metadata_missing",
                      "The holdout observations carry no bench/spec grouping metadata.")
    return run, rows


def _universe(rows):
    return sorted({(row["bench"], row["spec"]) for row in rows if row.get("bench") and row.get("spec")})


def _validate_dimensions(dimensions):
    chosen = [item for item in dict.fromkeys(dimensions)]
    unknown = [item for item in chosen if item not in vendor_groups.DIMENSIONS]
    if unknown:
        raise Problem(422, "unknown_dimension",
                      f"Dimensions must be chosen from: {', '.join(vendor_groups.DIMENSIONS)}.")
    return chosen


def _all_group_stats(rows):
    """Statistics for every canonical group, even ones below the cross limit.

    The internal map powers exact addition/subtraction: a cross cell may be
    subtracted from a bench margin even when cross groups were not requested or
    did not qualify for their own mailing.
    """
    stats = {}
    for dimension in vendor_groups.DIMENSIONS:
        for group in vendor_groups.build_groups(rows, dimension):
            stats[group["group_key"]] = group
    # Include sub-threshold cross cells so their sums are still subtractable.
    present = set(stats)
    for bench, spec in _universe(rows):
        key = vendor_groups.group_label(vendor_groups.CROSS, bench, spec)
        if key in present:
            continue
        cell_rows = [row for row in rows if row.get("bench") == bench and row.get("spec") == spec]
        sum_squares = sum(vendor_groups.residual_squares(row) for row in cell_rows)
        stats[key] = {
            "group_key": key, "dimension": vendor_groups.CROSS,
            "sum_squares": number(sum_squares), "sheet_count": len(cell_rows),
            "rmse": number((sum_squares / (len(cell_rows) * POINTS_PER_SHEET)) ** 0.5),
        }
    return stats


def _proposed_keys(rows, dimensions):
    keys = []
    for dimension in dimensions:
        for group in vendor_groups.build_groups(rows, dimension):
            keys.append(group["group_key"])
    return sorted(set(keys))


def _received_cells(ledger):
    cells = set()
    for entry in ledger:
        for group in entry["groups"]:
            cells.update(tuple(cell) for cell in group["cells"])
    return cells


def _plan(rows, dimensions, ledger):
    universe = _universe(rows)
    stats = _all_group_stats(rows)
    proposed_keys = _proposed_keys(rows, dimensions)
    if not proposed_keys:
        raise Problem(422, "no_sendable_group",
                      "No group reached the minimum support; cross groups need five mattresses.")
    status, terms = vendor_split.reconcile(
        proposed_keys, _received_cells(ledger), universe,
    )
    if status == "blocked":
        return status, [], stats, proposed_keys, universe
    stat_pairs = {key: (group["sum_squares"], group["sheet_count"]) for key, group in stats.items()}
    rendered = _render_terms(terms, stat_pairs)
    if not rendered:
        return "blocked", [], stats, proposed_keys, universe
    return status, rendered, stats, proposed_keys, universe


def plan(run_id, supplier_id, dimensions):
    """Preview what would be sent without writing a dispatch ledger row."""
    dimensions = _validate_dimensions(dimensions)
    with pool.connection() as conn:
        _supplier_or_404(conn, supplier_id)
        _run, rows = _approved_report(conn, run_id)
        ledger = dispatches.ledger_for_report(conn, run_id, supplier_id)

    status, rendered, stats, proposed_keys, universe = _plan(rows, dimensions, ledger)
    return {
        "run_id": run_id, "supplier_id": supplier_id, "plan_status": status,
        "universe": [list(cell) for cell in universe],
        "received_coverage": sorted(_received_cells(ledger)),
        "proposed": [stats[key] for key in proposed_keys], "plan": rendered,
    }


def dispatch(run_id, data, actor_id, request_key):
    if request_key is None:
        raise Problem(422, "request_key_required",
                      "An Idempotency-Key is required so retries never create a second send.")
    dimensions = _validate_dimensions(data.dimensions)
    with pool.connection() as conn:
        _supplier_or_404(conn, data.supplier_id)
        _run, rows = _approved_report(conn, run_id)
        # Serialize concurrent posts for one report/supplier pair.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                     (f"dispatch:{run_id}:{data.supplier_id}",))
        existing = dispatches.by_request_key(conn, data.supplier_id, request_key)
        if existing is not None:
            # Retry: return the original send, no new ledger entry.
            audit.record(conn, actor_id, "supplier_dispatch.replayed", existing["id"],
                         {"run_id": str(run_id)})
            return existing, False
        ledger = dispatches.ledger_for_report(conn, run_id, data.supplier_id)
        status, rendered, _stats, _keys, _universe = _plan(rows, dimensions, ledger)
        if status == "blocked":
            raise Problem(409, "dispatch_unsafe",
                          "The proposed groups cannot be split from coverage already received; nothing was sent.")
        saved, created = dispatches.insert(
            conn, run_id, data.supplier_id, actor_id, request_key, rendered, status,
        )
        if created:
            audit.record(conn, actor_id, "supplier_dispatch.sent", saved["id"],
                         {"run_id": str(run_id), "plan_status": status, "groups": len(rendered)})
        return saved, created


def readback(run_id, supplier_id):
    """Re-read every send of this report to this supplier in posting order."""
    with pool.connection() as conn:
        _supplier_or_404(conn, supplier_id)
        if runs.retrieve(conn, run_id) is None:
            raise Problem(404, "run_missing", "Run was not found.")
        ledger = dispatches.ledger_for_report(conn, run_id, supplier_id)
    return {
        "run_id": run_id, "supplier_id": supplier_id,
        "send_count": len(ledger),
        "sends": [
            {
                "dispatch_id": entry["id"], "posted_at": entry["created_at"],
                "plan_status": entry["plan_status"], "request_key": entry["request_key"],
                "group_count": entry["group_count"], "sheet_total": entry["sheet_total"],
                "groups": entry["groups"],
            }
            for entry in ledger
        ],
    }


def readback_one(dispatch_id):
    with pool.connection() as conn:
        entry = dispatches.retrieve(conn, dispatch_id)
    if entry is None:
        raise Problem(404, "dispatch_missing", "Supplier dispatch was not found.")
    return entry


def _render_terms(terms, stat_pairs):
    resolved = vendor_split.apply_plan(terms, stat_pairs)
    rendered = []
    for item in resolved:
        points = item["sheet_count"] * POINTS_PER_SHEET
        if points <= 0:
            return []
        rendered.append({
            "term": item["term"], "dimension": item["dimension"],
            "label": _label(item),
            "group_key": item["term"] if not item["subtract"] else None,
            "sum_squares": number(item["sum_squares"]),
            "sheet_count": item["sheet_count"], "points": points,
            "rmse": number((item["sum_squares"] / points) ** 0.5),
            "add": item["add"], "subtract": item["subtract"],
            "cells": [list(cell) for cell in sorted(item["cells"])],
        })
    rendered.sort(key=lambda group: (group["dimension"], group["term"]))
    return rendered


def _label(item):
    if not item["subtract"]:
        return item["term"]
    return f"{item['add'][0]} minus {' + '.join(item['subtract'])}"


def _supplier_or_404(conn, supplier_id):
    supplier = suppliers.by_id(conn, supplier_id)
    if supplier is None or not supplier["active"]:
        raise Problem(404, "supplier_missing", "Supplier was not found.")
    return supplier


def register_supplier(data, actor_id):
    with pool.connection() as conn:
        item, created = suppliers.insert(conn, data.code, data.name)
        if not created and item["name"] != data.name:
            raise Problem(409, "supplier_code_conflict", "That code already identifies another supplier.")
        if created:
            audit.record(conn, actor_id, "supplier.registered", item["id"], {"code": item["code"]})
    return item, created


def list_suppliers(limit, offset):
    with pool.connection() as conn:
        return suppliers.latest(conn, limit, offset)

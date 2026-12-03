"""HTTP-level tests for the supplier report API with auth dependencies overridden."""
from uuid import uuid4

import pytest
from contextlib import asynccontextmanager
from fastapi.testclient import TestClient

from src.app import app
from src.domain.algorithm import CHANNELS
from src.domain.fixture import sample_rows
from src.enums import Role
from src.principal import current_user
from src.routes import suppliers as suppliers_route
from src.services import suppliers as service
from src import cache


# Avoid opening the real PostgreSQL/Redis connections for these tests.
@asynccontextmanager
async def _test_lifespan(_app):
    yield


REVIEWER = {"id": uuid4(), "username": "reviewer", "role": Role.REVIEWER}
ANALYST = {"id": uuid4(), "username": "analyst", "role": Role.ANALYST}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app.router, "lifespan_context", _test_lifespan)
    monkeypatch.setattr(cache, "write_allowed", lambda *a, **k: True)
    monkeypatch.setattr(suppliers_route, "write_allowed", lambda *a, **k: True)
    run_id = uuid4()
    supplier_id = uuid4()
    rows = _holdout_rows()

    monkeypatch.setattr(service, "pool", type("StubPool", (), {"connection": staticmethod(lambda: _FakeCtx())})())
    monkeypatch.setattr(service.runs, "retrieve",
                        lambda conn, rid, lock=False: {
                            "id": rid, "state": "succeeded",
                            "report": {"artifact": {"records": rows}, "dataset_sha256": "0" * 64},
                        } if rid == run_id else None)
    monkeypatch.setattr(service.reviews, "retrieve", lambda conn, rid: {"verdict": "approve"})
    monkeypatch.setattr(service.suppliers, "by_id",
                        lambda conn, sid: {"id": sid, "code": "s1", "name": "One", "active": True,
                                           "created_at": None} if sid == supplier_id else None)
    monkeypatch.setattr(service.audit, "record", lambda *a, **k: None)

    state = {"dispatches": []}
    monkeypatch.setattr(service.dispatches, "ledger_for_report",
                        lambda conn, rid, sid: [e for e in state["dispatches"]
                                                if e["run_id"] == rid and e["supplier_id"] == sid])
    monkeypatch.setattr(service.dispatches, "by_request_key",
                        lambda conn, sid, key: next(
                            (e for e in state["dispatches"]
                             if e["supplier_id"] == sid and e["request_key"] == key), None))
    monkeypatch.setattr(service.dispatches, "insert", _make_insert(state))
    monkeypatch.setattr(service.dispatches, "retrieve",
                        lambda conn, did: next((e for e in state["dispatches"] if e["id"] == did), None))

    def identity(user):
        app.dependency_overrides[current_user] = lambda: user
        return user

    with TestClient(app) as test_client:
        yield test_client, identity, run_id, supplier_id, state
    app.dependency_overrides.clear()


class _FakeCtx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, args=()):
        class _Result:
            def fetchone(self_inner):
                return None
        return _Result()


def _make_insert(state):
    def insert(conn, rid, sid, actor, key, groups, plan_status):
        for entry in state["dispatches"]:
            if entry["supplier_id"] == sid and entry["request_key"] == key:
                return entry, False
        entry = {
            "id": uuid4(), "run_id": rid, "supplier_id": sid, "created_by": actor,
            "request_key": key, "groups": groups, "group_count": len(groups),
            "sheet_total": sum(g["sheet_count"] for g in groups),
            "plan_status": plan_status, "created_at": "2026-12-02T00:00:00Z",
        }
        state["dispatches"].append(entry)
        return entry, True
    return insert


def _holdout_rows():
    import numpy as np
    rows = sample_rows()
    mask = np.arange(len(rows)) % 5 == 1
    holdout = [row for row, take in zip(rows, mask) if take]
    rng = np.random.default_rng(11)
    for row in holdout:
        for channel in CHANNELS:
            row[f"residual_{channel}"] = float(rng.normal(0, 0.3))
        row["residual_z"] = row[f"residual_{CHANNELS[0]}"]
        row["worst_channel"] = CHANNELS[0]
        row["review"] = False
        row["factor_1"] = 0.1
        row["factor_2"] = 0.1
        row["noise_adjusted_residual"] = 0.2
    return holdout


def test_plan_requires_authentication(client):
    test_client, _identity, run_id, supplier_id, _state = client
    response = test_client.get(
        f"/api/runs/{run_id}/supplier-report/plan",
        params={"supplier_id": supplier_id, "dimensions": "bench"},
    )
    assert response.status_code == 401


def test_dispatch_requires_reviewer_role(client):
    test_client, identity, run_id, supplier_id, _state = client
    identity(ANALYST)
    response = test_client.post(
        f"/api/runs/{run_id}/supplier-report/dispatches",
        json={"supplier_id": str(supplier_id), "dimensions": ["bench"]},
        headers={"Idempotency-Key": "k1"},
    )
    assert response.status_code == 403


def test_full_dispatch_and_readback_flow(client):
    test_client, identity, run_id, supplier_id, state = client
    identity(REVIEWER)

    preview = test_client.get(
        f"/api/runs/{run_id}/supplier-report/plan",
        params={"supplier_id": supplier_id, "dimensions": "bench,cross"},
    )
    assert preview.status_code == 200
    body = preview.json()
    assert body["plan_status"] == "fresh"
    assert {g["group_key"] for g in body["plan"]} >= {"bench=A", "bench=B"}

    # Missing idempotency key is rejected.
    no_key = test_client.post(
        f"/api/runs/{run_id}/supplier-report/dispatches",
        json={"supplier_id": str(supplier_id), "dimensions": ["bench"]},
    )
    assert no_key.status_code == 422

    sent = test_client.post(
        f"/api/runs/{run_id}/supplier-report/dispatches",
        json={"supplier_id": str(supplier_id), "dimensions": ["bench"]},
        headers={"Idempotency-Key": "send-1"},
    )
    assert sent.status_code == 202
    dispatch_id = sent.json()["id"]
    assert sent.json()["group_count"] == 2

    # Retry with the same key returns the identical send and creates no new row.
    retry = test_client.post(
        f"/api/runs/{run_id}/supplier-report/dispatches",
        json={"supplier_id": str(supplier_id), "dimensions": ["bench"]},
        headers={"Idempotency-Key": "send-1"},
    )
    assert retry.status_code == 202
    assert retry.json()["id"] == dispatch_id
    assert len(state["dispatches"]) == 1

    # The identical coverage cannot be mailed again under a new key.
    duplicate = test_client.post(
        f"/api/runs/{run_id}/supplier-report/dispatches",
        json={"supplier_id": str(supplier_id), "dimensions": ["bench"]},
        headers={"Idempotency-Key": "send-2"},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "dispatch_unsafe"

    # Read-back follows posting order and carries the sent ranges and residuals.
    readback = test_client.get(
        f"/api/runs/{run_id}/supplier-report/dispatches",
        params={"supplier_id": supplier_id},
    )
    assert readback.status_code == 200
    payload = readback.json()
    assert payload["send_count"] == 1
    snapshot = payload["sends"][0]
    assert snapshot["dispatch_id"] == dispatch_id
    for group in snapshot["groups"]:
        assert {"term", "sum_squares", "sheet_count", "rmse", "cells", "add", "subtract"} <= set(group)

    one = test_client.get(f"/api/supplier-dispatches/{dispatch_id}")
    assert one.status_code == 200 and one.json()["id"] == dispatch_id


def test_unknown_supplier_returns_404(client):
    test_client, identity, run_id, _supplier_id, _state = client
    identity(REVIEWER)
    response = test_client.get(
        f"/api/runs/{run_id}/supplier-report/plan",
        params={"supplier_id": uuid4(), "dimensions": "bench"},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "supplier_missing"


def test_supplier_registration_requires_reviewer(client, monkeypatch):
    test_client, identity, _run_id, _supplier_id, _state = client
    created = {}

    def fake_register(data, actor_id):
        created["code"] = data.code
        return {"id": uuid4(), "code": data.code, "name": data.name, "active": True,
                "created_at": "2026-12-02T00:00:00Z"}, True

    monkeypatch.setattr(service, "register_supplier", fake_register)

    identity(ANALYST)
    denied = test_client.post("/api/suppliers", json={"code": "sup-9", "name": "Nine Co"})
    assert denied.status_code == 403

    identity(REVIEWER)
    ok = test_client.post("/api/suppliers", json={"code": "sup-9", "name": "Nine Co"})
    assert ok.status_code == 201 and ok.json()["code"] == "sup-9"
    assert created["code"] == "sup-9"


def test_plan_without_grouping_metadata_is_conflict(client, monkeypatch):
    test_client, identity, run_id, supplier_id, _state = client
    identity(REVIEWER)
    bare_rows = [{
        "id": "m1", "bench": None, "spec": None,
        **{f"residual_{c}": 0.1 for c in CHANNELS},
    }]
    monkeypatch.setattr(service.runs, "retrieve",
                        lambda conn, rid, lock=False: {
                            "id": rid, "state": "succeeded",
                            "report": {"artifact": {"records": bare_rows}, "dataset_sha256": "0" * 64},
                        })
    response = test_client.get(
        f"/api/runs/{run_id}/supplier-report/plan",
        params={"supplier_id": supplier_id, "dimensions": "bench"},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "grouping_metadata_missing"

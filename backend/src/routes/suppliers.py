from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.errors import Problem
from src.enums import Role
from src.principal import current_user, require
from src.schemas.suppliers import (
    DispatchInput, DispatchItem, PlanPreview, SupplierInput, SupplierItem,
    SupplierReadback,
)
from src.services import suppliers


router = APIRouter(tags=["Supplier residual reports"])


@router.get("/suppliers", response_model=list[SupplierItem])
def list_suppliers(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return suppliers.list_suppliers(limit, offset)


@router.post("/suppliers", response_model=SupplierItem, status_code=201)
def register_supplier(
    data: SupplierInput,
    user=Depends(require(Role.REVIEWER)),
):
    if not write_allowed(f"supplier:{user['id']}", 20):
        raise Problem(429, "supplier_limited", "Supplier quota reached.")
    item, _created = suppliers.register_supplier(data, user["id"])
    return item


@router.get("/runs/{run_id}/supplier-report/plan", response_model=PlanPreview)
def preview_plan(
    run_id: UUID,
    supplier_id: UUID,
    dimensions: Annotated[str, Query(description="Comma-separated: bench,spec,cross")],
    _user=Depends(current_user),
):
    selected = [part.strip() for part in dimensions.split(",") if part.strip()]
    return suppliers.plan(run_id, supplier_id, selected)


@router.post("/runs/{run_id}/supplier-report/dispatches", response_model=DispatchItem, status_code=202)
def send_dispatch(
    run_id: UUID,
    data: DispatchInput,
    user=Depends(require(Role.REVIEWER)),
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
):
    if not write_allowed(f"dispatch:{user['id']}", 30):
        raise Problem(429, "dispatch_limited", "Dispatch quota reached.")
    item, _created = suppliers.dispatch(run_id, data, user["id"], key)
    return item


@router.get("/runs/{run_id}/supplier-report/dispatches", response_model=SupplierReadback)
def read_report(
    run_id: UUID,
    supplier_id: UUID,
    _user=Depends(current_user),
):
    """Read back the ranges and residuals actually sent, by posting order."""
    return suppliers.readback(run_id, supplier_id)


@router.get("/supplier-dispatches/{dispatch_id}", response_model=DispatchItem)
def read_dispatch(dispatch_id: UUID, _user=Depends(current_user)):
    return suppliers.readback_one(dispatch_id)

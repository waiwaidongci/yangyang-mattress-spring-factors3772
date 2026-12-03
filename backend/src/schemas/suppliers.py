from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.domain.vendor_groups import DIMENSIONS


class SupplierInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(min_length=2, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=2, max_length=120)


class SupplierItem(BaseModel):
    id: UUID
    code: str
    name: str
    active: bool
    created_at: datetime


class DispatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    supplier_id: UUID
    dimensions: list[str] = Field(min_length=1, max_length=len(DIMENSIONS))

    @field_validator("dimensions")
    @classmethod
    def _valid_dimensions(cls, value):
        chosen = [item.strip() for item in value]
        if len(set(chosen)) != len(chosen):
            raise ValueError("Grouping dimensions must not repeat.")
        unknown = [item for item in chosen if item not in DIMENSIONS]
        if unknown:
            raise ValueError(f"Dimensions must be chosen from: {', '.join(DIMENSIONS)}.")
        return chosen


class DispatchGroup(BaseModel):
    term: str
    dimension: str
    label: str
    group_key: str | None = None
    sum_squares: float
    sheet_count: int
    points: int
    rmse: float
    add: list[str]
    subtract: list[str]
    cells: list[list[str]]


class GroupStat(BaseModel):
    group_key: str
    dimension: str
    sum_squares: float
    sheet_count: int
    rmse: float


class DispatchItem(BaseModel):
    id: UUID
    run_id: UUID
    supplier_id: UUID
    request_key: str
    plan_status: str
    group_count: int
    sheet_total: int
    groups: list[DispatchGroup]
    created_at: datetime


class PlanPreview(BaseModel):
    run_id: UUID
    supplier_id: UUID
    plan_status: str
    universe: list[list[str]]
    received_coverage: list[list[str]]
    proposed: list[GroupStat]
    plan: list[DispatchGroup]


class DispatchSend(BaseModel):
    dispatch_id: UUID
    posted_at: datetime
    plan_status: str
    request_key: str
    group_count: int
    sheet_total: int
    groups: list[DispatchGroup]


class SupplierReadback(BaseModel):
    run_id: UUID
    supplier_id: UUID
    send_count: int
    sends: list[DispatchSend]

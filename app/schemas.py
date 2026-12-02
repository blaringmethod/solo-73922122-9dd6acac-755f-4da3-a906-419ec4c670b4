"""API 请求与响应模型（同时用于 /docs 的 OpenAPI 展示）。"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .demo_data import DEMO_TRIAL_PAYLOAD
from .grid import cell_code, parse_cell

Mode = Literal["old", "new", "direct"]


def _normalize_cell_list(value: object) -> list[str]:
    """把任意支持的格坐标写法归一为按行主序排序、去重的 ``"A1"`` 列表。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("格坐标必须是列表，例如 [\"A1\", \"B2\"]")
    indices = sorted({parse_cell(item) for item in value})
    return [cell_code(i) for i in indices]


class OrderIn(BaseModel):
    """一份印单：必遮格与必留格；其余格不限。"""

    ref: Optional[str] = Field(
        default=None, max_length=40, description="印单编号（可选），如 D1 / O-01"
    )
    name: Optional[str] = Field(default=None, max_length=80, description="印单名称（可选）")
    must_mask: list[str] = Field(
        default_factory=list,
        description="必遮格：遮盖版必须全部遮住，坐标 A1–H8（也接受 0–63 索引或 [行,列]）",
        examples=[["A1", "A2", "B1", "B2"]],
    )
    must_keep: list[str] = Field(
        default_factory=list,
        description="必留格：遮盖版必须避开，坐标写法同 must_mask",
        examples=[["C4", "D4"]],
    )

    @field_validator("must_mask", "must_keep", mode="before")
    @classmethod
    def _normalize_cells(cls, value: object) -> list[str]:
        return _normalize_cell_list(value)

    @model_validator(mode="after")
    def _reject_same_cell_both(self) -> "OrderIn":
        overlap = sorted(set(self.must_mask) & set(self.must_keep), key=parse_cell)
        if overlap:
            cells = "、".join(overlap)
            label = self.ref or self.name or "未命名印单"
            raise ValueError(
                f"印单 {label} 存在同一格既必遮又必留（{cells}），同一格不能同时要求遮盖与保留，本次试算退回"
            )
        return self


class TrialCreate(BaseModel):
    """一次合版试算：1–14 份印单。"""

    note: Optional[str] = Field(default=None, max_length=200, description="试算备注（可选）")
    orders: list[OrderIn] = Field(
        min_length=1,
        max_length=14,
        description="本次交算的印单列表，最多 14 份",
    )

    model_config = ConfigDict(
        json_schema_extra={"example": DEMO_TRIAL_PAYLOAD},
    )


class PlateCreate(BaseModel):
    """登记一张车间已制好的遮盖版（入账后即成为后续试算可用的旧版）。"""

    mask: list[str] = Field(
        min_length=1,
        max_length=64,
        description="该版实际遮盖的格集合（1–64 格）",
        examples=[["A3", "B3", "C3", "D3", "E3"]],
    )
    code: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=32,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_\-]*$",
        description=(
            "版号（可选）；不传则自动领 B 系列号：从原本要发的 B0001、B0002… 起，"
            "取第一个未被占用的号，自动跳过已手填占用的版号。传入的版号若已存在则返回 409"
        ),
        examples=["B0003"],
    )
    note: Optional[str] = Field(default=None, max_length=200, description="版备注（可选）")

    @field_validator("mask", mode="before")
    @classmethod
    def _normalize_mask(cls, value: object) -> list[str]:
        return _normalize_cell_list(value)


class RegisterSlotBody(BaseModel):
    """把试算建议的某张新制版登记入账时的可选覆盖信息。"""

    code: Optional[str] = Field(default=None, max_length=32, pattern=r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
    note: Optional[str] = Field(default=None, max_length=200)


# ---------- 响应模型 ----------


class OrderBriefOut(BaseModel):
    order_index: int
    order_ref: Optional[str] = None
    order_name: Optional[str] = None


class AssignmentOut(BaseModel):
    order_index: int
    order_ref: Optional[str] = None
    order_name: Optional[str] = None
    mode: Mode = Field(description="old=复用旧版；new=使用本次新制版；direct=无必遮格直印")
    plate_id: Optional[int] = None
    plate_code: Optional[str] = None
    mask_cells: list[str] = Field(default_factory=list, description="所用版的遮格（旧版为其完整遮法）")
    required_mask: list[str] = Field(default_factory=list)
    required_keep: list[str] = Field(default_factory=list)
    new_plate_no: Optional[int] = Field(default=None, description="mode=new 时对应 new_plates[].no")
    compatible_plate_codes: list[str] = Field(default_factory=list, description="所有兼容旧版号（供核对）")
    detail: str = ""


class NewPlateOut(BaseModel):
    no: int
    mask_cells: list[str]
    mask_cell_count: int
    orders: list[OrderBriefOut]


class OldPlateOut(BaseModel):
    plate_id: int
    code: str
    mask_cells: list[str]
    note: str = ""
    serves: list[OrderBriefOut] = Field(default_factory=list)


class TrialOut(BaseModel):
    trial_id: int
    parent_trial_id: Optional[int] = None
    created_at: str
    note: Optional[str] = None
    order_count: int
    existing_plate_count: int
    new_plate_count: int
    old_plate_served_count: int
    direct_count: int
    optimal: bool
    algorithm: str
    max_orders_per_trial: int
    summary: str
    assignments: list[AssignmentOut]
    new_plates: list[NewPlateOut]
    old_plates_used: list[OldPlateOut]


class PlateOut(BaseModel):
    id: int
    code: str
    mask_cells: list[str]
    note: str
    source_trial_id: Optional[int] = None
    created_at: str


class TrialSummaryOut(BaseModel):
    trial_id: int
    parent_trial_id: Optional[int] = None
    created_at: str
    order_count: int
    new_plate_count: int
    summary: str | None = None


class HealthOut(BaseModel):
    status: str
    service: str
    grid_size: int
    cell_count: int
    plate_count: int
    trial_count: int

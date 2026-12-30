"""通用 DTO：错误体、分页元信息、响应通用字段（架构文档 §5.4）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    """接口层基类：未知字段一律报错，避免前端拼错字段被静默吞掉。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


#: 变更操作类型（§5.4 `FieldChange.operation`）。
ChangeOperation = Literal["set", "append", "replace", "clear"]


class FieldChange(BaseModel):
    """FR-2.5：单个字段的「变更前 / 变更后」。"""

    model_config = ConfigDict(extra="allow")

    field: str
    before: Any | None = None
    after: Any | None = None
    operation: ChangeOperation = "set"


class DiffReport(BaseModel):
    """FR-2.5 的差异报告（§5.4）。

    `changes` 是规范化视图；`field_diffs` 保留服务层的完整明细
    （含 `status` / `edit_distance` / `similarity`），供对比视图并排渲染。
    """

    model_config = ConfigDict(extra="allow")

    key: str
    changes: list[FieldChange] = Field(default_factory=list)
    field_diffs: list[dict[str, Any]] = Field(default_factory=list)


class ErrorBody(BaseModel):
    """对外错误体。`target` 由接口层注入（领域异常本身不含该字段）。"""

    model_config = ConfigDict(extra="allow")

    status: Literal["error"] = "error"
    code: str
    message: str
    target: str | None = None
    field: str | None = None
    value: Any | None = None
    hint: str | None = None
    request_id: str | None = None


class PageMeta(BaseModel):
    """分页元信息（与 `query_engine.Page.to_dict()` 同形）。"""

    model_config = ConfigDict(extra="forbid")

    hits: int
    page: int
    page_size: int
    pages: int
    truncated: bool


class LayoutInfo(BaseModel):
    """文件排版外观，用于「写回后逐字节一致」的可视化证明。"""

    model_config = ConfigDict(extra="allow")

    compact: bool
    indent: str
    indent_label: str
    newline: str
    trailing_newline: bool
    encoding: str
    bom: bool


class DatasetOverview(BaseModel):
    """`GET /api/datasets` 的单项。"""

    model_config = ConfigDict(extra="allow")

    target: str
    module: str
    label: str
    filename: str
    bytes: int
    top_level: str
    locate: str
    unique_key: str | None = None
    records: int
    fields: int
    categories: dict[str, int] = Field(default_factory=dict)
    layout: LayoutInfo | None = None
    sha256: str | None = None
    mtime: str | None = None
    priority: int | None = None
    status: str | None = None
    index: dict[str, Any] | None = None


class ModuleInfo(BaseModel):
    """`GET /api/modules` 的单项（模块 × 功能划分的可程序化视图，需求文档 §4.1）。"""

    model_config = ConfigDict(extra="allow")

    target: str
    label: str
    priority: int
    status: str
    dataset: str
    filename: str
    top_level: str
    locate: str
    unique_key: str | None = None
    record_count: int
    field_names: list[str] = Field(default_factory=list)
    shapes: list[dict[str, Any]] = Field(default_factory=list)
    set_fields: list[str] = Field(default_factory=list)
    category_axis: dict[str, Any] | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    labels_by_category: dict[str, dict[str, str]] = Field(default_factory=dict)
    module_specific: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)


class WarningItem(BaseModel):
    """告警项。服务层用「`W_*: 描述`」字符串，这里解析成结构化形状。"""

    model_config = ConfigDict(extra="allow")

    code: str
    message: str
    raw: str = ""

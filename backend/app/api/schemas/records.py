"""记录写操作 DTO（FR-1 新增 / FR-2 修改，架构文档 §7.1.2）。

字段与 `services.add_record.AddRequest` / `services.update_record.UpdateRequest`
一一对应；`target` 走路径参数，不在请求体里。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from .common import StrictModel

#: 插入位置（`services.add_record.POSITION_*`）。
Position = Literal["append", "prepend"]

#: 主键冲突策略（`services.add_record` 的 `on_duplicate`，架构文档 §7.1 端点表）。
OnDuplicate = Literal["error", "skip", "replace"]


class RecordCreateRequest(StrictModel):
    """`POST /api/datasets/{target}/records`（FR-1.1~FR-1.8）。"""

    record: dict[str, Any]
    category: str | None = None
    position: Position = "append"
    index: int | None = Field(default=None, ge=0)
    on_duplicate: OnDuplicate = "error"
    dry_run: bool = False
    backup: bool = True


class RecordValidateRequest(StrictModel):
    """`POST /api/datasets/{target}/records:validate`（FR-1.6 只校验不落盘）。

    等价于 `RecordCreateRequest` + `dry_run=True`，但语义上更明确。
    """

    record: dict[str, Any]
    category: str | None = None
    on_duplicate: OnDuplicate = "error"


class RecordPatchRequest(StrictModel):
    """`PATCH /api/datasets/{target}/records/{key}`（FR-2.1~FR-2.6）。"""

    patch: dict[str, Any]
    category: str | None = None
    replace: bool = False
    new_key: str | None = None
    new_category: str | None = None
    dry_run: bool = False
    backup: bool = True


class RollbackRequest(StrictModel):
    """`POST /api/datasets/{target}/records/{key}:rollback`。

    两份文档对该端点都只写了「从备份回滚指定条目版本」，未定义独立 FR；而
    `json_store.restore` 的粒度是**整份文件**（架构文档 §9.3）。因此这里按
    「整份文件恢复」实现，并用 `backup_id` 显式表达「恢复到哪一份备份」。
    """

    backup_id: str | None = None
    dry_run: bool = False


__all__ = [
    "OnDuplicate",
    "Position",
    "RecordCreateRequest",
    "RecordPatchRequest",
    "RecordValidateRequest",
    "RollbackRequest",
]

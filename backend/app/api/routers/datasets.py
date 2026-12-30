"""数据集 / 模块清单 / schema / 备份（架构文档 §7.1 端点表的前两行、schema 行与备份两行）。

本路由是**前端唯一的模块元数据来源**（架构文档 §4.6）：模块的定位键、元素结构、
分类轴、标签偏移全部由适配器给出，前端不做 `if (target === 'tongue')` 分支。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ...domain import query_engine
from ...domain.models import MODELS
from ...domain.modules import MODULES
from ...infra import config
from ...services import query_records
from ..deps import Context
from ..schemas.records import RollbackRequest

router = APIRouter(prefix="/api", tags=["datasets"])


def _index_entry(status: dict[str, Any], key: str) -> dict[str, Any] | None:
    datasets = status.get("datasets") or {}
    entry = datasets.get(key)
    return entry if isinstance(entry, dict) else None


def _module_summary(target: str) -> dict[str, Any]:
    """`GET /api/modules` 的单项：把适配器的声明照原样展开。"""
    adapter = MODULES[target]
    model = adapter.model
    axis = adapter.category_axis
    return {
        "target": adapter.target,
        "label": model.label or adapter.target,
        "priority": adapter.priority,
        "status": adapter.status,
        "dataset": adapter.dataset,
        "filename": model.filename,
        "top_level": model.top_level,
        "locate": adapter.locate,
        "unique_key": model.unique_key,
        "record_count": model.record_count,
        "field_names": list(model.field_names),
        "shapes": [
            {
                "shape_id": shape.shape_id,
                "applies_to": list(shape.applies_to),
                "key_field": shape.key_field,
                "required": list(shape.required),
                "compare_fields": list(shape.compare_fields),
            }
            for shape in adapter.shapes
        ],
        "set_fields": list(adapter.set_fields),
        "category_axis": (
            {
                "field": axis.field,
                "ordered": list(axis.ordered),
                "labels": {key: axis.label_of(key) for key in axis.ordered},
            }
            if axis
            else None
        ),
        "labels": adapter.label_map_for(axis.ordered[0] if axis and axis.ordered else None),
        "labels_by_category": (
            {key: adapter.label_map_for(key) for key in axis.ordered} if axis else {}
        ),
        "module_specific": list(adapter.module_specific),
        "pending": list(adapter.pending),
    }


@router.get("/datasets")
def list_datasets(context: Context) -> dict[str, Any]:
    """数据集概览：条目数、字段数、顶层结构、文件体积、排版、索引状态。"""
    status = context.index_status()
    items: list[dict[str, Any]] = []
    for model in MODELS.values():
        adapter = MODULES.get(model.key)
        describe = context.store.describe(model)
        items.append(
            {
                "target": model.key,
                "module": adapter.target if adapter else model.key,
                "label": model.label or model.key,
                "filename": model.filename,
                "bytes": describe["bytes"],
                "top_level": describe["top_level"],
                "locate": adapter.locate if adapter else "single",
                "unique_key": model.unique_key,
                "records": describe["records"],
                "fields": len(model.field_names),
                "categories": describe["categories"],
                "layout": describe["layout"],
                "sha256": describe["sha256"],
                "mtime": describe["mtime"],
                "priority": adapter.priority if adapter else None,
                "status": adapter.status if adapter else None,
                "index": _index_entry(status, model.key),
            }
        )
    return {"status": "ok", "count": len(items), "index": status, "items": items}


@router.get("/modules")
def list_modules() -> dict[str, Any]:
    """模块清单（需求文档 §4.1「模块 × 功能划分」的可程序化视图）。

    附带 `operators`：前端条件树构建器的操作符清单，避免在前端硬编码枚举
    （架构文档 §4.6 与需求文档 §4.4.1）。
    """
    items = [_module_summary(key) for key in MODULES]
    items.sort(key=lambda item: (item["priority"], item["target"]))
    return {
        "status": "ok",
        "count": len(items),
        "operators": query_engine.operator_catalog(),
        "items": items,
    }


@router.get("/datasets/{target}/schema")
def dataset_schema(target: str, context: Context) -> dict[str, Any]:
    """字段清单、必填（按结构）、枚举值、唯一键、`set_fields`、分类轴。

    与 `GET /api/modules` 的区别：这里按**元素结构**展开字段集合与标签，
    是前端「新增 / 修改表单随结构切换字段」的唯一依据（沿 `locate_key` 定位字段）。
    """
    catalog = query_records.field_catalog(context, target)
    model = context.model(target)
    describe = context.store.describe(model)
    catalog["layout"] = describe["layout"]
    catalog["shape"] = {
        "top_level": model.top_level,
        "locate": catalog["locate"],
        "unique_key": model.unique_key,
        "record_count": describe["records"],
        "element_names": [shape["shape_id"] for shape in catalog["shapes"]],
    }
    return catalog


@router.get("/datasets/{target}/backups")
def list_backups(target: str, context: Context) -> dict[str, Any]:
    """备份列表（需求文档 §8.8）。"""
    model = context.model(target)
    items = context.store.list_backups(model)
    return {
        "status": "ok",
        "target": model.key,
        "count": len(items),
        "keep": config.BACKUP_KEEP,
        "directory": str(context.store.backup_dir()),
        "items": items,
    }


@router.post("/datasets/{target}/backups/{backup_id}:restore")
def restore_backup(
    target: str, backup_id: str, context: Context, body: RollbackRequest | None = None
) -> dict[str, Any]:
    """从备份恢复**整份文件**（架构文档 §9.3）。

    恢复粒度是文件而不是条目，这是 `json_store.restore` 的真实能力；条目级回滚
    见 `POST /api/datasets/{target}/records/{key}:rollback`，两者语义一致。
    恢复前先给当前文件留一份快照，避免误恢复后无法回退。
    """
    body = body or RollbackRequest()
    model = context.model(target)
    if body.dry_run:
        listing = context.store.list_backups(model)
        matched = [item for item in listing if item["id"] == backup_id]
        return {
            "status": "ok",
            "target": model.key,
            "action": "restore",
            "scope": "file",
            "backup_id": backup_id,
            "dry_run": True,
            "applied": False,
            "backup": matched[0] if matched else None,
            "available": listing,
        }

    snapshot = context.store.backup(model)
    result = context.store.restore(model, backup_id)
    index = context.ensure_index(force=True)
    return {
        "status": "ok",
        "target": model.key,
        "action": "restore",
        "scope": "file",
        "backup_id": backup_id,
        "dry_run": False,
        "applied": True,
        "snapshot": str(snapshot),
        "restored": result,
        "index": index,
    }

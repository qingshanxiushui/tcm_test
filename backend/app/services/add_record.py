"""新增条目（FR-1.1~FR-1.7）。"""

from __future__ import annotations

import dataclasses
import time
from typing import Any

from ..domain import validator
from ..domain.errors import E_DUP_KEY, E_USAGE, AppError
from ..domain.models import CATEGORY_FIELD
from ..infra import layout as layout_mod
from ..infra import tree as tree_mod
from . import mutation
from .context import ServiceContext

#: 插入位置的两种模式（FR-1.7）。
POSITION_APPEND = "append"
POSITION_PREPEND = "prepend"


@dataclasses.dataclass
class AddRequest:
    target: str
    record: dict[str, Any]
    category: str | None = None
    position: str = POSITION_APPEND
    index: int | None = None
    on_duplicate: str = "error"
    dry_run: bool = False
    backup: bool = True


def add(ctx: ServiceContext, request: AddRequest) -> dict[str, Any]:
    """新增一个条目。`dry_run=True` 时完整跑一遍校验与序列化，但不落盘。"""
    started = time.perf_counter()
    model = ctx.model(request.target)
    adapter = ctx.adapter(request.target)

    category = mutation.require_category(adapter, "", request.category)
    record = _strip_category(request.record)
    key_field = validator.key_field_for(adapter, category)
    key_value = record.get(key_field)

    keys: list[str] = []
    with mutation.dataset_lock(ctx, model):
        # 锁定后重新读取：dry-run 的快照可能已被其他写者改动（防 TOCTOU）。
        # 注意新增是「无 key 的插入」，因此这里不需要二次定位，只需重读最新全量。
        tree = ctx.store.load_tree(model)
        records = mutation.iter_flat(model, tree)
        container = mutation.container_for(model, tree, category)

        # 重复检测必须先于 `validate_add` 完成：后者一旦发现重复键就**不再产出
        # `E_DUP_KEY`**（`validator.validate_add` 只在「无任何错误」时才追加该问题）。
        # 曾因此让 `skip` / `replace` 两个分支永远进不去 —— 三种取值全都抛 409（缺陷 ㊵）。
        existing = _find_duplicate(adapter, records, record, key_field, category)
        issues = validator.validate_add(
            model, adapter, record, category=category, existing=records
        )
        if existing is not None and not any(i.code == E_DUP_KEY for i in issues):
            # `validate_add` 只在整条记录其余字段全通过时才补 `E_DUP_KEY`；
            # 其余字段有错时它会略过重复检查，这里补齐，保证告警清单完整。
            issues.extend(_duplicate_issues(adapter, record, key_field, category))

        if existing is not None and request.on_duplicate == "skip":
            # `skip`：不写盘、不报错，由回执里的 `applied=False` 表达「已跳过」。
            return _result(
                adapter,
                request,
                category,
                record,
                applied=False,
                written=None,
                index=None,
                issues=issues,
                keys=keys,
                elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
            )

        if existing is not None and request.on_duplicate == "replace":
            # 覆盖策略下重复键不再是错误：旧条目随后被就地替换（FR-1.2 待决事项）。
            issues = [i for i in issues if i.code != E_DUP_KEY]
        mutation.raise_for_issues(issues)

        if request.dry_run:
            # 预演也要走一遍序列化，确保写回可还原排版（§7.1 第 5 步）。
            keys = _serialize(model, adapter, tree, container, record, category, request)
            return _result(
                adapter,
                request,
                category,
                record,
                applied=False,
                written=None,
                index=None,
                issues=issues,
                keys=keys,
                elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
            )

        if existing is not None and request.on_duplicate == "replace":
            remove = mutation.find_index(container, key_field, str(key_value))
            if remove is not None:
                container.pop(remove)

        keys = _serialize(model, adapter, tree, container, record, category, request)
        written = ctx.store.persist(model, tree, backup=request.backup)
        index = ctx.index.upsert_records(
            ctx.data_root,
            adapter,
            model,
            [(adapter.locate_key({**record, CATEGORY_FIELD: category}, category), record)],
            source_hash=tree_mod.source_hash(ctx.store.read_bytes(model)),
        )

    return _result(
        adapter,
        request,
        category,
        record,
        applied=True,
        written=written,
        index=index,
        issues=issues,
        keys=keys,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
    )


def _find_duplicate(
    adapter: Any,
    records: list[dict[str, Any]],
    record: dict[str, Any],
    key_field: str,
    category: str,
) -> dict[str, Any] | None:
    """按定位键在既有记录中查找重复条目（`on_duplicate` 策略的判定依据）。"""
    value = record.get(key_field)
    if validator.is_empty(value):
        return None
    return validator.find_duplicate(adapter, records, str(value), category)


def _duplicate_issues(
    adapter: Any, record: dict[str, Any], key_field: str, category: str
) -> list[Any]:
    """与 `validator.validate_add` 同构的 `E_DUP_KEY`，供跳过 `replace` 策略的调用方复用。"""
    from ..domain.errors import Issue

    key_value = record.get(key_field)
    return [
        Issue(
            E_DUP_KEY,
            f"唯一键已存在：{adapter.locate_key(record, category)}",
            field=key_field,
            value=key_value,
            hint="可用 on_duplicate=replace 覆盖，或改用 update",
            category_key=category,
        )
    ]


def _serialize(
    model: Any,
    adapter: Any,
    tree: Any,
    container: list[dict[str, Any]],
    record: dict[str, Any],
    category: str,
    request: AddRequest,
) -> list[str]:
    """把条目插入容器，并校验整份文件仍可序列化。返回受影响条目的 key。"""
    ordered = mutation.order_fields(model, record)
    if request.index is not None:
        if request.index < 0 or request.index > len(container):
            raise AppError(
                E_USAGE,
                f"插入索引越界：{request.index}（当前 {len(container)} 条）",
                field="index",
                value=request.index,
                hint=f"合法范围 0 ~ {len(container)}",
            )
        container.insert(request.index, ordered)
    elif request.position == POSITION_PREPEND:
        container.insert(0, ordered)
    else:
        container.append(ordered)

    # 序列化预检：排版还原失败必须发生在写盘之前（§7.1 第 5 步）。
    layout_mod.encode(tree, model.layout)
    key_field = validator.key_field_for(adapter, category)
    return [str(ordered.get(key_field, ""))]


def _strip_category(record: dict[str, Any]) -> dict[str, Any]:
    """`_category` 是合成字段，不写进文件。"""
    return {k: v for k, v in record.items() if k != CATEGORY_FIELD}


def _result(
    adapter: Any,
    request: AddRequest,
    category: str,
    record: dict[str, Any],
    *,
    applied: bool,
    written: dict[str, Any] | None,
    index: dict[str, Any] | None,
    issues: list[Any],
    keys: list[str],
    elapsed_ms: float,
) -> dict[str, Any]:
    warnings = [i.to_dict() for i in issues if not i.is_error]
    key = adapter.locate_key({**record, CATEGORY_FIELD: category}, category)
    out: dict[str, Any] = {
        "status": "ok",
        "target": adapter.target,
        "action": "add",
        "key": key,
        "category": category,
        "dry_run": request.dry_run,
        "applied": applied,
        "on_duplicate": request.on_duplicate,
        "record": record,
        "record_keys": keys,
        "issues": mutation.issues_to_dicts(issues),
        "warnings": warnings,
        "fields": list(adapter.model.field_names),
        "labels": adapter.label_map_for(category),
        "position": request.position,
        "index": request.index,
        "elapsed_ms": elapsed_ms,
    }
    if written:
        out["written"] = written
    if index:
        out["index"] = index
    return out


__all__ = ["POSITION_APPEND", "POSITION_PREPEND", "AddRequest", "add"]

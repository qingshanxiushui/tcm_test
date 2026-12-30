"""修改条目（FR-2.1~FR-2.7）。

关键语义：

- **局部更新**（默认）：只覆盖补丁里出现的字段，其余保持原值（FR-2.4）；
- **整体替换**（`replace=True`）：补丁须含全部必填字段（FR-2.2）；
- **改键**（`new_key`）：先校验新键未被占用（FR-2.3），再原地改名；
- **未找到**：抛 `E_NOT_FOUND` 而非静默失败（FR-2.7）；
- 返回 `field_diffs` 记录「变更前值 / 变更后值」（FR-2.5）。

校验统一为「最终记录 / 目标分类 / 最终键」三步（缺陷修复）：

1. 先解析目标分类、目标 shape、目标 key 字段；
2. 生成完整最终记录后，按**目标分类**统一校验类型 / 必填 / shape / 枚举；
3. 最终键非空 + 唯一性校验，且**禁止**通过 `patch` 修改定位字段（改键只走 `new_key`）；
4. dry-run 与实写共用同一条校验路径，空变更在两种模式下都拒绝。
"""

from __future__ import annotations

import dataclasses
import time
from typing import Any

from ..domain import validator
from ..domain.errors import (
    E_DUP_KEY,
    E_MISSING_FIELD,
    E_NOT_FOUND,
    E_USAGE,
    AppError,
    Issue,
)
from ..domain.models import CATEGORY_FIELD
from ..infra import tree as tree_mod
from . import mutation
from .context import ServiceContext


@dataclasses.dataclass
class UpdateRequest:
    target: str
    key: str
    patch: dict[str, Any]
    category: str | None = None
    replace: bool = False
    new_key: str | None = None
    new_category: str | None = None
    dry_run: bool = False
    backup: bool = True


def update(ctx: ServiceContext, request: UpdateRequest) -> dict[str, Any]:
    """按下述顺序执行：定位 → 解析目标 → 生成最终记录 → 统一校验 → 落盘 → 索引更新。

    校验对「最终记录 / 目标分类 / 最终键」统一执行，dry-run 与实写共用同一路径。
    """
    started = time.perf_counter()
    model = ctx.model(request.target)
    adapter = ctx.adapter(request.target)
    category = mutation.require_category(adapter, request.key, request.category)
    patch = {k: v for k, v in request.patch.items() if k != CATEGORY_FIELD}

    with mutation.dataset_lock(ctx, model):
        # 锁内重读 —— dry-run 读到的快照可能已过期（防 TOCTOU）。
        tree = ctx.store.load_tree(model)
        records = mutation.iter_flat(model, tree)
        container = mutation.container_for(model, tree, category)
        source_key_field = validator.key_field_for(adapter, category)
        target_key = request.key.split("\x1f", 1)[-1]

        index = mutation.find_index(container, source_key_field, target_key)
        if index is None:
            raise AppError(
                E_NOT_FOUND,
                f"未找到条目：{request.key}",
                field=source_key_field,
                value=target_key,
                hint=f"分类「{category}」下不存在该 {source_key_field}",
            )

        before_raw = dict(container[index])

        # ① 先解析目标分类、目标 shape、目标 key 字段。
        destination_category = request.new_category or category
        destination_key_field = validator.key_field_for(adapter, destination_category)
        moved = destination_category != category

        # ② 目标分类合法性；后续所有校验都以目标分类为口径。
        issues: list[Issue] = list(validator.validate_category(adapter, destination_category))

        # ③ 禁止通过 patch 修改定位字段——改键只允许走 new_key。
        issues.extend(_locating_field_issues(patch, source_key_field, destination_key_field))

        # ④ 解析最终键值；跨结构移动（定位字段变化）必须显式给 new_key。
        if request.new_key is not None:
            final_key_value = request.new_key
        elif destination_key_field == source_key_field:
            final_key_value = before_raw.get(source_key_field)
        else:
            final_key_value = None

        if final_key_value is None:
            issues.append(
                _missing_destination_key_issue(
                    source_key_field, destination_key_field, destination_category
                )
            )
        elif validator.is_empty(final_key_value):
            issues.append(_empty_key_issue(destination_key_field, destination_category))

        # ⑤ 生成完整的最终记录（写入目标定位字段）。
        merged = _merge(before_raw, patch, replace=request.replace)
        if final_key_value is not None:
            merged[destination_key_field] = final_key_value

        # ⑥ 对最终记录按目标分类统一校验类型 / 必填 / shape / 枚举。
        issues.extend(
            validator.validate_patch(
                model,
                adapter,
                patch,
                category=destination_category,
                replace=request.replace,
                merged={**merged, CATEGORY_FIELD: destination_category},
            )
        )

        # ⑦ 最终键唯一性（按目标分类，排除被改条目自身）。
        if final_key_value is not None and not validator.is_empty(final_key_value):
            duplicate = _find_key_collision(
                adapter,
                records,
                final_key_value,
                destination_key_field,
                destination_category,
                category,
                source_key_field,
                before_raw.get(source_key_field),
            )
            if duplicate is not None:
                issues.append(
                    _duplicate_issue(
                        adapter,
                        str(final_key_value),
                        destination_key_field,
                        destination_category,
                    )
                )

        mutation.raise_for_issues(issues)

        after = mutation.order_fields(model, merged)
        field_diffs = mutation.diff_before_after(
            adapter,
            {**before_raw, CATEGORY_FIELD: category},
            {**after, CATEGORY_FIELD: destination_category},
            key=request.key,
            category=destination_category,
        )

        # ⑧ 空变更在 dry-run 与实写两种模式下都拒绝。
        _reject_empty_change(field_diffs, moved, request)

        if request.dry_run:
            return _result(
                adapter,
                request,
                destination_category,
                after,
                before_raw,
                field_diffs,
                applied=False,
                written=None,
                index_info=None,
                issues=issues,
                moved=moved,
                elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
            )

        if moved:
            container.pop(index)
            destination = mutation.container_for(model, tree, destination_category)
            destination.append(after)
        else:
            container[index] = after

        written = ctx.store.persist(model, tree, backup=request.backup)
        index_info = _sync_index(
            ctx, model, adapter, category, destination_category, request, after, moved
        )

    return _result(
        adapter,
        request,
        destination_category,
        after,
        before_raw,
        field_diffs,
        applied=True,
        written=written,
        index_info=index_info,
        issues=issues,
        moved=moved,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
    )


def _merge(before: dict[str, Any], patch: dict[str, Any], *, replace: bool) -> dict[str, Any]:
    if replace:
        return dict(patch)
    merged = dict(before)
    merged.update(patch)
    return merged


def _locating_field_issues(
    patch: dict[str, Any], source_key_field: str, destination_key_field: str
) -> list[Issue]:
    """禁止通过 `patch` 修改定位字段——改键只允许走 `new_key`。

    源与目标定位字段可能不同（跨结构移动），两者都受保护；去重后逐项报错。
    """
    issues: list[Issue] = []
    for field in dict.fromkeys((source_key_field, destination_key_field)):
        if field is None or field not in patch:
            continue
        issues.append(
            Issue(
                E_USAGE,
                f"定位字段 {field} 不能通过 patch 修改，请改用 new_key",
                field=field,
                value=patch[field],
                hint="改键请用 new_key；跨分类移动请用 new_category",
            )
        )
    return issues


def _empty_key_issue(key_field: str, category: str) -> Issue:
    return Issue(
        E_MISSING_FIELD,
        f"最终唯一键不能为空：{key_field}",
        field=key_field,
        hint="通过 new_key 提供非空的新键",
        category_key=category,
    )


def _missing_destination_key_issue(
    source_key_field: str, destination_key_field: str, category: str
) -> Issue:
    return Issue(
        E_MISSING_FIELD,
        f"跨结构移动到「{category}」后定位字段由 {source_key_field} 变为 "
        f"{destination_key_field}，必须通过 new_key 提供",
        field=destination_key_field,
        hint=f"请用 new_key 指定目标结构「{category}」下的定位值",
        category_key=category,
    )


def _duplicate_issue(adapter: Any, key: str, key_field: str, category: str) -> Issue:
    return Issue(
        E_DUP_KEY,
        f"新唯一键已被占用：{key}",
        field=key_field,
        value=key,
        hint="换一个名称，或先删除 / 合并冲突条目",
        category_key=category,
    )


def _find_key_collision(
    adapter: Any,
    records: list[dict[str, Any]],
    key_value: Any,
    destination_key_field: str,
    destination_category: str,
    source_category: str,
    source_key_field: str,
    source_key_value: Any,
) -> dict[str, Any] | None:
    """在目标分类内查找已占用最终键的其它条目（排除被修改条目自身）。"""
    source_category = source_category or ""
    for record in records:
        record_category = record.get(CATEGORY_FIELD) or ""
        if adapter.locate == "composite" and record_category != destination_category:
            continue
        if (
            record_category == source_category
            and str(record.get(source_key_field) or "") == str(source_key_value or "")
        ):
            continue
        value = record.get(destination_key_field)
        if value is not None and str(value) == str(key_value):
            return record
    return None


def _reject_empty_change(
    field_diffs: list[dict[str, Any]], moved: bool, request: UpdateRequest
) -> None:
    """无实际变更时明确报错，避免前端把「无变化」误读为「已保存」。"""
    if not field_diffs and not moved:
        raise AppError(
            E_USAGE,
            "补丁未产生任何字段变更",
            hint="检查字段名是否拼写正确，或改用 replace 覆盖整条",
        )


def _sync_index(
    ctx: ServiceContext,
    model: Any,
    adapter: Any,
    source_category: str,
    destination_category: str,
    request: UpdateRequest,
    record: dict[str, Any],
    moved: bool,
) -> dict[str, Any]:
    """增量更新索引。条目跨分类移动时先删旧键再插新键。"""
    new_key = adapter.locate_key(
        {**record, CATEGORY_FIELD: destination_category}, destination_category
    )
    updates: list[tuple[str, dict[str, Any]]] = []
    if moved:
        old_key = adapter.locate_key(
            {**record, CATEGORY_FIELD: source_category}, source_category
        )
        ctx.index.delete_keys(ctx.data_root, adapter.dataset, [old_key])
    updates.append((new_key, record))
    return ctx.index.upsert_records(
        ctx.data_root,
        adapter,
        model,
        updates,
        source_hash=tree_mod.source_hash(ctx.store.read_bytes(model)),
    )


def _result(
    adapter: Any,
    request: UpdateRequest,
    category: str,
    after: dict[str, Any],
    before: dict[str, Any],
    field_diffs: list[dict[str, Any]],
    *,
    applied: bool,
    written: dict[str, Any] | None,
    index_info: dict[str, Any] | None,
    issues: list[Any],
    moved: bool,
    elapsed_ms: float,
) -> dict[str, Any]:
    key = adapter.locate_key({**after, CATEGORY_FIELD: category}, category)
    out: dict[str, Any] = {
        "status": "ok",
        "target": adapter.target,
        "action": "update",
        "key": key,
        "previous_key": request.key,
        "category": category,
        "moved": moved,
        "replace": request.replace,
        "dry_run": request.dry_run,
        "applied": applied,
        "record": after,
        "before": before,
        "field_diffs": field_diffs,
        "changed_fields": [d["field"] for d in field_diffs],
        "issues": mutation.issues_to_dicts(issues),
        "warnings": [i.to_dict() for i in issues if not i.is_error],
        "labels": adapter.label_map_for(category),
        "elapsed_ms": elapsed_ms,
    }
    if written:
        out["written"] = written
    if index_info:
        out["index"] = index_info
    return out


__all__ = ["UpdateRequest", "update"]

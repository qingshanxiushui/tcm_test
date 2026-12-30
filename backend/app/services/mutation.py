"""修改 / 新增共用：定位、合并、差异、落盘、索引更新的一次编排。

需求文档 §7.1 的写入流程在这里被实现为一条**带锁的临界区**：

1. 拿 `${file}.lock`（进程内 + 跨进程，架构文档 §6.5）；
2. 在锁内重新读取源文件 —— 这是防 TOCTOU 的关键：`dry-run` 阶段读到的
   快照可能已被其他写者改动，锁定后必须重读再校验一次；
3. 内存中执行变更 → 校验 → 序列化 → 临时文件 → 原子重命名；
4. 落盘成功后再增量更新索引；索引失败**不回滚数据**，只标记 stale（§6.4）。
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator
from typing import Any

from ..domain import differ, validator
from ..domain.errors import E_MISSING_FIELD, E_NOT_FOUND, AppError, Issue
from ..domain.models import CATEGORY_FIELD, DatasetModel
from ..domain.modules import ModuleAdapter
from ..infra import locking
from ..infra import tree as tree_mod
from .context import ServiceContext

logger = logging.getLogger(__name__)


@dataclasses.dataclass
class MutationResult:
    """一次写操作的完整回执，覆盖 FR-1.5 / FR-2.5 的「变更前后值」追溯要求。"""

    target: str
    action: str
    key: str
    category: str | None
    dry_run: bool
    applied: bool
    record: dict[str, Any]
    before: dict[str, Any] | None
    field_diffs: list[dict[str, Any]]
    written: dict[str, Any] | None
    index: dict[str, Any] | None
    elapsed_ms: float

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": "ok",
            "target": self.target,
            "action": self.action,
            "key": self.key,
            "category": self.category,
            "dry_run": self.dry_run,
            "applied": self.applied,
            "record": self.record,
            "field_diffs": self.field_diffs,
            "elapsed_ms": self.elapsed_ms,
        }
        if self.before is not None:
            out["before"] = self.before
        if self.written:
            out["written"] = self.written
        if self.index:
            out["index"] = self.index
        return out


def issues_to_dicts(issues: list[Issue]) -> list[dict[str, Any]]:
    return [issue.to_dict() for issue in issues]


def raise_for_issues(issues: list[Issue]) -> None:
    """有错误则抛首条错误；告警由调用方放进 `warnings[]`。"""
    for issue in issues:
        if issue.is_error:
            raise AppError(
                issue.code,
                issue.message,
                field=issue.field,
                value=issue.value,
                hint=issue.hint,
            )


def category_of(adapter: ModuleAdapter, key: str, record: dict[str, Any] | None = None) -> str | None:
    """解析条目所属分类。复合键自带分类；否则回落到记录上的合成字段。"""
    if "\x1f" in key:
        return key.split("\x1f", 1)[0]
    if record is not None:
        value = record.get(CATEGORY_FIELD)
        return str(value) if value is not None else None
    return None


def require_category(adapter: ModuleAdapter, key: str, category: str | None) -> str:
    """知识文件的条目必须落在某个分类下（§4.1.4.2「分类即检索轴」）。"""
    resolved = category or category_of(adapter, key)
    if adapter.locate == "composite" and not resolved:
        raise AppError(
            EV_MISSING_CATEGORY,
            "知识文件的条目必须指定分类",
            field=CATEGORY_FIELD,
            hint="分类是复合唯一键的前半段，缺省会导致同名条目无法区分",
        )
    return resolved or ""


#: 知识文件缺分类时使用的专用码，语义等同 `E_MISSING_FIELD` 但字段明确。
EV_MISSING_CATEGORY = E_MISSING_FIELD


def locate(
    ctx: ServiceContext, target: str, key: str, category: str | None
) -> tuple[DatasetModel, ModuleAdapter, Any, str, str]:
    """在锁内加载数据集并定位条目，返回 (model, adapter, tree, 分类, 条目键)。"""
    model = ctx.model(target)
    adapter = ctx.adapter(target)
    tree = ctx.store.load_tree(model)
    resolved = require_category(adapter, key, category)
    return model, adapter, tree, resolved, key


def iter_flat(model: DatasetModel, tree: Any) -> list[dict[str, Any]]:
    return [flat for _, flat in tree_mod.iter_flat(model, tree)]


def dataset_lock(ctx: ServiceContext, model: DatasetModel) -> Iterator[None]:
    """对数据文件加写锁（架构文档 §6.5）。"""
    return locking.exclusive_write(ctx.store.path_of(model))


def container_for(model: DatasetModel, tree: Any, category: str | None) -> list[dict[str, Any]]:
    """取条目所在的容器数组。知识文件按分类取，主数据文件即顶层数组。"""
    if model.top_level == "object":
        if category is None or category not in tree:
            raise AppError(
                E_NOT_FOUND,
                f"分类不存在：{category!r}",
                field=CATEGORY_FIELD,
                value=category,
                hint="现有分类：" + "、".join(tree.keys()),
            )
        return tree[category]
    return tree


def find_index(container: list[dict[str, Any]], key_field: str, key: str) -> int | None:
    for index, record in enumerate(container):
        value = record.get(key_field)
        if value is not None and str(value) == str(key):
            return index
    return None


def order_fields(model: DatasetModel, record: dict[str, Any]) -> dict[str, Any]:
    """按文件既有键顺序重排字段，保证写回后键顺序与源文件一致（§7.2）。

    未在 `model.fields` 中声明的键保留原相对顺序附在末尾——这样「未知字段」
    不会静默丢失。加键顺序以 `model.field_names`（实测的源文件键顺序）为准。
    """
    ordered: dict[str, Any] = {}
    for name in model.field_names:
        if name in record:
            ordered[name] = record[name]
    for name, value in record.items():
        if name not in ordered:
            ordered[name] = value
    return ordered


def diff_before_after(
    adapter: ModuleAdapter,
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    key: str,
    category: str | None,
) -> list[dict[str, Any]]:
    """生成「变更前值 / 变更后值」清单（FR-2.5），复用对比模块的字段差异算法。"""
    fields = [f for f in adapter.model.field_names if f in before or f in after]
    result = differ.compare_pair(
        adapter,
        left=before,
        right=after,
        left_key=key,
        right_key=key,
        fields=fields,
    )
    return [d.to_dict() for d in result.field_diffs if not d.same]


def _revalidate_after_write(
    model: DatasetModel,
    adapter: ModuleAdapter,
    records: list[dict[str, Any]],
    key: str,
    category: str | None,
) -> None:
    """落盘前对**重新读取到的整份数据**做一次体检，确保没有引入结构性破坏。"""
    issues, _ = validator.validate_dataset(model, adapter, records)
    fatal = [
        issue
        for issue in issues
        if issue.is_error and issue.code != "E_DUP_KEY"
    ]
    if fatal:
        raise AppError(
            fatal[0].code,
            f"写回后体检未通过：{fatal[0].message}",
            field=fatal[0].field,
            hint="事务已放弃，源文件未被修改",
        )


__all__ = [
    "MutationResult",
    "category_of",
    "container_for",
    "dataset_lock",
    "diff_before_after",
    "find_index",
    "issues_to_dicts",
    "iter_flat",
    "locate",
    "order_fields",
    "raise_for_issues",
    "require_category",
]

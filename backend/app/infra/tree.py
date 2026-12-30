"""知识文件的树访问辅助。

脉诊 / 舌诊的顶层是「分类 → 数组」的字典，条目本身不含分类字段。
为了让校验、查询、对比、索引四处在同一套字段路径上工作，把分类映射为
合成字段 `_category`（见 `models.CATEGORY_FIELD`）注入到条目上。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ..domain.models import CATEGORY_FIELD, DatasetModel
from . import layout as layout_mod


@dataclass
class Element:
    """一个条目及其在文件中的位置。`category` 仅知识文件非空。"""

    category: str | None
    ordinal: int
    record: dict[str, Any]

    @property
    def category_key(self) -> str:
        return self.category or ""


def is_object_dataset(model: DatasetModel) -> bool:
    return model.top_level == "object"


def iter_elements(model: DatasetModel, tree: Any) -> Iterator[Element]:
    """按文件中的实际顺序遍历条目。

    主数据文件的顺序是数组顺序；知识文件的顺序是「分类顺序（文件中的键顺序）
    → 数组内顺序」，与 §3.4 / §3.5 的分类表一致。
    """
    if is_object_dataset(model):
        if not isinstance(tree, dict):
            raise TypeError(f"{model.filename} 顶层应为对象，实际为 {type(tree).__name__}")
        ordinal = 0
        for category, items in tree.items():
            if not isinstance(items, list):
                raise TypeError(
                    f"{model.filename} 分类 {category!r} 应为数组，实际为 {type(items).__name__}"
                )
            for record in items:
                ordinal += 1
                yield Element(category=category, ordinal=ordinal, record=record)
    else:
        if not isinstance(tree, list):
            raise TypeError(f"{model.filename} 顶层应为数组，实际为 {type(tree).__name__}")
        for ordinal, record in enumerate(tree, start=1):
            yield Element(category=None, ordinal=ordinal, record=record)


def iter_flat(model: DatasetModel, tree: Any) -> Iterator[tuple[Element, dict[str, Any]]]:
    """给每个条目返回 (位置, 带合成分类字段的副本)。

    副本不写回文件——写入仍按真实键顺序构造（`models.py` 的字段顺序即键顺序）。
    """
    for element in iter_elements(model, tree):
        flat = dict(element.record)
        if element.category is not None:
            flat[CATEGORY_FIELD] = element.category
        yield element, flat


def categories_in_file(model: DatasetModel, tree: Any) -> tuple[str, ...]:
    """文件里实际出现的分类键（保持文件顺序）。"""
    if not is_object_dataset(model):
        return ()
    if not isinstance(tree, dict):
        raise TypeError(f"{model.filename} 顶层应为对象")
    return tuple(tree.keys())


def get_category_items(tree: Any, category: str) -> list[dict[str, Any]]:
    if category not in tree:
        raise KeyError(category)
    return tree[category]


def find_element(
    model: DatasetModel, tree: Any, key: str, category: str | None
) -> tuple[Element, dict[str, Any]] | None:
    """按键定位条目。知识文件下 `category` 必须给出（「分类即检索轴」）。"""
    if is_object_dataset(model):
        if category is None:
            raise ValueError("知识文件必须指定分类（§4.1.4.2 待决事项：分类即检索轴）")
        if category not in tree:
            return None
        for ordinal, record in enumerate(tree[category], start=1):
            if _key_matches(model, record, key):
                return Element(category=category, ordinal=ordinal, record=record), record
        return None

    for ordinal, record in enumerate(tree, start=1):
        if _key_matches(model, record, key):
            return Element(category=None, ordinal=ordinal, record=record), record
    return None


def _key_matches(model: DatasetModel, record: dict[str, Any], key: str) -> bool:
    value = record.get(model.unique_key or "")
    return value is not None and str(value) == str(key)


def global_ordinal(
    model: DatasetModel, tree: Any, category: str | None, ordinal: int
) -> int:
    """把「分类内序号」换算为「整份文件内的序号」（1-based）。

    `iter_elements` 已经产出全局序号，因此它是**幂等**的：`category` 必须与
    实际分类匹配才会被换算，否则退化为 `ordinal + 全文件条目数`。这条路径
    容易把全局序号二次累加（舌诊实测 117 条会被算成 max=229），调用方若
    手上已有 `Element`，直接用 `element.ordinal` 更安全。
    """
    if not is_object_dataset(model) or not isinstance(tree, dict):
        return ordinal
    total = 0
    for key, items in tree.items():
        if key == category:
            return total + ordinal
        total += len(items)
    return total + ordinal


def count_records(model: DatasetModel, tree: Any) -> int:
    if is_object_dataset(model):
        return sum(len(items) for items in tree.values())
    return len(tree)


def category_counts(model: DatasetModel, tree: Any) -> dict[str, int]:
    if not is_object_dataset(model):
        return {}
    return {category: len(items) for category, items in tree.items()}


def source_hash(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def refresh_from_bytes(model: DatasetModel, data: bytes) -> Any:
    """把文件的原始字节解析为有序树。"""
    import json

    return json.loads(data.decode("utf-8"))


__all__ = [
    "Element",
    "categories_in_file",
    "category_counts",
    "count_records",
    "find_element",
    "get_category_items",
    "global_ordinal",
    "is_object_dataset",
    "iter_elements",
    "iter_flat",
    "layout_mod",
    "refresh_from_bytes",
    "source_hash",
]

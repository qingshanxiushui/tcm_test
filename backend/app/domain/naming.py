"""字段路径访问：把「字段」从裸键名提升为可嵌套的路径。

需求文档 §4.4.2 示例 4 需要用 `prescription.pre_name` 这样的嵌套路径做查询，
§3.4 的 `symptom.size`（症状条数）又需要「长度」这种派生量，因此统一在这里
把「路径 → 候选值 + 形态」解析清楚，供 `query_engine` 与 `differ` 共用。

形态（`shape`）决定操作符语义（架构文档 §7.3 的语义表）：

| 形态 | 含义 | 典型字段 |
| --- | --- | --- |
| `scalar` | 单值标量 | 脉诊 `name` / `characte` |
| `array` | 值本身是数组 | 证候 `symptom` / 中药 `categories` |
| `multi` | 路径穿过多层数组，得到多个候选标量 | 证候 `prescription.pre_name` |
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

Shape = Literal["scalar", "array", "multi"]

#: 派生长度后缀：`symptom.size` 表示「症状条数」，支撑 `gt` / `lt`。
SIZE_SUFFIX = ".size"

#: 数组元素数目的比较字段别名（`count` 与 `size` 等价）。
COUNT_SUFFIXES = (".size", ".count", ".len")

#: 由投影层合成、**不在数据文件里**的字段。查询条件可以引用它们，
#: 但它们不出现在 `DatasetModel.field_names`，故字段合法性提示必须放行。
SYNTHETIC_FIELDS: tuple[str, ...] = ("_key", "_category", "category_label")


@dataclass(frozen=True)
class FieldValue:
    """一条记录在某个字段路径上的取值。"""

    field: str
    shape: Shape
    values: tuple[Any, ...]
    raw: Any
    present: bool

    @property
    def is_empty(self) -> bool:
        if not self.present:
            return True
        if self.shape == "scalar":
            return _empty(self.values[0] if self.values else None)
        if self.shape == "array":
            return len(self.raw) == 0 if isinstance(self.raw, list) else True
        return all(_empty(v) for v in self.values) or len(self.values) == 0

    @property
    def size(self) -> int:
        """数组形态的元素个数；标量形态返回 0/1；`multi` 返回候选值个数。"""
        if self.shape == "scalar":
            return 0 if self.is_empty else 1
        if self.shape == "array":
            return len(self.raw) if isinstance(self.raw, list) else 0
        return sum(1 for v in self.values if not _empty(v))


def _empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def split_path(path: str) -> list[str]:
    """`prescription.pre_name` -> ``["prescription", "pre_name"]``。"""
    return [part for part in path.split(".") if part]


def is_size_path(path: str) -> bool:
    return any(path.endswith(suffix) for suffix in COUNT_SUFFIXES)


def size_base(path: str) -> str:
    for suffix in COUNT_SUFFIXES:
        if path.endswith(suffix):
            return path[: -len(suffix)]
    return path


def normalize(value: str, loose: bool = False) -> str:
    """宽松比较前的归一化：NFKC + 大小写折叠（需求文档 §8.6 `--loose`）。

    用于消除全角/半角与大小写差异，例如 `甘草１` 与 `甘草1`。
    """
    if not loose:
        return value
    return unicodedata.normalize("NFKC", value).casefold()


def _walk(node: Any, parts: Sequence[str]) -> list[Any]:
    if not parts:
        return [node]
    head, rest = parts[0], parts[1:]
    if isinstance(node, dict):
        if head not in node:
            return []
        return _walk(node[head], rest)
    if isinstance(node, list):
        out: list[Any] = []
        for item in node:
            out.extend(_walk(item, parts))
        return out
    return []


def collect(record: dict[str, Any], path: str) -> FieldValue:
    """按路径收集候选值并判定形态。

    - 路径不存在 -> `present=False`，`values` 为空（`exists` 判否、`ne` 判真）；
    - 路径终点是数组 -> `shape="array"`，`values` 为数组元素，`raw` 为原数组；
    - 路径穿过数组再取标量 -> `shape="multi"`，`values` 为各元素的候选标量。
    """
    base = size_base(path) if is_size_path(path) else path
    parts = split_path(base)

    if len(parts) == 1:
        if parts[0] not in record:
            if is_size_path(path):
                return FieldValue(path, "scalar", (0,), 0, True)
            return FieldValue(path, "scalar", (), None, False)
        raw = record[parts[0]]
        if is_size_path(path):
            size = len(raw) if isinstance(raw, (list, str, dict)) else (0 if raw is None else 1)
            return FieldValue(path, "scalar", (size,), size, True)
        if isinstance(raw, list):
            items = tuple(raw)
            return FieldValue(path, "array", items, raw, True)
        return FieldValue(path, "scalar", (raw,), raw, True)

    found = _walk(record, parts)
    if is_size_path(path):
        return FieldValue(path, "scalar", (len(found),), len(found), True)
    if not found:
        return FieldValue(path, "scalar", (), None, False)
    if len(found) == 1 and isinstance(found[0], list):
        return FieldValue(path, "array", tuple(found[0]), found[0], True)
    return FieldValue(path, "multi", tuple(found), found, True)


def as_scalar(value: FieldValue) -> Any:
    """把字段值压成单个可比较标量（用于排序与展示）。"""
    if value.shape == "scalar":
        return value.values[0] if value.values else None
    if value.shape == "array":
        return "\u3001".join(str(v) for v in value.values)
    return max((str(v) for v in value.values if not _empty(v)), key=len, default=None)


def head_field(path: str) -> str:
    parts = split_path(size_base(path) if is_size_path(path) else path)
    return parts[0] if parts else path

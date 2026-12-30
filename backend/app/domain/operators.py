"""字段操作符。集合与《需求说明文档》§4.4.1 一致，并补上 §8.6.1 EBNF 中出现但
表格遗漏的 `endsWith`（该差异已记录于《架构设计文档》附录 D #10）。"""

from __future__ import annotations

from typing import Literal

Operator = Literal[
    "eq",
    "ne",
    "contains",
    "startsWith",
    "endsWith",
    "in",
    "exists",
    "gt",
    "lt",
]

#: 全部操作符（9 个）。
OPERATORS: tuple[str, ...] = (
    "eq",
    "ne",
    "contains",
    "startsWith",
    "endsWith",
    "in",
    "exists",
    "gt",
    "lt",
)

#: 数值比较操作符。
NUMERIC_OPERATORS: frozenset[str] = frozenset({"gt", "lt"})

#: 不需要取值的操作符。
NULLARY_OPERATORS: frozenset[str] = frozenset({"exists"})

#: 语义别名，允许大小写与下划线差异（`starts_with` 等写法被接受）。
OPERATOR_ALIASES: dict[str, str] = {
    "eq": "eq",
    "ne": "ne",
    "contains": "contains",
    "startswith": "startsWith",
    "starts_with": "startsWith",
    "ends_with": "endsWith",
    "endswith": "endsWith",
    "in": "in",
    "exists": "exists",
    "gt": "gt",
    "lt": "lt",
}


def resolve_operator(op: str) -> str:
    """把用户输入的操作符规范化，未知时抛 KeyError。"""
    normalized = OPERATOR_ALIASES.get(op.strip().replace("-", "_").lower())
    if normalized is None:
        raise KeyError(op)
    return normalized

"""查询 DTO：条件树 + 兼容需求文档 §4.4.2 的扁平写法 + 请求体归一化。

**必须解决的契约冲突**：需求文档 §4.4.2 用扁平形状（`logic` + `conditions` + `filters`），
架构文档 §7.1.3 用嵌套条件树（`tree.children`），而服务层 `query_engine.parse_condition`
只认 `children`。若直接透传扁平形状，会得到一个 **空 children 的 group**
（求值结果为「全命中」）—— 这是最难排查的静默错误类型。因此这里统一归一化为嵌套树。

归一化规则（优先级从高到低）：

1. `tree` 已给出 → 原样使用（架构文档 §7.1.3 的权威形状）；
2. `logic` + `conditions` → 组装成 group：`{"kind":"group","logic":logic,"children":conditions}`；
3. 顶层直接给出 `field`/`op` → 视为单个 leaf，包进 `AND` group；
4. 顶层给出的 `filters` → 作为 group 的**追加 AND 子节点**，实现「(A OR B) AND C」。

分类字段兼容：脉诊 / 舌诊的分类是**合成字段** `_category`（顶层分类字典的键），
而需求文档 §4.4.2 的示例统一写 `category`。两者都映射到 `_category`，
且仅对「顶层为分类字典」的模块生效，避免把方剂的数据字段 `category` 误改。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...domain.models import CATEGORY_FIELD

#: 查询请求允许的最大节点数，防止构造超深条件树拖垮求值（§9.5）。
MAX_CONDITION_NODES = 512

Logic = Literal["AND", "OR", "NOT"]
Order = Literal["asc", "desc"]

#: 无需 `value` 的一元操作符。**仅用于校验**：`exists` 的 `value` 是「判定方向」
#: （`false` 取补集），缺省即正向，因此归一化时必须原样保留显式 `false`。
_NULLARY_OPERATORS = ("exists",)


class ConditionNode(BaseModel):
    """一个条件节点。同时兼容嵌套组（`children`）与扁平叶（`field`/`op`/`value`）。"""

    model_config = ConfigDict(extra="allow")

    kind: Literal["group", "leaf"] | None = None
    logic: Logic | None = None
    children: list[ConditionNode] = Field(default_factory=list)
    field: str | None = None
    op: str | None = None
    value: Any = None


ConditionNode.model_rebuild()


class JoinSpec(BaseModel):
    """跨文件联合查询（FR-3.12）。契约已定义，但当前领域层未实现联表。"""

    model_config = ConfigDict(extra="forbid")

    with_: str = Field(alias="with")
    on: str


class QueryBody(BaseModel):
    """`POST /api/query` 与 `POST /api/query/count` 的请求体。

    除文档里的字段外，还允许顶层直接出现 `field`/`op`/`value`（`extra="allow"`），
    对应需求文档 §4.4.2「单条件查询」的最简写法。
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    target: str
    tree: dict[str, Any] | None = None
    logic: Logic | None = None
    conditions: list[ConditionNode] | None = None
    filters: list[ConditionNode] | None = None
    join: JoinSpec | None = None

    fields: list[str] | None = None
    order_by: str | None = None
    order: Order = "asc"
    page: int = 1
    page_size: int | None = None
    loose: bool = False
    exact: bool = False
    count_only: bool = False

    # -- 形状校验 -----------------------------------------------------------

    def _flat_leaf(self) -> dict[str, Any] | None:
        extra = self.model_extra or {}
        if "field" in extra and "op" in extra:
            # `exists` 的方向由 `value` 决定（`false` 取补集），故不能按一元操作符丢弃
            # 显式 `false`——否则 `{"op":"exists","value":false}` 会静默变成正向判定。
            return {"field": extra["field"], "op": extra["op"], "value": extra.get("value")}
        return None

    @model_validator(mode="after")
    def _check_shape(self) -> QueryBody:
        # 无条件的全量分页浏览是合法的（等价于列出模块全部条目）。
        total = _count_nodes(self.tree) + _count_nodes(self.conditions) + _count_nodes(self.filters)
        if total > MAX_CONDITION_NODES:
            raise ValueError(f"条件节点过多（{total} > {MAX_CONDITION_NODES}）")
        return self

    # -- 归一化 -------------------------------------------------------------

    def normalized_tree(self) -> dict[str, Any] | None:
        """归一化成服务层唯一接受的嵌套条件树形状。"""
        if self.tree is not None:
            return _dump_node(self.tree)

        flat = self._flat_leaf()
        if self.conditions is not None:
            children: list[Any] = [_dump_node(node) for node in self.conditions]
        elif flat is not None:
            children = [flat]
        else:
            children = []

        if self.filters:
            children = children + [_dump_node(node) for node in self.filters]

        if not children:
            return None
        return _make_group(children, self.logic or "AND")


def _dump_node(node: Any) -> Any:
    """递归导出节点，保留显式 `kind`（`parse_condition` 依此判定）。"""
    if isinstance(node, ConditionNode):
        kind = node.kind
        if kind is None:
            kind = "group" if (node.children or node.logic) else "leaf"
        if kind == "group":
            out: dict[str, Any] = {
                "kind": "group",
                "logic": node.logic or "AND",
                "children": [_dump_node(child) for child in node.children],
            }
        else:
            out = {"kind": "leaf", "field": node.field, "op": node.op}
            # `exists` 亦须携带 `value`：它编码判定方向（`false` 取补集），
            # 丢弃会让 `conditions` / `filters` 写法与 `tree` 写法语义相反。
            out["value"] = node.value
        for key, value in (node.model_extra or {}).items():
            out.setdefault(key, value)
        return out
    if isinstance(node, dict):
        out = dict(node)
        if "kind" not in out:
            out["kind"] = "group" if out.get("children") or out.get("logic") else "leaf"
        if out.get("kind") == "group":
            out["logic"] = out.get("logic") or "AND"
            out["children"] = [_dump_node(child) for child in out.get("children") or []]
        return out
    return node


def _make_group(children: list[Any], logic: str) -> dict[str, Any]:
    """组装 group 节点。`NOT` 必须恰有一个子节点，否则退化为 `AND`。"""
    if logic == "NOT" and len(children) != 1:
        logic = "AND"
    return {"kind": "group", "logic": logic, "children": children}


def _count_nodes(node: Any) -> int:
    if node is None:
        return 0
    if isinstance(node, list):
        return sum(_count_nodes(child) for child in node)
    if isinstance(node, ConditionNode):
        return 1 + sum(_count_nodes(child) for child in node.children)
    if isinstance(node, dict):
        return 1 + sum(_count_nodes(child) for child in node.get("children") or [])
    return 0


def normalize_category_field(condition: Any, *, top_level_object: bool) -> Any:
    """把条件里的 `category` 归一化为合成字段 `_category`（仅对分类字典模块生效）。

    脉诊 / 舌诊的顶层是分类字典，其分类是合成字段；需求文档 §4.4.2 的示例写的是
    `category`。仅对分类字典模块做替换，方剂 / 中药的 `category` / `categories`
    是真实数据字段，必须原样保留。
    """
    if not top_level_object:
        return condition
    if isinstance(condition, dict):
        out: dict[str, Any] = {}
        for key, value in condition.items():
            if key == "field" and isinstance(value, str):
                out[key] = _category_alias(value)
            elif key == "children" and isinstance(value, list):
                out[key] = [
                    normalize_category_field(child, top_level_object=True) for child in value
                ]
            else:
                out[key] = value
        return out
    if isinstance(condition, list):
        return [normalize_category_field(child, top_level_object=True) for child in condition]
    return condition


def _category_alias(field: str) -> str:
    head, sep, rest = field.partition(".")
    if head == "category":
        return f"{CATEGORY_FIELD}{sep}{rest}" if sep else CATEGORY_FIELD
    return field


class QueryCountBody(QueryBody):
    """`POST /api/query/count`：同形请求体，只返回命中条数。"""

    count_only: bool = True


__all__ = [
    "MAX_CONDITION_NODES",
    "ConditionNode",
    "JoinSpec",
    "QueryBody",
    "QueryCountBody",
    "normalize_category_field",
]

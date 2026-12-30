"""条件树求值：多条件查询（FR-3.9）的核心。

设计对齐《架构设计文档》§7.3 的语义表与《需求说明文档》§4.4.1：

```
tree := { "kind": "group", "logic": "AND"|"OR"|"NOT", "children": [tree...] }
      | { "kind": "leaf", "field": "name", "op": "contains", "value": "浮" }
```

- `AND` 空子节点为真（无约束）；`OR` 空子节点为假；`NOT` 恰取一个子节点；
- `exists` 为唯一的一元操作符；
- 字符串比较在 `loose=true` 时先做 NFKC 归一化 + 大小写折叠；
- 数组字段的操作符语义见架构文档 §7.3（`contains` = 数组含该元素）。

本模块**不依赖索引**：索引（`infra/fts.py`）只负责给出候选集，最终判定一律回到这里，
保证「预筛只可能跳过错失，不可能改变语义」（架构文档 §7.3）。
"""

from __future__ import annotations

import dataclasses
import re
import time
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from . import naming
from .errors import E_QUERY_SYNTAX, W_CATEGORY_UNSPECIFIED, AppError
from .models import CATEGORY_FIELD
from .modules import ModuleAdapter
from .operators import NULLARY_OPERATORS, NUMERIC_OPERATORS, OPERATORS, resolve_operator

Logic = Literal["AND", "OR", "NOT"]
KIND_GROUP = "group"
KIND_LEAF = "leaf"


@dataclasses.dataclass(frozen=True)
class Leaf:
    field: str
    op: str
    value: Any = None
    kind: str = KIND_LEAF
    loose: bool = False


@dataclasses.dataclass(frozen=True)
class Group:
    logic: Logic
    children: tuple[Any, ...] = ()
    kind: str = KIND_GROUP
    loose: bool = False


Condition = Leaf | Group


# ---------------------------------------------------------------------------
# 解析与语法校验
# ---------------------------------------------------------------------------


def parse_condition(raw: Mapping[str, Any]) -> Condition:
    """把请求体中的条件节点解析为条件对象；非法结构抛 `E_QUERY_SYNTAX`。"""
    if not isinstance(raw, Mapping):
        raise AppError(
            E_QUERY_SYNTAX,
            f"条件节点应为对象，实际为 {type(raw).__name__}",
            hint='节点形状：{"kind":"group","logic":"AND","children":[...]} '
            '或 {"kind":"leaf","field":"name","op":"contains","value":"浮"}',
        )
    kind = str(raw.get("kind", "")).lower()
    if not kind:
        # 宽容写法：含 children 视为分组，含 field 视为叶子。
        kind = KIND_GROUP if "children" in raw or "logic" in raw else KIND_LEAF
    if kind == KIND_GROUP:
        return _parse_group(raw)
    if kind == KIND_LEAF:
        return _parse_leaf(raw)
    raise AppError(
        E_QUERY_SYNTAX,
        f"未知的条件节点类型「{raw.get('kind')!r}」",
        hint="kind 只能为 group 或 leaf",
    )


def _parse_group(raw: Mapping[str, Any]) -> Group:
    logic = str(raw.get("logic", "AND")).strip().upper()
    if logic not in ("AND", "OR", "NOT"):
        raise AppError(
            E_QUERY_SYNTAX,
            f"未知的逻辑运算符「{raw.get('logic')!r}」",
            field="logic",
            value=raw.get("logic"),
            hint="logic 只能为 AND / OR / NOT",
        )
    children_raw = raw.get("children", [])
    if children_raw is None:
        children_raw = []
    if not isinstance(children_raw, (list, tuple)):
        raise AppError(
            E_QUERY_SYNTAX,
            "group.children 应为数组",
            field="children",
            value=children_raw,
        )
    if logic == "NOT" and len(children_raw) != 1:
        raise AppError(
            E_QUERY_SYNTAX,
            "NOT 分组必须恰好包含一个子条件",
            field="children",
            value=len(children_raw),
        )
    children = tuple(parse_condition(child) for child in children_raw)
    return Group(logic=logic, children=children, loose=bool(raw.get("loose", False)))


def _parse_leaf(raw: Mapping[str, Any]) -> Leaf:
    field = raw.get("field")
    if not field or not isinstance(field, str):
        raise AppError(E_QUERY_SYNTAX, "叶子条件缺少 field", field="field")
    op_raw = raw.get("op", "eq")
    try:
        op = resolve_operator(str(op_raw))
    except KeyError:
        raise AppError(
            E_QUERY_SYNTAX,
            f"未知的操作符「{op_raw!r}」",
            field="op",
            value=op_raw,
            hint="可用操作符：" + "、".join(OPERATORS),
        ) from None

    if op not in NULLARY_OPERATORS and ("value" not in raw or raw.get("value") is None):
        raise AppError(
            E_QUERY_SYNTAX,
            f"操作符 {op} 需要一个 value",
            field=field,
            value=None,
            hint="exists 是无参操作符，用于判定字段非空",
        )

    if op == "in":
        value = raw.get("value")
        if not isinstance(value, (list, tuple, str)):
            raise AppError(
                E_QUERY_SYNTAX,
                "操作符 in 的 value 应为数组或字符串",
                field=field,
                value=value,
            )
    elif op in NUMERIC_OPERATORS and isinstance(raw.get("value"), str):
        try:
            float(raw["value"])
        except ValueError:
            raise AppError(
                E_QUERY_SYNTAX,
                f"操作符 {op} 需要数值，实际为「{raw['value']}」",
                field=field,
                value=raw["value"],
            ) from None

    return Leaf(
        field=field,
        op=op,
        value=raw.get("value"),
        loose=bool(raw.get("loose", False)),
    )


def describe(condition: Condition) -> dict[str, Any]:
    """回显规范化后的条件树，供前端确认实际生效的查询。"""
    if isinstance(condition, Group):
        return {
            "kind": KIND_GROUP,
            "logic": condition.logic,
            "children": [describe(c) for c in condition.children],
        }
    return {"kind": KIND_LEAF, "field": condition.field, "op": condition.op, "value": condition.value}


# ---------------------------------------------------------------------------
# 求值
# ---------------------------------------------------------------------------


def evaluate(condition: Condition | None, record: Mapping[str, Any]) -> bool:
    """判定单条记录是否命中条件树。`None` 表示无条件（恒真）。"""
    if condition is None:
        return True
    if isinstance(condition, Group):
        return _eval_group(condition, record)
    return _eval_leaf(condition, record)


def _eval_group(group: Group, record: Mapping[str, Any]) -> bool:
    if group.logic == "AND":
        return all(evaluate(child, record) for child in group.children)
    if group.logic == "OR":
        return any(evaluate(child, record) for child in group.children)
    return not evaluate(group.children[0], record)


def _eval_leaf(leaf: Leaf, record: Mapping[str, Any]) -> bool:
    value = naming.collect(record, leaf.field)
    loose = leaf.loose

    if leaf.op == "exists":
        # `exists` 的语义是「字段（数组）非空」，value 只是**判定方向**：
        # `value is False`（含显式 `false`）取反，其余（含缺省 / `true` / `null`）取正。
        return not value.is_empty if leaf.value is not False else value.is_empty

    if leaf.field == CATEGORY_FIELD and value.shape == "scalar":
        pass  # 合成分类字段参与普通标量语义

    if leaf.op in NUMERIC_OPERATORS:
        return _compare_numeric(leaf, value)

    if leaf.op == "eq":
        if value.shape == "scalar":
            return _scalar_eq(leaf, value, loose)
        if value.shape == "array":
            return _set_eq(leaf, value, loose)
        return _multi_eq(leaf, value, loose)

    if leaf.op == "ne":
        return not _eval_leaf(dataclasses.replace(leaf, op="eq"), record)

    if leaf.op == "contains":
        if value.shape == "array":
            return _array_contains(leaf, value, loose)
        if value.shape == "multi":
            return _multi_contains(leaf, value, loose)
        return _scalar_contains(leaf, value, loose)

    if leaf.op == "in":
        return _in(leaf, value, loose)

    if leaf.op == "startsWith":
        return _affix(leaf, value, loose, prefix=True)

    if leaf.op == "endsWith":
        return _affix(leaf, value, loose, prefix=False)

    # 解析阶段已保证操作符合法，走到这里说明实现遗漏。
    raise AppError(E_QUERY_SYNTAX, f"操作符 {leaf.op} 尚未实现")


def _fold(text: str, loose: bool) -> str:
    return naming.normalize(text, loose)


def _scalar_eq(leaf: Leaf, value: naming.FieldValue, loose: bool) -> bool:
    if not value.values:
        # 字段缺失：显式以 null 为值时不成立，避免把「缺字段」当成匹配。
        return leaf.value is None
    actual = value.values[0]
    if isinstance(leaf.value, str) and isinstance(actual, str):
        return _fold(actual, loose) == _fold(leaf.value, loose)
    return actual == leaf.value


def _set_eq(leaf: Leaf, value: naming.FieldValue, loose: bool) -> bool:
    """数组字段的 `eq` 为集合相等（架构文档 §7.3 语义表）。"""
    expected = leaf.value
    if not isinstance(expected, (list, tuple)):
        expected = [expected]
    actual = [str(v) for v in value.values]
    want = [str(v) for v in expected]
    if loose:
        actual = [_fold(v, True) for v in actual]
        want = [_fold(v, True) for v in want]
    return sorted(actual) == sorted(want)


def _multi_eq(leaf: Leaf, value: naming.FieldValue, loose: bool) -> bool:
    """多层数组路径：任一候选命中即成立（如 `prescription.pre_name eq 桂枝汤`）。"""
    wanted = (
        tuple(leaf.value) if isinstance(leaf.value, (list, tuple)) else (leaf.value,)
    )
    for item in value.values:
        for want in wanted:
            if isinstance(want, str) and isinstance(item, str):
                if _fold(item, loose) == _fold(want, loose):
                    return True
            elif item == want:
                return True
    return False


def _scalar_contains(leaf: Leaf, value: naming.FieldValue, loose: bool) -> bool:
    if not value.values:
        return False
    actual = value.values[0]
    if not isinstance(actual, str) or not isinstance(leaf.value, str):
        return False
    return _fold(leaf.value, loose) in _fold(actual, loose)


def _array_contains(leaf: Leaf, value: naming.FieldValue, loose: bool) -> bool:
    needle = leaf.value
    if isinstance(needle, (list, tuple)):
        # 数组字段 + 数组值：任一元素命中（等价于 in）。
        return any(_array_contains(dataclasses.replace(leaf, value=item), value, loose) for item in needle)
    for item in value.values:
        if not isinstance(item, str) or not isinstance(needle, str):
            if item == needle:
                return True
            continue
        if _fold(item, loose) == _fold(needle, loose):
            return True
        # 数组元素本身可能是一句话（如证候 symptom），允许子串命中
        if _fold(needle, loose) in _fold(item, loose):
            return True
    return False


def _multi_contains(leaf: Leaf, value: naming.FieldValue, loose: bool) -> bool:
    needle = leaf.value
    for item in value.values:
        if isinstance(item, str) and isinstance(needle, str):
            if _fold(needle, loose) in _fold(item, loose):
                return True
        elif isinstance(item, list) and isinstance(needle, str):
            if any(
                isinstance(x, str) and _fold(needle, loose) in _fold(x, loose) for x in item
            ):
                return True
        elif item == needle:
            return True
    return False


def _in(leaf: Leaf, value: naming.FieldValue, loose: bool) -> bool:
    raw = leaf.value
    candidates = [raw] if isinstance(raw, str) else [str(v) for v in raw]

    if value.shape == "array":
        actual = [str(v) for v in value.values]
        if loose:
            actual = [_fold(v, True) for v in actual]
            candidates = [_fold(v, True) for v in candidates]
        return bool(set(actual) & set(candidates))

    if value.shape == "multi":
        return any(
            _multi_eq(dataclasses.replace(leaf, op="eq", value=c), value, loose)
            for c in candidates
        )

    if not value.values:
        return False
    actual = value.values[0]
    if isinstance(actual, str):
        folded = _fold(actual, loose)
        return any(folded == _fold(c, loose) for c in candidates)
    return actual in raw if isinstance(raw, (list, tuple)) else actual == raw


def _affix(leaf: Leaf, value: naming.FieldValue, loose: bool, *, prefix: bool) -> bool:
    needle = leaf.value
    if not isinstance(needle, str):
        return False
    folded = _fold(needle, loose)
    for item in value.values:
        if not isinstance(item, str):
            continue
        text = _fold(item, loose)
        if (text.startswith(folded) if prefix else text.endswith(folded)):
            return True
    return False


def _compare_numeric(leaf: Leaf, value: naming.FieldValue) -> bool:
    """`gt` / `lt`：标量比数值，数组（含 `symptom.size`）比长度。"""
    actual = value.values[0] if value.shape == "scalar" and value.values else None
    if value.shape != "scalar":
        actual = value.size
    if actual is None:
        return False
    try:
        number = float(actual)
    except (TypeError, ValueError):
        return False
    try:
        target = float(leaf.value)
    except (TypeError, ValueError):
        return False
    return number > target if leaf.op == "gt" else number < target


def filter_records(
    condition: Condition | None, records: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    return [record for record in records if evaluate(condition, record)]


# ---------------------------------------------------------------------------
# 排序 / 分页 / 投影
# ---------------------------------------------------------------------------


def sort_records(
    records: list[dict[str, Any]],
    order_by: str | None,
    order: str = "asc",
    *,
    category_axis: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """按字段排序。

    - `order_by` 为空时不排序（保持文件中的原始顺序），符合需求文档 §8.6「默认按文件顺序」；
    - `order_by="_category"` 时按 `category_axis` 的分类顺序排序，用于脉诊「分类即检索轴」
      （同一分类内的条目相邻，便于两两比对）；
    - 中文排序使用码位序，保证跨平台一致；
    - 字段缺失的条目统一排到末尾。
    """
    if not order_by:
        return records

    reverse = str(order).lower() == "desc"
    axis_index: dict[str, int] = {}
    if category_axis:
        axis_index = {key: pos for pos, key in enumerate(category_axis)}

    field = order_by
    if field == CATEGORY_FIELD and axis_index:
        def category_key(record: dict[str, Any]) -> tuple[Any, ...]:
            raw = record.get(CATEGORY_FIELD)
            index = axis_index.get(str(raw), len(axis_index))
            # 未知分类排在已知分类之后，但仍按名称排序以保持确定性。
            return (index if raw is not None and str(raw) in axis_index else 1, index, str(raw or ""))

        return sorted(records, key=category_key, reverse=reverse)

    def value_key(record: dict[str, Any]) -> tuple[Any, ...]:
        value = naming.collect(record, field)
        scalar = naming.as_scalar(value)
        if scalar is None or _is_blank(scalar):
            return (1, 0, "")
        if isinstance(scalar, bool):
            return (0, float(scalar), "")
        if isinstance(scalar, (int, float)):
            return (0, float(scalar), "")
        try:
            return (0, float(scalar), "")
        except (TypeError, ValueError):
            return (0, 0, str(scalar))

    return sorted(records, key=value_key, reverse=reverse)


def _is_blank(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


@dataclasses.dataclass
class Page:
    items: list[dict[str, Any]]
    hits: int
    page: int
    page_size: int
    pages: int
    truncated: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "hits": self.hits,
            "page": self.page,
            "page_size": self.page_size,
            "pages": self.pages,
            "truncated": self.truncated,
        }


def paginate(records: list[dict[str, Any]], page: int = 1, page_size: int = 20) -> Page:
    page = max(1, int(page or 1))
    page_size = int(page_size or 0)
    if page_size <= 0:
        page_size = 20
    total = len(records)
    pages = (total + page_size - 1) // page_size if total else 0
    start = (page - 1) * page_size
    items = records[start : start + page_size]
    return Page(
        items=items,
        hits=total,
        page=page,
        page_size=page_size,
        pages=pages,
        truncated=start + page_size < total,
    )


def project(record: Mapping[str, Any], fields: Sequence[str] | None) -> dict[str, Any]:
    """投影。未指定则返回整条；指定时按请求顺序输出，缺失字段以 `None` 占位。"""
    if not fields:
        return dict(record)
    if len(fields) == 1 and fields[0] == "*":
        return dict(record)
    out: dict[str, Any] = {}
    for field in fields:
        value = naming.collect(record, field)
        if value.shape == "scalar":
            out[field] = value.values[0] if value.values else None
        elif value.shape == "array":
            out[field] = list(value.values)
        else:
            out[field] = [v for v in value.values if not isinstance(v, list)] or list(value.values)
    return out


def hunts_terms(condition: Condition | None) -> list[tuple[str, str, Any]]:
    """抽取可安全用于**索引预筛**的叶子条件，返回 `(field, op, value)` 列表。

    只有 AND 链上的条件才能作为候选集约束：OR / NOT 的任一侧都可能命中，
    若拿它们做预筛会漏掉真实命中，破坏「预筛不改变语义」的不变量。
    """
    out: list[tuple[str, str, Any]] = []
    if condition is None:
        return out
    if isinstance(condition, Leaf):
        out.append((condition.field, condition.op, condition.value))
        return out
    if condition.logic == "AND":
        for child in condition.children:
            out.extend(hunts_terms(child))
    return out


def has_category_constraint(condition: Condition | None) -> bool:
    """判断条件树是否已约束分类——对应脉诊「分类即检索轴」的消歧要求。"""
    if condition is None:
        return False
    if isinstance(condition, Leaf):
        return naming.head_field(condition.field) == CATEGORY_FIELD
    return any(has_category_constraint(child) for child in condition.children)


def category_hint(adapter: ModuleAdapter, condition: Condition | None) -> list[str]:
    """知识文件未携带分类约束时给出告警（需求文档 §4.1.4.2 待决事项）。

    告警是**条件性的**：`category_axis` / `shapes` 是模型级静态元数据，与具体
    查询条件无关，所以判据必须落在条件树上。逐叶子检查「该条件是否恰好命中
    歧义定位字段」：

    - `locate="single"`（证候 / 中药 / 方剂）的键字段全局唯一，无需分类约束；
    - `locate="composite"`（脉诊 / 舌诊）中，只有**多个结构共用同一定位字段**
      （舌诊结构一与结构三都用 `type`）才会产生歧义。舌诊的结构二用 `region`、
      文献出处用 `name`，这两个字段在各自分类内唯一，因此按 `region` / `name`
      或是按内容字段（`feature` 等）查询时给出「建议补分类」是误导性告警。
    """
    if condition is None or adapter.category_axis is None:
        return []
    if has_category_constraint(condition):
        return []
    ambiguous = _ambiguous_key_fields(adapter)
    if not ambiguous or not _mentions_field(condition, ambiguous):
        return []
    # 用模块自己的 `key_field` 命名而不是硬编码「脉名」——舌诊的定位字段随
    # 结构在 `type` / `region` / `name` 之间变化（§4.1.4.1）。
    return [
        f"{W_CATEGORY_UNSPECIFIED}: {adapter.target} 为复合键数据集，"
        f"定位字段（{'/'.join(ambiguous)}）的取值可能出现在多个分类；"
        f"未指定 {adapter.category_axis.field} 时限定时，命中结果跨分类，"
        "建议补充分类条件以消歧",
    ]


def _mentions_field(condition: Condition, fields: Iterable[str]) -> bool:
    """条件树中是否出现给定的字段（含 `.size` 等派生路径的路径首段）。"""
    wanted = set(fields)
    if isinstance(condition, Leaf):
        return naming.head_field(condition.field) in wanted
    return any(_mentions_field(child, wanted) for child in condition.children)


def _ambiguous_key_fields(adapter: ModuleAdapter) -> list[str]:
    """覆盖了多个分类的定位字段（即单独使用会产生跨分类歧义的字段）。

    判据是**该字段作为定位键覆盖的分类数**，而不是「被几个结构声明」：脉诊
    只有一个结构（10 个分类都用 `name` 定位），单单按脉名查询同样会跨分类；
    舌诊的 `type` 被结构一（8 分类）与结构三（1 分类）共用，而 `region` /
    `name` 各自只服务一个分类。
    """
    coverage: dict[str, int] = {}
    for shape in adapter.shapes:
        coverage[shape.key_field] = coverage.get(shape.key_field, 0) + len(shape.applies_to)
    return sorted({field for field, count in coverage.items() if count > 1})


class Timer:
    """轻量计时器，用于响应中的 `elapsed_ms`。"""

    def __init__(self) -> None:
        self._start = time.perf_counter()

    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self._start) * 1000, 3)


#: 供前端「条件树构建器」使用的字段与操作符清单。
def operator_catalog() -> dict[str, Any]:
    return {
        "operators": list(OPERATORS),
        "numeric": sorted(NUMERIC_OPERATORS),
        "nullary": sorted(NULLARY_OPERATORS),
        "logic": ["AND", "OR", "NOT"],
    }


#: 供查询层做字段合法性提示（未知字段不报错，只是不会命中）。
def validate_field_names(condition: Condition | None, known: Iterable[str]) -> list[str]:
    """返回**未知字段名**列表（去重、保持出现顺序）。

    只返回字段名而非整句提示，调用方才能把它放进错误响应的 `field` 槽位
    （实测缺陷：此前返回整句 `字段「x」不在已知字段集合内…`，接口层把整句当作
    字段名回显，前端无法据此高亮表单项）。
    """
    known_set = set(known)
    out: list[str] = []
    if condition is None:
        return out
    if isinstance(condition, Leaf):
        head = naming.head_field(condition.field)
        # `_category` / `_key` 等合成字段不在 `model.field_names` 里，但完全合法。
        if head not in known_set and head not in naming.SYNTHETIC_FIELDS:
            out.append(head)
        return out
    for child in condition.children:
        for name in validate_field_names(child, known_set):
            if name not in out:
                out.append(name)
    return out


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def field_is_ident(path: str) -> bool:
    """字段路径是否由合法标识符段组成（防注入式拼接）。"""
    return all(_IDENT.match(part) for part in naming.split_path(path))

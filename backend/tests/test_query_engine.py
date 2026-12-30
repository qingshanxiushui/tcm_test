"""查询引擎（需求文档 §7.3 操作符语义表）——以舌诊 4 种结构为真实语料。

舌诊是唯一的多元素结构模块，多条件查询（分类 + 内容 + 复合键定位）是本次
「查询支持按多个条件查询」验收点的核心。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain import naming, query_engine
from app.domain.errors import E_QUERY_SYNTAX, W_CATEGORY_UNSPECIFIED, AppError
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES
from app.infra import tree as tree_mod
from app.services import query_records
from app.services.context import ServiceContext

pytestmark = pytest.mark.tongue

TARGET = "tongue"


def leaf(field: str, op: str, value=None) -> dict:
    return {"kind": "leaf", "field": field, "op": op, "value": value}


def group(logic: str, *children: dict) -> dict:
    return {"kind": "group", "logic": logic, "children": list(children)}


@pytest.fixture(scope="module")
def records(real_data_root: Path) -> list[dict]:
    model = MODELS[TARGET]
    raw = (real_data_root / model.filename).read_bytes()
    tree = tree_mod.refresh_from_bytes(model, raw)
    return [flat for _, flat in tree_mod.iter_flat(model, tree)]


# ---------------------------------------------------------------------------
# 条件树解析
# ---------------------------------------------------------------------------


def test_parse_leaf_and_aliases() -> None:
    # `op` 是唯一的操作符键；`CONTAINS` 经 `resolve_operator` 归一化为小写。
    cond = query_engine.parse_condition({"field": "feature", "op": "CONTAINS", "value": "舌体"})
    assert isinstance(cond, query_engine.Leaf)
    assert (cond.field, cond.op, cond.value) == ("feature", "contains", "舌体")

    # 别名（`starts_with` / `ends_with`）与连字符形式归一化到规范名。
    assert query_engine.parse_condition(
        {"field": "type", "op": "starts_with", "value": "淡"}
    ).op == "startsWith"
    assert query_engine.parse_condition(
        {"field": "type", "op": "ends-with", "value": "舌"}
    ).op == "endsWith"

    # 缺省 `op` 视为 `eq`。
    assert query_engine.parse_condition({"field": "type", "value": "淡白舌"}).op == "eq"


def test_parse_has_no_operator_as_key_shorthand() -> None:
    """**没有**「以操作符名做键」的简写：只认 `op`，其余键被忽略。"""
    with pytest.raises(AppError) as caught:
        query_engine.parse_condition({"field": "feature", "contains": "舌体"})
    assert caught.value.code == E_QUERY_SYNTAX

    # 显式 `op` + 未知键时不报错（未知键不参与解析）。
    cond = query_engine.parse_condition({"field": "type", "op": "eq", "value": "红舌", "x": 1})
    assert cond.value == "红舌"


def test_parse_group_and_implicit_and() -> None:
    cond = query_engine.parse_condition(
        {"children": [leaf("feature", "contains", "淡"), leaf("type", "eq", "淡白舌")]}
    )
    assert isinstance(cond, query_engine.Group)
    assert cond.logic == "AND"


def test_parse_rejects_malformed_nodes() -> None:
    with pytest.raises(AppError) as caught:
        query_engine.parse_condition(leaf("feature", "contains"))
    assert caught.value.code == E_QUERY_SYNTAX

    with pytest.raises(AppError) as caught:
        query_engine.parse_condition(leaf("feature", "no_such_op", "x"))
    assert caught.value.code == E_QUERY_SYNTAX

    # NOT 必须恰好一个子条件：0 个与 2 个都拒绝（`_parse_group` 的 `!= 1`）。
    with pytest.raises(AppError) as caught:
        query_engine.parse_condition(group("NOT", leaf("a", "exists"), leaf("b", "exists")))
    assert caught.value.code == E_QUERY_SYNTAX
    assert "NOT" in caught.value.message

    with pytest.raises(AppError):
        query_engine.parse_condition(group("NOT"))
    with pytest.raises(AppError):
        query_engine.parse_condition(group("XOR", leaf("a", "exists")))
    with pytest.raises(AppError):
        query_engine.parse_condition(42)


def test_describe_roundtrips_tree() -> None:
    cond = query_engine.parse_condition(
        group("AND", leaf("_category", "eq", "coating_color"), leaf("feature", "contains", "白"))
    )
    described = query_engine.describe(cond)
    assert described["logic"] == "AND"
    assert [c["field"] for c in described["children"]] == [CATEGORY_FIELD, "feature"]


# ---------------------------------------------------------------------------
# 操作符语义（§7.3）
# ---------------------------------------------------------------------------


def _count(records, raw) -> int:
    cond = query_engine.parse_condition(raw)
    return len(query_engine.filter_records(cond, records))


def test_group_identity() -> None:
    assert query_engine.evaluate(None, {"a": 1}) is True
    # AND 空子节点恒真，OR 空子节点恒假（De Morgan 一致性）。
    assert query_engine.evaluate(query_engine.Group("AND"), {"a": 1}) is True
    assert query_engine.evaluate(query_engine.Group("OR"), {"a": 1}) is False


def test_eq_on_scalar_and_multi() -> None:
    cond = query_engine.parse_condition(leaf("type", "eq", "淡白舌"))
    hit = query_engine.filter_records(cond, [{"type": "淡白舌"}, {"type": "红舌"}])
    assert [r["type"] for r in hit] == ["淡白舌"]

    # 真实数据里 `correspondence` 是**标量**（117/117 实测），不是多值字段。
    integrated = [
        {"region": "舌尖", "correspondence": "心肺"},
        {"region": "舌中", "correspondence": "脾胃"},
    ]
    cond = query_engine.parse_condition(leaf("correspondence", "eq", "心肺"))
    assert query_engine.filter_records(cond, integrated) == [integrated[0]]

    # 多层数组路径才是 `multi`：任一候选值命中即成立。
    nested = [{"prescription": [{"pre_name": "桂枝汤"}]}]
    cond = query_engine.parse_condition(leaf("prescription.pre_name", "eq", "桂枝汤"))
    assert query_engine.filter_records(cond, nested) == nested


def test_ne_is_complement_of_eq() -> None:
    cond = query_engine.parse_condition(leaf("type", "ne", "淡白舌"))
    records = [{"type": "淡白舌"}, {"type": "红舌"}]
    assert len(query_engine.filter_records(cond, records)) == 1

    # 空值条目：`ne` 对缺失字段为真（「不是淡白舌」的松散语义）
    assert query_engine.filter_records(cond, [{"type": ""}]) == [{"type": ""}]


def test_exists_distinguishes_empty_and_absent() -> None:
    """`exists` 的语义是「字段（数组）非空」；`value is False` 取反。

    注意路径**存在但值为空字符串**（`"region": ""`）与路径**不存在**都判为
    `exists=false`（`FieldValue.is_empty` 对两者都返回 True）。
    """
    records = [{"type": "A", "region": "舌尖"}, {"type": "B"}, {"type": "C", "region": ""}]
    yes = query_engine.parse_condition(leaf("region", "exists", True))
    no = query_engine.parse_condition(leaf("region", "exists", False))
    assert [r["type"] for r in query_engine.filter_records(yes, records)] == ["A"]
    assert [r["type"] for r in query_engine.filter_records(no, records)] == ["B", "C"]

    # 缺省的 value（`exists` 的 value 在解析阶段即被丢弃）同样是正向判定。
    default = query_engine.parse_condition(leaf("region", "exists"))
    assert query_engine.parse_condition(leaf("region", "exists")).value is None
    assert query_engine.filter_records(default, records) == query_engine.filter_records(yes, records)

    # 多层路径穿过数组：候选值全为空即 `exists=false`。
    nested = {"prescription": [{"pre_name": ""}, {"pre_name": ""}]}
    assert query_engine.evaluate(
        query_engine.parse_condition(leaf("prescription.pre_name", "exists", False)), nested
    )

    # 数组字段：`exists` 即「数组非空」。
    assert query_engine.evaluate(
        query_engine.parse_condition(leaf("a", "exists", True)), {"a": ["x"]}
    )
    assert query_engine.evaluate(
        query_engine.parse_condition(leaf("a", "exists", False)), {"a": []}
    )


def test_contains_on_scalar_array_and_multi() -> None:
    records = [
        {"type": "A", "feature": "舌体淡白"},
        {"type": "B", "feature": "舌体红绛"},
        {"type": "C", "prescription": [{"pre_name": "桂枝汤"}, {"pre_name": "麻黄汤"}]},
        {"type": "D", "prescription": [{"pre_name": "白虎汤"}]},
    ]
    scalar = query_engine.filter_records(
        query_engine.parse_condition(leaf("feature", "contains", "淡")), records
    )
    assert [r["type"] for r in scalar] == ["A"]

    # 多层数组路径（`multi`）：任一候选值含该子串即命中。
    multi = query_engine.filter_records(
        query_engine.parse_condition(leaf("prescription.pre_name", "contains", "桂枝")), records
    )
    assert [r["type"] for r in multi] == ["C"]

    # 数组形态：任一元素含该子串即命中（允许元素本身是一句话）。
    arrays = [{"a": ["舌体淡白", "舌苔白"]}, {"a": ["舌体红绛"]}]
    hits = query_engine.filter_records(
        query_engine.parse_condition(leaf("a", "contains", "淡白")), arrays
    )
    assert hits == [arrays[0]]


def test_starts_ends_with() -> None:
    records = [{"type": "淡白舌"}, {"type": "红舌"}, {"type": "舌色淡"}]
    starts = query_engine.filter_records(
        query_engine.parse_condition(leaf("type", "startsWith", "淡")), records
    )
    ends = query_engine.filter_records(
        query_engine.parse_condition(leaf("type", "endsWith", "舌")), records
    )
    assert [r["type"] for r in starts] == ["淡白舌"]
    assert [r["type"] for r in ends] == ["淡白舌", "红舌"]


def test_in_operator() -> None:
    records = [{"_category": "tongue_color"}, {"_category": "coating_color"}, {"_category": "x"}]
    cond = query_engine.parse_condition(
        leaf(CATEGORY_FIELD, "in", ["tongue_color", "coating_color"])
    )
    assert query_engine.filter_records(cond, records) == records[:2]

    # 数组形态：数组与给定集合有交集即命中。
    arrays = [{"a": ["x", "y"]}, {"a": ["z"]}, {"a": []}]
    hits = query_engine.filter_records(
        query_engine.parse_condition(leaf("a", "in", ["z", "w"])), arrays
    )
    assert hits == [arrays[1]]


def test_in_string_value_is_a_single_candidate() -> None:
    """`in` 的字符串 value 是**单个候选值**，不按逗号切分（EBNF 只定义数组形式）。"""
    records = [{"_category": "tongue_color"}, {"_category": "coating_color"}]
    single = query_engine.parse_condition(leaf(CATEGORY_FIELD, "in", "tongue_color"))
    assert query_engine.filter_records(single, records) == records[:1]

    comma = query_engine.parse_condition(leaf(CATEGORY_FIELD, "in", "tongue_color,coating_color"))
    assert query_engine.filter_records(comma, records) == []

    # 索引层同样按「单一候选」处理（与精筛一致）。
    assert query_engine.hunts_terms(comma) == [(CATEGORY_FIELD, "in", "tongue_color,coating_color")]


def test_gt_lt_on_numeric_path_and_non_numeric_value() -> None:
    field = "correspondence.size"
    records = [{"correspondence": ["A"]}, {"correspondence": ["A", "B", "C"]}]
    gt = query_engine.filter_records(
        query_engine.parse_condition(leaf(field, "gt", 1)), records
    )
    assert len(gt) == 1

    lt = query_engine.filter_records(
        query_engine.parse_condition(leaf(field, "lt", 2)), records
    )
    assert len(lt) == 1

    # 非数值路径（这里是标量字符串「心肺」）→ 恒假（不抛错）。
    strings = [{"correspondence": "心肺"}, {"correspondence": "脾胃"}]
    bad = query_engine.parse_condition(leaf("correspondence", "gt", 1))
    assert query_engine.filter_records(bad, strings) == []


def test_numeric_operator_rejects_non_numeric_literal() -> None:
    """`gt` / `lt` 的**字面值**必须是数字（解析阶段即拒绝），不同于路径值。"""
    with pytest.raises(AppError) as caught:
        query_engine.parse_condition(leaf("a.size", "gt", "不是数字"))
    assert caught.value.code == E_QUERY_SYNTAX
    assert "数值" in caught.value.message


def test_loose_normalization_is_case_and_width_insensitive() -> None:
    assert naming.normalize("ＡＢＣ", True) == naming.normalize("ABC", True) == "abc"
    assert naming.normalize("ABC") == "ABC"

    records = [{"type": "ABC"}, {"type": "ＡＢＣ"}, {"type": "红舌"}]
    strict = query_engine.filter_records(
        query_engine.parse_condition(leaf("type", "eq", "abc")), records
    )
    assert strict == []

    loose = query_engine.parse_condition(
        {"kind": "leaf", "field": "type", "op": "eq", "value": "abc", "loose": True}
    )
    assert [r["type"] for r in query_engine.filter_records(loose, records)] == ["ABC", "ＡＢＣ"]


def test_loose_does_not_fold_ideographic_space() -> None:
    """NFKC 折叠全角**字母**，但 `U+3000`（表意空格）不在折叠范围，故不被裁剪。

    实测：`normalize("\\u3000ＡＢＣ\\u3000", True) == " abc "` —— 前后的
    `U+3000` 原样保留，因此这类值不会被松散匹配到 `"abc"`。
    """
    assert naming.normalize("\u3000ＡＢＣ\u3000", True) == " abc "
    assert naming.normalize("\u3000ＡＢＣ\u3000", True) != "abc"


def test_array_eq_requires_set_equality() -> None:
    records = [{"a": ["x", "y"]}, {"a": ["y", "x"]}, {"a": ["x"]}]
    cond = query_engine.parse_condition(leaf("a", "eq", ["x", "y"]))
    assert len(query_engine.filter_records(cond, records)) == 2


def test_nested_not_over_and() -> None:
    records = [
        {"type": "A", "feature": "舌体淡白"},
        {"type": "B", "feature": "舌体淡白红绛"},
        {"type": "C", "feature": "舌体红绛"},
    ]
    cond = query_engine.parse_condition(
        group("AND", group("NOT", leaf("feature", "contains", "红绛")),
              leaf("feature", "contains", "淡白"))
    )
    assert [r["type"] for r in query_engine.filter_records(cond, records)] == ["A"]


# ---------------------------------------------------------------------------
# 预筛安全性：`hunts_terms` 只取 AND 链
# ---------------------------------------------------------------------------


def test_hunts_terms_only_walks_and_chain() -> None:
    cond = query_engine.parse_condition(
        group("AND", leaf("type", "eq", "淡白舌"), group("OR", leaf("feature", "contains", "淡"),
                                                        leaf("coating", "contains", "白")))
    )
    assert query_engine.hunts_terms(cond) == [("type", "eq", "淡白舌")]

    cond = query_engine.parse_condition(
        group("OR", leaf("type", "eq", "淡白舌"), leaf("feature", "contains", "淡"))
    )
    assert query_engine.hunts_terms(cond) == []


def test_prefilter_is_a_safe_superset(records: list[dict]) -> None:
    """真实语料上的核心不变量：预筛候选 ⊇ 真实命中（AND 链条件）。"""
    model = MODELS[TARGET]
    probe_conditions = [
        leaf(CATEGORY_FIELD, "eq", "tongue_color"),
        group("AND", leaf(CATEGORY_FIELD, "eq", "coating_color"),
              leaf("feature", "contains", "舌苔")),
        group("AND", leaf("feature", "contains", "舌体"), leaf("significance", "exists", True)),
        group("AND", leaf("type", "eq", "淡白舌"),
              group("OR", leaf("feature", "contains", "淡"), leaf("feature", "contains", "白"))),
        leaf("correspondence", "contains", "心"),
    ]
    for raw in probe_conditions:
        cond = query_engine.parse_condition(raw)
        terms = query_engine.hunts_terms(cond)
        assert terms, f"该条件应至少抽出一个预筛项：{raw}"
        truth = {id(r) for r in query_engine.filter_records(cond, records)}
        # 逐项取候选集合并求交（与 `IndexDb.candidates` 的 AND 链语义一致）。
        candidate_pool: set[int] | None = None
        for field_name, op, value in terms:
            subset = {
                id(r)
                for r in query_engine.filter_records(
                    query_engine.parse_condition(
                        {"kind": "leaf", "field": field_name, "op": op, "value": value}
                    ),
                    records,
                )
            }
            candidate_pool = subset if candidate_pool is None else candidate_pool & subset
        assert truth <= (candidate_pool or set())
    assert model.record_count == len(records) == 117


def test_prefilter_is_skipped_for_or_and_bare_not(records: list[dict]) -> None:
    """OR 与裸 NOT 不参与预筛（`terms` 为空），否则会漏掉真实命中。

    注意 `startsWith` **会**被抽取为预筛项：`_term_candidates` 对它返回 `None`
    表示「无法从索引得到候选集」，于是 `candidates` 直接放弃约束（而不是漏筛）。
    """
    or_cond = group(
        "OR", leaf("type", "eq", "淡白舌"), leaf("type", "eq", "红舌")
    )
    assert query_engine.hunts_terms(query_engine.parse_condition(or_cond)) == []
    assert query_engine.hunts_terms(
        query_engine.parse_condition(group("NOT", leaf("type", "eq", "淡白舌")))
    ) == []
    assert query_engine.hunts_terms(
        query_engine.parse_condition(leaf("type", "startsWith", "淡"))
    ) == [("type", "startsWith", "淡")]

    # 枚举分类本身是安全预筛项，但它只在 AND 链上才会被抽取。
    assert query_engine.hunts_terms(
        query_engine.parse_condition(
            group("AND", leaf(CATEGORY_FIELD, "eq", "tongue_color"),
                  leaf("feature", "contains", "舌苔"))
        )
    ) == [(CATEGORY_FIELD, "eq", "tongue_color"), ("feature", "contains", "舌苔")]

    # OR 侧按分类枚举是**非连续**区间（`in` 按分类逐个取候选并集）：
    # `tongue_color` 11 + `coating_nature` 18 = 29，实测一致。
    hits_or = query_engine.filter_records(
        query_engine.parse_condition(
            group("OR", leaf(CATEGORY_FIELD, "eq", "tongue_color"),
                  leaf(CATEGORY_FIELD, "eq", "coating_nature"))
        ),
        records,
    )
    assert len(hits_or) == 29
    assert len(query_engine.filter_records(query_engine.parse_condition(or_cond), records)) == 2


# ---------------------------------------------------------------------------
# 排序 / 分页 / 投影
# ---------------------------------------------------------------------------


def test_sort_by_category_axis_preserves_ordinal_order(records: list[dict]) -> None:
    axis = MODULES[TARGET].category_axis.ordered
    ordered = query_engine.sort_records(
        list(records), CATEGORY_FIELD, "asc", category_axis=axis
    )
    categories = [r[CATEGORY_FIELD] for r in ordered]
    ranks = [axis.index(c) for c in categories]
    assert ranks == sorted(ranks)
    assert set(categories) == set(axis)


def test_sort_without_order_by_keeps_file_order(records: list[dict]) -> None:
    assert query_engine.sort_records(list(records), None) == records


def test_sort_puts_missing_last_on_ascending() -> None:
    """`asc` 把空值 / 缺失字段排到末尾。"""
    records = [{"type": ""}, {"type": "B"}, {"type": "A"}]
    asc = query_engine.sort_records(records, "type", "asc")
    assert [r["type"] for r in asc] == ["A", "B", ""]


def test_sort_descending_puts_missing_first() -> None:
    """`desc` 只是 `reverse=True`，因此空值 / 缺失字段被翻到**最前**。

    实测：`sort_records([{x:1},{type:'B'},{type:'A'}], 'type', 'desc')`
    → `[缺失, 'B', 'A']`。这是既有实现的真实行为。
    """
    records = [{"x": 1}, {"type": "B"}, {"type": "A"}]
    desc = query_engine.sort_records(records, "type", "desc")
    assert [r.get("type") for r in desc] == [None, "B", "A"]


def test_paginate_bounds() -> None:
    items = list(range(117))
    page = query_engine.paginate(items, 3, 50)
    assert page.page == 3 and page.page_size == 50 and page.pages == 3
    assert page.items[:3] == [100, 101, 102]
    assert page.truncated is False

    page = query_engine.paginate(items, 1, 20)
    assert page.hits == 117 and page.pages == 6 and page.truncated is True

    page = query_engine.paginate(items, 99, 20)
    assert page.items == [] and page.truncated is False


def test_project_by_structure_field() -> None:
    record = {"type": "淡白舌", "feature": "舌体淡白", "correspondence": "心肺"}
    picked = query_engine.project(record, ["type", "feature"])
    assert picked == {"type": "淡白舌", "feature": "舌体淡白"}
    assert query_engine.project(record, None) == record
    assert query_engine.project(record, ["*"]) == record
    assert query_engine.project(record, ["region"]) == {"region": None}


def test_field_is_ident() -> None:
    assert query_engine.field_is_ident("feature")
    assert query_engine.field_is_ident("correspondence.size")
    # `_category` / `category_label` 是**合成字段**，但仍是合法标识符。
    assert query_engine.field_is_ident(CATEGORY_FIELD)
    assert query_engine.field_is_ident("category_label")
    assert not query_engine.field_is_ident("feature; DROP TABLE record")
    assert not query_engine.field_is_ident("feature->x")
    # 空路径拆成 0 段，`all(...)` 对空序列为真 → 认为是合法标识符。
    # 这是 `field_is_ident` 的真实行为（`""` 最终会作为未知字段被拒绝）。
    assert query_engine.field_is_ident("") is True


def test_operator_catalog_lists_all_operators() -> None:
    catalog = query_engine.operator_catalog()
    assert set(catalog["operators"]) == {
        "eq", "ne", "contains", "startsWith", "endsWith", "in", "exists", "gt", "lt",
    }
    assert catalog["numeric"] == ["gt", "lt"]
    assert catalog["nullary"] == ["exists"]


# ---------------------------------------------------------------------------
# 分类歧义告警（§4.1.4.2 待决事项）
# ---------------------------------------------------------------------------


def test_category_hint_when_missing() -> None:
    adapter = MODULES[TARGET]
    assert query_engine.category_hint(adapter, None) == []

    # 未指定分类 → 告警（仅针对会跨分类的定位字段 `type`）。
    warns = query_engine.category_hint(
        adapter, query_engine.parse_condition(leaf("type", "eq", "淡白舌"))
    )
    assert warns and W_CATEGORY_UNSPECIFIED in warns[0]
    assert "定位字段（type）" in warns[0]

    assert query_engine.has_category_constraint(
        query_engine.parse_condition(leaf(CATEGORY_FIELD, "eq", "tongue_color"))
    )
    assert query_engine.category_hint(
        adapter, query_engine.parse_condition(leaf(CATEGORY_FIELD, "eq", "tongue_color"))
    ) == []


def test_category_hint_only_for_ambiguous_key_fields() -> None:
    """`region` / `name` 各自只服务一个分类，单独使用时不应报消歧告警。"""
    adapter = MODULES[TARGET]
    for field_name in ("region", "name"):
        cond = query_engine.parse_condition(leaf(field_name, "contains", "舌"))
        assert query_engine.category_hint(adapter, cond) == [], field_name

    # 内容字段（`feature` 等）与歧义定位字段无关，同样不告警。
    content = query_engine.parse_condition(leaf("feature", "contains", "舌苔"))
    assert query_engine.category_hint(adapter, content) == []

    # 结构一（8 分类）与结构三（1 分类）共用 `type` → 覆盖 9 个分类，需要消歧。
    assert query_engine._ambiguous_key_fields(adapter) == ["type"]
    assert query_engine.category_hint(
        adapter,
        query_engine.parse_condition(
            group("AND", leaf("type", "eq", "淡白舌"), leaf("feature", "contains", "舌"))
        ),
    )

    # 脉诊只有一个结构，但该结构覆盖 10 个分类，同样需要消歧。
    assert query_engine._ambiguous_key_fields(MODULES["pulse"]) == ["name"]
    assert query_engine.category_hint(
        MODULES["pulse"], query_engine.parse_condition(leaf("name", "eq", "浮脉"))
    )
    # 单结构模块的 `applies_to` 为空 → 定位字段不算歧义（`locate="single"`）。
    assert query_engine._ambiguous_key_fields(MODULES["medicine"]) == []


def test_validate_field_names_warns_but_does_not_raise() -> None:
    cond = query_engine.parse_condition(
        group("AND", leaf("feature", "contains", "x"), leaf("不存在字段", "eq", "y"))
    )
    warns = query_engine.validate_field_names(cond, MODELS[TARGET].field_names)
    assert len(warns) == 1 and "不存在字段" in warns[0]

    # 合成字段（`naming.SYNTHETIC_FIELDS`）不在 `field_names` 里，但必须放行。
    for synthetic in naming.SYNTHETIC_FIELDS:
        clean = query_engine.parse_condition(leaf(synthetic, "exists", True))
        assert query_engine.validate_field_names(clean, MODELS[TARGET].field_names) == []

    # `.size` 派生路径按 `head_field` 归并，不误报。
    sized = query_engine.parse_condition(leaf("tongue_body.size", "gt", 1))
    assert query_engine.validate_field_names(sized, MODELS[TARGET].field_names) == []


# ---------------------------------------------------------------------------
# 服务层多条件查询（端到端）
# ---------------------------------------------------------------------------


@pytest.fixture
def service_ctx(indexed_ctx: ServiceContext) -> ServiceContext:
    """带索引的服务上下文——多条件查询的验收点要求预筛与精筛都真实执行。"""
    return indexed_ctx


def test_query_multi_condition_and(service_ctx: ServiceContext) -> None:
    result = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=group("AND", leaf(CATEGORY_FIELD, "eq", "coating_color"),
                       leaf("feature", "contains", "舌苔")),
        ),
    )
    assert result["hits"] == 1  # 实测：coating_color 内 `feature` 含「舌苔」仅 1 条
    assert all(item["category"] == "coating_color" for item in result["items"])
    assert all(item["category_label"] for item in result["items"])
    assert result["warnings"] == []

    # 分类条件本身就是预筛项：索引可用时 `index_used=True`，且与全量精筛一致。
    exact = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=group("AND", leaf(CATEGORY_FIELD, "eq", "coating_color"),
                       leaf("feature", "contains", "舌苔")),
            exact=True,
        ),
    )
    assert exact["hits"] == result["hits"] == 1
    assert result["index_used"] is True and exact["index_used"] is False


def test_query_by_composite_key_parts(service_ctx: ServiceContext) -> None:
    """结构二用 `region` 定位；结构三用 `type` 定位但含二元组字段。"""
    region = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=group("AND", leaf(CATEGORY_FIELD, "eq", "tongue_region"),
                       leaf("region", "contains", "舌")),
            page_size=100,
        ),
    )
    assert region["hits"] == 6
    first = region["items"][0]["record"]
    assert first["_key"] == f"tongue_region\x1f{first['region']}"
    assert first["category_label"] == MODULES[TARGET].category_axis.label_of("tongue_region")

    combo = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=group("AND", leaf(CATEGORY_FIELD, "eq", "tongue_combination"),
                       leaf("tongue_body", "exists", True),
                       leaf("coating", "exists", True)),
            page_size=100,
        ),
    )
    assert combo["hits"] == 16
    assert all(item["record"]["tongue_body"] for item in combo["items"])


def test_query_three_conditions_spanning_structures(service_ctx: ServiceContext) -> None:
    """跨结构的 `OR` 无法预筛（`hunts_terms` 取空）→ 退化为全量精筛。"""
    result = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=group(
                "OR",
                group("AND", leaf(CATEGORY_FIELD, "eq", "tongue_color"),
                      leaf("type", "contains", "淡")),
                group("AND", leaf(CATEGORY_FIELD, "eq", "coating_nature"),
                      leaf("feature", "contains", "白")),
            ),
            order_by=CATEGORY_FIELD,
            page_size=1000,
        ),
    )
    assert result["hits"] == 9
    categories = {item["category"] for item in result["items"]}
    assert categories <= {"tongue_color", "coating_nature"}
    assert result["index_used"] is False
    assert result["tree"]["logic"] == "OR"


def test_query_without_category_warns_about_disambiguation(service_ctx: ServiceContext) -> None:
    result = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET, tree=leaf("type", "contains", "淡"), page_size=1000
        ),
    )
    assert any(W_CATEGORY_UNSPECIFIED in w for w in result["warnings"])

    scoped = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=group("AND", leaf(CATEGORY_FIELD, "eq", "tongue_color"),
                       leaf("type", "contains", "淡")),
        ),
    )
    assert not any(W_CATEGORY_UNSPECIFIED in w for w in scoped["warnings"])


def test_query_count_only_short_circuits(service_ctx: ServiceContext) -> None:
    result = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=leaf(CATEGORY_FIELD, "eq", "literature_sources"),
            count_only=True,
        ),
    )
    assert result["hits"] == 5
    assert "items" not in result


def test_query_exact_skips_index(service_ctx: ServiceContext) -> None:
    indexed = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET, tree=leaf(CATEGORY_FIELD, "eq", "tongue_color"), page_size=50
        ),
    )
    exact = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=leaf(CATEGORY_FIELD, "eq", "tongue_color"),
            page_size=50,
            exact=True,
        ),
    )
    assert indexed["hits"] == exact["hits"] == 11
    assert indexed["index_used"] is True and exact["index_used"] is False
    assert [i["key"] for i in indexed["items"]] == [i["key"] for i in exact["items"]]


def test_query_unknown_field_raises(service_ctx: ServiceContext) -> None:
    with pytest.raises(AppError) as caught:
        query_records.query(
            service_ctx,
            query_records.QueryRequest(target=TARGET, tree=leaf("nope", "eq", "x")),
        )
    assert caught.value.code == E_QUERY_SYNTAX


def test_query_fields_projection_keeps_synthetic_columns(service_ctx: ServiceContext) -> None:
    result = query_records.query(
        service_ctx,
        query_records.QueryRequest(
            target=TARGET,
            tree=leaf(CATEGORY_FIELD, "eq", "normal_tongue"),
            fields=["feature"],
        ),
    )
    assert result["fields"] == MODELS[TARGET].field_names
    for item in result["items"]:
        assert set(item["record"]) == {"feature", "_key", CATEGORY_FIELD, "category_label"}


def test_query_hits_equal_linear_scan_for_all_four_structures(service_ctx: ServiceContext) -> None:
    """四结构各取一个条件，索引查询与全量精筛结果必须完全一致。"""
    cases = [
        ("normal_tongue", "type"),
        ("tongue_region", "region"),
        ("tongue_combination", "coating"),
        ("literature_sources", "name"),
    ]
    for category, field in cases:
        tree = group("AND", leaf(CATEGORY_FIELD, "eq", category), leaf(field, "exists", True))
        fast = query_records.query(
            service_ctx,
            query_records.QueryRequest(target=TARGET, tree=tree, page_size=1000),
        )
        slow = query_records.query(
            service_ctx,
            query_records.QueryRequest(target=TARGET, tree=tree, page_size=1000, exact=True),
        )
        assert fast["hits"] == slow["hits"], category
        assert {i["key"] for i in fast["items"]} == {i["key"] for i in slow["items"]}


def test_field_catalog_exposes_structure_metadata(service_ctx: ServiceContext) -> None:
    catalog = query_records.field_catalog(service_ctx, TARGET)
    assert [s["shape_id"] for s in catalog["shapes"]] == [
        "结构一", "结构二", "结构三", "文献出处",
    ]
    assert catalog["shapes"][0]["key_field"] == "type"
    assert catalog["shapes"][1]["key_field"] == "region"
    assert catalog["shapes"][3]["key_field"] == "name"
    assert catalog["shapes"][2]["required"] == [
        "type", "tongue_body", "coating", "significance", "pathogenesis",
    ]
    by_name = {f["name"]: f for f in catalog["fields"]}
    assert by_name["region"]["required_in_shapes"] == ["结构二"]
    assert by_name["feature"]["required_in_shapes"] == ["结构一"]
    assert by_name["name"]["label"] == "著作名称"
    assert by_name["characte"]["label"] == "著作内容"
    assert by_name["type"]["label"] == "舌象名称"
    assert by_name["region"]["label"] == "舌面分区"
    # 文献出处结构覆盖了 `significance` / `pathogenesis` 的标签（「价值意义」/「学术机理」）。
    assert by_name["significance"]["required_in_shapes"] == ["结构一", "结构二", "结构三"]
    assert by_name["significance"]["label"] == "临床意义"

    for shape in catalog["shapes"]:
        assert shape["categories"]
        # `shape["fields"]` 是 `{'name','type','label','key_field','shape'}` dict 列表。
        exposed = {field["name"] for field in shape["fields"]}
        for field_name in shape["required"]:
            assert field_name in exposed
        assert exposed == set(shape["required"])


def test_field_catalog_labels_are_category_specific(service_ctx: ServiceContext) -> None:
    """`label_of` 接受分类覆盖：`literature_sources` 下 `significance` 改称「价值意义」。"""
    adapter = MODULES[TARGET]
    assert adapter.label_of("significance", "literature_sources") == "价值意义"
    assert adapter.label_of("pathogenesis", "literature_sources") == "学术机理"
    assert adapter.label_of("significance", "tongue_color") == "临床意义"

    fields = {f["name"]: f for f in query_records.field_catalog(service_ctx, TARGET)["fields"]}
    for field_name in adapter.compare_fields:
        assert fields[field_name]["name"] == field_name


def test_naming_helpers_on_tongue_scalar_field() -> None:
    """实测：舌诊 12 个字段在真实数据上**全部是标量**（`correspondence` 亦然）。"""
    value = naming.collect({"correspondence": "心肺"}, "correspondence")
    assert value.shape == "scalar" and value.size == 1
    assert naming.as_scalar(value) == "心肺"

    # 数组形态只在真的遇到数组时出现。
    arrays = naming.collect({"tags": ["a", "b"]}, "tags")
    assert arrays.shape == "array" and arrays.size == 2

    # `multi` 只在路径穿过数组时出现，且 `size` 统计非空候选个数。
    nested = {"prescription": [{"pre_name": "桂枝汤"}, {"pre_name": ""}]}
    multi = naming.collect(nested, "prescription.pre_name")
    assert multi.shape == "multi" and multi.size == 1
    assert naming.collect(nested, "prescription.pre_name.size").values == (2,)

    assert naming.is_size_path("correspondence.size")
    assert naming.head_field("correspondence.size") == "correspondence"

    # 真实数据上 `correspondence.size` 的取值分布（实测 {0, 2, 5, 7, 64}）；
    # 下例覆盖「缺失 / 二字 / 长句」三种形态，长句实测长度 23。
    sizes = sorted({
        naming.collect({"correspondence": v}, "correspondence.size").values[0]
        for v in (None, "心肺", "以舌尖属心肺、舌中属脾胃、舌根属肾、舌边属肝胆")
    })
    assert sizes == [0, 2, 23]

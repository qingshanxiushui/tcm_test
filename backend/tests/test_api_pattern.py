"""证候模块的接口层端到端测试（标记 `api` / `pattern`）。

覆盖《架构设计文档》§7.1 端点表与《需求说明文档》§4.1.4.3 证候功能：
多条件查询（含元素级反查方剂）、三类辨证的集合与分类对比、五集合字段的主字段切换、
新增 / 修改的元素结构校验与悬空引用告警、草案查重、批量对比与异步任务、导出。

**隔离**：全程用 `api_client`（临时数据副本 + `TCM_DATA_ROOT` + 临时备份目录），
绝不触碰真实 `data/tcm_pattern.json`。本文件只读，所有写路径一律 `dry_run=True`。

**基准说明**：断言里的数字来自实测（1 953 条真实证候），其中
`symptom` 空 71 条、`qixuejinye_class` 空 611 条、`standard_alias` 空 1 921 条、
`prescription` 空 32 条、936 条记录的推荐方剂名不在方剂模块中 —— 这些是真实数据的
既有特征，不是本模块引入的缺陷。
"""

from __future__ import annotations

import json

import pytest

pytestmark = [pytest.mark.api, pytest.mark.pattern]

CATEGORY = "_category"
PATTERN = "pattern"
SEP = "\x1f"

FIELD_NAMES = [
    "pattern",
    "symptom",
    "tongue",
    "pulse",
    "prescription",
    "bagang_class",
    "zangfu_class",
    "qixuejinye_class",
    "precautions",
    "treatment_advice",
    "standard_alias",
]
LABELS = {
    "pattern": "证候名称",
    "symptom": "症状",
    "tongue": "舌象",
    "pulse": "脉象",
    "prescription": "推荐方剂",
    "bagang_class": "八纲辨证",
    "zangfu_class": "脏腑辨证",
    "qixuejinye_class": "气血津液辨证",
    "precautions": "注意事项",
    "treatment_advice": "诊疗建议",
    "standard_alias": "标准别名",
}
SET_FIELDS = ["symptom", "bagang_class", "zangfu_class", "qixuejinye_class", "prescription"]
OPERATORS = {
    "operators": ["eq", "ne", "contains", "startsWith", "endsWith", "in", "exists", "gt", "lt"],
    "numeric": ["gt", "lt"],
    "nullary": ["exists"],
    "logic": ["AND", "OR", "NOT"],
}


def leaf(field: str, op: str, value=None) -> dict:
    node = {"kind": "leaf", "field": field, "op": op}
    if op != "exists":
        node["value"] = value
    return node


def exists_leaf(field: str, value=True) -> dict:
    """显式携带 `value` 的 `exists` 叶子。

    无参写法（`leaf()` 省略 value）与 `exists_leaf(field, False)` 语义相反：
    引擎只在 `value is False` 时才取补集，其余一律表示「字段非空」。
    """
    return {"kind": "leaf", "field": field, "op": "exists", "value": value}


def group(logic: str, *children: dict) -> dict:
    return {"kind": "group", "logic": logic, "children": list(children)}


def query(api_client, tree: dict, **extra) -> dict:
    body = {"target": PATTERN, "tree": tree}
    body.update(extra)
    return api_client.post("/api/query", json=body).json()


def pair(api_client, **extra) -> dict:
    body = {"target": PATTERN, "left": {"name": "表虚证"}, "right": {"name": "表实证"}}
    body.update(extra)
    return api_client.post("/api/compare/pair", json=body).json()


# ---------------------------------------------------------------------------
# 元数据端点
# ---------------------------------------------------------------------------


def test_root_health_and_dataset_list_describe_pattern(api_client) -> None:
    root = api_client.get("/")
    assert root.status_code == 200
    assert root.json()["service"] == "tcm-knowledge-base"

    health = api_client.get("/api/health").json()
    assert health["healthy"] is True
    assert health["status"] == "ok"
    entry = next(d for d in health["datasets"] if d["target"] == PATTERN)
    assert entry["available"] is True
    assert entry["records"] == 1953
    assert entry["bytes"] == 11892275
    assert set(health["index"]["datasets"]) == {
        "formula",
        "medicine",
        "pattern",
        "pulse",
        "tongue",
    }
    assert health["index"]["datasets"][PATTERN]["up_to_date"] is True

    listing = api_client.get("/api/datasets").json()
    assert listing["count"] == 5
    item = next(i for i in listing["items"] if i["target"] == PATTERN)
    assert item["filename"] == "tcm_pattern.json"
    assert item["top_level"] == "array"
    assert item["locate"] == "single"
    assert item["unique_key"] == PATTERN
    assert item["records"] == 1953
    assert item["fields"] == len(FIELD_NAMES)
    # 证候的顶层是纯数组，没有分类维度。
    assert item["categories"] == {}
    assert item["layout"] == {
        "compact": False,
        "indent": "  ",
        "indent_label": "2 空格",
        "newline": "LF",
        "trailing_newline": True,
        "encoding": "utf-8",
        "bom": False,
    }
    assert item["priority"] == 5
    assert item["status"] == "stable"


def test_modules_and_schema_expose_pattern_metadata(api_client) -> None:
    """§4.6：前端不得硬编码模块差异，集合字段与分类对比字段必须从接口拿到。"""
    modules = api_client.get("/api/modules").json()
    assert modules["count"] == 5
    # 实施顺序对齐需求文档 §4.1.6（中药 → 脉诊 → 舌诊 → 方剂 → 证候）。
    assert [i["target"] for i in modules["items"]] == [
        "medicine",
        "pulse",
        "tongue",
        "formula",
        PATTERN,
    ]
    assert modules["operators"] == OPERATORS

    meta = next(i for i in modules["items"] if i["target"] == PATTERN)
    assert meta["label"] == "证候"
    assert meta["priority"] == 5
    assert meta["status"] == "stable"
    assert meta["dataset"] == PATTERN
    assert meta["record_count"] == 1953
    assert meta["category_axis"] is None
    assert meta["labels_by_category"] == {}
    assert meta["field_names"] == FIELD_NAMES
    assert meta["set_fields"] == SET_FIELDS
    assert meta["labels"] == LABELS
    assert len(meta["module_specific"]) == 3
    assert len(meta["pending"]) == 2

    shape = meta["shapes"][0]
    assert shape["shape_id"] == "统一结构"
    assert shape["applies_to"] == []
    assert shape["key_field"] == PATTERN
    assert shape["required"] == [
        PATTERN,
        "symptom",
        "tongue",
        "pulse",
        "bagang_class",
        "zangfu_class",
        "precautions",
        "treatment_advice",
    ]
    # `compare_fields` 是必填 8 项去掉主键、加上可选的三项（集合字段全部参与对比）。
    assert shape["compare_fields"] == [
        "symptom",
        "tongue",
        "pulse",
        "bagang_class",
        "zangfu_class",
        "qixuejinye_class",
        "prescription",
        "precautions",
        "treatment_advice",
    ]


def test_schema_lists_set_fields_with_required_and_member_flags(api_client) -> None:
    body = api_client.get(f"/api/datasets/{PATTERN}/schema").json()
    # 记录数只挂在 `shape` 内，顶层没有 `record_count`（实测契约）。
    assert "record_count" not in body
    assert body["shape"] == {
        "top_level": "array",
        "locate": "single",
        "unique_key": PATTERN,
        "record_count": 1953,
        "element_names": ["统一结构"],
    }
    assert "fields" not in body["shape"]
    assert body["locate"] == "single"
    assert body["top_level"] == "array"
    assert body["unique_key"] == PATTERN
    assert body["category_axis"] is None
    assert body["labels_by_category"] == {}
    assert body["operators"] == OPERATORS
    assert body["set_fields"] == SET_FIELDS
    assert [f["name"] for f in body["fields"]] == FIELD_NAMES
    # 证候没有分类轴，`_category` 不会插到字段表首位。
    assert body["fields"][0]["name"] == PATTERN

    # `shapes[i]["fields"]` 是逐字段展开，含可选集合字段（缺了它前端渲染不出集合对比）。
    assert [f["name"] for f in body["shapes"][0]["fields"]] == [
        PATTERN,
        "symptom",
        "tongue",
        "pulse",
        "bagang_class",
        "zangfu_class",
        "precautions",
        "treatment_advice",
        "qixuejinye_class",
        "prescription",
    ]
    flags = [(f["name"], f["required"], f["set_field"]) for f in body["shapes"][0]["fields"]]
    assert flags == [
        (PATTERN, True, False),
        ("symptom", True, True),
        ("tongue", True, False),
        ("pulse", True, False),
        ("bagang_class", True, True),
        ("zangfu_class", True, True),
        ("precautions", True, False),
        ("treatment_advice", True, False),
        ("qixuejinye_class", False, True),
        ("prescription", False, True),
    ]

    first = body["fields"][0]
    assert first["type"] == "str"
    assert first["required"] is True
    assert first["searchable"] is True
    assert first["set_field"] is False
    assert first["completeness"] == 1953
    assert first["label"] == "证候名称"
    assert first["description"] == "类型 文本；必填；完整度 1953/1953"
    assert first["required_in_shapes"] == ["统一结构"]

    # `standard_alias` 既不在必填内也不是集合字段，且只覆盖 32 条。
    alias = next(f for f in body["fields"] if f["name"] == "standard_alias")
    assert alias["type"] == "str[]|null"
    assert alias["required"] is False
    assert alias["searchable"] is False
    assert alias["set_field"] is False
    assert alias["completeness"] == 32
    assert alias["required_in_shapes"] == []


def test_unknown_target_reports_usage_error(api_client) -> None:
    for path in (
        "/api/datasets/unknown/schema",
        "/api/datasets/unknown/backups",
    ):
        resp = api_client.get(path)
        assert resp.status_code == 400
        body = resp.json()
        assert body["code"] == "E_USAGE"
        assert body["target"] == "unknown"
        assert body["field"] == "target"
        assert body["value"] == "unknown"
        # 可用值按字母序排列。
        assert body["hint"] == "可用值：formula、medicine、pattern、pulse、tongue"

    resp = api_client.post("/api/query", json={"target": "nope", "tree": leaf(PATTERN, "eq", "x")})
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "target"
    assert body["value"] == "nope"
    # 查询端点的错误体不带 `target` 回显。
    assert "target" not in body


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def test_query_empty_condition_lists_every_record(api_client) -> None:
    body = api_client.post(
        "/api/query", json={"target": PATTERN, "logic": "AND", "conditions": []}
    ).json()
    assert body["status"] == "ok"
    assert body["tree"] is None
    assert body["hits"] == 1953
    assert body["page"] == 1
    assert body["pages"] == 98
    assert body["truncated"] is True
    assert body["index_used"] is False
    assert body["fields"] == FIELD_NAMES
    assert body["warnings"] == ["W_TRUNCATED: 结果已截断，共 1953 条，当前第 1/98 页"]
    item = body["items"][0]
    assert item["key"] == "表虚证"
    # 顶层数组模块没有分类维度，三个合成列都为空。
    assert item["category"] is None
    assert item["category_label"] is None
    assert set(item["record"]) == set(FIELD_NAMES) | {"_key", CATEGORY, "category_label"}
    assert item["record"]["_key"] == item["key"]


def test_query_name_lookup_uses_index_and_stays_silent(api_client) -> None:
    body = query(api_client, leaf(PATTERN, "eq", "表虚证"))
    assert body["hits"] == 1
    assert body["index_used"] is True
    # 单命中不进分页截断，因此没有告警。
    assert body["warnings"] == []
    assert body["items"][0]["key"] == "表虚证"


def test_query_symptom_membership_operators(api_client) -> None:
    """`symptom` 是自由文本集合：`contains` 走子串扫描，`in` 走元素倒排。"""
    contains = query(api_client, leaf("symptom", "contains", "汗出"))
    assert contains["hits"] == 158
    assert contains["index_used"] is False

    membership = query(api_client, leaf("symptom", "in", ["汗出", "恶寒"]))
    assert membership["hits"] == 236
    assert membership["index_used"] is True

    # 集合“不等”判据下没有一条记录的症状恰好等于 `{恶寒}`。
    negated = query(api_client, leaf("symptom", "ne", ["恶寒"]))
    assert negated["hits"] == 1953
    assert negated["index_used"] is False


def test_query_classification_multi_value_operators(api_client) -> None:
    """三类辨证是受控词表数组：`in` 走元素倒排，`contains` 退化为子串扫描。"""
    bagang_in = query(api_client, leaf("bagang_class", "in", ["表证", "里证"]))
    assert bagang_in["hits"] == 1945
    assert bagang_in["index_used"] is True

    bagang_contains = query(api_client, leaf("bagang_class", "contains", "表证"))
    assert bagang_contains["hits"] == 82
    assert bagang_contains["index_used"] is False

    zangfu_in = query(api_client, leaf("zangfu_class", "in", ["心", "肝"]))
    assert zangfu_in["hits"] == 312
    # 缺陷 ㉞ 回归：元素倒排必须能预筛，否则这里会退化成 `index_used=False`。
    assert zangfu_in["index_used"] is True

    zangfu_contains = query(api_client, leaf("zangfu_class", "contains", "心"))
    assert zangfu_contains["hits"] == 145
    assert zangfu_contains["index_used"] is False


def test_query_qixuejinye_exists_and_membership(api_client) -> None:
    no_arg = query(api_client, leaf("qixuejinye_class", "exists"))
    assert no_arg["hits"] == 1342
    assert no_arg["index_used"] is True

    explicit_true = query(api_client, exists_leaf("qixuejinye_class", True))
    assert explicit_true["hits"] == 1342

    explicit_false = query(api_client, exists_leaf("qixuejinye_class", False))
    assert explicit_false["hits"] == 611
    assert explicit_false["hits"] + explicit_true["hits"] == 1953

    contains = query(api_client, leaf("qixuejinye_class", "contains", "气虚"))
    assert contains["hits"] == 281
    assert contains["index_used"] is False

    membership = query(api_client, leaf("qixuejinye_class", "in", ["气虚"]))
    assert membership["hits"] == 281
    assert membership["index_used"] is True

    # 集合相等需要整组匹配，比「包含某元素」严格。
    equal = query(api_client, leaf("qixuejinye_class", "eq", ["气虚"]))
    assert equal["hits"] == 167


def test_query_standard_alias_exists_variants(api_client) -> None:
    """`standard_alias` 不是集合字段，不进元素倒排，两种形态都只能全量精筛。"""
    present = query(api_client, exists_leaf("standard_alias", True))
    assert present["hits"] == 32
    assert present["index_used"] is False
    assert present["items"][0]["key"] == "湿困脾胃证"

    missing = query(api_client, exists_leaf("standard_alias", False))
    assert missing["hits"] == 1921
    assert present["hits"] + missing["hits"] == 1953


def test_query_prescription_reverse_lookup_by_element(api_client) -> None:
    """§4.1.4.3 查询⑤：反查引用某方剂的证候，必须按 `pre_name` 元素匹配。"""
    equal = query(api_client, leaf("prescription.pre_name", "eq", "桂枝汤"))
    assert equal["hits"] == 13
    # 缺陷 ㉝ 回归：复合元素字段必须能预筛。
    assert equal["index_used"] is True
    assert equal["items"][0]["key"] == "表虚证"

    membership = query(
        api_client, leaf("prescription.pre_name", "in", ["桂枝汤", "麻黄汤"])
    )
    assert membership["hits"] == 21
    assert membership["index_used"] is True

    partial = query(api_client, leaf("prescription.pre_name", "contains", "桂枝"))
    assert partial["hits"] == 69
    # 缺陷 ㉟ 回归：元素倒排字段名必须与写入侧对称，否则只剩全量扫描或漏报。
    assert partial["index_used"] is False

    prefix = query(api_client, leaf("prescription.pre_name", "startsWith", "桂"))
    assert prefix["hits"] == 75
    assert prefix["index_used"] is False


def test_query_array_size_and_free_text_predicates(api_client) -> None:
    many = query(api_client, leaf("symptom.size", "gt", 20))
    assert many["hits"] == 118
    assert many["items"][0]["key"] == "外寒里热证"

    advice = query(api_client, leaf("treatment_advice", "contains", "宜"))
    assert advice["hits"] == 195

    name = query(api_client, leaf(PATTERN, "contains", "表"))
    assert name["hits"] == 32


def test_query_nested_groups_combine_index_and_scan(api_client) -> None:
    """§4.1.4.3 查询⑥：`(A OR B) AND C` 形态的嵌套条件树。"""
    and_three = query(
        api_client,
        group(
            "AND",
            leaf("bagang_class", "contains", "表证"),
            leaf("symptom", "contains", "汗出"),
            exists_leaf("qixuejinye_class", True),
        ),
    )
    assert and_three["hits"] == 10
    assert and_three["warnings"] == []
    assert and_three["pages"] == 1

    or_not = query(
        api_client,
        group(
            "OR",
            leaf("bagang_class", "in", ["虚证"]),
            group("NOT", exists_leaf("qixuejinye_class", True)),
        ),
    )
    assert or_not["hits"] == 1142
    assert or_not["index_used"] is False

    nested = query(
        api_client,
        group(
            "AND",
            group(
                "OR",
                leaf("bagang_class", "contains", "表证"),
                leaf("bagang_class", "contains", "里证"),
            ),
            leaf("symptom", "contains", "汗出"),
        ),
    )
    assert nested["hits"] == 158


def test_query_pagination_and_field_projection(api_client) -> None:
    body = query(
        api_client,
        leaf("bagang_class", "in", ["表证"]),
        fields=[PATTERN, "symptom"],
        page=2,
        page_size=5,
    )
    assert body["hits"] == 82
    assert body["pages"] == 17
    assert body["page"] == 2
    assert body["index_used"] is True
    assert len(body["items"]) == 5
    assert body["warnings"] == ["W_TRUNCATED: 结果已截断，共 82 条，当前第 2/17 页"]

    item = body["items"][0]
    assert item["key"] == "表寒里饮证"
    # 投影保留请求字段 + 三个合成列。
    assert set(item["record"]) == {PATTERN, "symptom", "_key", CATEGORY, "category_label"}
    assert item["record"]["_key"] == item["key"]
    assert item["record"][CATEGORY] is None
    assert item["category"] is None


def test_query_exact_skips_index(api_client) -> None:
    body = query(api_client, leaf("zangfu_class", "in", ["心", "肝"]), exact=True)
    assert body["index_used"] is False
    assert body["hits"] == 312


def test_query_invalid_conditions_are_rejected(api_client) -> None:
    resp = api_client.post("/api/query", json={"target": PATTERN, "tree": leaf("nope", "eq", "x")})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_QUERY_SYNTAX"
    assert body["message"] == "条件中使用了未知字段：nope"
    assert body["field"] == "nope"
    assert body["hint"] == (
        "可用字段：pattern、symptom、tongue、pulse、prescription、bagang_class、"
        "zangfu_class、qixuejinye_class、precautions、treatment_advice、standard_alias"
    )

    # 跨模块字段按前缀匹配被识别，报出的字段名是前缀（不含 `.category`）。
    resp = api_client.post(
        "/api/query", json={"target": PATTERN, "tree": leaf("formula.category", "eq", "x")}
    )
    assert resp.status_code == 422
    assert resp.json()["field"] == "formula"

    resp = api_client.post(
        "/api/query",
        json={"target": PATTERN, "join": {"with": "formula", "on": "pre_name"}, "tree": leaf(PATTERN, "eq", "表虚证")},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "join"

    resp = api_client.post(
        "/api/query",
        json={"target": PATTERN, "tree": group("AND", *[leaf(PATTERN, "eq", "x")] * 513)},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "E_USAGE"


def test_query_count_endpoint_omits_items(api_client) -> None:
    body = api_client.post(
        "/api/query/count", json={"target": PATTERN, "tree": leaf(PATTERN, "eq", "表虚证")}
    ).json()
    assert body["status"] == "ok"
    assert body["count_only"] is True
    assert body["target"] == PATTERN
    assert body["hits"] == 1
    assert body["warnings"] == []
    assert "items" not in body


# ---------------------------------------------------------------------------
# 对比
# ---------------------------------------------------------------------------


def test_compare_pair_reports_symptom_and_class_differences(api_client) -> None:
    """§4.5.2 的样例对：症状集合差异 + 三类辨证归属差异 + 方剂差异。"""
    body = pair(api_client)
    assert body["status"] == "ok"
    assert body["target"] == PATTERN
    # `algorithm` 是请求原值，解析后的结果在 `similarity.algorithm`。
    assert body["algorithm"] == "auto"
    assert body["threshold"] == 0.5

    assert body["left"]["key"] == "表虚证"
    assert body["left"]["name"] == "表虚证"
    assert body["left"]["category"] is None
    assert body["left"]["category_label"] is None
    assert body["right"]["key"] == "表实证"

    # `_display` 会剥掉合成字段 `_category`（证候单层定位，无分类轴），
    # 所以 `record` 里只剩 11 个业务字段。
    assert CATEGORY not in body["left"]["record"]
    assert "prescription" in body["left"]["record"]

    assert body["set_field"] == "symptom"
    assert body["set_fields"] == SET_FIELDS
    assert body["similarity"] == {
        "algorithm": "jaccard",
        "text": 0.49076,
        "set_field": "symptom",
        "jaccard": 0.076923,
        "dice": 0.142857,
        "overlap": 0.166667,
    }
    assert body["summary"] == {
        "fields": 9,
        "same": 1,
        "changed": 7,
        "only_in_left": 1,
        "only_in_right": 0,
        "changed_fields": [
            "symptom",
            "tongue",
            "pulse",
            "bagang_class",
            "prescription",
            "precautions",
            "treatment_advice",
        ],
        "max_edit_distance": 195,
    }

    symptom_diff = {
        "shared": ["恶寒"],
        "only_in_left": ["容易疲劳", "恶风", "汗出", "淅淅畏风", "肌肉酸楚"],
        "only_in_right": [
            "发热",
            "头身疼痛",
            "头面浮肿",
            "无汗",
            "痹痛",
            "身痛",
            "骨节肿胀",
        ],
        "similarity": {
            "jaccard": 0.076923,
            "dice": 0.142857,
            "overlap": 0.166667,
            "containment_left": 0.166667,
            "containment_right": 0.125,
        },
    }
    assert body["symptom_diff"] == symptom_diff

    assert body["class_reference_side"] == "right"
    assert body["class_diff"] == {
        "bagang_class": {
            "shared": ["表证"],
            "only_in_left": ["虚证"],
            "only_in_right": ["实证"],
            "added": ["实证"],
            "removed": ["虚证"],
            "reference": "right",
        },
        "zangfu_class": {
            "shared": ["肌肤"],
            "only_in_left": [],
            "only_in_right": [],
            "added": [],
            "removed": [],
            "reference": "right",
        },
        "qixuejinye_class": {
            "shared": [],
            "only_in_left": ["气虚"],
            "only_in_right": [],
            "added": [],
            "removed": ["气虚"],
            "reference": "right",
        },
    }

    # 主集合字段（症状）的差异形状：成员已排序，且因为有 `set_labels` 之外的受控
    # 词表信息，`unmapped` 只写给带标签的字段，`symptom` 是自由文本，因此不出现。
    assert body["set_diff"] == {
        "shared": ["恶寒"],
        "only_in_left": symptom_diff["only_in_left"],
        "only_in_right": symptom_diff["only_in_right"],
        "shared_count": 1,
        "left_count": 6,
        "right_count": 8,
        "similarity": symptom_diff["similarity"],
        "left_members": ["容易疲劳", "恶寒", "恶风", "汗出", "淅淅畏风", "肌肉酸楚"],
        "right_members": [
            "发热",
            "头身疼痛",
            "头面浮肿",
            "恶寒",
            "无汗",
            "痹痛",
            "身痛",
            "骨节肿胀",
        ],
    }
    assert "unmapped" not in body["set_diff"]
    assert "unmapped_ratio" not in body["set_diff"]
    assert set(body["set_diffs"]) == {"symptom"}
    assert body["set_diffs"]["symptom"] == body["set_diff"]

    # 顶层差异列与症状集合差异保持一致（前端并排视图直接用这一层）。
    assert body["shared"] == symptom_diff["shared"]
    assert body["only_in_left"] == symptom_diff["only_in_left"]
    assert body["only_in_right"] == symptom_diff["only_in_right"]

    assert body["labels"] == {name: {"label": LABELS[name]} for name in body["labels"]}
    assert [(d["field"], d["status"]) for d in body["field_diffs"]] == [
        ("symptom", "changed"),
        ("tongue", "changed"),
        ("pulse", "changed"),
        ("bagang_class", "changed"),
        ("zangfu_class", "same"),
        ("qixuejinye_class", "only_in_left"),
        ("prescription", "changed"),
        ("precautions", "changed"),
        ("treatment_advice", "changed"),
    ]
    # `diff_rows` 与 `field_diff` 都只列非相同字段，字段集必须一致；
    # `diff_rows` 沿用 `field_diffs` 的字段顺序（`prescription` 前是 `qixuejinye_class`），
    # 而不是 `summary.changed_fields` 的顺序。
    assert [r["field"] for r in body["diff_rows"]] == [
        d["field"] for d in body["field_diffs"] if d["status"] != "same"
    ]
    assert {d["field"] for d in body["field_diff"]} == {r["field"] for r in body["diff_rows"]}
    first_row = body["diff_rows"][0]
    assert first_row["label"] == "症状"
    assert first_row["left_label"] is None
    assert first_row["right_label"] is None
    assert first_row["edit_distance"] == 24
    assert first_row["similarity"] == 0.230769


def test_compare_pair_restricted_fields_still_reports_set_diff(api_client) -> None:
    """`fields` 只收窄文本字段；集合对比与分类对比不受影响。"""
    body = pair(api_client, fields=["tongue", "pulse"])
    assert body["summary"] == {
        "fields": 2,
        "same": 0,
        "changed": 2,
        "only_in_left": 0,
        "only_in_right": 0,
        "changed_fields": ["tongue", "pulse"],
        "max_edit_distance": 3,
    }
    assert body["similarity"]["text"] == 0.81448
    assert body["set_field"] == "symptom"
    assert "set_diff" in body
    assert "symptom_diff" in body
    assert body["labels"] == {
        "tongue": {"label": "舌象"},
        "pulse": {"label": "脉象"},
    }
    assert [d["field"] for d in body["field_diffs"]] == ["tongue", "pulse"]
    assert [d["field"] for d in body["field_diff"]] == ["tongue", "pulse"]


def test_compare_pair_primary_set_field_can_be_switched(api_client) -> None:
    """§4.1.4.3 对比③：切主字段到方剂时，`set_diff` 内的成员必须是方剂名而非对象。"""
    body = pair(api_client, set_field="prescription")
    assert body["set_field"] == "prescription"
    assert body["similarity"] == {
        "algorithm": "jaccard",
        "text": 0.49076,
        "set_field": "prescription",
        "jaccard": 0.0,
        "dice": 0.0,
        "overlap": 0.0,
    }
    # `set_fields` 仍是全模块的 5 项集合字段，只是把主字段提到首位。
    assert body["set_fields"] == [
        "prescription",
        "symptom",
        "bagang_class",
        "zangfu_class",
        "qixuejinye_class",
    ]
    assert body["set_diff"] == {
        "shared": [],
        "only_in_left": ["桂枝汤", "玉屏风散", "表虚六合汤"],
        "only_in_right": ["大青龙汤", "麻黄汤"],
        "shared_count": 0,
        "left_count": 3,
        "right_count": 2,
        "similarity": {
            "jaccard": 0.0,
            "dice": 0.0,
            "overlap": 0.0,
            "containment_left": 0.0,
            "containment_right": 0.0,
        },
        "left_members": ["桂枝汤", "玉屏风散", "表虚六合汤"],
        "right_members": ["大青龙汤", "麻黄汤"],
    }
    # `obj[]` 字段的成员名必须是 `pre_name` 抽出的纯字符串，不能残留对象字面量。
    assert all("{" not in m and "pre_name" not in m for m in body["set_diff"]["left_members"])
    assert body["set_diffs"] == {"prescription": body["set_diff"]}
    # 只有 `symptom` 有主字段语义，切到方剂后 `symptom_diff` 不再输出。
    assert "symptom_diff" not in body
    assert body["class_reference_side"] == "right"
    assert set(body["class_diff"]) == {"bagang_class", "zangfu_class", "qixuejinye_class"}


def test_compare_pair_rejects_bad_arguments(api_client) -> None:
    resp = api_client.post(
        "/api/compare/pair",
        json={"target": PATTERN, "left": {"name": "表虚证"}, "right": {"name": "表实证"}, "set_field": "tongue"},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["message"] == "字段 'tongue' 不是该模块的集合字段"
    assert body["field"] == "set_field"
    assert body["value"] == "tongue"
    assert body["hint"] == (
        "可用集合字段：symptom、bagang_class、zangfu_class、qixuejinye_class、prescription"
    )

    # `prescription.pre_name` 只能作查询条件，不能作对比字段。
    resp = api_client.post(
        "/api/compare/pair",
        json={"target": PATTERN, "left": {"name": "表虚证"}, "right": {"name": "表实证"}, "fields": ["nope"]},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "fields"
    assert body["value"] == "nope"

    resp = api_client.post(
        "/api/compare/pair",
        json={"target": PATTERN, "left": {"name": "表虚证"}, "right": {"name": "表虚证"}},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["message"] == "左右条目为同一条，无法对比"
    assert body["field"] == "right"
    assert body["value"] == "表虚证"
    assert body["hint"] == "请选择两条不同的条目"


def test_compare_pair_missing_key_and_explicit_key_form(api_client) -> None:
    resp = api_client.post(
        "/api/compare/pair",
        json={"target": PATTERN, "left": "不存在的证候", "right": {"name": "表实证"}},
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "E_NOT_FOUND"
    assert body["message"] == "未找到条目：不存在的证候"
    assert body["field"] == "key"
    assert body["value"] == "不存在的证候"
    assert body["hint"] == "先用 POST /api/query 确认真实名称（复合键为「分类 + 名称」）"

    # 单结构模块的裸名即唯一键，显式重复给出 key 必须等价。
    body = pair(api_client, left={"key": "表虚证", "name": "表虚证"})
    assert body["status"] == "ok"
    assert body["left"]["key"] == "表虚证"
    assert not body["left"]["key"].startswith(SEP)


def test_compare_draft_returns_neighbors_without_duplicates(api_client) -> None:
    body = api_client.post(
        "/api/compare/draft",
        json={
            "target": PATTERN,
            "draft": {
                PATTERN: "表虚证（草案）",
                "symptom": ["恶寒", "汗出", "恶风"],
                "bagang_class": ["表证", "虚证"],
                "zangfu_class": ["肌肤"],
                "qixuejinye_class": ["气虚"],
                "tongue": "色淡，苔薄白",
                "pulse": "脉浮细，按之无力",
                "prescription": [{"pre_name": "桂枝汤", "pre_reason": "解肌发表"}],
                "precautions": "忌生冷",
                "treatment_advice": "宜益气固表",
            },
        },
    ).json()
    assert body["action"] == "draft"
    assert body["algorithm"] == "auto"
    assert body["set_field"] == "symptom"
    assert body["compared"] == 1953
    assert body["fields"] == [
        "symptom",
        "tongue",
        "pulse",
        "bagang_class",
        "zangfu_class",
        "qixuejinye_class",
        "prescription",
        "precautions",
        "treatment_advice",
    ]
    # 草案带「（草案）」后缀，与库内均分不到 0.8，不该被当成重复。
    assert body["duplicates"] == []
    assert body["duplicate_threshold"] == 0.8

    neighbors = body["neighbors"]
    assert len(neighbors) >= 3
    assert neighbors[0] == {
        "key": "表虚证",
        "name": "表虚证",
        "category": None,
        "score": 0.432948,
        "score100": 43.295,
        "algorithm": "jaccard",
        "text": 0.159292,
        "set": 0.615385,
        "set_scores": {"jaccard": 0.615385, "dice": 0.761905, "overlap": 1.0},
    }
    assert [n["key"] for n in neighbors[:3]] == ["表虚证", "太阳中风证", "风袭表疏证"]
    assert neighbors[1]["score"] == 0.246644
    assert neighbors[2]["score"] == 0.245113


def test_compare_job_events_stream_emits_snapshot_frame(api_client) -> None:
    """SSE 帧格式：首帧 `snapshot`，随后以 `done`（或保活 `ping`）收束。

    这里用舌诊（117 条 → 6 786 对）而非证候，目的是把测试成本压在传输层上：
    证候的 1 905 978 对是真实计算量，跑完要两分钟以上，对 SSE 契约没有额外价值。
    """
    accepted = api_client.post(
        "/api/compare/batch", json={"target": "tongue", "top": 1, "async": True}
    ).json()
    assert accepted["async"] is True
    resp = api_client.get(f"/api/compare/jobs/{accepted['job_id']}/events")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert "event: snapshot" in resp.text
    assert "event: done" in resp.text or "event: ping" in resp.text
    assert resp.text.rstrip().endswith(": stream closed")


def test_compare_job_unknown_id_is_not_found(api_client) -> None:
    resp = api_client.get("/api/compare/jobs/cmp-nope")
    assert resp.status_code == 404
    assert resp.json()["code"] == "E_NOT_FOUND"


def test_compare_export_json_lists_full_results(api_client) -> None:
    resp = api_client.post(
        "/api/compare/export",
        json={
            "target": PATTERN,
            "left_keys": ["表虚证"],
            "right_keys": ["表实证"],
            "format": "json",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/json; charset=utf-8"
    disposition = resp.headers["content-disposition"]
    assert "attachment" in disposition
    assert "compare-pattern-" in disposition
    assert disposition.endswith('.json"')

    body = json.loads(resp.text)
    assert sorted(body) == ["format", "pairs", "results", "target"]
    assert body["target"] == PATTERN
    assert body["format"] == "json"
    assert body["pairs"] == 1
    result = body["results"][0]
    assert result["status"] == "ok"
    assert result["set_field"] == "symptom"
    assert result["similarity"]["text"] == 0.49076
    assert result["class_reference_side"] == "right"


def test_compare_export_markdown_has_download_headers(api_client) -> None:
    resp = api_client.post(
        "/api/compare/export",
        json={
            "target": PATTERN,
            "pairs": [{"left": {"name": "表虚证"}, "right": {"name": "表实证"}}],
            "format": "markdown",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/markdown; charset=utf-8"
    disposition = resp.headers["content-disposition"]
    assert "attachment" in disposition
    assert "compare-pattern-" in disposition
    assert disposition.endswith('.md"')

    text = resp.text
    assert text.startswith("# 对比导出：pattern")
    assert "- 条目对数：1" in text
    assert "## 1. 表虚证 ↔ 表实证" in text
    assert "- 左：`表虚证`" in text
    assert "- 右：`表实证`" in text
    assert "- 字段：9 项，相同 1，不同 7" in text
    assert "- 文本相似度：0.49076" in text
    assert "- 集合相似度：Jaccard 0.076923，Dice 0.142857，Overlap 0.166667" in text
    assert "| 字段 | 左 | 右 | 状态 | 编辑距离 |" in text
    assert "| 症状 |" in text
    assert "| 八纲辨证 |" in text


def test_compare_export_errors_are_explicit(api_client) -> None:
    resp = api_client.post("/api/compare/export", json={"target": PATTERN, "format": "json"})
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "pairs"
    assert body["hint"] == "提供 pairs，或 left_keys/right_keys，或 baseline + right_keys"

    resp = api_client.post(
        "/api/compare/export",
        json={
            "target": PATTERN,
            "left_keys": ["表虚证"],
            "right_keys": ["表实证"],
            "format": "csv",
        },
    )
    assert resp.status_code == 400
    assert resp.json()["field"] == "format"


# ---------------------------------------------------------------------------
# 校验与写路径（一律 dry_run）
# ---------------------------------------------------------------------------


def test_maintenance_validate_reports_real_data_gaps(api_client) -> None:
    body = api_client.post("/api/maintenance/validate", json={}).json()
    assert body["status"] == "ok"
    assert body["action"] == "validate"
    item = next(i for i in body["items"] if i["target"] == PATTERN)
    # 真实数据里 71 条证候没有症状，因此整体状态是 error 而不是 warning。
    assert item["status"] == "error"
    assert item["stats"] == {
        "target": PATTERN,
        "records": 1953,
        "errors": 71,
        "warnings": 936,
        "categories": {"": 1953},
        "empty_fields": {
            "standard_alias": 1921,
            "qixuejinye_class": 611,
            "symptom": 71,
            "prescription": 32,
        },
    }
    assert len(item["errors"]) == 71
    assert all(e["code"] == "E_MISSING_FIELD" for e in item["errors"])
    assert all(e["field"] == "symptom" for e in item["errors"])
    assert item["errors"][0]["message"] == "缺少必填字段（或值为空）：symptom（症状）"

    # 悬空引用（推荐方剂不在方剂模块中）逐条聚合为一条告警，不阻断写入。
    assert len(item["warnings"]) == 936
    assert all(w["code"] == "W_DANGLING_REF" for w in item["warnings"])
    assert all(w["field"] == "prescription" for w in item["warnings"])
    first = item["warnings"][0]
    assert first["message"] == "字段 prescription 有 1 个pre_name不在 formula 模块中（共 1 次引用），已放行"
    assert first["value"] == "温中散寒汤"
    assert first["hint"] == (
        "示例：温中散寒汤；悬空引用不代表错误，formula 模块尚未收录时属正常"
    )

    assert item["index"]["records"] == 1953
    assert item["index"]["up_to_date"] is True
    # 全局计数 = 方剂 67 + 证候 71；告警 = 证候 936（中药在补齐 MEDICINE_CATEGORIES
    # 后已降到 0 告警，见架构文档 D35）。
    assert body["total_errors"] == 138
    assert body["total_warnings"] == 936


def test_records_validate_endpoint_is_read_only(api_client) -> None:
    resp = api_client.post(
        f"/api/datasets/{PATTERN}/records:validate",
        json={"record": _valid_record("测试证候·校验端点", "桂枝汤")},
    )
    assert resp.status_code == 200
    body = resp.json()
    # 端点复用新增逻辑，但 `action` 被覆写成 `validate`，且不落盘。
    assert body["action"] == "validate"
    assert body["key"] == "测试证候·校验端点"
    assert body["dry_run"] is True
    assert body["applied"] is False
    assert body["issues"] == []
    assert body["warnings"] == []


def test_add_dry_run_accepts_complete_record(api_client) -> None:
    resp = api_client.post(
        f"/api/datasets/{PATTERN}/records",
        json={"record": _valid_record("测试证候·结构校验", "桂枝汤"), "dry_run": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["target"] == PATTERN
    assert body["action"] == "add"
    assert body["key"] == "测试证候·结构校验"
    # 证候没有分类轴，分类恒为空串（不是 null）。
    assert body["category"] == ""
    assert body["dry_run"] is True
    assert body["applied"] is False
    assert body["position"] == "append"
    assert body["index"] is None
    assert body["on_duplicate"] == "error"
    assert body["record_keys"] == ["测试证候·结构校验"]
    assert body["issues"] == []
    assert body["warnings"] == []
    assert body["fields"] == FIELD_NAMES
    assert body["labels"] == LABELS

    # 可选字段留空不算缺字段（`qixuejinye_class` 有 611 条真实空值）。
    record = _valid_record("测试证候·空脉诊分类", "桂枝汤")
    record["qixuejinye_class"] = []
    resp = api_client.post(
        f"/api/datasets/{PATTERN}/records", json={"record": record, "dry_run": True}
    )
    assert resp.status_code == 200
    assert resp.json()["issues"] == []

    # 写入路径不做引用校验（悬空引用只在 `/api/maintenance/validate` 报出）。
    resp = api_client.post(
        f"/api/datasets/{PATTERN}/records",
        json={"record": _valid_record("测试证候·悬空引用", "不存在的方剂XYZ"), "dry_run": True},
    )
    assert resp.status_code == 200
    assert resp.json()["warnings"] == []


def test_add_dry_run_rejects_missing_fields(api_client) -> None:
    record = _valid_record("测试证候·空症状", "桂枝汤")
    record["symptom"] = []
    resp = api_client.post(
        f"/api/datasets/{PATTERN}/records", json={"record": record, "dry_run": True}
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_MISSING_FIELD"
    assert body["message"] == "缺少必填字段（或值为空）：symptom（症状）"
    assert body["target"] == PATTERN
    assert body["field"] == "symptom"

    # 方剂元素必须同时带 `pre_name` 与 `pre_reason`。
    record = _valid_record("测试证候·元素结构", "桂枝汤")
    record["prescription"] = [{"pre_name": "桂枝汤"}]
    resp = api_client.post(
        f"/api/datasets/{PATTERN}/records", json={"record": record, "dry_run": True}
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_MISSING_FIELD"
    assert body["message"] == "字段 prescription 下标 0 的元素缺少必填键：pre_reason"
    assert body["field"] == "prescription[0].pre_reason"
    assert body["hint"] == "元素结构要求：pre_name、pre_reason"


def test_add_dry_run_rejects_duplicate_key(api_client) -> None:
    record = _valid_record("表虚证", "桂枝汤")
    resp = api_client.post(
        f"/api/datasets/{PATTERN}/records", json={"record": record, "dry_run": True}
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "E_DUP_KEY"
    assert body["message"] == "唯一键已存在：表虚证"
    assert body["target"] == PATTERN
    assert body["field"] == PATTERN
    assert body["value"] == "表虚证"
    assert body["hint"] == "可用 on_duplicate=replace 覆盖，或改用 update"


def test_patch_dry_run_reports_field_diff(api_client) -> None:
    resp = api_client.patch(
        f"/api/datasets/{PATTERN}/records/表虚证",
        json={"patch": {"tongue": "色淡红，苔薄白"}, "dry_run": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["action"] == "update"
    assert body["key"] == "表虚证"
    assert body["previous_key"] == "表虚证"
    assert body["category"] == ""
    assert body["moved"] is False
    assert body["replace"] is False
    assert body["dry_run"] is True
    assert body["applied"] is False
    assert body["changed_fields"] == ["tongue"]
    assert body["field_diffs"] == [
        {
            "field": "tongue",
            "label": "舌象",
            "left": "色淡，苔薄白",
            "right": "色淡红，苔薄白",
            "same": False,
            "status": "changed",
            "edit_distance": 1,
            "similarity": 0.923077,
        }
    ]


def _valid_record(name: str, pre_name: str) -> dict:
    return {
        PATTERN: name,
        "symptom": ["恶寒", "汗出"],
        "tongue": "色淡，苔薄白",
        "pulse": "脉浮细，按之无力",
        "bagang_class": ["表证"],
        "zangfu_class": ["肌肤"],
        "precautions": "忌生冷",
        "treatment_advice": "宜益气固表",
        "prescription": [{"pre_name": pre_name, "pre_reason": "解肌发表，调和营卫。"}],
    }

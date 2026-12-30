"""方剂模块的接口层端到端测试（标记 `api` + `formula`）。

覆盖《架构设计文档》§7.1 端点表与《需求说明文档》§4.1.4.5 方剂功能：
多条件查询、`composition` 的分词归一化集合语义、草案查重、批量对比与异步决策、
导出、`on_duplicate` 三分支、修改、维护体检。

方剂与中药的三点结构差异决定了本文件的形状：
1. **唯一的 `str` 型集合字段** `composition`——集合成员不是「按标点切开的整值」，
   而要经 `domain.composition.split_herbs` 的「分词 → 剂量剥离 → 词典归一化」；
   缺陷 ㊹ 的回归护栏就落在这里（接口层对比路径曾绕过该分词器）；
2. **正文超出 FTS 预算**（35.7 MB > 4 MiB）——索引不建倒排（`fts_enabled=False`），
   因此**任何**查询响应都带 `W_INDEX_STALE`，断言 `warnings == []` 一律不成立；
3. **有分类字典但无分类轴**——`category` 是普通可查字段（64 个受控值），
   不是检索轴，所以 `category` 别名不参与定位。

**隔离**：全程用 `api_client`（临时数据副本 + `TCM_DATA_ROOT` + 临时备份目录），
绝不触碰真实 `data/formula.json`。
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.api, pytest.mark.formula]

CATEGORY = "_category"
TARGET = "formula"
TONGUE = "tongue"
SEP = "\x1f"
TOTAL = 24968
#: 索引未建倒排时的固定告警（正文 35.7 MB 超过 4 MiB 预算）。
INDEX_STALE = (
    "W_INDEX_STALE: formula 的正文超出 FTS 预算（4194304 字节），全文条件走线性扫描"
)

FIELD_NAMES = [
    "formula_name",
    "composition",
    "indications",
    "formula_analysis",
    "preparation_method",
    "dosage_administration",
    "precautions",
    "commentaries",
    "source_book",
    "category",
    "functions",
    "alias_names",
]
REQUIRED_FIELDS = FIELD_NAMES[:4]
COMPARE_FIELDS = [
    "composition",
    "indications",
    "formula_analysis",
    "preparation_method",
    "dosage_administration",
    "precautions",
    "source_book",
    "functions",
]
FIELD_HINT = "可用字段：" + "、".join(FIELD_NAMES)
LABELS = {
    "formula_name": "方剂名称",
    "composition": "组成（需分词归一化）",
    "indications": "主治",
    "formula_analysis": "方解",
    "preparation_method": "制备方法",
    "dosage_administration": "用法用量",
    "precautions": "注意事项",
    "commentaries": "方论",
    "source_book": "出处典籍",
    "category": "分类",
    "functions": "功效",
    "alias_names": "别名",
}

#: 基准查询：`(字段, 操作符, 取值, 命中数, 是否用索引)`。
#: `index_used=True` 只出现在三种形状上——唯一键等值、`composition exists`、
#: `indications exists`（它们是仅有的可预筛条件，见 §7.3）。
QUERY_BASELINES = [
    ("formula_name", "eq", "桂枝汤", 1, True),
    ("formula_name", "contains", "汤", 7030, False),
    ("formula_name", "startsWith", "四", 93, False),
    ("composition", "contains", "甘草", 7721, False),
    ("composition", "contains", "桂枝", 532, False),
    ("indications", "contains", "头痛", 604, False),
    ("formula_analysis", "contains", "解表", 6517, False),
    ("preparation_method", "contains", "水煎服", 11, False),
    ("dosage_administration", "contains", "温服", 2139, False),
    ("precautions", "contains", "忌", 17955, False),
    ("commentaries", "contains", "此方", 175, False),
    ("source_book", "contains", "金匮要略", 139, False),
    ("source_book", "eq", "《伤寒论》", 106, False),
    ("functions", "contains", "解表", 38, False),
    ("alias_names", "contains", "至宝丹", 0, False),
    ("category", "eq", "祛湿剂·清热祛湿", 37, False),
    ("category", "contains", "祛湿剂", 72, False),
    ("commentaries", "exists", None, 902, False),
    ("preparation_method", "exists", None, 15342, False),
    ("composition", "exists", None, 24907, True),
    ("indications", "exists", None, 24962, True),
    ("alias_names", "exists", None, 17, False),
]

#: 空值表（`exists value=False` 的命中数）。三个可控样本按字段逐一钉住。
ABSENT_COUNTS = [
    ("alias_names", 24951),
    ("commentaries", 24066),
    ("preparation_method", 9626),
    ("composition", 61),
    ("indications", 6),
]

#: `POST /api/query` 的响应键（14 键，含 `count_only` 与 `truncated`）。
QUERY_KEYS = {
    "count_only",
    "elapsed_ms",
    "fields",
    "hits",
    "index_used",
    "items",
    "page",
    "page_size",
    "pages",
    "status",
    "target",
    "tree",
    "truncated",
    "warnings",
}


def leaf(field: str, op: str, value=None) -> dict:
    node = {"kind": "leaf", "field": field, "op": op}
    if op != "exists":
        node["value"] = value
    return node


def exists_leaf(field: str, value) -> dict:
    """`exists` 的**显式**取值叶片：`value=False` 才是取补集（缺陷 ㊴）。"""
    return {"kind": "leaf", "field": field, "op": "exists", "value": value}


def group(logic: str, *children: dict) -> dict:
    return {"kind": "group", "logic": logic, "children": list(children)}


def query(client, body: dict) -> dict:
    resp = client.post("/api/query", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _sample_record(client) -> dict:
    """从查询结果里取一条完整记录，作为写入用例的素材（含全部 12 个字段）。

    `_project` 会补三个**合成列**（`_key` / `_category` / `category_label`），它们不是
    数据元素的一部分；原样回传会触发 `W_EXTRA_FIELD`，噪声会盖住真正要断言的校验结论。
    """
    body = query(client, {"target": TARGET, "tree": leaf("formula_name", "eq", "桂枝汤")})
    synthetic = {"_key", CATEGORY, "category_label"}
    return {k: v for k, v in body["items"][0]["record"].items() if k not in synthetic}


# ---------------------------------------------------------------------------
# 元数据端点
# ---------------------------------------------------------------------------


def test_root_and_health_are_available(api_client) -> None:
    root = api_client.get("/")
    assert root.status_code == 200
    assert root.json()["service"] == "tcm-knowledge-base"

    health = api_client.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert body["healthy"] is True
    assert body["datasets"], "健康检查必须逐数据集回报"
    formula = next(d for d in body["datasets"] if d["target"] == TARGET)
    assert formula["available"] is True
    assert formula["records"] == TOTAL
    assert formula["bytes"] == 35749619


def test_modules_expose_formula_metadata(api_client) -> None:
    """§4.6：前端不得硬编码模块差异，集合字段与定位键必须从接口拿到。"""
    body = api_client.get("/api/modules").json()
    assert body["count"] == 5
    formula = next(i for i in body["items"] if i["target"] == TARGET)

    assert formula["label"] == "方剂"
    assert formula["status"] == "watch"
    assert formula["priority"] == 4
    assert formula["dataset"] == TARGET
    assert formula["filename"] == "formula.json"
    assert formula["top_level"] == "array"
    assert formula["locate"] == "single"
    assert formula["unique_key"] == "formula_name"
    assert formula["record_count"] == TOTAL
    assert formula["field_names"] == FIELD_NAMES
    assert formula["set_fields"] == ["composition"]
    assert formula["category_axis"] is None, "有分类字典但没有分类检索轴"
    assert formula["labels"] == LABELS
    assert formula["labels_by_category"] == {}
    # 方剂是全库唯一需要「分词 → 归一化」前置步骤的集合字段。
    assert formula["module_specific"] == ["唯一需要「分词 → 归一化」前置步骤的集合字段"]
    assert len(formula["pending"]) == 1
    assert "567" in formula["pending"][0]

    # 单结构「统一结构」：`locate="single"` 时不存在跨结构的字段切换。
    assert len(formula["shapes"]) == 1
    shape = formula["shapes"][0]
    assert shape["shape_id"] == "统一结构"
    assert shape["applies_to"] == []
    assert shape["key_field"] == "formula_name"
    assert shape["required"] == REQUIRED_FIELDS
    assert shape["compare_fields"] == COMPARE_FIELDS


def test_schema_expands_formula_fields(api_client) -> None:
    body = api_client.get(f"/api/datasets/{TARGET}/schema").json()
    # 记录数只挂在 `shape` 内，顶层没有 `record_count`（实测契约）。
    assert "record_count" not in body
    assert body["shape"]["record_count"] == TOTAL
    assert body["shape"]["element_names"] == ["统一结构"]
    assert body["shape"]["unique_key"] == "formula_name"
    assert body["shape"]["locate"] == "single"
    assert body["shape"]["top_level"] == "array"
    assert body["labels"] == LABELS
    assert body["set_fields"] == ["composition"]
    assert body["category_axis"] is None
    assert body["labels_by_category"] == {}
    assert body["module_specific"] == ["唯一需要「分词 → 归一化」前置步骤的集合字段"]

    assert [f["name"] for f in body["fields"]] == FIELD_NAMES
    assert body["fields"][0] == {
        "name": "formula_name",
        "type": "str",
        "required": True,
        "searchable": True,
        "set_field": False,
        "completeness": TOTAL,
        "label": "方剂名称",
        "description": f"类型 文本；必填；完整度 {TOTAL}/{TOTAL}",
        "required_in_shapes": ["统一结构"],
    }
    # 唯一集合字段：类型仍是 `str`（不是数组），由 `set_field` 标记区分。
    composition = body["fields"][1]
    assert composition["set_field"] is True
    assert composition["type"] == "str"
    assert composition["completeness"] == 24907
    assert composition["label"] == "组成（需分词归一化）"
    assert (
        composition["description"]
        == "类型 文本；必填；集合字段（对比按集合相似度）；完整度 24907/24968"
    )

    # 分类字典：`category` 只有 567/24968 有值，枚举 64 项必须随 schema 下发。
    category = body["fields"][9]
    assert category["name"] == "category"
    assert category["type"] == "str|null"
    assert category["required"] is False
    assert category["set_field"] is False
    assert category["completeness"] == 567
    assert category["label"] == "分类"
    assert category["enum"] == "formula_category"
    assert len(category["values"]) == 64
    assert "祛湿剂·清热祛湿" in category["values"]

    # 无分类轴 → `shapes[0]["categories"]` 是空列表（不是缺键）。
    assert body["shapes"][0]["categories"] == []
    assert body["shapes"][0]["required"] == REQUIRED_FIELDS
    assert body["shapes"][0]["compare_fields"] == COMPARE_FIELDS
    assert body["operators"]["logic"] == ["AND", "OR", "NOT"]
    assert body["operators"]["nullary"] == ["exists"]


def test_schema_for_unknown_target_reports_usage_error(api_client) -> None:
    resp = api_client.get("/api/datasets/unknown/schema")
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert TARGET in body["hint"]


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def test_query_empty_condition_lists_every_record(api_client) -> None:
    body = query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})
    assert set(body) == QUERY_KEYS
    assert body["hits"] == TOTAL
    assert body["pages"] == 1249
    assert body["page"] == 1
    assert body["index_used"] is False
    assert body["truncated"] is True
    # 结果被截断时必须提示（§4.4.3）；方剂另有正文超预算的固定告警。
    assert any(w.startswith("W_TRUNCATED:") for w in body["warnings"])
    assert INDEX_STALE in body["warnings"]


@pytest.mark.parametrize(("field", "op", "value", "hits", "indexed"), QUERY_BASELINES)
def test_query_single_condition_baselines(
    api_client, field: str, op: str, value, hits: int, indexed: bool
) -> None:
    """§4.1.4.5 查询的六类条件逐条校验，并锁定索引启用口径。

    `index_used=False` 不是缺陷而是设计：自由文本 `contains`、前缀匹配与集合整值
    比较都无法用倒排约束（方剂的正文还整体超出 FTS 预算，索引根本没建倒排），
    此时必须放弃预筛（§7.3「预筛不改变语义」）——所以命中数与走索引时完全一致，
    只是慢。
    """
    body = query(api_client, {"target": TARGET, "tree": leaf(field, op, value)})
    assert body["hits"] == hits
    assert body["index_used"] is indexed
    assert INDEX_STALE in body["warnings"]


@pytest.mark.parametrize(("field", "absent"), ABSENT_COUNTS)
def test_query_exists_field_is_absent_consistently_across_request_shapes(
    api_client, field: str, absent: int
) -> None:
    """缺陷 ㊴ 的回归护栏（跨模块共用 DTO），本方剂版给出五个不同规模的补集。

    修复前 `tree` 写法丢掉 `value=False` 后**语义反转**，与 `conditions` / `filters`
    给出相反结果。四种形状必须完全一致——否则前端换个写法就会拿到相反的数据集。
    """
    shapes = {
        "tree": {"target": TARGET, "tree": exists_leaf(field, False)},
        "tree_group": {"target": TARGET, "tree": group("AND", exists_leaf(field, False))},
        "conditions": {
            "target": TARGET,
            "logic": "AND",
            "conditions": [exists_leaf(field, False)],
        },
        "filters": {"target": TARGET, "filters": [exists_leaf(field, False)]},
    }
    results = {name: query(api_client, body)["hits"] for name, body in shapes.items()}
    assert set(results.values()) == {absent}, results
    # 补集 + 正集必须恰好覆盖全集。
    positive = query(api_client, {"target": TARGET, "tree": leaf(field, "exists")})["hits"]
    assert positive + absent == TOTAL


def test_query_absent_hint_field_is_never_filtered_by_index(api_client) -> None:
    """三个「低完整度」字段只有 567/24,968 有值，且**不在**索引字段集合内。

    实测要点：`category` / `source_book` / `functions` 的 `exists value=false` 命中
    24,401（= 24,968 − 567），但它们**不是**可预筛条件（`_indexed_fields` 只有 4 项），
    因此 `index_used` 必须是 `False`；索引层对它们返回 `keys=None`（无法给出安全超集），
    查询只能退化为全量线性扫描。这与 `composition` / `indications` 的 `exists`（可预筛）
    形成对照，是「567 条孤岛」这一数据特征在检索行为上的直接后果。
    """
    for field in ("category", "source_book", "functions"):
        body = query(api_client, {"target": TARGET, "tree": exists_leaf(field, False)})
        assert body["hits"] == 24401, field
        assert body["index_used"] is False, f"{field} 不在索引字段集合内，不得声称走了索引"
        assert INDEX_STALE in body["warnings"]
        positive = query(api_client, {"target": TARGET, "tree": leaf(field, "exists")})
        assert positive["hits"] == 567
        assert positive["index_used"] is False

    # 对照：同规模但落在索引字段集合内的 `composition / indications` 可以预筛。
    indexed = query(api_client, {"target": TARGET, "tree": exists_leaf("indications", False)})
    assert indexed["hits"] == 6
    assert indexed["index_used"] is True


def test_query_exists_true_forms_agree(api_client) -> None:
    positive_shapes = {
        "tree": {"target": TARGET, "tree": exists_leaf("composition", True)},
        "bare": {"target": TARGET, "tree": leaf("composition", "exists")},
        "conditions": {
            "target": TARGET,
            "logic": "AND",
            "conditions": [exists_leaf("composition", True)],
        },
        "conditions_bare": {
            "target": TARGET,
            "logic": "AND",
            "conditions": [leaf("composition", "exists")],
        },
    }
    positives = {name: query(api_client, body)["hits"] for name, body in positive_shapes.items()}
    assert set(positives.values()) == {24907}, positives


def test_query_multi_condition_and(api_client) -> None:
    """§4.1.4.5 查询第 ① 条：多条件 AND 必须同时收窄（分类 + 组成的成员词）。"""
    body = query(
        api_client,
        {
            "target": TARGET,
            "tree": group(
                "AND",
                leaf("category", "eq", "解表剂·辛温解表"),
                leaf("composition", "contains", "麻黄"),
            ),
        },
    )
    assert body["hits"] == 17
    assert body["hits"] < 37, "AND 必须比单条件（分类 37 条）更窄"


def test_query_multi_condition_or_and_not(api_client) -> None:
    both = query(
        api_client,
        {
            "target": TARGET,
            "tree": group(
                "OR", leaf("formula_name", "eq", "桂枝汤"), leaf("formula_name", "eq", "麻黄汤")
            ),
        },
    )
    assert both["hits"] == 2
    assert {i["key"] for i in both["items"]} == {"桂枝汤", "麻黄汤"}

    negated = query(
        api_client, {"target": TARGET, "tree": group("NOT", leaf("formula_name", "eq", "桂枝汤"))}
    )
    assert negated["hits"] == TOTAL - 1


def test_query_nested_group_scopes_the_or(api_client) -> None:
    """嵌套分组：OR 只作用于方名，分类条件仍然全局收窄（§4.4.2 条件树）。"""
    body = query(
        api_client,
        {
            "target": TARGET,
            "tree": group(
                "AND",
                group(
                    "OR",
                    leaf("formula_name", "startsWith", "桂枝"),
                    leaf("formula_name", "startsWith", "麻黄"),
                ),
                leaf("category", "eq", "解表剂·辛温解表"),
            ),
        },
    )
    assert body["hits"] >= 2
    for item in body["items"]:
        assert item["record"]["category"] == "解表剂·辛温解表"
        assert item["key"].startswith(("桂枝", "麻黄"))


def test_query_flat_form_is_normalized_not_silently_full_hit(api_client) -> None:
    """扁平写法（需求文档 §4.4.2）必须归一化；若原样透传会退化为「全命中」。"""
    flat = query(
        api_client,
        {"target": TARGET, "logic": "AND", "conditions": [leaf("formula_name", "eq", "桂枝汤")]},
    )
    filters = query(api_client, {"target": TARGET, "filters": [leaf("formula_name", "eq", "桂枝汤")]})
    nested = query(api_client, {"target": TARGET, "tree": leaf("formula_name", "eq", "桂枝汤")})
    assert flat["hits"] == filters["hits"] == nested["hits"] == 1


def test_query_pagination_and_field_projection(api_client) -> None:
    body = query(
        api_client,
        {
            "target": TARGET,
            "tree": leaf("formula_name", "contains", "汤"),
            "fields": ["formula_name", "composition"],
            "page": 1,
            "page_size": 5,
        },
    )
    assert body["hits"] == 7030
    assert body["pages"] == 1406
    assert body["page_size"] == 5
    assert len(body["items"]) == 5
    item = body["items"][0]
    assert set(item) == {"key", "category", "category_label", "record"}
    # 投影保留请求字段 + 三个合成列。
    assert set(item["record"]) == {"formula_name", "composition", "_key", CATEGORY, "category_label"}
    assert item["record"]["_key"] == item["key"]
    assert item["category"] is None
    assert item["category_label"] is None
    # 未请求的字段不得泄漏。
    assert "indications" not in item["record"]
    assert "formula_analysis" not in item["record"]


def test_query_count_only_echo(api_client) -> None:
    body = api_client.post(
        "/api/query/count",
        json={"target": TARGET, "tree": leaf("category", "eq", "解表剂·辛温解表")},
    ).json()
    assert set(body) == {
        "status",
        "target",
        "tree",
        "hits",
        "elapsed_ms",
        "warnings",
        "count_only",
    }
    assert body["count_only"] is True
    assert body["hits"] == 31
    assert body["target"] == TARGET
    assert "items" not in body
    assert INDEX_STALE in body["warnings"]


def test_query_unknown_field_is_syntax_error(api_client) -> None:
    resp = api_client.post("/api/query", json={"target": TARGET, "tree": leaf("nope", "eq", "x")})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_QUERY_SYNTAX"
    assert body["field"] == "nope"
    assert body["hint"] == FIELD_HINT
    # error_body 会省略 value=None 的键，所以这里断言的是「不出现」而不是「为 null」。
    assert "value" not in body


def test_query_unknown_operator_is_syntax_error(api_client) -> None:
    resp = api_client.post(
        "/api/query", json={"target": TARGET, "tree": leaf("formula_name", "nope", "x")}
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_QUERY_SYNTAX"
    assert body["field"] == "op"
    assert body["value"] == "nope"
    assert body["hint"].startswith("可用操作符：")


def test_query_bad_logic_is_usage_error(api_client) -> None:
    resp = api_client.post(
        "/api/query",
        json={"target": TARGET, "logic": "XOR", "conditions": [leaf("formula_name", "eq", "桂枝汤")]},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "E_USAGE"


def test_query_exact_skips_index(api_client) -> None:
    """`exact=True` 表示「要用精筛层逐条确认」，此时必须放弃预筛。"""
    body = query(
        api_client,
        {"target": TARGET, "tree": leaf("formula_name", "eq", "桂枝汤"), "exact": True},
    )
    assert body["index_used"] is False
    assert body["hits"] == 1


# ---------------------------------------------------------------------------
# 对比
# ---------------------------------------------------------------------------


def test_compare_pair_splits_the_composition_into_members(api_client) -> None:
    """§4.1.4.5 对比：`composition` 是 `str` 型集合字段，必须先分词再比集合。

    这是缺陷 ㊹ 的回归护栏。修复前接口层把所有 `str` 型集合字段都交给纯标点切分器，
    `桂枝、芍药，各二钱半。甘草（炙.三钱）` 会被切成 3 个「成员」（含剂量片段），
    与 `麻黄（去节）6g桂枝4g…` 的 1 个成员毫无交集，`jaccard` 恒为 `0.0`。
    修复后走 `domain.composition.split_herbs`：命中词典的裸药名保留、剂量剥离，
    两侧共享 `桂枝` / `甘草` → Jaccard = 2/3。
    """
    resp = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "桂枝汤", "right": "麻黄汤"}
    )
    assert resp.status_code == 200
    body = resp.json()

    assert sorted(body) == [
        "algorithm",
        "diff_rows",
        "elapsed_ms",
        "field_diff",
        "field_diffs",
        "labels",
        "left",
        "only_in_left",
        "only_in_right",
        "right",
        "set_diff",
        "set_diffs",
        "set_field",
        "shared",
        "similarity",
        "status",
        "summary",
        "target",
        "threshold",
    ]
    assert body["status"] == "ok"
    assert body["target"] == TARGET
    assert body["algorithm"] == "auto"
    assert body["threshold"] == 0.5
    assert body["set_field"] == "composition"

    # 单层定位 → 键就是方名；无分类轴 → `category` 恒 `None`。
    assert body["left"]["key"] == "桂枝汤"
    assert body["left"]["name"] == "桂枝汤"
    assert body["left"]["category"] is None
    assert body["left"]["category_label"] is None
    assert SEP not in body["left"]["key"]

    # 8 个对比字段：`formula_name` 是定位键、`composition` 走集合差异、其余不进对比。
    assert body["summary"] == {
        "fields": 8,
        "same": 2,
        "changed": 6,
        "only_in_left": 0,
        "only_in_right": 0,
        "changed_fields": ["composition", "indications", "formula_analysis", "dosage_administration", "precautions", "functions"],
        "max_edit_distance": 108,
    }
    assert set(body["labels"]) == set(COMPARE_FIELDS)
    assert body["labels"]["composition"] == {"label": "组成（需分词归一化）"}
    assert "formula_name" not in body["labels"], "定位键不参与字段级对比"
    assert "category" not in body["labels"]

    # 集合差异：左侧分词出 2 个真实药名，右侧 3 个；共享 2 个。
    assert sorted(body["set_diff"]) == [
        "left_count",
        "left_members",
        "only_in_left",
        "only_in_right",
        "right_count",
        "right_members",
        "shared",
        "shared_count",
        "similarity",
    ]
    assert body["set_diff"]["left_members"] == ["桂枝", "甘草"]
    assert body["set_diff"]["right_members"] == ["桂枝", "甘草", "麻黄"]
    assert body["shared"] == ["桂枝", "甘草"]
    assert body["set_diff"]["left_count"] == 2
    assert body["set_diff"]["right_count"] == 3
    assert body["set_diff"]["shared_count"] == 2
    assert body["set_diff"]["similarity"] == {
        "jaccard": 0.666667,
        "dice": 0.8,
        "overlap": 1.0,
        "containment_left": 1.0,
        "containment_right": 0.666667,
    }
    # 裸剂量片段（`各二钱半。甘草（炙.三钱）` 这类）必须已被剔除，不得出现在成员表里。
    assert not any("钱" in m for m in body["set_diff"]["left_members"])
    assert not any("g" in m for m in body["set_diff"]["right_members"])

    assert body["similarity"] == {
        "algorithm": "jaccard",
        "text": 0.293964,
        "set_field": "composition",
        "jaccard": 0.666667,
        "dice": 0.8,
        "overlap": 1.0,
    }

    assert set(body["set_diffs"]) == {"composition"}, "集合差异表按字段名索引"
    assert body["set_diffs"]["composition"] == body["set_diff"], "主集合字段的差异是同一份"

    assert len(body["field_diffs"]) == 8
    assert [d["field"] for d in body["field_diffs"]] == COMPARE_FIELDS
    assert [d["field"] for d in body["diff_rows"]] == body["summary"]["changed_fields"], (
        "差异行 = 非相同字段；`preparation_method` 与 `source_book` 两侧同为空，不入差异表"
    )
    # `field_diff` 是 §4.5.1 的兼容命名，过滤规则与 `diff_rows` 同源（只含非相同字段）。
    assert body["field_diff"] == [
        {"field": d["field"], "left": d["left"], "right": d["right"]} for d in body["diff_rows"]
    ]
    assert {d["field"] for d in body["field_diff"]} == set(body["summary"]["changed_fields"])
    composition = next(d for d in body["field_diffs"] if d["field"] == "composition")
    assert composition["status"] == "changed"
    assert composition["same"] is False
    assert composition["edit_distance"] == 23
    assert composition["label"] == "组成（需分词归一化）"


def test_compare_pair_similarity_algorithm_can_be_pinned(api_client) -> None:
    """显式 `similarity="jaccard"` 与 `auto` 在同一条对子上结果相同。"""
    auto = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "桂枝汤", "right": "麻黄汤"}
    ).json()
    pinned = api_client.post(
        "/api/compare/pair",
        json={"target": TARGET, "left": "桂枝汤", "right": "麻黄汤", "similarity": "jaccard"},
    ).json()
    assert pinned["similarity"] == auto["similarity"]
    assert pinned["similarity"]["algorithm"] == "jaccard"


def test_compare_pair_disjoint_compositions_score_zero(api_client) -> None:
    """桂枝汤 ↔ 四物汤：组成无共同药味 → 集合分全 0，但文本分仍须给出。"""
    body = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "桂枝汤", "right": "四物汤"}
    ).json()
    assert body["shared"] == []
    assert body["similarity"]["jaccard"] == 0.0
    assert body["similarity"]["dice"] == 0.0
    assert body["similarity"]["overlap"] == 0.0
    assert body["similarity"]["text"] == 0.22518
    # 文本分与集合分必须解耦：集合分 0 不等于「不可比」。
    assert body["similarity"]["text"] > 0


def test_compare_pair_same_record_is_usage_error(api_client) -> None:
    """左右指向同一条目时必须报 `E_USAGE` 并提示改选（需求文档 §4.1.4.1）。"""
    resp = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "桂枝汤", "right": "桂枝汤"}
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["message"] == "左右条目为同一条，无法对比"
    assert body["field"] == "right"
    assert body["value"] == "桂枝汤"
    assert body["hint"] == "请选择两条不同的条目"


def test_compare_pair_missing_key_is_not_found(api_client) -> None:
    resp = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "不存在方", "right": "桂枝汤"}
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "E_NOT_FOUND"
    assert body["message"] == "未找到条目：不存在方"
    assert body["field"] == "key"
    assert body["value"] == "不存在方"
    assert "POST /api/query" in body["hint"]


def test_compare_pair_rejects_field_of_another_module(api_client) -> None:
    """`set_field` 必须是本模块声明的集合字段，且提示要列出可用值（§4.1.5）。"""
    resp = api_client.post(
        "/api/compare/pair",
        json={"target": TARGET, "left": "桂枝汤", "right": "麻黄汤", "set_field": "tongue"},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["message"] == "字段 'tongue' 不是该模块的集合字段"
    assert body["field"] == "set_field"
    assert body["value"] == "tongue"
    assert body["hint"] == "可用集合字段：composition"


def test_compare_pair_rejects_unknown_compare_field(api_client) -> None:
    resp = api_client.post(
        "/api/compare/pair",
        json={"target": TARGET, "left": "桂枝汤", "right": "麻黄汤", "fields": ["tongue"]},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["message"] == "对比字段不在该模块中：tongue"
    assert body["field"] == "fields"
    assert body["value"] == "tongue"
    assert body["hint"] == FIELD_HINT


def test_compare_pair_field_subset_narrows_the_diff(api_client) -> None:
    """显式 `fields` 只做指定字段的字段级对比；集合差异仍按集合字段给出。"""
    body = api_client.post(
        "/api/compare/pair",
        json={"target": TARGET, "left": "桂枝汤", "right": "麻黄汤", "fields": ["composition"]},
    ).json()
    assert [d["field"] for d in body["field_diffs"]] == ["composition"]
    assert body["summary"]["fields"] == 1
    assert body["summary"]["changed"] == 1
    assert body["summary"]["max_edit_distance"] == 23
    assert body["set_field"] == "composition", "集合字段不受 `fields` 收窄影响"
    assert body["set_diff"]["shared"] == ["桂枝", "甘草"]


def test_compare_draft_returns_neighbors(api_client) -> None:
    """§4.1.4.5 对比草案：录入新方时给出相似方剂与查重结果。

    请求键是 `draft`（不是 `record`）。方剂草案的 `composition` 能被词典解析，
    因此**近邻必须给出集合分**（`set` / `set_scores`），与中药草案的显式降级路径相反。
    """
    resp = api_client.post(
        "/api/compare/draft",
        json={
            "target": TARGET,
            "draft": {
                "formula_name": "桂枝汤",
                "composition": "桂枝三两，芍药三两，甘草二两，生姜三两，大枣十二枚",
                "indications": "外感风寒",
                "formula_analysis": "解肌发表",
            },
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert sorted(body) == [
        "action",
        "algorithm",
        "compared",
        "duplicate_threshold",
        "duplicates",
        "elapsed_ms",
        "fields",
        "neighbors",
        "set_field",
        "status",
        "target",
    ]
    assert "summary" not in body, "草案对比不产出左右差异摘要"
    assert body["action"] == "draft"
    assert body["target"] == TARGET
    assert body["compared"] == TOTAL
    assert body["set_field"] == "composition"
    assert body["fields"] == COMPARE_FIELDS
    assert body["duplicate_threshold"] == 0.8
    assert body["duplicates"] == []

    assert len(body["neighbors"]) == 10, "`top` 默认 10"
    scores = [n["score"] for n in body["neighbors"]]
    assert scores == sorted(scores, reverse=True), "近邻按分数降序"
    for neighbor in body["neighbors"]:
        # 近邻只有一种键形状：`composition` 可解析 → 不出现 `set_degraded`（㊹ 修复后实测）。
        assert set(neighbor) == {
            "key",
            "name",
            "category",
            "score",
            "score100",
            "algorithm",
            "text",
            "set",
            "set_scores",
        }
        assert neighbor["category"] is None
        assert neighbor["algorithm"] == "jaccard"
        assert neighbor["set"] is not None, "方剂草案的集合侧必须可用"
        assert set(neighbor["set_scores"]) == {"jaccard", "dice", "overlap"}
        assert neighbor["score100"] == pytest.approx(neighbor["score"] * 100, abs=1e-3)
    assert body["neighbors"][0]["key"] == "栝楼桂枝汤"
    assert body["neighbors"][0]["score"] == 0.68
    assert body["neighbors"][0]["set"] == 1.0


def test_compare_draft_finds_the_duplicate_candidate_for_a_new_name(api_client) -> None:
    """改掉方名做草案时，近邻仍应按「组成 + 主治」把真身排到第一。"""
    body = api_client.post(
        "/api/compare/draft",
        json={
            "target": TARGET,
            "draft": {
                "formula_name": "完全新的方",
                "composition": "麻黄（去节）6g桂枝4g杏仁（去皮尖）9g甘草（炙）3g",
                "indications": "外感风寒。恶寒发热，头痛身疼，无汗而喘",
                "formula_analysis": "本方为发汗解表之剂",
            },
            "top": 3,
        },
    ).json()
    assert [n["key"] for n in body["neighbors"]] == ["麻黄汤", "麻黄桂枝各半汤", "甘草麻桂汤"]
    assert body["neighbors"][0]["score"] == 0.701431
    assert body["neighbors"][0]["set"] == 1.0
    assert body["duplicates"] == []


def test_compare_draft_requires_the_draft_field(api_client) -> None:
    resp = api_client.post("/api/compare/draft", json={"target": TARGET})
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "draft"


def test_compare_export_json_accepts_baseline_and_right_keys(api_client) -> None:
    """§4.1.4.5 导出：基线 + 右向清单（不是 `left`/`right` 对）。"""
    resp = api_client.post(
        "/api/compare/export",
        json={"target": TARGET, "baseline": "桂枝汤", "right_keys": ["麻黄汤"], "format": "json"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert sorted(body) == ["format", "pairs", "results", "target"]
    assert body["target"] == TARGET
    assert body["format"] == "json"
    assert body["pairs"] == 1
    result = body["results"][0]
    assert result["status"] == "ok"
    assert result["left"]["key"] == "桂枝汤"
    assert result["right"]["key"] == "麻黄汤"
    assert result["set_field"] == "composition"
    # 导出必须带上修复后的集合分（缺陷 ㊹ 的端到端护栏）。
    assert result["similarity"]["jaccard"] == 0.666667


def test_compare_export_markdown_has_download_headers(api_client) -> None:
    resp = api_client.post(
        "/api/compare/export",
        json={"target": TARGET, "pairs": [{"left": "桂枝汤", "right": "麻黄汤"}], "format": "markdown"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/markdown; charset=utf-8"
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="compare-formula-')
    assert disposition.endswith('.md"')

    text = resp.text
    assert text.startswith("# 对比导出：formula\n")
    assert "- 条目对数：1" in text
    assert "## 1. 桂枝汤 ↔ 麻黄汤" in text
    assert "- 字段：8 项，相同 2，不同 6" in text
    assert "- 文本相似度：0.293964" in text
    # 修复前这里是「Jaccard 0.0」（缺陷 ㊹）。
    assert "- 集合相似度：Jaccard 0.666667，Dice 0.8，Overlap 1.0" in text
    assert "| 字段 | 左 | 右 | 状态 | 编辑距离 |" in text
    assert "| 组成（需分词归一化） | " in text


# ---------------------------------------------------------------------------
# 新增 / 修改
# ---------------------------------------------------------------------------


def test_validate_full_record_passes(api_client) -> None:
    """§4.1.4.5 增加：结构完整时必须零问题通过（方剂的 67 个错误只在存量数据里）。"""
    record = _sample_record(api_client)
    record["formula_name"] = "草案测试方"
    body = api_client.post(
        f"/api/datasets/{TARGET}/records:validate", json={"record": record}
    ).json()
    assert body["status"] == "ok"
    assert body["action"] == "validate"
    assert body["key"] == "草案测试方"
    assert body["category"] == "", "无分类轴 → 定位分类为空字符串"
    assert body["dry_run"] is True
    assert body["applied"] is False
    assert body["on_duplicate"] == "error"
    assert body["record_keys"] == ["草案测试方"]
    assert body["issues"] == []
    assert body["warnings"] == []
    assert body["fields"] == FIELD_NAMES
    assert body["labels"] == LABELS
    assert body["record"]["formula_name"] == "草案测试方"


def test_validate_reports_missing_required_field(api_client) -> None:
    """`composition` 是方剂最高频的缺项（存量 61 条），必须 422 + 中文标签。"""
    record = _sample_record(api_client)
    record.pop("composition")
    resp = api_client.post(f"/api/datasets/{TARGET}/records:validate", json={"record": record})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_MISSING_FIELD"
    assert body["field"] == "composition"
    assert body["message"] == "缺少必填字段（或值为空）：composition（组成）"


def test_validate_unknown_category_is_a_warning_not_an_error(api_client) -> None:
    """受控词表是**软校验**：未知分类放行但告警，且消息里报出当前词表规模。"""
    record = _sample_record(api_client)
    record["formula_name"] = "草案测试方"
    record["category"] = "瞎编分类"
    body = api_client.post(
        f"/api/datasets/{TARGET}/records:validate", json={"record": record}
    ).json()
    assert body["status"] == "ok"
    assert [i["code"] for i in body["issues"]] == ["W_ENUM_UNKNOWN"]
    issue = body["issues"][0]
    assert issue["category"] == "warning"
    assert issue["field"] == "category"
    assert issue["value"] == "瞎编分类"
    assert issue["message"] == (
        "字段 category 的取值「瞎编分类」不在已知枚举集合内（共 64 个值），已放行"
    )
    assert body["warnings"] == body["issues"]
    assert body["applied"] is False


def test_add_dry_run_does_not_touch_the_file(api_client) -> None:
    record = _sample_record(api_client)
    record["formula_name"] = "草案测试方"
    resp = api_client.post(
        f"/api/datasets/{TARGET}/records", json={"record": record, "dry_run": True}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "add"
    assert body["dry_run"] is True
    assert body["applied"] is False
    assert body["key"] == "草案测试方"
    assert body["position"] == "append"
    assert body["index"] is None
    assert body["on_duplicate"] == "error"
    assert body["issues"] == []
    assert "written" not in body

    assert (
        query(api_client, {"target": TARGET, "tree": leaf("formula_name", "eq", "草案测试方")})[
            "hits"
        ]
        == 0
    )


def test_add_writes_and_is_readable_back(api_client) -> None:
    record = _sample_record(api_client)
    record["formula_name"] = "草案测试方"
    resp = api_client.post(f"/api/datasets/{TARGET}/records", json={"record": record})
    assert resp.status_code == 200
    body = resp.json()
    assert body["applied"] is True
    assert body["dry_run"] is False
    assert body["record_keys"] == ["草案测试方"]
    written = body["written"]
    assert written["bytes"] > 0
    assert written["file"].endswith("formula.json")
    assert written["backup"].endswith(".json"), "缺省必须留备份"

    found = query(api_client, {"target": TARGET, "tree": leaf("formula_name", "eq", "草案测试方")})
    assert found["hits"] == 1
    assert found["items"][0]["record"]["composition"] == record["composition"]
    assert found["items"][0]["key"] == "草案测试方"

    # 总数 +1，且查询随写同步可见（§6.3）。
    assert (
        query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL + 1
    )


def test_add_rejects_duplicate_by_default(api_client) -> None:
    """缺省 `on_duplicate="error"`：重名必须 409 且不改盘。"""
    record = _sample_record(api_client)
    resp = api_client.post(f"/api/datasets/{TARGET}/records", json={"record": record})
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "E_DUP_KEY"
    assert body["message"] == "唯一键已存在：桂枝汤"
    assert body["target"] == TARGET
    assert body["field"] == "formula_name"
    assert body["value"] == "桂枝汤"
    assert body["hint"] == "可用 on_duplicate=replace 覆盖，或改用 update"

    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_add_skip_leaves_the_dataset_untouched(api_client) -> None:
    """缺陷 ㊵ 的回归护栏：`skip` 必须 200 + `applied=False`，而不是 409。"""
    record = _sample_record(api_client)
    resp = api_client.post(
        f"/api/datasets/{TARGET}/records", json={"record": record, "on_duplicate": "skip"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["applied"] is False
    assert body["dry_run"] is False
    assert body["on_duplicate"] == "skip"
    assert body["record_keys"] == []
    assert [i["code"] for i in body["issues"]] == ["E_DUP_KEY"]
    assert body["issues"][0]["message"] == "唯一键已存在：桂枝汤"
    assert body["issues"][0]["category"] == "error"
    assert body["warnings"] == []
    assert "written" not in body

    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_add_replace_overwrites_in_place(api_client) -> None:
    """缺陷 ㊵ 的回归护栏：`replace` 必须就地覆盖且条数不变。"""
    record = _sample_record(api_client)
    record["indications"] = "外感风寒（覆盖测试）"
    resp = api_client.post(
        f"/api/datasets/{TARGET}/records", json={"record": record, "on_duplicate": "replace"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["applied"] is True
    assert body["on_duplicate"] == "replace"
    assert body["record_keys"] == ["桂枝汤"]
    assert body["issues"] == [], "覆盖是显式意图，不再把重名当问题报出"

    found = query(api_client, {"target": TARGET, "tree": leaf("formula_name", "eq", "桂枝汤")})
    assert found["hits"] == 1, "`replace` 必须是覆盖而不是追加"
    assert found["items"][0]["record"]["indications"] == "外感风寒（覆盖测试）"
    assert found["items"][0]["record"]["composition"] == record["composition"]
    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_patch_updates_a_single_field(api_client) -> None:
    """方剂的存量空值集中在 `category` / `source_book` / `functions`（24,401 条），
    逐条补写是主用法：`None` → 有值，`field_diff` 的状态是 `only_in_right`。
    """
    empty = query(
        api_client,
        {
            "target": TARGET,
            "tree": group(
                "AND",
                leaf("formula_name", "eq", "安宫散"),
                exists_leaf("functions", False),
            ),
        },
    )
    assert empty["hits"] == 1, "素材必须确实缺 `functions`"
    assert empty["items"][0]["record"]["functions"] is None

    resp = api_client.patch(
        f"/api/datasets/{TARGET}/records/%E5%AE%89%E5%AE%AB%E6%95%A3",
        json={"patch": {"functions": "安胎，养血益气"}},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "update"
    assert body["key"] == "安宫散"
    assert body["previous_key"] == "安宫散"
    assert body["category"] == ""
    assert body["moved"] is False
    assert body["replace"] is False
    assert body["applied"] is True
    assert body["changed_fields"] == ["functions"]
    assert body["field_diffs"] == [
        {
            "field": "functions",
            "label": "功效",
            "left": None,
            "right": "安胎，养血益气",
            "same": False,
            "status": "only_in_right",
        }
    ]
    assert body["before"]["functions"] is None
    assert body["labels"] == LABELS

    found = query(api_client, {"target": TARGET, "tree": leaf("formula_name", "eq", "安宫散")})
    assert found["items"][0]["record"]["functions"] == "安胎，养血益气"
    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_patch_renames_the_key(api_client) -> None:
    """改名走 `new_key`；响应里的 `key` 是新键、`previous_key` 是旧键。"""
    resp = api_client.patch(
        f"/api/datasets/{TARGET}/records/%E6%A1%82%E6%9E%9D%E6%B1%A4",
        json={"patch": {}, "new_key": "桂枝汤（校准）"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["key"] == "桂枝汤（校准）"
    assert body["previous_key"] == "桂枝汤"
    assert body["record"]["formula_name"] == "桂枝汤（校准）"
    assert body["changed_fields"] == ["formula_name"]

    assert (
        query(api_client, {"target": TARGET, "tree": leaf("formula_name", "eq", "桂枝汤（校准）")})[
            "hits"
        ]
        == 1
    )
    assert query(api_client, {"target": TARGET, "tree": leaf("formula_name", "eq", "桂枝汤")})[
        "hits"
    ] == 0
    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_patch_unknown_key_is_not_found(api_client) -> None:
    resp = api_client.patch(
        f"/api/datasets/{TARGET}/records/%E6%97%A0%E6%AD%A4%E6%96%B9", json={"patch": {"functions": "x"}}
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "E_NOT_FOUND"
    assert body["message"] == "未找到条目：无此方"
    assert body["hint"] == "分类「」下不存在该 formula_name"


def test_add_unknown_target_is_usage_error(api_client) -> None:
    resp = api_client.post(
        "/api/datasets/unknown/records:validate", json={"record": {"formula_name": "x"}}
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "target"
    assert body["hint"] == "可用值：formula、medicine、pattern、pulse、tongue"


# ---------------------------------------------------------------------------
# 维护
# ---------------------------------------------------------------------------


def test_maintenance_validate_reports_formula_errors(api_client) -> None:
    """§4.9：整库体检里方剂项必须报出 67 个必填缺失，且索引判定为最新。

    只看 formula 项——整库的 `total_warnings` 会被证候的悬空方剂引用（936）污染，
    那不是方剂的问题；方剂自身的 `warnings` 必须是 0（64 个分类值与数据双向一致）。
    """
    resp = api_client.post("/api/maintenance/validate")
    assert resp.status_code == 200
    body = resp.json()
    assert sorted(body) == [
        "action",
        "datasets",
        "elapsed_ms",
        "items",
        "status",
        "total_errors",
        "total_warnings",
    ]
    assert body["status"] == "ok"
    assert body["datasets"] == 5
    assert body["total_errors"] == 138
    assert body["total_warnings"] == 936

    formula = next(i for i in body["items"] if i["target"] == TARGET)
    assert formula["label"] == "方剂"
    assert formula["status"] == "error"
    assert formula["stats"]["records"] == TOTAL
    assert formula["stats"]["errors"] == 67
    assert formula["stats"]["warnings"] == 0
    # 无分类轴 → 全部记录归入空分类。
    assert formula["stats"]["categories"] == {"": TOTAL}
    assert formula["stats"]["empty_fields"] == {
        "commentaries": 24066,
        "source_book": 24401,
        "category": 24401,
        "functions": 24401,
        "alias_names": 24951,
        "preparation_method": 9626,
        "dosage_administration": 2106,
        "composition": 61,
        "indications": 6,
    }
    assert len(formula["errors"]) == 67
    assert {e["code"] for e in formula["errors"]} == {"E_MISSING_FIELD"}
    assert formula["errors"][0]["field"] == "composition"

    index = formula["index"]
    assert index["records"] == TOTAL
    assert index["fts"] is False, "正文超 FTS 预算 → 不建倒排"
    assert index["stale_flag"] is False
    assert index["up_to_date"] is True
    assert len(index["source_hash"]) == 64
    assert index["current_hash"] == index["source_hash"]

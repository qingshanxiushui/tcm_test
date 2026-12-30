"""中药模块的接口层端到端测试（标记 `api` + `medicine`）。

覆盖《架构设计文档》§7.1 端点表与《需求说明文档》§4.1.4.4 中药功能：
多条件查询、集合字段的两种语义（成员 `contains`/`in` vs 整集合 `eq`）、
跨四种请求形状的 `exists` 语义、集合相似度对比、草案查重、批量对比与异步决策、
导出、`on_duplicate` 三分支、修改与改名、维护体检。

中药与其它模块的三点结构差异决定了本文件的形状：
1. **单层定位、无分类轴**——键就是药名（无 `\x1f` 分隔），`category` 恒 `null`；
2. **有一个集合字段** `categories`——对比会自动启用集合相似度；
3. **零空值**——`exists` 一律 397 或 0，可作恒真/恒假基准。

**隔离**：全程用 `api_client`（临时数据副本 + `TCM_DATA_ROOT` + 临时备份目录），
绝不触碰真实 `data/medicine.json`。
"""

from __future__ import annotations

import pytest

pytestmark = [pytest.mark.api, pytest.mark.medicine]

CATEGORY = "_category"
TARGET = "medicine"
TONGUE = "tongue"
SEP = "\x1f"
TOTAL = 397

REQUIRED_FIELDS = [
    "name",
    "functions",
    "properties",
    "applications",
    "dosage",
    "precautions",
    "origin",
    "collection",
    "characteristics",
    "processing",
    "categories",
]
COMPARE_FIELDS = REQUIRED_FIELDS[1:-1]
FIELD_HINT = "可用字段：" + "、".join(REQUIRED_FIELDS)
#: 中文标签（`labels` 与 `set_field` 拒绝提示都基于它）。
LABELS = {
    "name": "药名",
    "functions": "功效",
    "properties": "性味归经",
    "applications": "应用",
    "dosage": "用法用量",
    "precautions": "使用注意",
    "origin": "产地",
    "collection": "采收",
    "characteristics": "性状特征",
    "processing": "炮制",
    "categories": "分类（多值）",
}

#: 基准查询：`(请求体片段, 命中数, 是否用索引)`。
#: `index_used=False` 的三类情况——① 自由文本 `contains`（无倒排可用）；
#: ② `startsWith`（前缀不是倒排能约束的形状）；③ 集合整值 `eq`（不是成员语义）。
QUERY_BASELINES = [
    ("name", "eq", "麻黄", 1, True),
    ("name", "contains", "参", 11, False),
    ("name", "startsWith", "黄", 6, False),
    ("categories", "contains", "理气药", 39, True),
    ("categories", "in", ["理气药"], 39, True),
    ("categories", "eq", ["理气药"], 5, False),
    ("properties", "contains", "归肺经", 14, True),
    ("functions", "contains", "发汗", 3, False),
    ("applications", "contains", "煎服", 17, False),
    ("origin", "contains", "内蒙古", 23, True),
    ("collection", "contains", "秋", 239, False),
    ("processing", "contains", "蜜炙", 17, False),
    ("characteristics", "contains", "断面", 161, False),
    ("dosage", "contains", "g", 391, False),
    ("precautions", "contains", "慎用", 201, False),
]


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
    """从查询结果里取一条完整记录，作为写入用例的素材（含全部 11 个字段）。

    `_project` 会补三个**合成列**（`_key` / `_category` / `category_label`），它们不是
    数据元素的一部分；原样回传会触发 `W_EXTRA_FIELD`（「不属于 medicine.json 的
    元素结构，已忽略」），噪声会盖住真正要断言的校验结论。
    """
    body = query(client, {"target": TARGET, "tree": leaf("name", "eq", "麻黄")})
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
    medicine = next(d for d in body["datasets"] if d["target"] == TARGET)
    assert medicine["records"] == TOTAL


def test_modules_expose_medicine_metadata(api_client) -> None:
    """§4.6：前端不得硬编码模块差异，集合字段与定位键必须从接口拿到。"""
    body = api_client.get("/api/modules").json()
    assert body["count"] == 5
    medicine = next(i for i in body["items"] if i["target"] == TARGET)

    assert medicine["label"] == "中药"
    assert medicine["status"] == "stable"
    assert medicine["dataset"] == TARGET
    assert medicine["filename"] == "medicine.json"
    assert medicine["top_level"] == "array"
    assert medicine["locate"] == "single"
    assert medicine["unique_key"] == "name"
    assert medicine["record_count"] == TOTAL
    assert medicine["field_names"] == REQUIRED_FIELDS
    assert medicine["set_fields"] == ["categories"]
    assert medicine["category_axis"] is None, "中药按药名唯一定位，没有分类检索轴"
    assert medicine["labels"] == LABELS
    assert medicine["labels_by_category"] == {}
    assert medicine["module_specific"] == ["方剂药味归一化的标准名基准"]
    assert medicine["pending"] == []

    # 单结构「统一结构」：`locate="single"` 时不存在跨结构的字段切换。
    assert len(medicine["shapes"]) == 1
    shape = medicine["shapes"][0]
    assert shape["shape_id"] == "统一结构"
    assert shape["applies_to"] == []
    assert shape["key_field"] == "name"
    assert shape["required"] == REQUIRED_FIELDS
    assert shape["compare_fields"] == COMPARE_FIELDS


def test_schema_expands_medicine_fields(api_client) -> None:
    body = api_client.get(f"/api/datasets/{TARGET}/schema").json()
    # 记录数只挂在 `shape` 内，顶层没有 `record_count`（实测契约）。
    assert "record_count" not in body
    assert body["shape"]["record_count"] == TOTAL
    assert body["shape"]["element_names"] == ["统一结构"]
    assert body["shape"]["unique_key"] == "name"
    assert body["shape"]["locate"] == "single"
    assert body["labels"] == LABELS
    assert body["set_fields"] == ["categories"]
    assert body["category_axis"] is None
    assert body["labels_by_category"] == {}

    # 顶层字段表按模型声明顺序；没有分类轴 → 不注入 `_category` 合成字段。
    assert [f["name"] for f in body["fields"]] == REQUIRED_FIELDS
    assert CATEGORY not in [f["name"] for f in body["fields"]]
    assert body["fields"][0] == {
        "name": "name",
        "type": "str",
        "required": True,
        "searchable": True,
        "set_field": False,
        "completeness": TOTAL,
        "label": "药名",
        "description": f"类型 文本；必填；完整度 {TOTAL}/{TOTAL}",
        "required_in_shapes": ["统一结构"],
    }
    categories = body["fields"][-1]
    assert categories["set_field"] is True
    assert categories["label"] == "分类（多值）"

    # 无分类轴 → `shapes[0]["categories"]` 是空列表（不是缺键）。
    assert body["shapes"][0]["categories"] == []
    assert [f["name"] for f in body["shapes"][0]["fields"]] == REQUIRED_FIELDS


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
    assert body["hits"] == TOTAL
    assert body["pages"] == 20  # 默认 `page_size` 与舌诊 / 证候一致
    assert body["index_used"] is False
    assert body["warnings"], "结果被截断时必须提示（§4.4.3）"


@pytest.mark.parametrize(("field", "op", "value", "hits", "indexed"), QUERY_BASELINES)
def test_query_single_condition_baselines(
    api_client, field: str, op: str, value, hits: int, indexed: bool
) -> None:
    """§4.1.4.4 查询的六个条件类型逐条校验，并锁定索引启用口径。

    `index_used=False` 不是缺陷而是设计：自由文本 `contains`、前缀匹配与集合整值
    比较都无法用倒排约束，此时必须放弃预筛（§7.3「预筛不改变语义」）——所以命中数
    与走索引时完全一致，只是慢。
    """
    body = query(api_client, {"target": TARGET, "tree": leaf(field, op, value)})
    assert body["hits"] == hits
    assert body["index_used"] is indexed


def test_query_collection_member_versus_whole_set(api_client) -> None:
    """集合字段的两种语义必须区分开：成员命中 39 条，整集合相等只命中 5 条。

    `contains`/`in` 判「是否属于该分类」；`eq` 判「分类列表是否就是这个列表」。
    前端筛选器用的是前者，若实现把 `eq` 当成成员判断，会把 39 条缩成 5 条。
    """
    member = query(api_client, {"target": TARGET, "tree": leaf("categories", "contains", "理气药")})
    same_list = query(api_client, {"target": TARGET, "tree": leaf("categories", "eq", ["理气药"])})
    assert member["hits"] == 39
    assert same_list["hits"] == 5
    assert same_list["hits"] < member["hits"]
    # 每条命中都必须真的含该成员。
    for item in member["items"]:
        assert "理气药" in item["record"]["categories"]


def test_query_flat_form_is_normalized_not_silently_full_hit(api_client) -> None:
    """扁平写法（需求文档 §4.4.2）必须归一化；若原样透传会退化为「全命中」。"""
    flat = query(
        api_client, {"target": TARGET, "logic": "AND", "conditions": [leaf("name", "eq", "麻黄")]}
    )
    filters = query(api_client, {"target": TARGET, "filters": [leaf("name", "eq", "麻黄")]})
    nested = query(api_client, {"target": TARGET, "tree": leaf("name", "eq", "麻黄")})
    assert flat["hits"] == filters["hits"] == nested["hits"] == 1


def test_query_multi_condition_and(api_client) -> None:
    """§4.1.4.4 查询第 ① 条：多条件 AND 同时收窄（分类 + 功效）。"""
    body = query(
        api_client,
        {
            "target": TARGET,
            "tree": group(
                "AND",
                leaf("categories", "contains", "理气药"),
                leaf("functions", "contains", "止痛"),
            ),
        },
    )
    assert body["hits"] == 19
    assert body["hits"] < 39, "AND 必须比单条件更窄"
    assert body["index_used"] is True


def test_query_multi_condition_or_and_not(api_client) -> None:
    both = query(
        api_client,
        {
            "target": TARGET,
            "tree": group("OR", leaf("name", "eq", "麻黄"), leaf("name", "eq", "桂枝")),
        },
    )
    assert both["hits"] == 2
    assert {i["key"] for i in both["items"]} == {"麻黄", "桂枝"}

    negated = query(
        api_client, {"target": TARGET, "tree": group("NOT", leaf("name", "eq", "麻黄"))}
    )
    assert negated["hits"] == TOTAL - 1


def test_query_nested_group_scopes_the_or(api_client) -> None:
    """嵌套分组：OR 只作用于药名，分类条件仍然全局收窄（§4.4.2 条件树）。"""
    body = query(
        api_client,
        {
            "target": TARGET,
            "tree": group(
                "AND",
                group("OR", leaf("name", "eq", "麻黄"), leaf("name", "eq", "桂枝")),
                leaf("categories", "contains", "解表药·发散风寒药"),
            ),
        },
    )
    assert body["hits"] == 2
    assert body["index_used"] is True


@pytest.mark.parametrize("target", [TARGET, TONGUE])
def test_query_exists_field_is_absent_consistently_across_request_shapes(
    api_client, target: str
) -> None:
    """缺陷 ㊴ 的回归护栏（跨模块共用 DTO）。

    修复前：`tree` 写法丢掉 `value=False` 后**语义反转**，与 `conditions` / `filters` /
    顶层扁平写法给出相反结果。修复后四种形状必须完全一致——这正是「同一语义只有一种
    结果」的最低要求，否则前端换个写法就会拿到相反的数据集。

    中药零空值，所以补集恒 0；舌诊的 `region` 只有结构二有值，补集是 110。
    """
    if target == TARGET:
        field, complement, positive = "precautions", 0, TOTAL
    else:
        field, complement, positive = "region", 110, 7

    shapes = {
        "tree": {"target": target, "tree": exists_leaf(field, False)},
        "tree_group": {
            "target": target,
            "tree": group("AND", exists_leaf(field, False)),
        },
        "conditions": {
            "target": target,
            "logic": "AND",
            "conditions": [exists_leaf(field, False)],
        },
        "filters": {"target": target, "filters": [exists_leaf(field, False)]},
        "flat": {"target": target, "logic": "AND", "conditions": [{"field": field, "op": "exists", "value": False}]},
    }
    results = {name: query(api_client, body)["hits"] for name, body in shapes.items()}
    assert set(results.values()) == {complement}, results

    # 四种形状下的 `true` 与「无参」也要一致地走正向分支。
    positive_shapes = {
        "tree": {"target": target, "tree": exists_leaf(field, True)},
        "bare": {"target": target, "tree": leaf(field, "exists")},
        "conditions": {
            "target": target,
            "logic": "AND",
            "conditions": [exists_leaf(field, True)],
        },
        "conditions_bare": {
            "target": target,
            "logic": "AND",
            "conditions": [leaf(field, "exists")],
        },
    }
    positives = {name: query(api_client, body)["hits"] for name, body in positive_shapes.items()}
    assert set(positives.values()) == {positive}, positives


def test_query_zero_empty_dataset_exists_is_a_tautology(api_client) -> None:
    """中药零空值 → `exists` 是恒真条件，且补集为空（不是被漏掉的空集）。"""
    every = query(api_client, {"target": TARGET, "tree": leaf("precautions", "exists")})
    assert every["hits"] == TOTAL
    assert every["index_used"] is True

    none = query(api_client, {"target": TARGET, "tree": exists_leaf("precautions", False)})
    assert none["hits"] == 0
    assert none["items"] == []
    assert none["pages"] == 0


def test_query_pagination_and_field_projection(api_client) -> None:
    body = query(
        api_client,
        {
            "target": TARGET,
            "tree": leaf("categories", "contains", "理气药"),
            "fields": ["name", "dosage"],
            "page": 1,
            "page_size": 5,
        },
    )
    assert body["hits"] == 39
    assert body["pages"] == 8
    assert len(body["items"]) == 5
    item = body["items"][0]
    # 投影保留请求字段 + 三个合成列；`_key` 也在列内（实测契约）。
    assert set(item["record"]) == {"name", "dosage", "_key", CATEGORY, "category_label"}
    assert item["key"] == "紫苏叶"
    assert item["category"] is None
    assert item["category_label"] is None
    assert item["record"]["_key"] == item["key"]
    # 未请求的字段不得泄漏。
    assert "functions" not in item["record"]


def test_query_no_category_axis_means_no_category_alias(api_client) -> None:
    """`category` 别名只在「分类字典 + 分类轴」模块生效；中药的 `category` 是未知字段。

    这条护栏防止把舌诊 / 脉诊的 `category`→`_category` 归一化误用到中药上——
    否则 `_category` 会被当成真实字段参与定位，药名定位随之错位。
    """
    resp = api_client.post("/api/query", json={"target": TARGET, "tree": leaf("category", "eq", "x")})
    assert resp.status_code == 422
    assert resp.json()["code"] == "E_QUERY_SYNTAX"
    assert resp.json()["field"] == "category"


def test_query_count_only_echo(api_client) -> None:
    body = api_client.post(
        "/api/query/count",
        json={"target": TARGET, "tree": leaf("categories", "contains", "理气药")},
    ).json()
    assert body["count_only"] is True
    assert body["hits"] == 39
    assert body["target"] == TARGET
    assert "items" not in body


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
    resp = api_client.post("/api/query", json={"target": TARGET, "tree": leaf("name", "nope", "x")})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_QUERY_SYNTAX"
    assert body["field"] == "op"
    assert body["value"] == "nope"
    assert body["hint"].startswith("可用操作符：")


def test_query_bad_logic_is_usage_error(api_client) -> None:
    resp = api_client.post(
        "/api/query",
        json={"target": TARGET, "logic": "XOR", "conditions": [leaf("name", "eq", "麻黄")]},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "E_USAGE"


def test_query_exact_skips_index(api_client) -> None:
    body = query(
        api_client,
        {"target": TARGET, "tree": leaf("name", "eq", "麻黄"), "exact": True},
    )
    assert body["index_used"] is False
    assert body["hits"] == 1


# ---------------------------------------------------------------------------
# 对比
# ---------------------------------------------------------------------------


def test_compare_pair_uses_the_collection_field(api_client) -> None:
    """§4.1.4.4 对比：中药有唯一集合字段 `categories`，自动启用集合相似度。"""
    resp = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "麻黄", "right": "桂枝"}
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
    assert body["set_field"] == "categories"

    # 单层定位 → 键就是药名；无分类轴 → `category` 恒 `None`。
    assert body["left"] == {
        "key": "麻黄",
        "name": "麻黄",
        "category": None,
        "category_label": None,
        "record": body["left"]["record"],
    }
    assert SEP not in body["left"]["key"]

    # 9 个对比字段全部不同（`name` 与 `categories` 不参与字段级对比）。
    assert body["summary"] == {
        "fields": 9,
        "same": 0,
        "changed": 9,
        "only_in_left": 0,
        "only_in_right": 0,
        "changed_fields": COMPARE_FIELDS,
        "max_edit_distance": 632,
    }
    assert set(body["labels"]) == set(COMPARE_FIELDS)
    assert body["labels"]["dosage"] == {"label": "用法用量"}
    assert "categories" not in body["labels"], "集合字段走集合差异，不进字段对比"

    # 集合差异：Jaccard 2/4 = 0.5，Dice 与 Overlap 都是 2/3。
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
    assert body["set_diff"]["left_count"] == 3
    assert body["set_diff"]["right_count"] == 3
    assert body["set_diff"]["shared_count"] == 2
    assert body["set_diff"]["similarity"] == {
        "jaccard": 0.5,
        "dice": 0.666667,
        "overlap": 0.666667,
        "containment_left": 0.666667,
        "containment_right": 0.666667,
    }
    assert body["shared"] == ["利水渗湿药·利水消肿药", "解表药·发散风寒药"]
    assert body["only_in_left"] == ["化痰止咳平喘药·止咳平喘药"]
    assert body["only_in_right"] == ["温里药"]

    # 综合相似度：集合分与文本分都给出，`similarity.algorithm` 反映主算法。
    assert body["similarity"] == {
        "algorithm": "jaccard",
        "text": 0.362819,
        "set_field": "categories",
        "jaccard": 0.5,
        "dice": 0.666667,
        "overlap": 0.666667,
    }

    # 中药无 `class_fields` → 不出现分类归属差异（与证候的关键区别）。
    assert set(body["set_diffs"]) == {"categories"}, "集合差异表按字段名索引"
    assert body["set_diffs"]["categories"] == body["set_diff"], "主集合字段的差异是同一份"
    assert "class_diff" not in body
    assert "class_reference_side" not in body

    assert len(body["field_diffs"]) == 9
    assert {d["field"] for d in body["field_diffs"]} == set(COMPARE_FIELDS)
    assert [d["field"] for d in body["diff_rows"]] == COMPARE_FIELDS
    assert body["field_diff"] == [
        {"field": d["field"], "left": d["left"], "right": d["right"]}
        for d in body["field_diffs"]
    ]
    dosage = next(d for d in body["field_diffs"] if d["field"] == "dosage")
    assert dosage["label"] == "用法用量"
    assert dosage["status"] == "changed"
    assert dosage["same"] is False
    assert dosage["edit_distance"] == 16
    assert dosage["left"] == "煎服，2～10g；发汗解表宜生用，平喘宜蜜炙用"
    assert dosage["right"] == "煎服，3～10g"


def test_compare_pair_similar_herbs_share_the_whole_category_set(api_client) -> None:
    """川乌 ↔ 草乌：分类集合完全相同（相似度全 1.0），仍有 7 个字段不同。

    这条用例把「集合相似度」与「文本相似度」解耦：集合分满分不等于条目相同，
    两者必须分别给出（§4.1.4.4 对比第 ⑤ 条）。
    """
    body = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "川乌", "right": "草乌"}
    ).json()
    assert body["summary"]["same"] == 2
    assert body["summary"]["changed"] == 7
    assert body["summary"]["max_edit_distance"] == 117
    assert body["set_diff"]["similarity"] == {
        "jaccard": 1.0,
        "dice": 1.0,
        "overlap": 1.0,
        "containment_left": 1.0,
        "containment_right": 1.0,
    }
    assert body["only_in_left"] == []
    assert body["only_in_right"] == []


def test_compare_pair_same_record_is_usage_error(api_client) -> None:
    """左右指向同一条目时必须报 `E_USAGE` 并提示改选（需求文档 §4.1.4.2）。"""
    resp = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "麻黄", "right": "麻黄"}
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["message"] == "左右条目为同一条，无法对比"
    assert body["field"] == "right"
    assert body["value"] == "麻黄"
    assert body["hint"] == "请选择两条不同的条目"


def test_compare_pair_missing_key_is_not_found(api_client) -> None:
    resp = api_client.post(
        "/api/compare/pair", json={"target": TARGET, "left": "不存在药", "right": "桂枝"}
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "E_NOT_FOUND"
    assert body["message"] == "未找到条目：不存在药"
    assert body["field"] == "key"
    assert body["value"] == "不存在药"
    assert "POST /api/query" in body["hint"]


def test_compare_pair_rejects_field_of_another_module(api_client) -> None:
    """`set_field` 必须是本模块声明的集合字段，且提示要列出可用值（§4.1.5）。"""
    resp = api_client.post(
        "/api/compare/pair",
        json={"target": TARGET, "left": "麻黄", "right": "桂枝", "set_field": "tongue"},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "set_field"
    assert body["value"] == "tongue"
    assert body["hint"] == "可用集合字段：categories"


def test_compare_pair_rejects_unknown_compare_field(api_client) -> None:
    resp = api_client.post(
        "/api/compare/pair",
        json={"target": TARGET, "left": "麻黄", "right": "桂枝", "fields": ["tongue"]},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["message"] == "对比字段不在该模块中：tongue"
    assert body["field"] == "fields"
    assert body["hint"] == FIELD_HINT


def test_compare_pair_field_subset_narrows_the_diff(api_client) -> None:
    """显式 `fields` 只做指定字段的字段级对比；集合差异仍按集合字段给出。"""
    body = api_client.post(
        "/api/compare/pair",
        json={"target": TARGET, "left": "麻黄", "right": "桂枝", "fields": ["dosage"]},
    ).json()
    assert [d["field"] for d in body["field_diffs"]] == ["dosage"]
    assert body["summary"]["fields"] == 1
    assert body["summary"]["changed"] == 1
    assert body["set_field"] == "categories", "集合字段不受 `fields` 收窄影响"


def test_compare_draft_returns_neighbors(api_client) -> None:
    """§4.1.4.4 对比草案：录入新药时给出相似条目与查重结果。

    请求键是 `draft`（不是 `record`）。中药是三层结构里最"扁平"的一层，
    草案往往只填药名 + 功效，此时集合侧无法解析 → 必须显式降级并给出原因，
    而不是静默把集合分当 0（否则相似度会毫无征兆地偏低）。
    """
    resp = api_client.post(
        "/api/compare/draft",
        json={"target": TARGET, "draft": {"name": "辛夷", "functions": "发散风寒，通鼻窍"}},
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
    assert body["set_field"] == "categories"
    assert body["fields"] == COMPARE_FIELDS
    assert body["duplicate_threshold"] == 0.8
    assert body["duplicates"] == []

    assert body["neighbors"], "草案必须给出近邻"
    # `top` 的默认值是 10（DTO 层 `Field(default=10, ge=1, le=200)`），本用例未显式收窄。
    assert len(body["neighbors"]) == 10
    scores = [n["score"] for n in body["neighbors"]]
    assert scores == sorted(scores, reverse=True), "近邻按分数降序"
    for neighbor in body["neighbors"]:
        assert neighbor["category"] is None
        assert neighbor["algorithm"] == "text"
        assert neighbor["set_degraded"] is True
        assert neighbor["set_degraded_reason"] == "左侧或右侧的集合字段无法解析为成员列表"
    assert body["neighbors"][0]["key"] == "辛夷"


def test_compare_draft_requires_the_draft_field(api_client) -> None:
    resp = api_client.post("/api/compare/draft", json={"target": TARGET})
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "draft"


def test_compare_batch_for_large_scope_defaults_to_async(api_client) -> None:
    """397 条 → 78 606 对，超过同步阈值 → 默认返回 202 与任务句柄（§7.4）。"""
    resp = api_client.post("/api/compare/batch", json={"target": TARGET, "top": 3})
    assert resp.status_code == 202
    body = resp.json()
    assert sorted(body) == [
        "async",
        "available",
        "created_at",
        "error",
        "finished_at",
        "job_id",
        "message",
        "progress",
        "status",
        "target",
    ]
    assert body["async"] is True
    assert body["status"] == "running"
    assert body["available"] is False
    assert body["progress"] == 0.0
    assert body["job_id"].startswith("cmp-")

    job = api_client.get(f"/api/compare/jobs/{body['job_id']}")
    assert job.status_code == 200
    assert job.json()["job_id"] == body["job_id"]


def test_compare_batch_sync_returns_the_closest_pairs(api_client) -> None:
    """显式 `async=false` → 同步返回；分数键是 `score`/`text`/`set`（不是 `similarity`）。"""
    resp = api_client.post(
        "/api/compare/batch", json={"target": TARGET, "top": 3, "async": False}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["action"] == "batch"
    assert body["records"] == TOTAL
    assert body["candidate_pairs"] == TOTAL * (TOTAL - 1) // 2 == 78606
    assert body["algorithm"] == "auto"
    assert body["set_field"] == "categories"
    assert body["fields"] == COMPARE_FIELDS
    assert body["threshold"] is None
    assert body["returned"] == 3
    assert body["category"] is None

    pairs = body["pairs"]
    assert len(pairs) == 3
    assert [p["left"] for p in pairs] == ["川乌", "稻芽", "小蓟"]
    assert [p["right"] for p in pairs] == ["草乌", "谷芽", "大蓟"]
    scores = [p["score"] for p in pairs]
    assert scores == sorted(scores, reverse=True)
    for pair in pairs:
        assert sorted(pair) == [
            "algorithm",
            "left",
            "left_name",
            "right",
            "right_name",
            "score",
            "set",
            "set_scores",
            "text",
        ]
        assert pair["algorithm"] == "jaccard"
        assert pair["set"] == 1.0
        assert pair["set_scores"] == {"jaccard": 1.0, "dice": 1.0, "overlap": 1.0}
        assert 0.0 <= pair["text"] <= 1.0


def test_compare_batch_narrowing_fields_still_counts_all_pairs(api_client) -> None:
    """`fields` 收窄只影响字段级相似度；配对数与集合字段保持不变（§7.4）。"""
    body = api_client.post(
        "/api/compare/batch",
        json={"target": TARGET, "top": 3, "async": False, "fields": ["functions"]},
    ).json()
    assert body["fields"] == ["functions"]
    assert body["candidate_pairs"] == 78606
    assert body["returned"] == 3
    assert body["set_field"] == "categories"


def test_compare_export_json_accepts_baseline_and_right_keys(api_client) -> None:
    """§4.1.4.4 导出：基线 + 右向清单（不是 `left`/`right` 对）。"""
    resp = api_client.post(
        "/api/compare/export",
        json={
            "target": TARGET,
            "baseline": "麻黄",
            "right_keys": ["桂枝", "紫苏叶"],
            "format": "json",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert sorted(body) == ["format", "pairs", "results", "target"]
    assert body["target"] == TARGET
    assert body["format"] == "json"
    assert body["pairs"] == 2
    assert [r["right"]["name"] for r in body["results"]] == ["桂枝", "紫苏叶"]
    for result in body["results"]:
        assert result["status"] == "ok"
        assert result["left"]["key"] == "麻黄"
        assert result["set_field"] == "categories"


def test_compare_export_markdown_has_download_headers(api_client) -> None:
    resp = api_client.post(
        "/api/compare/export",
        json={"target": TARGET, "pairs": [{"left": "麻黄", "right": "桂枝"}], "format": "markdown"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/markdown; charset=utf-8"
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="compare-medicine-')
    assert disposition.endswith('.md"')

    text = resp.text
    assert text.startswith("# 对比导出：medicine\n")
    assert "- 条目对数：1" in text
    assert "## 1. 麻黄 ↔ 桂枝" in text
    assert "| 字段 | 左 | 右 | 状态 | 编辑距离 |" in text
    # 换行必须转义成 `<br>`，否则单元格会被折成表格行。
    assert "<br>" in text
    assert "\n1. 风寒表实证" not in text


# ---------------------------------------------------------------------------
# 新增 / 修改
# ---------------------------------------------------------------------------


def test_validate_full_record_passes(api_client) -> None:
    """§4.1.4.4 增加：结构完整时必须零问题通过（中药零告警）。"""
    record = _sample_record(api_client)
    record["name"] = "草案测试药"
    body = api_client.post(f"/api/datasets/{TARGET}/records:validate", json={"record": record}).json()
    assert body["status"] == "ok"
    assert body["action"] == "validate"
    assert body["key"] == "草案测试药"
    assert body["category"] == "", "无分类轴 → 定位分类为空字符串"
    assert body["issues"] == []
    assert body["record"]["name"] == "草案测试药"
    assert set(body["record"]) == set(REQUIRED_FIELDS)


def test_validate_reports_missing_required_field(api_client) -> None:
    record = _sample_record(api_client)
    record.pop("name")
    resp = api_client.post(f"/api/datasets/{TARGET}/records:validate", json={"record": record})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_MISSING_FIELD"
    assert body["field"] == "name"
    assert body["message"] == "缺少必填字段（或值为空）：name（药名）"


def test_validate_unknown_category_is_a_warning_not_an_error(api_client) -> None:
    """受控词表是**软校验**：未知分类放行但告警，且消息里报出当前词表规模。

    「共 45 个值」正是缺陷 ㊳ 的护栏——漏掉 `理气药` 时这里会变成「共 44 个值」。
    """
    record = _sample_record(api_client)
    record["name"] = "草案测试药"
    record["categories"] = ["不存在"]
    body = api_client.post(f"/api/datasets/{TARGET}/records:validate", json={"record": record}).json()
    assert body["status"] == "ok"
    assert [i["code"] for i in body["issues"]] == ["W_ENUM_UNKNOWN"]
    issue = body["issues"][0]
    assert issue["category"] == "warning"
    assert issue["field"] == "categories"
    assert issue["value"] == "不存在"
    assert issue["message"] == "字段 categories 的取值「不存在」不在已知枚举集合内（共 45 个值），已放行"
    assert issue["category_key"] == ""
    # `warnings` 是 `issues` 里非 error 项的另一视图。
    assert body["warnings"] == body["issues"]
    assert body["applied"] is False


def test_add_dry_run_does_not_touch_the_file(api_client) -> None:
    record = _sample_record(api_client)
    record["name"] = "草案测试药"
    resp = api_client.post(
        f"/api/datasets/{TARGET}/records", json={"record": record, "dry_run": True}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "add"
    assert body["dry_run"] is True
    assert body["applied"] is False
    assert body["key"] == "草案测试药"
    assert body["position"] == "append"
    assert body["index"] is None
    assert body["on_duplicate"] == "error"
    assert body["issues"] == []
    assert body["fields"] == REQUIRED_FIELDS
    assert body["labels"] == LABELS
    assert "written" not in body

    assert query(api_client, {"target": TARGET, "tree": leaf("name", "eq", "草案测试药")})[
        "hits"
    ] == 0


def test_add_writes_and_is_readable_back(api_client) -> None:
    record = _sample_record(api_client)
    record["name"] = "草案测试药"
    resp = api_client.post(
        f"/api/datasets/{TARGET}/records", json={"record": record, "backup": False}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["applied"] is True
    assert body["dry_run"] is False
    assert body["record_keys"] == ["草案测试药"]
    written = body["written"]
    assert written["bytes"] > 0
    assert written["backup"] is None, "`backup=false` 时不得产生备份"
    assert written["file"].endswith("medicine.json")

    found = query(api_client, {"target": TARGET, "tree": leaf("name", "eq", "草案测试药")})
    assert found["hits"] == 1
    assert found["items"][0]["record"]["functions"] == record["functions"]
    assert found["items"][0]["record"]["categories"] == record["categories"]

    # 总数 +1，且索引随写同步更新（§6.3）。
    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL + 1


def test_add_rejects_duplicate_by_default(api_client) -> None:
    """缺省 `on_duplicate="error"`：重名必须 409 且不改盘（缺陷 ㊵ 的回归护栏）。"""
    record = _sample_record(api_client)
    resp = api_client.post(
        f"/api/datasets/{TARGET}/records", json={"record": record, "backup": False}
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "E_DUP_KEY"
    assert body["message"] == "唯一键已存在：麻黄"
    assert body["target"] == TARGET
    assert body["field"] == "name"
    assert body["value"] == "麻黄"
    assert body["hint"] == "可用 on_duplicate=replace 覆盖，或改用 update"

    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_add_skip_leaves_the_dataset_untouched(api_client) -> None:
    """缺陷 ㊵ 的回归护栏：`skip` 必须 200 + `applied=False`，而不是 409。

    修复前 `skip` / `replace` 两个分支是死代码（`validate_add` 只在无错误时才补
    `E_DUP_KEY`，`existing` 前置条件恒假），三种取值一律 409——前端「批量导入跳过
    已有条目」因此完全不可用。
    """
    record = _sample_record(api_client)
    resp = api_client.post(
        f"/api/datasets/{TARGET}/records",
        json={"record": record, "on_duplicate": "skip", "backup": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["applied"] is False
    assert body["dry_run"] is False
    assert body["on_duplicate"] == "skip"
    assert body["record_keys"] == []
    assert [i["code"] for i in body["issues"]] == ["E_DUP_KEY"]
    assert body["issues"][0]["message"] == "唯一键已存在：麻黄"
    assert body["issues"][0]["category"] == "error"
    assert body["warnings"] == []
    assert "written" not in body

    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_add_replace_overwrites_in_place(api_client) -> None:
    """缺陷 ㊵ 的回归护栏：`replace` 必须就地覆盖且条数不变。"""
    record = _sample_record(api_client)
    record["dosage"] = "煎服，1g（覆盖测试）"
    resp = api_client.post(
        f"/api/datasets/{TARGET}/records",
        json={"record": record, "on_duplicate": "replace", "backup": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["applied"] is True
    assert body["on_duplicate"] == "replace"
    assert body["record_keys"] == ["麻黄"]
    assert body["issues"] == [], "覆盖是显式意图，不再把重名当问题报出"

    found = query(api_client, {"target": TARGET, "tree": leaf("name", "eq", "麻黄")})
    assert found["hits"] == 1, "`replace` 必须是覆盖而不是追加"
    assert found["items"][0]["record"]["dosage"] == "煎服，1g（覆盖测试）"
    # 其余字段照旧（覆盖是整条替换，未在草案里给的字段以草案为准）。
    assert found["items"][0]["record"]["functions"] == record["functions"]
    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_patch_updates_a_single_field(api_client) -> None:
    resp = api_client.patch(
        f"/api/datasets/{TARGET}/records/%E9%BA%BB%E9%BB%84",
        json={"patch": {"dosage": "煎服，2～9g"}, "backup": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["action"] == "update"
    assert body["key"] == "麻黄"
    assert body["previous_key"] == "麻黄"
    assert body["category"] == ""
    assert body["moved"] is False
    assert body["applied"] is True
    assert body["changed_fields"] == ["dosage"]
    assert body["field_diffs"] == [
        {
            "field": "dosage",
            "label": "用法用量",
            "left": "煎服，2～10g；发汗解表宜生用，平喘宜蜜炙用",
            "right": "煎服，2～9g",
            "same": False,
            "status": "changed",
            "edit_distance": 17,
            "similarity": 0.4,
        }
    ]
    assert body["labels"] == LABELS
    assert body["before"]["dosage"] == "煎服，2～10g；发汗解表宜生用，平喘宜蜜炙用"

    found = query(api_client, {"target": TARGET, "tree": leaf("name", "eq", "麻黄")})
    assert found["items"][0]["record"]["dosage"] == "煎服，2～9g"
    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_patch_renames_the_key(api_client) -> None:
    """改名走 `new_key`；响应里的 `key` 是新键、`previous_key` 是旧键。"""
    resp = api_client.patch(
        f"/api/datasets/{TARGET}/records/%E9%BA%BB%E9%BB%84",
        json={"patch": {}, "new_key": "麻黄草", "backup": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["key"] == "麻黄草"
    assert body["previous_key"] == "麻黄"
    assert body["record"]["name"] == "麻黄草"
    assert body["changed_fields"] == ["name"]
    assert body["field_diffs"][0]["edit_distance"] == 1

    assert query(api_client, {"target": TARGET, "tree": leaf("name", "eq", "麻黄草")})["hits"] == 1
    assert query(api_client, {"target": TARGET, "tree": leaf("name", "eq", "麻黄")})["hits"] == 0
    assert query(api_client, {"target": TARGET, "logic": "AND", "conditions": []})["hits"] == TOTAL


def test_patch_unknown_key_is_not_found(api_client) -> None:
    resp = api_client.patch(
        f"/api/datasets/{TARGET}/records/%E6%97%A0%E6%AD%A4%E8%8D%AF",
        json={"patch": {"dosage": "x"}, "backup": False},
    )
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "E_NOT_FOUND"
    assert body["message"] == "未找到条目：无此药"
    assert body["hint"] == "分类「」下不存在该 name"


def test_add_unknown_target_is_usage_error(api_client) -> None:
    resp = api_client.post("/api/datasets/unknown/records:validate", json={"record": {"name": "x"}})
    assert resp.status_code == 400
    assert resp.json()["code"] == "E_USAGE"


# ---------------------------------------------------------------------------
# 维护
# ---------------------------------------------------------------------------


def test_maintenance_validate_reports_medicine_clean(api_client) -> None:
    """§4.9：整库体检里中药项必须零错误零告警（全库唯一如此的数据集）。

    只看 medicine 项——整库的 `total_warnings` 会被证候的悬空方剂引用污染，
    那不是中药的问题。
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

    medicine = next(i for i in body["items"] if i["target"] == TARGET)
    assert medicine["label"] == "中药"
    assert medicine["status"] == "ok"
    assert medicine["errors"] == []
    assert medicine["warnings"] == []
    assert medicine["stats"] == {
        "target": TARGET,
        "records": TOTAL,
        "errors": 0,
        "warnings": 0,
        "categories": {"": TOTAL},
        "empty_fields": {},
    }
    assert medicine["index"]["records"] == TOTAL
    assert medicine["index"]["records"] == TOTAL
    assert medicine["index"]["fts"] is True
    assert medicine["index"]["stale_flag"] is False
    assert medicine["index"]["up_to_date"] is True
    assert len(medicine["index"]["source_hash"]) == 64

"""舌诊模块的接口层端到端测试（标记 `api`）。

覆盖《架构设计文档》§7.1 端点表与《需求说明文档》§4.1.4 舌诊功能：
多条件查询、条件树与扁平写法归一化、复合键定位、四结构字段切换、跨结构对比、
新增 / 修改写盘、草案查重、批量对比与异步任务、导出、回滚与维护端点。

**隔离**：全程用 `api_client`（临时数据副本 + `TCM_DATA_ROOT` + 临时备份目录），
绝不触碰真实 `data/tongue_diagnosis.json`。
"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.api

CATEGORY = "_category"
TONGUE = "tongue"
SEP = "\x1f"


def leaf(field: str, op: str, value=None) -> dict:
    node = {"kind": "leaf", "field": field, "op": op}
    if op != "exists":
        node["value"] = value
    return node


def group(logic: str, *children: dict) -> dict:
    return {"kind": "group", "logic": logic, "children": list(children)}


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
    tongue = next(d for d in body["datasets"] if d["target"] == TONGUE)
    assert tongue["records"] == 117
    assert isinstance(body["index"]["datasets"], dict)


def test_modules_expose_tongue_structures(api_client) -> None:
    """§4.6：前端不得硬编码模块差异，四结构的定位键必须从接口拿到。"""
    body = api_client.get("/api/modules").json()
    assert body["count"] == 5
    tongue = next(i for i in body["items"] if i["target"] == TONGUE)
    assert tongue["locate"] == "composite"
    assert tongue["record_count"] == 117
    assert [s["shape_id"] for s in tongue["shapes"]] == [
        "结构一",
        "结构二",
        "结构三",
        "文献出处",
    ]
    assert [s["key_field"] for s in tongue["shapes"]] == ["type", "region", "type", "name"]
    assert tongue["category_axis"]["ordered"][0] == "normal_tongue"
    assert tongue["set_fields"] == []


def test_schema_expands_fields_per_structure(api_client) -> None:
    body = api_client.get(f"/api/datasets/{TONGUE}/schema").json()
    # 记录数只挂在 `shape` 内，顶层没有 `record_count`（实测契约）。
    assert "record_count" not in body
    assert body["shape"]["record_count"] == 117
    assert body["shape"]["element_names"] == ["结构一", "结构二", "结构三", "文献出处"]
    assert body["fields"][0]["name"] == CATEGORY
    assert body["fields"][0]["values"][-1] == "literature_sources"

    by_shape = {s["shape_id"]: [f["name"] for f in s["fields"]] for s in body["shapes"]}
    assert by_shape["结构一"] == ["type", "feature", "significance", "pathogenesis"]
    assert by_shape["结构二"] == ["region", "correspondence", "significance", "pathogenesis"]
    assert by_shape["结构三"] == [
        "type",
        "tongue_body",
        "coating",
        "significance",
        "pathogenesis",
    ]
    assert by_shape["文献出处"] == ["name", "characte", "indications", "mechanism"]

    literature = next(s for s in body["shapes"] if s["shape_id"] == "文献出处")
    # `shapes[i]` 自身没有 `labels`，字段标签挂在 `categories[j]["labels"]`。
    assert "labels" not in literature
    labels = literature["categories"][0]["labels"]
    assert labels["pathogenesis"] == "学术机理"
    assert labels["name"] == "著作名称"
    assert labels["characte"] == "著作内容"


def test_schema_for_unknown_target_reports_usage_error(api_client) -> None:
    resp = api_client.get("/api/datasets/unknown/schema")
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["target"] == "unknown"
    assert TONGUE in body["hint"]


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def test_query_empty_condition_lists_every_record(api_client) -> None:
    resp = api_client.post(
        "/api/query", json={"target": TONGUE, "logic": "AND", "conditions": []}
    )
    assert resp.status_code == 200
    assert resp.json()["hits"] == 117


def test_query_flat_form_is_normalized_not_silently_full_hit(api_client) -> None:
    """扁平写法（需求文档 §4.4.2）必须归一化；若原样透传会退化为「全命中」。"""
    flat = api_client.post(
        "/api/query",
        json={"target": TONGUE, "logic": "AND", "conditions": [leaf("type", "eq", "淡白舌")]},
    ).json()
    nested = api_client.post(
        "/api/query", json={"target": TONGUE, "tree": leaf("type", "eq", "淡白舌")}
    ).json()
    assert flat["hits"] == nested["hits"] == 1


def test_query_category_alias_matches_native_field(api_client) -> None:
    """`category`（文档写法）与 `_category`（合成字段）必须等价（仅分类字典模块）。"""
    alias = api_client.post(
        "/api/query", json={"target": TONGUE, "tree": leaf("category", "eq", "tongue_region")}
    ).json()
    native = api_client.post(
        "/api/query", json={"target": TONGUE, "tree": leaf(CATEGORY, "eq", "tongue_region")}
    ).json()
    assert alias["hits"] == native["hits"] == 7


def test_query_array_module_category_field_is_preserved(api_client) -> None:
    """方剂的 `category` 是真实数据字段，不能被归一化成 `_category`。"""
    body = api_client.post(
        "/api/query", json={"target": "formula", "tree": leaf("category", "exists", 1)}
    ).json()
    assert body["status"] == "ok"
    assert body["hits"] >= 1


def test_query_multi_condition_and(api_client) -> None:
    body = api_client.post(
        "/api/query",
        json={
            "target": TONGUE,
            "tree": group(
                "AND",
                leaf(CATEGORY, "eq", "coating_color"),
                leaf("feature", "contains", "舌苔"),
            ),
        },
    ).json()
    assert body["hits"] == 1
    assert body["items"][0]["category"] == "coating_color"
    assert body["items"][0]["category_label"] == "苔色"


def test_query_multi_condition_or_and_not(api_client) -> None:
    both = api_client.post(
        "/api/query",
        json={
            "target": TONGUE,
            "tree": group("OR", leaf("type", "eq", "淡白舌"), leaf("type", "eq", "红舌")),
        },
    ).json()
    assert both["hits"] == 2

    negated = api_client.post(
        "/api/query",
        json={"target": TONGUE, "tree": group("NOT", leaf("type", "eq", "淡白舌"))},
    ).json()
    assert negated["hits"] == 116


def test_query_exists_across_heterogeneous_shapes(api_client) -> None:
    """`tongue_combination` 含 `tongue_body` + `coating`，其余结构没有这两个字段。"""
    present = api_client.post(
        "/api/query",
        json={
            "target": TONGUE,
            "tree": group(
                "AND",
                leaf(CATEGORY, "eq", "tongue_combination"),
                leaf("tongue_body", "exists", 1),
                leaf("coating", "exists", 1),
            ),
        },
    ).json()
    assert present["hits"] == 16

    # `exists` 是无参操作符（`leaf()` 辅助函数因此不带 value）：
    # 「非空」只命中结构二那 7 条，其余 110 条根本没有 `region` 字段。
    held = api_client.post(
        "/api/query", json={"target": TONGUE, "tree": leaf("region", "exists")}
    ).json()
    assert held["hits"] == 7

    # 取补集必须显式给 `value=False`，不能走 `leaf()`（它会略去 value）。
    missing = api_client.post(
        "/api/query",
        json={
            "target": TONGUE,
            "tree": {"kind": "leaf", "field": "region", "op": "exists", "value": False},
        },
    ).json()
    assert missing["hits"] == 117 - 7


def test_query_warns_when_key_field_is_ambiguous(api_client) -> None:
    """`type` 跨结构重复，未限定分类时必须给出消歧告警（需求文档 §4.1.4.2）。"""
    loose = api_client.post(
        "/api/query", json={"target": TONGUE, "tree": leaf("type", "contains", "舌")}
    ).json()
    assert loose["warnings"]

    scoped = api_client.post(
        "/api/query",
        json={
            "target": TONGUE,
            "tree": group(
                "AND", leaf(CATEGORY, "eq", "tongue_color"), leaf("type", "contains", "舌")
            ),
        },
    ).json()
    assert not [w for w in scoped["warnings"] if "定位" in w]


def test_query_index_used_and_count_only_echo(api_client) -> None:
    body = api_client.post(
        "/api/query", json={"target": TONGUE, "tree": leaf("type", "eq", "淡白舌")}
    ).json()
    assert body["index_used"] is True
    assert body["count_only"] is False

    count = api_client.post(
        "/api/query/count", json={"target": TONGUE, "tree": leaf("type", "eq", "淡白舌")}
    ).json()
    assert count["count_only"] is True
    assert count["hits"] == 1
    assert "items" not in count


def test_query_exact_skips_index(api_client) -> None:
    body = api_client.post(
        "/api/query",
        json={"target": TONGUE, "tree": leaf("type", "eq", "淡白舌"), "exact": True},
    ).json()
    assert body["index_used"] is False
    assert body["hits"] == 1


def test_query_pagination_and_field_projection(api_client) -> None:
    body = api_client.post(
        "/api/query",
        json={
            "target": TONGUE,
            "tree": leaf(CATEGORY, "eq", "coating_nature"),
            "fields": ["type", "feature"],
            "page": 2,
            "page_size": 5,
        },
    ).json()
    assert body["hits"] == 18
    assert body["pages"] == 4
    assert len(body["items"]) == 5
    item = body["items"][0]
    # 投影保留请求字段 + 三个合成列；`_key` 也在列内（实测契约）。
    assert set(item["record"]) == {"type", "feature", "category_label", CATEGORY, "_key"}
    assert item["key"].startswith(f"coating_nature{SEP}")
    assert item["record"]["_key"] == item["key"]


def test_query_unknown_field_is_syntax_error(api_client) -> None:
    resp = api_client.post("/api/query", json={"target": TONGUE, "tree": leaf("nope", "eq", "x")})
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "E_QUERY_SYNTAX"
    assert body["field"] == "nope"


def test_query_join_is_explicitly_unimplemented(api_client) -> None:
    resp = api_client.post(
        "/api/query",
        json={
            "target": TONGUE,
            "join": {"with": "pulse", "on": "type"},
            "tree": leaf(CATEGORY, "eq", "tongue_color"),
        },
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "join"


def test_query_rejects_too_many_nodes(api_client) -> None:
    resp = api_client.post(
        "/api/query",
        json={"target": TONGUE, "tree": group("AND", *[leaf("type", "eq", "x")] * 513)},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "E_USAGE"


# ---------------------------------------------------------------------------
# 对比
# ---------------------------------------------------------------------------


def test_compare_pair_within_structure(api_client) -> None:
    body = api_client.post(
        "/api/compare/pair",
        json={
            "target": TONGUE,
            "left": {"name": "淡白舌", "category": "tongue_color"},
            "right": {"name": "红舌", "category": "tongue_color"},
        },
    ).json()
    assert body["status"] == "ok"
    assert body["left"]["key"] == f"tongue_color{SEP}淡白舌"
    assert body["left"]["category_label"] == "舌色"
    assert body["algorithm"] == "auto"
    assert body["threshold"] == 0.5
    assert body["similarity"] == {"algorithm": "edit_distance", "text": 0.330358}
    assert body["summary"]["changed_fields"] == ["feature", "significance", "pathogenesis"]
    assert body["diff_rows"]
    # 舌诊 `set_fields` 为空，对比一律走文本相似度分支 → 响应里不出现 `set_field`。
    assert "set_field" not in body
    assert "set_diff" not in body


def test_compare_pair_accepts_plain_name_within_single_category(api_client) -> None:
    """结构二只有 `region` 一个定位键，7 条里不存在重名，可裸名定位。"""
    body = api_client.post(
        "/api/compare/pair",
        json={"target": TONGUE, "left": "舌尖", "right": "舌中"},
    ).json()
    assert body["left"]["key"].startswith("tongue_region")


def test_compare_pair_same_record_is_usage_error(api_client) -> None:
    """左右指向同一条目时必须报 `E_USAGE` 并提示改选（需求文档 §4.1.4.2）。"""
    resp = api_client.post(
        "/api/compare/pair",
        json={
            "target": TONGUE,
            "left": {"name": "淡白舌", "category": "tongue_color"},
            "right": {"name": "淡白舌", "category": "tongue_color"},
        },
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "E_USAGE"
    assert body["field"] == "right"
    assert body["hint"] == "请选择两条不同的条目"


def test_compare_pair_plain_name_spans_structures_without_error(api_client) -> None:
    """裸名定位逐结构回退：`淡白舌` 命中结构一，`舌尖` 命中结构二（实测缺陷 ㉓）。"""
    body = api_client.post(
        "/api/compare/pair",
        json={"target": TONGUE, "left": "淡白舌", "right": "舌尖"},
    ).json()
    assert body["status"] == "ok"
    assert body["left"]["key"] == f"tongue_color{SEP}淡白舌"
    assert body["right"]["key"] == f"tongue_region{SEP}舌尖"


def test_compare_pair_across_structures_has_few_comparable_fields(api_client) -> None:
    """结构二 `region` vs 结构一 `type`：可比字段是全模块 `compare_fields` 并集。"""
    body = api_client.post(
        "/api/compare/pair",
        json={
            "target": TONGUE,
            "left": {"name": "舌尖", "category": "tongue_region"},
            "right": {"name": "淡白舌", "category": "tongue_color"},
        },
    ).json()
    compared = {d["field"] for d in body["field_diffs"]}
    assert compared == {
        "feature",
        "significance",
        "pathogenesis",
        "correspondence",
        "tongue_body",
        "coating",
        "characte",
        "indications",
        "mechanism",
    }
    # 结构一没有 `correspondence`，结构二没有 `feature`；其余 5 项两边皆空 → `same`。
    assert {d["field"] for d in body["field_diffs"] if d["status"] != "same"} == {
        "feature",
        "significance",
        "pathogenesis",
        "correspondence",
    }
    assert body["summary"]["only_in_left"] == 1
    assert body["summary"]["only_in_right"] == 1
    assert body["only_in_left"] == []
    assert body["only_in_right"] == []
    assert set(body["labels"]) == compared


def test_compare_pair_three_structure_fields(api_client) -> None:
    """结构三的 `tongue_body` + `coating` 是它的特征字段，必须进入对比。"""
    rows = api_client.post(
        "/api/compare/pair",
        json={
            "target": TONGUE,
            "left": {"name": "舌淡白·苔薄白", "category": "tongue_combination"},
            "right": {"name": "舌淡白·苔白滑", "category": "tongue_combination"},
        },
    ).json()
    assert rows["status"] == "ok"
    assert rows["left"]["key"] == f"tongue_combination{SEP}舌淡白·苔薄白"
    fields = {d["field"] for d in rows["field_diffs"]}
    assert {"tongue_body", "coating"} <= fields
    assert {d["field"] for d in rows["field_diffs"] if d["status"] != "same"} == {
        "significance",
        "pathogenesis",
        "tongue_body",
        "coating",
    }


def test_compare_pair_unknown_combination_name_is_not_found(api_client) -> None:
    """结构三的真实条目名带间隔号，编造的名字必须报 `E_NOT_FOUND`。"""
    resp = api_client.post(
        "/api/compare/pair",
        json={
            "target": TONGUE,
            "left": {"name": "舌淡红苔白腻", "category": "tongue_combination"},
            "right": {"name": "舌淡白·苔薄白", "category": "tongue_combination"},
        },
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "E_NOT_FOUND"


def test_compare_pair_missing_key_is_not_found(api_client) -> None:
    resp = api_client.post(
        "/api/compare/pair",
        json={"target": TONGUE, "left": f"tongue_color{SEP}不存在", "right": "舌尖"},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "E_NOT_FOUND"


def test_compare_draft_returns_neighbors(api_client) -> None:
    body = api_client.post(
        "/api/compare/draft",
        json={
            "target": TONGUE,
            "draft": {"type": "淡白舌2", "feature": "舌色淡白", "significance": "主虚证", "pathogenesis": "气血不足"},
        },
    ).json()
    assert body["action"] == "draft"
    assert body["compared"] == 117
    assert body["neighbors"]
    assert body["set_field"] is None


def test_compare_batch_sync_for_small_scope(api_client) -> None:
    body = api_client.post(
        "/api/compare/batch",
        json={"target": TONGUE, "category": "literature_sources", "top": 3, "async": False},
    ).json()
    assert body["status"] == "ok"
    assert body["action"] == "batch"
    assert body["category"] == "literature_sources"
    assert body["candidate_pairs"] == 5 * 4 // 2


def test_compare_batch_async_job_lifecycle(api_client) -> None:
    accepted = api_client.post(
        "/api/compare/batch",
        json={"target": TONGUE, "category": "tongue_region", "top": 2, "async": True},
    )
    assert accepted.status_code == 202
    job = accepted.json()
    assert job["job_id"]
    assert job["async"] is True

    status = api_client.get(f"/api/compare/jobs/{job['job_id']}").json()
    assert status["status"] in ("running", "done")
    assert status["target"] == TONGUE

    listing = api_client.get("/api/compare/jobs").json()
    assert any(item["job_id"] == job["job_id"] for item in listing["items"])


def test_compare_job_events_stream_emits_snapshot_frame(api_client) -> None:
    accepted = api_client.post(
        "/api/compare/batch",
        json={"target": TONGUE, "category": "tongue_region", "top": 2, "async": True},
    ).json()
    resp = api_client.get(f"/api/compare/jobs/{accepted['job_id']}/events")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert "event: snapshot" in resp.text
    assert "event: ping" in resp.text or "event: done" in resp.text


def test_compare_job_unknown_id_is_not_found(api_client) -> None:
    resp = api_client.get("/api/compare/jobs/cmp-nope")
    assert resp.status_code == 404
    assert resp.json()["code"] == "E_NOT_FOUND"


def test_compare_export_markdown_has_download_headers(api_client) -> None:
    resp = api_client.post(
        "/api/compare/export",
        json={
            "target": TONGUE,
            "left_keys": [f"tongue_color{SEP}淡白舌"],
            "right_keys": [f"tongue_color{SEP}红舌"],
            "format": "markdown",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/markdown")
    assert "attachment" in resp.headers["content-disposition"]
    assert "#" in resp.text

    resp = api_client.post(
        "/api/compare/export",
        json={
            "target": TONGUE,
            "left_keys": [f"tongue_color{SEP}淡白舌"],
            "right_keys": [f"tongue_color{SEP}红舌"],
            "format": "json",
        },
    )
    assert resp.status_code == 200
    assert json.loads(resp.text)["target"] == TONGUE


def test_compare_export_without_pairs_is_usage_error(api_client) -> None:
    resp = api_client.post("/api/compare/export", json={"target": TONGUE, "format": "json"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "E_USAGE"

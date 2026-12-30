"""索引层：证候分区必须完整收录 1 953 条，且 5 个集合字段都要有倒排行。

回归背景（本轮实测）：`_indexed_fields` 原先只取该结构声明的 `required`，而证候的
`qixuejinye_class`（完整度 1 342）与 `prescription`（1 921）**不在 `required` 里**。
缺了倒排行，`qixuejinye_class contains 气虚` 会被预筛直接判成空集，实测漏掉 281 条
真实命中 —— 这正是「预筛不改变语义」（架构设计文档 §7.3）最危险的失效方式。

同批修复的还有 `element_field_for`：`_contains_candidates` 曾用裸字段名去查
`record_element`，而写入侧写的是 `prescription.pre_name`，于是「反查引用某方剂的
证候」整批落空。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.domain import query_engine
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES
from app.infra import index_db as index_mod

pytestmark = pytest.mark.pattern

TARGET = "pattern"
TOTAL_RECORDS = 1953

#: `record_field` 的字段集合（**不含 `standard_alias`**：它既不参与检索、
#: 也不参与对比，只有 32 条有值）。
FIELD_FIELDS = {
    "bagang_class",
    "pattern",
    "precautions",
    "prescription",
    "pulse",
    "qixuejinye_class",
    "symptom",
    "tongue",
    "treatment_advice",
    "zangfu_class",
}
#: 每字段行数 —— 证候单层定位、无分类轴，所以每个字段都是「全部 1 953 条各一行」。
FIELD_ROWS_EACH = 1953
#: `is_empty=1` 的行数（真实数据既有特征：文档称 8 项必填，实际 `symptom` 空 71 条）。
FIELD_EMPTY = {"symptom": 71, "prescription": 32, "qixuejinye_class": 611}

#: `record_element`：普通数组字段用字段名，`obj[]` 字段用「字段名点成员键」。
ELEMENT_ROWS = {
    "symptom": 22132,
    "zangfu_class": 2362,
    "bagang_class": 5392,
    "qixuejinye_class": 1685,
    "prescription.pre_name": 6754,
}


@pytest.fixture(scope="module")
def built_index(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """在临时副本上构建索引（**绝不触碰真实 `data/.index`**）。

    必须复制**全部五个**数据文件：`IndexDb.status()` 会遍历 `MODELS.values()`，
    缺一个文件就会让「索引是否最新」判定失败。
    """
    from app.services.context import ServiceContext

    root = tmp_path_factory.mktemp("index-pattern")
    data_dir = Path(__file__).resolve().parents[2] / "data"
    for model in MODELS.values():
        (root / model.filename).write_bytes((data_dir / model.filename).read_bytes())

    ctx = ServiceContext(root)
    result = ctx.index.build(root, MODELS.values(), store=ctx.store, adapters=MODULES)
    assert result["datasets"][TARGET]["records"] == TOTAL_RECORDS
    return root


@pytest.fixture
def conn(built_index: Path):
    db = built_index / ".index" / "index.sqlite3"
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture(scope="module")
def pattern_records(built_index: Path) -> list[dict]:
    """内存中的真实记录集合，`candidates` 完整性校验需要它。"""
    from app.infra import tree as tree_mod

    model = MODELS[TARGET]
    raw = (built_index / model.filename).read_bytes()
    payload = tree_mod.refresh_from_bytes(model, raw)
    return [flat for _, flat in tree_mod.iter_flat(model, payload)]


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple = (TARGET,)):
    return conn.execute(sql, params).fetchone()[0]


def test_record_rows_and_ordinals_are_contiguous(conn: sqlite3.Connection) -> None:
    """1 953 条必须一一入表；`ordinal` 是数组下标，连续且不重复（1..1953）。"""
    rows = conn.execute(
        "SELECT key, ordinal, category FROM record WHERE target = ?", (TARGET,)
    ).fetchall()
    assert len(rows) == TOTAL_RECORDS
    assert len({r["key"] for r in rows}) == TOTAL_RECORDS

    ordinals = sorted(r["ordinal"] for r in rows)
    assert ordinals == list(range(1, TOTAL_RECORDS + 1))


def test_category_is_null_for_single_layout(conn: sqlite3.Connection) -> None:
    """证候是「单层定位 / 无分类轴」：没有分类维度，全部落 `NULL`。"""
    nulls = _scalar(conn, "SELECT COUNT(*) FROM record WHERE target = ? AND category IS NULL")
    assert nulls == TOTAL_RECORDS


def test_dataset_meta_describes_pattern(conn: sqlite3.Connection) -> None:
    meta = dict(conn.execute("SELECT * FROM dataset_meta WHERE target = ?", (TARGET,)).fetchone())
    assert meta["filename"] == "tcm_pattern.json"
    assert meta["top_level"] == "array"
    assert meta["unique_key"] == "pattern"
    assert meta["record_count"] == TOTAL_RECORDS
    assert meta["stale"] == 0
    assert meta["fts_enabled"] == 1
    assert len(meta["source_hash"]) == 64


def test_field_rows_cover_every_required_field_once(conn: sqlite3.Connection) -> None:
    """10 个字段 × 1 953 条 = 19 530 行；`standard_alias` 不在其中。"""
    rows = conn.execute(
        "SELECT field, COUNT(*) AS n FROM record_field WHERE target = ? GROUP BY field", (TARGET,)
    ).fetchall()
    assert {r["field"] for r in rows} == FIELD_FIELDS
    assert "standard_alias" not in {r["field"] for r in rows}
    assert {r["field"]: r["n"] for r in rows} == dict.fromkeys(FIELD_FIELDS, FIELD_ROWS_EACH)
    assert _scalar(conn, "SELECT COUNT(*) FROM record_field WHERE target = ?") == 19530
    assert _scalar(conn, "SELECT COUNT(DISTINCT field) FROM record_field WHERE target = ?") == 10


def test_field_rows_record_real_emptiness(conn: sqlite3.Connection) -> None:
    """缺陷 ㉝ 的护栏：集合字段必须也有行，且 `is_empty` 如实反映空值。"""
    rows = conn.execute(
        "SELECT field, SUM(is_empty) AS n FROM record_field WHERE target = ? GROUP BY field",
        (TARGET,),
    ).fetchall()
    assert {r["field"]: r["n"] for r in rows} == {
        name: FIELD_EMPTY.get(name, 0) for name in FIELD_FIELDS
    }
    # 若 `_indexed_fields` 退回到只看 `required`，下面两行会直接失败。
    for field in ("qixuejinye_class", "prescription"):
        present = _scalar(
            conn,
            "SELECT COUNT(*) FROM record_field WHERE target = ? AND field = ? AND is_empty = 0",
            (TARGET, field),
        )
        assert present == TOTAL_RECORDS - FIELD_EMPTY[field]


def test_element_rows_split_by_member_key(conn: sqlite3.Connection) -> None:
    """`prescription` 是 `obj[]`，元素行必须落在 `prescription.pre_name` 上。

    这同时是 `element_field_for` 与写入侧对称的验收点：写入写 `prescription.pre_name`，
    查询按 `prescription.pre_name` 查同一张表。
    """
    rows = conn.execute(
        "SELECT field, COUNT(*) AS n FROM record_element WHERE target = ? GROUP BY field",
        (TARGET,),
    ).fetchall()
    assert {r["field"]: r["n"] for r in rows} == ELEMENT_ROWS
    assert _scalar(conn, "SELECT COUNT(*) FROM record_element WHERE target = ?") == 38325
    # 裸字段名不应出现在元素表里（元素表只存「抽出来的成员文本」）。
    assert "prescription" not in {r["field"] for r in rows}


def test_fts_rows_equal_scalar_rows_plus_element_rows(conn: sqlite3.Connection) -> None:
    """证候的 FTS 行数 = 标量文本字段行 + 元素行 = 9 765 + 38 325 = 48 090。

    舌诊的 FTS 行与字段行是 1:1（484 + 0），证候**不是**：它 10 个字段里只有 5 个是
    `str` 标量（各 1 953 行 → 9 765），其余 5 个数组/`obj[]` 字段的行**不进** FTS，
    改由每个元素各占一行（38 325）。否则 `contains` 的长查询会因 `MATCH` 返回空集
    而静默漏报（§7.3 的语义陷阱）。
    """
    scalar_fields = ("pattern", "tongue", "pulse", "precautions", "treatment_advice")
    total = _scalar(conn, "SELECT COUNT(*) FROM record_field_fts WHERE target = ?")
    assert total == 48090 == len(scalar_fields) * TOTAL_RECORDS + 38325

    rows = conn.execute(
        "SELECT field, COUNT(*) AS n FROM record_field_fts WHERE target = ? GROUP BY field",
        (TARGET,),
    ).fetchall()
    per_field = {r["field"]: r["n"] for r in rows}
    assert {name: per_field[name] for name in scalar_fields} == dict.fromkeys(
        scalar_fields, TOTAL_RECORDS
    )
    # 数组字段在 FTS 里的行数与元素行完全重合；`prescription` 用成员键名出现。
    assert per_field["symptom"] == ELEMENT_ROWS["symptom"]
    assert per_field["bagang_class"] == ELEMENT_ROWS["bagang_class"]
    assert per_field["zangfu_class"] == ELEMENT_ROWS["zangfu_class"]
    assert per_field["qixuejinye_class"] == ELEMENT_ROWS["qixuejinye_class"]
    assert per_field["prescription.pre_name"] == ELEMENT_ROWS["prescription.pre_name"]
    assert "prescription" not in per_field

    fields = {
        r["field"]
        for r in conn.execute(
            "SELECT DISTINCT field FROM record_field_fts WHERE target = ?", (TARGET,)
        )
    }
    assert fields == (FIELD_FIELDS - {"prescription"}) | {"prescription.pre_name"}


def test_other_modules_still_intact(conn: sqlite3.Connection) -> None:
    """证候的修复不得回退其余模块（脉诊 / 舌诊 / 中药的行数与本轮基线一致）。"""
    expected = {
        "pulse": (108, 432, 0),
        "tongue": (117, 484, 0),
        "medicine": (397, 4367, 823),
        "formula": (24968, 99872, 0),
    }
    rows = conn.execute(
        "SELECT m.target AS t, "
        "(SELECT COUNT(*) FROM record r WHERE r.target = m.target) AS records, "
        "(SELECT COUNT(*) FROM record_field f WHERE f.target = m.target) AS fields, "
        "(SELECT COUNT(*) FROM record_element e WHERE e.target = m.target) AS elements "
        "FROM dataset_meta m ORDER BY m.target"
    ).fetchall()
    seen = {r["t"]: (r["records"], r["fields"], r["elements"]) for r in rows}
    for target, counts in expected.items():
        assert seen[target] == counts, target


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"kind": "leaf", "field": "pattern", "op": "eq", "value": "表虚证"}, 1),
        (
            {"kind": "leaf", "field": "bagang_class", "op": "in", "value": ["表证", "里证"]},
            1945,
        ),
        ({"kind": "leaf", "field": "zangfu_class", "op": "in", "value": ["心", "肝"]}, 312),
        (
            {
                "kind": "leaf",
                "field": "prescription.pre_name",
                "op": "eq",
                "value": "桂枝汤",
            },
            13,
        ),
        (
            {"kind": "leaf", "field": "qixuejinye_class", "op": "in", "value": ["气虚"]},
            281,
        ),
    ],
)
def test_candidates_are_safe_supersets(
    built_index: Path, pattern_records: list[dict], body: dict, expected: int
) -> None:
    """预筛候选集必须是精确结果的**安全超集**：`candidates ⊇ truth` 且不放大到全量。

    这是「预筛不改变语义」的核心不变量：候选集可以多（由 `query_engine` 精筛），
    绝不能少。`qixuejinye_class in ["气虚"]` 的 281 条正是缺陷 ㉝ 曾经漏掉的那批。
    """
    condition = query_engine.parse_condition(body)
    truth = query_engine.filter_records(condition, pattern_records)
    assert len(truth) == expected

    keys, warnings = index_mod.IndexDb().candidates(
        built_index, MODULES[TARGET], condition, all_records=pattern_records
    )
    assert warnings == []
    assert keys is not None, "该条件必须能被索引约束，否则退化为全量扫描"
    assert {MODULES[TARGET].locate_key(r, r.get(CATEGORY_FIELD)) for r in truth} <= keys


def test_contains_candidates_degrade_instead_of_emptying(
    built_index: Path, pattern_records: list[dict]
) -> None:
    """`contains` 无法用倒排约束时必须返回 `None`（"放弃约束"），不能返回空集。"""
    condition = query_engine.parse_condition(
        {"kind": "leaf", "field": "symptom", "op": "contains", "value": "汗出"}
    )
    truth = query_engine.filter_records(condition, pattern_records)
    assert len(truth) == 158

    keys, _ = index_mod.IndexDb().candidates(
        built_index, MODULES[TARGET], condition, all_records=pattern_records
    )
    assert keys is None


def test_text_fields_declaration_layer() -> None:
    """`text_fields` 声明的是 `searchable` 的字符串字段；`standard_alias` 不参与检索。

    注意它与**实际建 FTS 的行**不同口径：`symptom`（`str[]`）在声明层里，它的可见性
    由 `record_element` 承担；`adapter` 只用来剔除结构外字段（这里剔除 `pattern`，
    因为证候的 `compare_fields` 不含主键）。
    """
    model = MODELS[TARGET]
    adapter = MODULES[TARGET]
    declared = index_mod.text_fields(model)
    narrowed = index_mod.text_fields(model, adapter)

    assert "standard_alias" not in declared
    assert set(declared) == {
        "bagang_class",
        "pattern",
        "precautions",
        "pulse",
        "qixuejinye_class",
        "symptom",
        "tongue",
        "treatment_advice",
        "zangfu_class",
    }
    assert narrowed == sorted(set(declared) - {"pattern"})
    assert set(narrowed) <= set(adapter.compare_fields)

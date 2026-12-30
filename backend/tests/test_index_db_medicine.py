"""索引层：中药是全库**唯一零空值**的数据集，11 个字段逐条都有行。

与证候 / 舌诊的分区测试同构，但有两点中药特有：

1. `categories` 是 `str[]`，它的可见性完全由 `record_element`（823 行）承担——
   普通数组字段在 `record_field` 里只有「一条记录一行」（397），成员文本不进 B-tree
   等值列，只进 FTS 的逐元素行；
2. 因此 `record_field_fts` 的行数 = 10 个标量字段 × 397 + 823 = **4 793**，
   而不是与 `record_field` 的 4 367 相等（D21 规则，与证候同款）。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.domain import query_engine
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES
from app.infra import index_db as index_mod

pytestmark = pytest.mark.medicine

TARGET = "medicine"
TOTAL_RECORDS = 397

#: 11 个字段各 397 行（全部 `empty=0`——中药没有空值）。
FIELD_FIELDS = (
    "applications",
    "categories",
    "characteristics",
    "collection",
    "dosage",
    "functions",
    "name",
    "origin",
    "precautions",
    "processing",
    "properties",
)
FIELD_ROWS_EACH = TOTAL_RECORDS
FIELD_ROWS_TOTAL = 4367
#: 只有 `categories` 是数组，成员行落在 `record_element`。
ELEMENT_ROWS = {"categories": 823}
ELEMENT_ROWS_TOTAL = 823
#: 10 个标量字段（`categories` 之外）各行进 FTS。
SCALAR_FIELDS = tuple(name for name in FIELD_FIELDS if name != "categories")
#: 长文本被 `MAX_INDEXED_VALUE_CHARS` 挡在等值列之外：`value IS NULL` 但 `is_empty=0`。
NULL_BUT_NOT_EMPTY = 329


@pytest.fixture(scope="module")
def built_index(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """在临时副本上构建索引（**绝不触碰真实 `data/.index`**）。

    必须复制**全部五个**数据文件：`IndexDb.status()` 会遍历 `MODELS.values()`，
    缺一个文件就会让「索引是否最新」判定失败。
    """
    from app.services.context import ServiceContext

    root = tmp_path_factory.mktemp("index-medicine")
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
def medicine_records(built_index: Path) -> list[dict]:
    """内存中的真实记录集合，`candidates` 完整性校验需要它。"""
    from app.infra import tree as tree_mod

    model = MODELS[TARGET]
    raw = (built_index / model.filename).read_bytes()
    payload = tree_mod.refresh_from_bytes(model, raw)
    return [flat for _, flat in tree_mod.iter_flat(model, payload)]


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple = (TARGET,)):
    return conn.execute(sql, params).fetchone()[0]


def test_record_rows_and_ordinals_are_contiguous(conn: sqlite3.Connection) -> None:
    """397 条一一入表；`ordinal` 是数组下标，连续且不重复（1..397）。"""
    rows = conn.execute(
        "SELECT key, ordinal, category FROM record WHERE target = ?", (TARGET,)
    ).fetchall()
    assert len(rows) == TOTAL_RECORDS
    assert len({r["key"] for r in rows}) == TOTAL_RECORDS

    ordinals = sorted(r["ordinal"] for r in rows)
    assert ordinals == list(range(1, TOTAL_RECORDS + 1))


def test_category_is_null_for_single_layout(conn: sqlite3.Connection) -> None:
    """中药是「单层定位 / 无分类轴」：没有分类维度，全部落 `NULL`。

    注意这与「中药有 `categories` 字段」并不矛盾：`categories` 是**记录内的集合
    字段**（用于集合相似度与倒排），不是用于分区的分类轴。
    """
    nulls = _scalar(conn, "SELECT COUNT(*) FROM record WHERE target = ? AND category IS NULL")
    assert nulls == TOTAL_RECORDS
    assert MODULES[TARGET].category_axis is None


def test_dataset_meta_describes_medicine(conn: sqlite3.Connection) -> None:
    meta = dict(conn.execute("SELECT * FROM dataset_meta WHERE target = ?", (TARGET,)).fetchone())
    assert meta["filename"] == "medicine.json"
    assert meta["top_level"] == "array"
    assert meta["unique_key"] == "name"
    assert meta["record_count"] == TOTAL_RECORDS
    assert meta["stale"] == 0
    assert meta["fts_enabled"] == 1
    assert len(meta["source_hash"]) == 64


def test_field_rows_cover_every_field_once(conn: sqlite3.Connection) -> None:
    """11 个字段 × 397 条 = 4 367 行；没有任何字段缺席。"""
    rows = conn.execute(
        "SELECT field, COUNT(*) AS n FROM record_field WHERE target = ? GROUP BY field", (TARGET,)
    ).fetchall()
    assert {r["field"] for r in rows} == set(FIELD_FIELDS)
    assert {r["field"]: r["n"] for r in rows} == dict.fromkeys(FIELD_FIELDS, FIELD_ROWS_EACH)
    assert _scalar(conn, "SELECT COUNT(*) FROM record_field WHERE target = ?") == FIELD_ROWS_TOTAL
    assert (
        _scalar(conn, "SELECT COUNT(DISTINCT field) FROM record_field WHERE target = ?")
        == len(FIELD_FIELDS)
    )


def test_no_field_row_is_empty(conn: sqlite3.Connection) -> None:
    """真实数据零空值：`SUM(is_empty) = 0`（中药是全库唯一如此的数据集）。

    这与《需求说明文档》§4.1.4.4 的「11 字段完整度 397/397」一致；若索引层把
    集合字段漏掉（缺陷 ㉝ 的形态），`categories` 的 397 行会消失。
    """
    assert (
        _scalar(conn, "SELECT SUM(is_empty) FROM record_field WHERE target = ?") == 0
    )
    rows = conn.execute(
        "SELECT field, SUM(is_empty) AS n FROM record_field WHERE target = ? GROUP BY field",
        (TARGET,),
    ).fetchall()
    assert {r["field"]: r["n"] for r in rows} == dict.fromkeys(FIELD_FIELDS, 0)
    # `_indexed_fields` 若退回只看 `required`，`categories` 会整批消失。
    assert (
        _scalar(
            conn,
            "SELECT COUNT(*) FROM record_field WHERE target = ? AND field = 'categories'",
            (TARGET,),
        )
        == TOTAL_RECORDS
    )


def test_long_values_are_kept_in_fts_only(conn: sqlite3.Connection) -> None:
    """缺陷 ㉞ 的护栏：超长文本值不进等值列（`value IS NULL`）但仍进 FTS。

    中药的 `applications` 多数是长段落，被 `MAX_INDEXED_VALUE_CHARS` 截在 B-tree
    之外——**但 `is_empty` 必须仍为 0**（否则「该字段为空」会被误报，且 `exists`
    查询会把有值的记录判成无值）。
    """
    assert (
        _scalar(
            conn,
            "SELECT COUNT(*) FROM record_field WHERE target = ?"
            " AND value IS NULL AND is_empty = 0",
            (TARGET,),
        )
        == NULL_BUT_NOT_EMPTY
    )
    rows = conn.execute(
        "SELECT field, COUNT(*) AS n FROM record_field WHERE target = ?"
        " AND value IS NULL AND is_empty = 0 GROUP BY field",
        (TARGET,),
    ).fetchall()
    assert {r["field"]: r["n"] for r in rows} == {"applications": NULL_BUT_NOT_EMPTY}
    # 这些记录在 FTS 里必须查得到（否则 `contains` 会静默漏报）。
    hits = conn.execute(
        "SELECT COUNT(*) FROM record_field_fts WHERE target = ? AND field = 'applications'"
        " AND key = '麻黄'",
        (TARGET,),
    ).fetchone()[0]
    assert hits == 1


def test_element_rows_split_by_member_key(conn: sqlite3.Connection) -> None:
    """`categories` 是普通 `str[]`，成员行落在裸字段名下（没有成员键后缀）。"""
    rows = conn.execute(
        "SELECT field, COUNT(*) AS n FROM record_element WHERE target = ? GROUP BY field",
        (TARGET,),
    ).fetchall()
    assert {r["field"]: r["n"] for r in rows} == ELEMENT_ROWS
    assert (
        _scalar(conn, "SELECT COUNT(*) FROM record_element WHERE target = ?") == ELEMENT_ROWS_TOTAL
    )
    # 元素行必须一一对应真实成员（重复成员不入表）。
    assert (
        _scalar(
            conn,
            "SELECT COUNT(DISTINCT key || '|' || element) FROM record_element WHERE target = ?",
            (TARGET,),
        )
        == ELEMENT_ROWS_TOTAL
    )


def test_element_rows_match_real_membership(
    conn: sqlite3.Connection, medicine_records: list[dict]
) -> None:
    """倒排行是真实分类归属的**精确**投影（既不多也不少）。"""
    expected = {
        (r["name"], member)
        for r in medicine_records
        for member in (r.get("categories") or [])
    }
    actual = {
        (row["key"], row["element"])
        for row in conn.execute(
            "SELECT key, element FROM record_element WHERE target = ?", (TARGET,)
        )
    }
    assert actual == expected
    assert len(actual) == ELEMENT_ROWS_TOTAL


def test_element_index_finds_membership_by_category(conn: sqlite3.Connection) -> None:
    """缺陷 ㊳ 的索引侧护栏：`理气药` 必须能在倒排里查到 39 条。"""
    rows = conn.execute(
        "SELECT key FROM record_element WHERE target = ? AND field = 'categories'"
        " AND element = ? ORDER BY key",
        (TARGET, "理气药"),
    ).fetchall()
    keys = [r["key"] for r in rows]
    assert len(keys) == 39
    for sample in ("三棱", "乌药", "九香虫"):
        assert sample in keys
    # 榜首分类的条数（用于发现受控词表漂移导致的成批漏排）。
    top = conn.execute(
        "SELECT COUNT(*) FROM record_element WHERE target = ? AND field = 'categories'"
        " AND element = ?",
        (TARGET, "清热药·清热解毒药"),
    ).fetchone()[0]
    assert top == 55
    distinct = conn.execute(
        "SELECT COUNT(DISTINCT element) FROM record_element WHERE target = ? AND field = 'categories'",
        (TARGET,),
    ).fetchone()[0]
    assert distinct == 45


def test_fts_rows_equal_scalar_rows_plus_element_rows(conn: sqlite3.Connection) -> None:
    """中药的 FTS 行数 = 10 个标量字段行 + 元素行 = 3 970 + 823 = 4 793。

    与 `record_field` 的 4 367 不同——`categories` 的 397 行被 823 个元素行取代
    （多值字段在 FTS 里逐成员建行），其余 10 个字段 1:1。否则 `categories contains
    理气药` 的长查询会因 `MATCH` 返回空集而静默漏报（§7.3 的语义陷阱）。
    """
    total = _scalar(conn, "SELECT COUNT(*) FROM record_field_fts WHERE target = ?")
    assert total == 4793 == len(SCALAR_FIELDS) * TOTAL_RECORDS + ELEMENT_ROWS_TOTAL

    rows = conn.execute(
        "SELECT field, COUNT(*) AS n FROM record_field_fts WHERE target = ? GROUP BY field",
        (TARGET,),
    ).fetchall()
    per_field = {r["field"]: r["n"] for r in rows}
    assert set(per_field) == set(FIELD_FIELDS)
    assert {name: per_field[name] for name in SCALAR_FIELDS} == dict.fromkeys(
        SCALAR_FIELDS, TOTAL_RECORDS
    )
    assert per_field["categories"] == ELEMENT_ROWS["categories"]


def test_text_fields_declaration_layer() -> None:
    """`text_fields` 声明的是 `searchable` 的字符串字段；`adapter` 收窄到对比字段。

    中药的 `name` 虽是字符串且可检索，但不在 `compare_fields` 里（主键不参与相似度），
    因此收窄后是 9 个字段——与「方剂药味归一化基准」的定位一致：检索用 `name`，
    对比不用。
    """
    model = MODELS[TARGET]
    adapter = MODULES[TARGET]
    declared = index_mod.text_fields(model)
    narrowed = index_mod.text_fields(model, adapter)

    assert set(declared) == set(FIELD_FIELDS)
    assert narrowed == sorted(set(adapter.compare_fields))
    assert narrowed == sorted(set(declared) - {"name", "categories"})
    assert "categories" not in narrowed, "集合字段的可见性由 record_element 承担"


@pytest.mark.parametrize(
    ("body", "expected", "indexed"),
    [
        ({"kind": "leaf", "field": "name", "op": "eq", "value": "麻黄"}, 1, True),
        ({"kind": "leaf", "field": "name", "op": "startsWith", "value": "黄"}, 6, False),
        (
            {"kind": "leaf", "field": "categories", "op": "contains", "value": "理气药"},
            39,
            True,
        ),
        ({"kind": "leaf", "field": "categories", "op": "in", "value": ["理气药"]}, 39, True),
        ({"kind": "leaf", "field": "properties", "op": "contains", "value": "归肺经"}, 14, True),
        ({"kind": "leaf", "field": "functions", "op": "contains", "value": "发汗"}, 3, False),
        ({"kind": "leaf", "field": "origin", "op": "contains", "value": "内蒙古"}, 23, True),
        ({"kind": "leaf", "field": "processing", "op": "contains", "value": "蜜炙"}, 17, False),
        ({"kind": "leaf", "field": "precautions", "op": "contains", "value": "慎用"}, 201, False),
    ],
)
def test_candidates_are_safe_supersets(
    built_index: Path,
    medicine_records: list[dict],
    body: dict,
    expected: int,
    indexed: bool,
) -> None:
    """预筛候选集必须是精确结果的**安全超集**：`candidates ⊇ truth` 且不放大到全量。

    这是「预筛不改变语义」的核心不变量（架构设计文档 §7.3）：候选集可以多（由
    `query_engine` 精筛），绝不能少。集合字段的预筛走 `record_element` 倒排。

    `indexed=False` 的条件（`startsWith` / 自由文本 `contains`）**必须**放弃约束
    （返回 `None`）而不是返回空集——返回空集会让精确结果整批消失。
    """
    condition = query_engine.parse_condition(body)
    truth = query_engine.filter_records(condition, medicine_records)
    assert len(truth) == expected

    keys, warnings = index_mod.IndexDb().candidates(
        built_index, MODULES[TARGET], condition, all_records=medicine_records
    )
    assert warnings == []
    if keys is None:
        assert not indexed, "该条件本应能被索引约束，却退化为全量扫描"
        return
    assert indexed, "该条件本应放弃约束（返回 None），却给出了候选集"
    assert {MODULES[TARGET].locate_key(r, r.get(CATEGORY_FIELD)) for r in truth} <= keys


def test_contains_candidates_degrade_instead_of_emptying(
    built_index: Path, medicine_records: list[dict]
) -> None:
    """`contains` 无法用倒排约束时必须返回 `None`（"放弃约束"），不能返回空集。"""
    condition = query_engine.parse_condition(
        {"kind": "leaf", "field": "collection", "op": "contains", "value": "秋"}
    )
    truth = query_engine.filter_records(condition, medicine_records)
    assert len(truth) == 239

    keys, _ = index_mod.IndexDb().candidates(
        built_index, MODULES[TARGET], condition, all_records=medicine_records
    )
    assert keys is None


def test_exists_candidates_cover_the_whole_partition(
    built_index: Path, medicine_records: list[dict]
) -> None:
    """`exists` 是零空值数据集上的恒真条件：候选集就是全量（不得被压成空集）。"""
    condition = query_engine.parse_condition(
        {"kind": "leaf", "field": "precautions", "op": "exists"}
    )
    truth = query_engine.filter_records(condition, medicine_records)
    assert len(truth) == TOTAL_RECORDS

    keys, warnings = index_mod.IndexDb().candidates(
        built_index, MODULES[TARGET], condition, all_records=medicine_records
    )
    assert warnings == []
    assert keys is None or len(keys) == TOTAL_RECORDS

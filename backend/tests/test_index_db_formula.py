"""索引层：方剂是全库**最大的数据集**（24 968 条 / 36 MB），也是唯一 FTS 被关闭的。

与中药 / 证候 / 舌诊的分区测试同构，但有四点方剂特有：

1. 单结构「统一结构」、单层定位、**无分类轴**，`record.category` 全为 `NULL`；
2. 入索引的字段集合恰是 `shape.required` 的 4 个（`formula_name` / `composition` /
   `indications` / `formula_analysis`）——`_indexed_fields` 的「required + 集合字段」
   规则在方剂上不追加任何字段（`composition` 已在 `required` 里），因此
   `record_field` = 4 × 24 968 = **99 872** 行；
3. 没有任何数组 / 复合元素字段（`alias_names` 是 `str[]` 但不在索引字段集合内），
   所以 `record_element` 是 **0 行**；
4. `composition` 等长文本达 22.6 MB，超过 `FTS_TEXT_BUDGET_BYTES`（4 MB）→
   `fts_enabled = 0`、`record_field_fts` **0 行**，全文条件退回线性扫描并出
   `W_INDEX_STALE`——但 `record_field` 的 B-tree 等值列仍然有效。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.domain import query_engine
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES
from app.infra import index_db as index_mod

pytestmark = pytest.mark.formula

TARGET = "formula"
TOTAL_RECORDS = 24_968

#: 恰为 `shape.required`：主键 + 两个必填正文 + 一项必填方解。
REQUIRED_ORDER = ("formula_name", "composition", "indications", "formula_analysis")
FIELD_FIELDS = tuple(sorted(REQUIRED_ORDER))
FIELD_ROWS_TOTAL = 99_872
#: 只有必填字段入索引，其余 8 个字段（含 `alias_names`）整批缺席。
UNINDEXED_FIELDS = (
    "alias_names",
    "category",
    "commentaries",
    "dosage_administration",
    "functions",
    "precautions",
    "preparation_method",
    "source_book",
)
#: 真实空值：`composition` 61 + `indications` 6 = 67（与 `validate_dataset` 一致）。
EMPTY_PER_FIELD = {"composition": 61, "formula_analysis": 0, "formula_name": 0, "indications": 6}
EMPTY_TOTAL = 67
#: 长文本被 `MAX_INDEXED_VALUE_CHARS`（256）挡在等值列外：`value IS NULL` 但 `is_empty=0`。
NULL_BUT_NOT_EMPTY = 13_067
NULL_BUT_NOT_EMPTY_PER_FIELD = {
    "composition": 145,
    "formula_analysis": 12_909,
    "indications": 13,
}
#: 正文总量（字节），超过 `FTS_TEXT_BUDGET_BYTES`（4 194 304）4.4 倍。
TEXT_BYTES = 22_609_715
FTS_BUDGET_BYTES = 4_194_304


@pytest.fixture(scope="module")
def built_index(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """在临时副本上构建索引（**绝不触碰真实 `data/.index`**）。

    必须复制**全部五个**数据文件：`IndexDb.status()` 会遍历 `MODELS.values()`，
    缺一个文件就会让「索引是否最新」判定失败。方剂索引是全套里最慢的一步
    （实测 6.4~9.5 秒），所以夹具是 module 级的。
    """
    from app.services.context import ServiceContext

    root = tmp_path_factory.mktemp("index-formula")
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
def formula_records(built_index: Path) -> list[dict]:
    """内存中的真实记录集合，`candidates` 完整性校验需要它。"""
    from app.infra import tree as tree_mod

    model = MODELS[TARGET]
    raw = (built_index / model.filename).read_bytes()
    payload = tree_mod.refresh_from_bytes(model, raw)
    return [flat for _, flat in tree_mod.iter_flat(model, payload)]


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple = (TARGET,)):
    return conn.execute(sql, params).fetchone()[0]


def test_build_reports_fts_disabled_and_no_elements(conn: sqlite3.Connection) -> None:
    """构建摘要必须如实报告「FTS 关闭」与「零元素行」，而不是静默跳过。

    若把 `fts_enabled=False` 误报成 `True`，`contains` 查询会走 `MATCH` 得到空集，
    静默漏报 7 721 条「含甘草」的方剂——索引层最危险的失效方式。
    """
    meta = dict(conn.execute("SELECT * FROM dataset_meta WHERE target = ?", (TARGET,)).fetchone())
    assert meta["filename"] == "formula.json"
    assert meta["top_level"] == "array"
    assert meta["unique_key"] == "formula_name"
    assert meta["record_count"] == TOTAL_RECORDS
    assert meta["stale"] == 0
    assert meta["fts_enabled"] == 0
    assert len(meta["source_hash"]) == 64

    assert _scalar(conn, "SELECT COUNT(*) FROM record_field_fts WHERE target = ?") == 0
    assert _scalar(conn, "SELECT COUNT(*) FROM record_element WHERE target = ?") == 0


def test_record_rows_and_ordinals_are_contiguous(conn: sqlite3.Connection) -> None:
    """24 968 条一一入表；`ordinal` 是数组下标，连续且不重复（1..24968）。"""
    rows = conn.execute(
        "SELECT key, ordinal, category FROM record WHERE target = ?", (TARGET,)
    ).fetchall()
    assert len(rows) == TOTAL_RECORDS
    assert len({r["key"] for r in rows}) == TOTAL_RECORDS

    ordinals = sorted(r["ordinal"] for r in rows)
    assert ordinals[0] == 1
    assert ordinals[-1] == TOTAL_RECORDS
    assert len(set(ordinals)) == TOTAL_RECORDS


def test_category_is_null_for_single_layout(conn: sqlite3.Connection) -> None:
    """方剂是「单层定位 / 无分类轴」：`record.category` 全部 `NULL`。

    这与「方剂有 `category` 字段（64 个受控值）」并不矛盾：那个 `category` 是
    **记录内的普通字段**，不是分区轴；`MODULES["formula"].category_axis is None`，
    因此它不进 `record.category`，也不在索引字段集合里。
    """
    nulls = _scalar(conn, "SELECT COUNT(*) FROM record WHERE target = ? AND category IS NULL")
    assert nulls == TOTAL_RECORDS
    assert MODULES[TARGET].category_axis is None
    assert CATEGORY_FIELD not in MODELS[TARGET].field_names


def test_field_rows_cover_exactly_the_required_shape(conn: sqlite3.Connection) -> None:
    """`record_field` = 4 个必填字段 × 24 968 条 = 99 872 行，其余 8 个字段整批缺席。

    `_indexed_fields` 只取「该分类所属元素结构的 `required` + 不在其中但属于
    `set_fields` 的字段」。方剂只有一个结构、`set_fields` 仅 `composition`
    且已在 `required` 里，所以字段集合与 `shape.required` **完全相等**。
    """
    adapter = MODULES[TARGET]
    model = MODELS[TARGET]
    # 索引字段集合与 `shape.required` 逐项相等（顺序即 `required` 的声明顺序）。
    assert tuple(index_mod._indexed_fields(adapter, model, None)) == REQUIRED_ORDER
    assert tuple(adapter.shape_for(None).required) == REQUIRED_ORDER
    assert set(FIELD_FIELDS) == set(REQUIRED_ORDER)

    rows = conn.execute(
        "SELECT field, COUNT(*) AS n FROM record_field WHERE target = ? GROUP BY field", (TARGET,)
    ).fetchall()
    assert {r["field"] for r in rows} == set(FIELD_FIELDS)
    assert {r["field"]: r["n"] for r in rows} == dict.fromkeys(FIELD_FIELDS, TOTAL_RECORDS)
    assert _scalar(conn, "SELECT COUNT(*) FROM record_field WHERE target = ?") == FIELD_ROWS_TOTAL
    assert (
        _scalar(conn, "SELECT COUNT(DISTINCT field) FROM record_field WHERE target = ?")
        == len(FIELD_FIELDS)
    )
    for name in UNINDEXED_FIELDS:
        assert (
            _scalar(
                conn,
                "SELECT COUNT(*) FROM record_field WHERE target = ? AND field = ?",
                (TARGET, name),
            )
            == 0
        ), f"{name} 不该进索引字段集合"


def test_empty_flags_match_validate_dataset(conn: sqlite3.Connection) -> None:
    """`is_empty` 逐字段等于 `validate_dataset` 的 `empty_fields`：67 条必填缺失。

    索引层的空值标记与域层校验必须**同源**，否则
    `composition exists` 的候选集（24 907）会和精确结果不一致。
    """
    rows = conn.execute(
        "SELECT field, SUM(is_empty) AS n FROM record_field WHERE target = ? GROUP BY field",
        (TARGET,),
    ).fetchall()
    assert {r["field"]: r["n"] for r in rows} == EMPTY_PER_FIELD
    assert _scalar(conn, "SELECT SUM(is_empty) FROM record_field WHERE target = ?") == EMPTY_TOTAL
    # 空值只落在两个字段上（`formula_name` / `formula_analysis` 零缺失）。
    assert (
        _scalar(
            conn,
            "SELECT COUNT(*) FROM record_field WHERE target = ? AND is_empty = 1",
            (TARGET,),
        )
        == EMPTY_TOTAL
    )


def test_long_values_are_kept_out_of_the_equality_column(conn: sqlite3.Connection) -> None:
    """超长文本不进等值列（`value IS NULL`）但 `is_empty` 必须仍为 0。

    方剂的 `formula_analysis` 半数以上是长段落，被 `MAX_INDEXED_VALUE_CHARS`（256）
    截在 B-tree 之外。若同时把 `is_empty` 置 1，「该字段为空」会被误报，
    `exists` 查询会把有值的记录判成无值（缺陷 ㉞ 的形态）。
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
    assert {r["field"]: r["n"] for r in rows} == NULL_BUT_NOT_EMPTY_PER_FIELD
    # 两个计数必须互斥：空值行写的是空串（非 `NULL`），因此与「超长截断」无交集。
    assert (
        _scalar(
            conn,
            "SELECT COUNT(*) FROM record_field WHERE target = ?"
            " AND is_empty = 1 AND value IS NULL",
            (TARGET,),
        )
        == 0
    )


def test_text_fields_declaration_layer() -> None:
    """`text_fields` 声明 11 个可检索字符串字段；按 `compare_fields` 收窄到 8 个。

    方剂有 12 个字段：`alias_names` 是数组（集合字段，按 `record_element` 承担可见性），
    排除后是 11 个标量；收窄再减掉主键 `formula_name`，得到 8 个对比字段。
    """
    model = MODELS[TARGET]
    adapter = MODULES[TARGET]
    declared = index_mod.text_fields(model)
    narrowed = index_mod.text_fields(model, adapter)

    assert declared == [
        "category",
        "commentaries",
        "composition",
        "dosage_administration",
        "formula_analysis",
        "formula_name",
        "functions",
        "indications",
        "precautions",
        "preparation_method",
        "source_book",
    ]
    assert len(declared) == 11
    assert narrowed == sorted(set(adapter.compare_fields))
    assert narrowed == [
        "composition",
        "dosage_administration",
        "formula_analysis",
        "functions",
        "indications",
        "precautions",
        "preparation_method",
        "source_book",
    ]
    assert "formula_name" not in narrowed, "主键不参与相似度"
    assert "alias_names" not in declared, "别名数组是集合字段，不进 FTS 文本字段"


def test_stale_warning_is_reported_for_oversized_corpus(
    built_index: Path, conn: sqlite3.Connection
) -> None:
    """正文超出 FTS 预算时必须给出 `W_INDEX_STALE`，让调用方能显式降级提示。

    22.6 MB 远超 4 MB 预算（实测 `text_bytes` = 22 609 715），方剂是唯一触发该路径
    的数据集；警告文案里必须带出预算数值，便于用户调整 `TCM_FTS_BUDGET`。
    """
    assert _scalar(conn, "SELECT COUNT(*) FROM record_field_fts WHERE target = ?") == 0
    assert TEXT_BYTES > FTS_BUDGET_BYTES

    condition = query_engine.parse_condition(
        {"kind": "leaf", "field": "precautions", "op": "contains", "value": "忌"}
    )
    _, warnings = index_mod.IndexDb().candidates(
        built_index, MODULES[TARGET], condition, all_records=[]
    )
    assert len(warnings) == 1
    assert warnings[0].startswith("W_INDEX_STALE: formula")
    assert str(FTS_BUDGET_BYTES) in warnings[0]

    status = index_mod.IndexDb().status(built_index, MODELS.values(), store=_Store(built_index))
    assert status.stale is False
    assert status.datasets[TARGET]["fts"] is False
    assert status.datasets[TARGET]["records"] == TOTAL_RECORDS
    assert status.datasets[TARGET]["up_to_date"] is True


class _Store:
    """`status()` 只需要一个能按模型读原始字节的 `store`。"""

    def __init__(self, root: Path) -> None:
        self._root = root

    def read_bytes(self, model) -> bytes:
        return (self._root / model.filename).read_bytes()


@pytest.mark.parametrize(
    ("body", "expected", "indexed"),
    [
        ({"kind": "leaf", "field": "formula_name", "op": "eq", "value": "桂枝汤"}, 1, True),
        ({"kind": "leaf", "field": "formula_name", "op": "startsWith", "value": "四"}, 93, False),
        ({"kind": "leaf", "field": "formula_name", "op": "contains", "value": "汤"}, 7030, False),
        ({"kind": "leaf", "field": "composition", "op": "contains", "value": "甘草"}, 7721, False),
        ({"kind": "leaf", "field": "composition", "op": "exists", "value": True}, 24907, True),
        ({"kind": "leaf", "field": "composition", "op": "exists", "value": False}, 61, True),
        ({"kind": "leaf", "field": "indications", "op": "exists", "value": True}, 24962, True),
        ({"kind": "leaf", "field": "indications", "op": "exists", "value": False}, 6, True),
        ({"kind": "leaf", "field": "indications", "op": "contains", "value": "头痛"}, 604, False),
        ({"kind": "leaf", "field": "precautions", "op": "contains", "value": "忌"}, 17955, False),
        ({"kind": "leaf", "field": "category", "op": "exists", "value": True}, 567, False),
        ({"kind": "leaf", "field": "category", "op": "eq", "value": "祛湿剂·清热祛湿"}, 37, False),
        ({"kind": "leaf", "field": "source_book", "op": "eq", "value": "《伤寒论》"}, 106, False),
        ({"kind": "leaf", "field": "alias_names", "op": "contains", "value": "至宝丹"}, 0, False),
        ({"kind": "leaf", "field": "alias_names", "op": "eq", "value": "局方至宝散"}, 1, False),
        ({"kind": "leaf", "field": "formula_analysis", "op": "exists", "value": False}, 0, True),
    ],
)
def test_candidates_are_safe_supersets(
    built_index: Path,
    formula_records: list[dict],
    body: dict,
    expected: int,
    indexed: bool,
) -> None:
    """预筛候选集必须是精确结果的**安全超集**：`candidates ⊇ truth`。

    这是「预筛不改变语义」的核心不变量（架构设计文档 §7.3）。`indexed=True` 表示
    索引能给出真实约束（方剂只有 `exists` 与 `formula_name eq` 两种）；
    `indexed=False` 表示必须**放弃约束**（返回 `None`）而不是返回空集——
    返回空集会让精确结果整批消失，而方剂**没有任何 FTS 行**，一旦放弃约束的
    分支写错，全部全文查询都会变成 0 命中。
    """
    condition = query_engine.parse_condition(body)
    truth = query_engine.filter_records(condition, formula_records)
    assert len(truth) == expected

    keys, _ = index_mod.IndexDb().candidates(
        built_index, MODULES[TARGET], condition, all_records=formula_records
    )
    if keys is None:
        assert not indexed, "该条件本应能被索引约束，却退化为全量扫描"
        return
    assert indexed, "该条件本应放弃约束（返回 None），却给出了候选集"
    assert {
        MODULES[TARGET].locate_key(r, r.get(CATEGORY_FIELD)) for r in truth
    } <= keys


def test_unindexed_field_exists_falls_back_to_full_scan(
    built_index: Path, formula_records: list[dict]
) -> None:
    """未入索引的 8 个字段（含 `category` / `source_book`）**必须**退回全量扫描。

    方剂只索引 4 个必填字段，但查询功能声明支持全部 12 个字段（§4.1.4.5）。
    对未入索引的字段，索引层必须返回 `None`（放弃约束）；若它「找不到行」就
    返回空集，`category eq 祛湿剂·清热祛湿` 的 37 条会全部消失。
    """
    for field in UNINDEXED_FIELDS:
        condition = query_engine.parse_condition(
            {"kind": "leaf", "field": field, "op": "exists", "value": True}
        )
        truth = query_engine.filter_records(condition, formula_records)
        keys, _ = index_mod.IndexDb().candidates(
            built_index, MODULES[TARGET], condition, all_records=formula_records
        )
        assert keys is None, f"{field} 未入索引，必须放弃约束"
        assert len(truth) == len(formula_records) - _empty_count(formula_records, field)


def _empty_count(records: list[dict], field: str) -> int:
    def empty(value: object) -> bool:
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        if isinstance(value, (list, tuple, dict, set)):
            return len(value) == 0
        return False

    return sum(1 for record in records if empty(record.get(field)))


def test_exists_candidates_use_the_partition_total(
    built_index: Path, formula_records: list[dict]
) -> None:
    """`exists` 的候选集必须与精确结果**完全相等**（这是方剂唯一有真实约束的条件）。"""
    condition = query_engine.parse_condition(
        {"kind": "leaf", "field": "composition", "op": "exists", "value": True}
    )
    truth = query_engine.filter_records(condition, formula_records)
    keys, _ = index_mod.IndexDb().candidates(
        built_index, MODULES[TARGET], condition, all_records=formula_records
    )
    assert keys == {
        MODULES[TARGET].locate_key(r, r.get(CATEGORY_FIELD)) for r in truth
    }
    assert len(keys) == 24_907

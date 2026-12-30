"""索引层：舌诊分区必须完整收录 117 条，且字段按结构收窄。

回归背景（本轮实测）：旧适配器 `key_field="name"` 而结构一/二/三**没有 `name` 键**，
96 条记录的 key 退化为 `分类\\x1f`（空名称），全部撞在 `record(target, key)` 主键上互相覆盖，
索引只剩 **21 行**，而 `dataset_meta.record_count` 却写着 117（由 `_build_one` 按元素计数）。
同批修复的还有 ordinal 二次累加（117 条被算成 max=229）与长文本被 `MAX_INDEXED_VALUE_CHARS`
连带挡在 FTS 之外。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.domain import query_engine
from app.domain.errors import W_INDEX_STALE
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES
from app.infra import index_db as index_mod

pytestmark = pytest.mark.tongue

CATEGORY_COUNTS: dict[str, int] = {
    "normal_tongue": 11,
    "tongue_region": 7,
    "tongue_combination": 16,
    "tongue_color": 11,
    "tongue_shape": 9,
    "tongue_movement": 9,
    "sublingual_veins": 6,
    "coating_nature": 18,
    "coating_color": 18,
    "tongue_method": 7,
    "literature_sources": 5,
}
TOTAL_RECORDS = 117
SHAPE_ONE_FIELDS = ["feature", "pathogenesis", "significance", "type"]
SHAPE_TWO_FIELDS = ["correspondence", "pathogenesis", "region", "significance"]


@pytest.fixture(scope="module")
def built_index(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """在临时副本上构建索引（**绝不触碰真实 `data/.index`**）。

    必须复制**全部五个**数据文件：`IndexDb.status()` 会遍历 `MODELS.values()`，
    缺一个文件就会让「索引是否最新」判定失败，进而污染后续依赖索引的用例。
    """
    from app.services.context import ServiceContext

    root = tmp_path_factory.mktemp("index")
    data_dir = Path(__file__).resolve().parents[2] / "data"
    for model in MODELS.values():
        (root / model.filename).write_bytes((data_dir / model.filename).read_bytes())

    ctx = ServiceContext(root)
    result = ctx.index.build(root, MODELS.values(), store=ctx.store, adapters=MODULES)
    assert result["datasets"]["tongue"]["records"] == TOTAL_RECORDS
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


def _tongue_rows(conn: sqlite3.Connection, sql: str) -> list[sqlite3.Row]:
    return conn.execute(sql, ("tongue",)).fetchall()


def test_record_rows_equal_117(conn: sqlite3.Connection) -> None:
    rows = _tongue_rows(conn, "SELECT key, ordinal, category FROM record WHERE target = ?")
    assert len(rows) == TOTAL_RECORDS, "旧缺陷：key_field 错误导致 96 条互相覆盖，只剩 21 行"
    assert {r["category"] for r in rows} == set(CATEGORY_COUNTS)


def test_distinct_keys_equal_117(conn: sqlite3.Connection) -> None:
    """复合键必须全局唯一——这正是「定位字段随结构变化」的验收点。"""
    total = conn.execute(
        "SELECT COUNT(DISTINCT key) FROM record WHERE target = ?", ("tongue",)
    ).fetchone()[0]
    assert total == TOTAL_RECORDS


def test_no_empty_composite_key(conn: sqlite3.Connection) -> None:
    """回归护栏：任何 key 的后半段都不能为空（旧缺陷的指纹）。"""
    bad = _tongue_rows(
        conn, "SELECT key FROM record WHERE target = ? AND key LIKE '\x1f'"
    )
    assert bad == []


def test_category_counts_match_file(conn: sqlite3.Connection) -> None:
    rows = _tongue_rows(
        conn, "SELECT category, COUNT(*) AS n FROM record WHERE target = ? GROUP BY category"
    )
    assert {r["category"]: r["n"] for r in rows} == CATEGORY_COUNTS


def test_ordinals_are_contiguous_1_to_117(conn: sqlite3.Connection) -> None:
    """回归护栏：`global_ordinal` 二次累加会把 max 算成 229。"""
    rows = _tongue_rows(conn, "SELECT ordinal FROM record WHERE target = ?")
    ordinals = sorted(r["ordinal"] for r in rows)
    assert len(set(ordinals)) == TOTAL_RECORDS
    assert ordinals[0] == 1
    assert ordinals[-1] == TOTAL_RECORDS
    assert ordinals == list(range(1, TOTAL_RECORDS + 1))


def test_ordinals_follow_file_order(conn: sqlite3.Connection) -> None:
    """序号区间必须与文件中的分类顺序一致（分类 → 数组顺序）。"""
    rows = _tongue_rows(
        conn, "SELECT category, MIN(ordinal) AS lo, MAX(ordinal) AS hi FROM record "
        "WHERE target = ? GROUP BY category ORDER BY lo"
    )
    seen = {r["category"]: (r["lo"], r["hi"]) for r in rows}
    previous_hi = 0
    for module_category, count in CATEGORY_COUNTS.items():
        lo, hi = seen[module_category]
        assert lo == previous_hi + 1, module_category
        assert hi == lo + count - 1, module_category
        previous_hi = hi


def test_meta_record_count_agrees_with_rows(conn: sqlite3.Connection) -> None:
    meta = conn.execute(
        "SELECT record_count, fts_enabled FROM dataset_meta WHERE target = ?", ("tongue",)
    ).fetchone()
    assert meta is not None
    assert meta["record_count"] == TOTAL_RECORDS
    assert meta["fts_enabled"] == 1
    rows = conn.execute("SELECT COUNT(*) FROM record WHERE target = ?", ("tongue",)).fetchone()[0]
    assert rows == meta["record_count"], "旧缺陷：meta 说 117，record 表只有 21 行"


@pytest.mark.parametrize(
    ("category", "expected"),
    [
        ("normal_tongue", SHAPE_ONE_FIELDS),
        ("coating_color", SHAPE_ONE_FIELDS),
        ("tongue_region", SHAPE_TWO_FIELDS),
        ("tongue_combination", ["coating", "pathogenesis", "significance", "tongue_body", "type"]),
        (
            "literature_sources",
            ["characte", "indications", "mechanism", "name"],
        ),
    ],
)
def test_record_field_narrowed_by_shape(
    conn: sqlite3.Connection, category: str, expected: list[str]
) -> None:
    """字段必须按该分类所属结构收窄，而不是插入全部 12 个字段（含大量空行）。"""
    fields = [
        r["field"]
        for r in conn.execute(
            "SELECT DISTINCT field FROM record_field WHERE target = ? AND key LIKE ? ORDER BY field",
            ("tongue", f"{category}\x1f%"),
        )
    ]
    assert fields == expected


def test_field_row_count_matches_expected(conn: sqlite3.Connection) -> None:
    """117 条 × 各自结构的字段数 = 484（实测值）。"""
    expected = sum(
        len(MODULES["tongue"].shape_for(category).required) * count
        for category, count in CATEGORY_COUNTS.items()
    )
    total = conn.execute(
        "SELECT COUNT(*) FROM record_field WHERE target = ?", ("tongue",)
    ).fetchone()[0]
    assert total == expected == 484


def test_no_empty_field_rows(conn: sqlite3.Connection) -> None:
    """按结构收窄后，舌诊不应存在 `is_empty=1` 的索引行。"""
    empties = conn.execute(
        "SELECT COUNT(*) FROM record_field WHERE target = ? AND is_empty = 1", ("tongue",)
    ).fetchone()[0]
    assert empties == 0


def test_fts_rows_cover_every_indexed_field(conn: sqlite3.Connection) -> None:
    """回归护栏：`multi` 结构的长文本曾被 `MAX_INDEXED_VALUE_CHARS` 连带挡在 FTS 之外。

    实测舌诊 `fields == fts_rows == 484`（1:1），所以「FTS 字段集合 == 索引字段集合」
    对每一行都成立；旧实现只放行 `scalar`，`multi` 字段会整批缺失。
    """
    field_rows = {
        r["field"]
        for r in conn.execute(
            "SELECT DISTINCT field FROM record_field WHERE target = ?", ("tongue",)
        )
    }
    fts_fields = {
        r["field"]
        for r in conn.execute(
            "SELECT DISTINCT field FROM record_field_fts WHERE target = ?", ("tongue",)
        )
    }
    assert fts_fields == field_rows

    total = conn.execute(
        "SELECT COUNT(*) FROM record_field_fts WHERE target = ?", ("tongue",)
    ).fetchone()[0]
    assert total == 484


def test_fts_search_matches_a_known_tongue_term(conn: sqlite3.Connection, built_index: Path) -> None:
    """≥3 字的中文查询在 trigram 分词器下可靠；2 字查询由 FTS 声明不可用（见 fuzzy）。"""
    from app.infra import fts

    with sqlite3.connect(built_index / ".index" / "index.sqlite3") as plain:
        matches = fts.match(plain, "tongue", "淡白舌")
    assert matches, "trigram 分词器对 ≥3 字查询应命中"
    assert all("\x1f" in key for key in matches)

    short = fts.match(plain, "tongue", "舌")
    assert short is None, "2 字以下查询必须声明 FTS 不可用，否则会静默漏报"


def test_multi_shape_fields_are_searchable(conn: sqlite3.Connection, built_index: Path) -> None:
    """舌诊的 `correspondence` 等多值字段也能被 FTS 检索到（按结构收窄后仍在列）。"""
    import json

    payload = json.loads((built_index / "tongue_diagnosis.json").read_text(encoding="utf-8"))
    needle = next(
        text[:4]
        for item in payload["tongue_region"]
        for text in [str(item["correspondence"])]
        if len(text) >= 4
    )

    from app.infra import fts

    with sqlite3.connect(built_index / ".index" / "index.sqlite3") as plain:
        matches = fts.match(plain, "tongue", needle, fields=["correspondence"])
    assert matches
    assert all(key.startswith("tongue_region\x1f") for key in matches)


def test_build_is_idempotent(built_index: Path) -> None:
    """重复构建必须得到同样的行数与同样的 key 集合（结构收窄逻辑稳定）。"""
    from app.services.context import ServiceContext

    ctx = ServiceContext(built_index)
    first = ctx.index.build(ctx.data_root, MODELS.values(), store=ctx.store, adapters=MODULES)
    assert first["datasets"]["tongue"]["records"] == TOTAL_RECORDS

    ctx.index.build(ctx.data_root, MODELS.values(), store=ctx.store, adapters=MODULES)
    with ctx.index.connect(ctx.data_root) as conn:
        rows = conn.execute("SELECT COUNT(*) FROM record WHERE target = 'tongue'").fetchone()[0]
        distinct = conn.execute(
            "SELECT COUNT(DISTINCT key) FROM record WHERE target = 'tongue'"
        ).fetchone()[0]
    assert rows == distinct == TOTAL_RECORDS


def test_pulse_still_intact_after_tongue_fix(conn: sqlite3.Connection) -> None:
    """舌诊修复不得回退脉诊：脉诊仍应 108 行 / 432 字段 / ordinal 1..108。"""
    assert conn.execute("SELECT COUNT(*) FROM record WHERE target = 'pulse'").fetchone()[0] == 108
    assert (
        conn.execute("SELECT COUNT(*) FROM record_field WHERE target = 'pulse'").fetchone()[0]
        == 432
    )
    top = conn.execute("SELECT MAX(ordinal) FROM record WHERE target = 'pulse'").fetchone()[0]
    assert top == 108


def test_index_keys_match_in_memory_keys(built_index: Path) -> None:
    """索引 key 集合必须与内存中 `locate_key` 的结果完全一致（无缺无多）。"""
    from app.services.context import ServiceContext

    ctx = ServiceContext(built_index)
    dataset = ctx.dataset("tongue")
    memory_keys = {
        dataset.adapter.locate_key(record, record.get(CATEGORY_FIELD))
        for record in dataset.records
    }
    assert len(memory_keys) == TOTAL_RECORDS

    with ctx.index.connect(ctx.data_root) as conn:
        index_keys = {
            row["key"]
            for row in conn.execute("SELECT key FROM record WHERE target = 'tongue'")
        }
    assert index_keys == memory_keys


def test_status_reports_up_to_date(built_index: Path) -> None:
    from app.services.context import ServiceContext

    ctx = ServiceContext(built_index)
    status = ctx.index_status()
    entry = status["datasets"]["tongue"] if isinstance(status, dict) else status.datasets["tongue"]
    assert entry["up_to_date"] is True
    assert entry["records"] == TOTAL_RECORDS


def _all_keys(root: Path) -> set[str]:
    with sqlite3.connect(root / ".index" / "index.sqlite3") as conn:
        return {row[0] for row in conn.execute("SELECT key FROM record WHERE target = 'tongue'")}


@pytest.fixture(scope="module")
def tongue_records(built_index: Path) -> list[dict]:
    """索引副本里的内存记录集合。

    `candidates` 要求提供它来做完整性校验：索引可能落后于数据文件，只信任索引
    行会漏命中，因此服务层总是传入内存全量记录。
    """
    from app.infra import tree as tree_mod

    model = MODELS["tongue"]
    raw = (built_index / model.filename).read_bytes()
    payload = tree_mod.refresh_from_bytes(model, raw)
    return [flat for _, flat in tree_mod.iter_flat(model, payload)]


def test_exists_candidates_handles_null(
    built_index: Path, tongue_records: list[dict]
) -> None:
    """回归护栏：`_exists_candidates` 曾把 `IS NULL` 硬编码忽略。

    按结构收窄后，字段在某分类下是「**没有行**」而非「`is_empty=1` 的行」，
    所以 `exists=false` 必须返回「该分类之外的全部 key」，而不是空集。
    """
    adapter = MODULES["tongue"]
    db = index_mod.IndexDb()

    absent, warnings = db.candidates(
        built_index,
        adapter,
        query_engine.parse_condition(
            {"kind": "leaf", "field": "region", "op": "exists", "value": False}
        ),
        all_records=tongue_records,
    )
    assert warnings == []
    assert absent is not None
    assert len(absent) == TOTAL_RECORDS - CATEGORY_COUNTS["tongue_region"]
    assert absent == {key for key in _all_keys(built_index) if not key.startswith("tongue_region\x1f")}

    present, _ = db.candidates(
        built_index,
        adapter,
        query_engine.parse_condition(
            {"kind": "leaf", "field": "region", "op": "exists", "value": True}
        ),
        all_records=tongue_records,
    )
    assert present is not None
    assert len(present) == CATEGORY_COUNTS["tongue_region"]
    assert present.isdisjoint(absent)
    assert present | absent == _all_keys(built_index)


def test_candidates_degrades_without_in_memory_records(
    built_index: Path, tongue_records: list[dict]
) -> None:
    """未提供内存记录集合时，候选集可能漏报 → 必须降级并告警。"""
    db = index_mod.IndexDb()
    cond = query_engine.parse_condition(
        {"kind": "leaf", "field": CATEGORY_FIELD, "op": "eq", "value": "tongue_color"}
    )
    keys, warnings = db.candidates(built_index, MODULES["tongue"], cond)
    assert keys is None
    assert any(W_INDEX_STALE in w for w in warnings)

    keys, warnings = db.candidates(
        built_index, MODULES["tongue"], cond, all_records=tongue_records
    )
    assert warnings == []
    expected = {
        MODULES["tongue"].locate_key(r, r[CATEGORY_FIELD])
        for r in tongue_records
        if r[CATEGORY_FIELD] == "tongue_color"
    }
    assert keys == expected


def test_text_fields_narrows_by_adapter() -> None:
    """`text_fields(adapter=…)` 必须按结构收窄，`pulse_text_fields` 是无 adapter 的兼容入口。"""
    model = MODELS["tongue"]
    adapter = MODULES["tongue"]
    declared = index_mod.text_fields(model)
    narrowed = index_mod.text_fields(model, adapter)
    assert index_mod.pulse_text_fields(model) == declared
    assert set(narrowed) <= set(declared)
    # 结构二的 `correspondence`、结构三的 `coating` 都是可检索字段。
    for field in ("feature", "correspondence", "coating", "mechanism"):
        assert field in narrowed, field


def test_replace_with_retry_returns_after_first_success(tmp_path: Path) -> None:
    """回归护栏：成功分支缺少 `return` 会把一次成功误报为 `FileNotFoundError`。

    复现条件正是「多轮循环」——`os.replace` 是移动语义，源路径在第一轮后即消失。
    """
    source = tmp_path / "a.tmp"
    target = tmp_path / "a.json"
    source.write_text("{}", encoding="utf-8")

    index_mod._replace_with_retry(source, target)

    assert target.read_text(encoding="utf-8") == "{}"
    assert not source.exists(), "成功一次后不应再尝试第二次"


def test_replace_with_retry_is_idempotent_across_repeats(tmp_path: Path) -> None:
    target = tmp_path / "meta.json"
    for index in range(12):
        source = tmp_path / f"{index}.tmp"
        source.write_text(str(index), encoding="utf-8")
        index_mod._replace_with_retry(source, target)
        assert target.read_text(encoding="utf-8") == str(index)
        assert not source.exists()


def test_meta_json_is_written_by_retry_helper(built_index: Path) -> None:
    """`_write_meta` 必须走重试助手，元数据文件才可读且无残留 `.tmp`。"""
    import json

    meta_path = built_index / ".index" / "meta.json"
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    assert payload["datasets"]["tongue"]["records"] == TOTAL_RECORDS
    assert not list(meta_path.parent.glob("*.tmp"))


def test_candidates_never_lose_true_hits(built_index: Path) -> None:
    """预筛只可能跳过错失、不可能改变语义（架构文档 §7.3）。"""
    from app.services.context import ServiceContext

    ctx = ServiceContext(built_index)
    dataset = ctx.dataset("tongue")
    adapter = dataset.adapter
    records = dataset.records

    trees = [
        {"kind": "leaf", "field": CATEGORY_FIELD, "op": "eq", "value": "coating_color"},
        {"kind": "leaf", "field": "type", "op": "contains", "value": "淡白舌"},
        {"kind": "leaf", "field": "feature", "op": "contains", "value": "舌体瘦薄"},
        {"kind": "leaf", "field": "significance", "op": "contains", "value": "气虚"},
        {
            "kind": "group",
            "logic": "AND",
            "children": [
                {"kind": "leaf", "field": CATEGORY_FIELD, "op": "eq", "value": "coating_color"},
                {"kind": "leaf", "field": "feature", "op": "contains", "value": "苔"},
            ],
        },
        {
            "kind": "group",
            "logic": "AND",
            "children": [
                {"kind": "leaf", "field": CATEGORY_FIELD, "op": "eq", "value": "tongue_region"},
                {"kind": "leaf", "field": "region", "op": "eq", "value": "舌尖"},
            ],
        },
    ]

    checked = 0
    for tree in trees:
        condition = query_engine.parse_condition(tree)
        truth = {
            adapter.locate_key(record, record.get(CATEGORY_FIELD))
            for record in records
            if query_engine.evaluate(condition, record)
        }
        keys, _ = ctx.index.candidates(ctx.data_root, adapter, condition, all_records=records)
        narrowed = truth if keys is None else {k for k in truth if k in keys}
        assert narrowed == truth, query_engine.describe(condition)
        checked += 1
    assert checked == len(trees)

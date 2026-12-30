"""中药真实数据体检（域层，不经过 HTTP）。

只读真实 `data/medicine.json`（不写回的副本），断言真实数据的既有特征：
397 条 / 397 唯一键 / **11 个字段全部 `empty=0`**——中药是全库唯一
「声明完整度 100% 且实测也 100%」的数据集（§4.1.4.4 增加功能第 ① 条）。

因此这里可以断言 `errors == 0 and warnings == 0`：这是全库最严格的数据集，
任何新增告警都意味着代码与附录 A.2 的受控词表发生漂移（缺陷 ㊳ 正是这种情况：
`理气药` 被真实数据与文档承认，却漏在 `MEDICINE_CATEGORIES` 里，导致 39 条误报）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain import validator
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES

pytestmark = pytest.mark.medicine

TARGET = "medicine"
TOTAL_RECORDS = 397
FILE_BYTES = 795_392

REQUIRED_FIELDS = (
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
)
#: `compare_fields` 排除主键 `name` 与集合字段 `categories`（后者走集合相似度分支）。
COMPARE_FIELDS = (
    "functions",
    "properties",
    "applications",
    "dosage",
    "precautions",
    "origin",
    "collection",
    "characteristics",
    "processing",
)
SET_FIELDS = ("categories",)

#: 真实数据的分类规模（与 `POST /api/maintenance/validate` 的 `categories` 一致）。
CATEGORY_MEMBERSHIPS = 823
CATEGORY_DISTINCT = 45
#: 附录 A.2 的 45 个细分值里，被真实数据引用到的最大 / 最小条数。
CATEGORY_MIN_PER_RECORD = 1
CATEGORY_MAX_PER_RECORD = 5

#: 域内基准：`categories` 里出现次数居前的值（用于回归护栏，非完备清单）。
TOP_CATEGORY = "清热药·清热解毒药"
TOP_CATEGORY_COUNT = 55
#: 缺陷 ㊳ 的回归护栏：真实数据与附录 A.2 都有、代码曾经漏掉的第 45 个值。
REGRESSION_CATEGORY = "理气药"
REGRESSION_CATEGORY_COUNT = 39
REGRESSION_CATEGORY_SAMPLES = ("三棱", "乌药", "九香虫")

#: `HerbLexicon` 覆盖率（§4.1.4.4 模块特有作用）在**分词口径**下的实测值。
#: 需求文档 §4.1.4.4 / §4.1.4.5 原先写 368 / 397 与 369 / 397（同一句话、两种口径），
#: 本次实测的分词口径给出 **380 / 397**（见 `test_lexicon_coverage_matches_documented_order`）。
#: 差异来自「先剥离剂量与炮制注记、再按标准名归一化」的分词步骤，以及方剂分词器的
#: 三处修复（㊷㊸㊽）；两份文档已同步改为 380，并记入《架构设计文档》附录 D 的 D42、D44。
LEXICON_DOCUMENTED_COVERAGE = 368  #: 旧文档值，仅留作「实测必须不低于它」的方向性护栏
LEXICON_SPLIT_COVERAGE = 380
#: 宽松子串口径（药名是否出现在任何 `composition` 文本里）——显著高于上面两个。
LEXICON_SUBSTRING_COVERAGE = 384


def _read_records(real_data_root: Path, target: str) -> list[dict]:
    from app.infra import tree as tree_mod

    model = MODELS[target]
    raw = (real_data_root / model.filename).read_bytes()
    payload = tree_mod.refresh_from_bytes(model, raw)
    return [flat for _, flat in tree_mod.iter_flat(model, payload)]


@pytest.fixture(scope="module")
def records(real_data_root: Path) -> list[dict]:
    """只从真实数据目录读一次，全部断言基于内存副本。"""
    return _read_records(real_data_root, TARGET)


@pytest.fixture(scope="module")
def formulas(real_data_root: Path) -> list[dict]:
    """方剂全量——`HerbLexicon` 的引用侧。24,968 条约 36 MB，只读一次。"""
    return _read_records(real_data_root, "formula")


def test_real_file_shape(real_data_root: Path, records: list[dict]) -> None:
    """顶层数组、795 392 字节、11 个字段名与顺序与模型声明一致。"""
    model = MODELS[TARGET]
    raw = (real_data_root / model.filename).read_bytes()
    assert len(raw) == FILE_BYTES
    assert model.top_level == "array"
    assert model.unique_key == "name"
    assert model.record_count == TOTAL_RECORDS
    assert len(records) == TOTAL_RECORDS
    # 中药单层定位、无分类轴：合成字段恒为 `None`。
    assert {r.get(CATEGORY_FIELD) for r in records} == {None}
    for record in records:
        assert set(record) - {CATEGORY_FIELD} == set(model.field_names)
        assert list(record) == list(model.field_names), "键顺序即写回顺序（§7.2）"


def test_every_record_has_the_unique_key(records: list[dict]) -> None:
    keys = [r["name"] for r in records]
    assert len(keys) == TOTAL_RECORDS
    assert len(set(keys)) == TOTAL_RECORDS, "药名必须全局唯一"
    assert all(key.strip() for key in keys), "药名不得为空或纯空白"


def test_adapter_declares_medicine_metadata() -> None:
    """单结构「统一结构」；11 项必填、9 项对比字段、1 个集合字段、无分类轴。"""
    adapter = MODULES[TARGET]
    assert len(adapter.shapes) == 1
    shape = adapter.shape_for(None)
    assert shape is not None
    assert shape.shape_id == "统一结构"
    assert shape.applies_to == ()
    assert shape.key_field == "name"
    assert shape.required == REQUIRED_FIELDS
    assert shape.compare_fields == COMPARE_FIELDS

    assert adapter.locate == "single"
    assert adapter.set_fields == SET_FIELDS
    assert adapter.primary_set_field is None, "只有一个集合字段，无需默认值"
    assert adapter.class_fields == ()
    assert adapter.category_axis is None
    assert adapter.reference_fields == {}
    assert adapter.status == "stable"
    assert adapter.pending == ()
    assert adapter.module_specific == ("方剂药味归一化的标准名基准",)
    assert adapter.label_of("categories", None) == "分类（多值）"
    # 未在 `label_map` 里声明的字段回落到模型里的中文标签。
    assert adapter.label_of("name", None) == "药名"
    assert adapter.label_of("functions", None) == "功效"


def test_validate_dataset_reports_only_real_gaps(records: list[dict]) -> None:
    """真实数据必须零错误零告警通过整份体检（全库唯一如此的数据集）。

    这也是缺陷 ㊳ 的护栏：漏掉 `理气药` 时这里会变成 39 条 `W_ENUM_UNKNOWN`。
    """
    issues, stats = validator.validate_dataset(MODELS[TARGET], MODULES[TARGET], records)

    assert stats == {
        "target": TARGET,
        "records": TOTAL_RECORDS,
        "errors": 0,
        "warnings": 0,
        "categories": {"": TOTAL_RECORDS},
        "empty_fields": {},
    }
    assert issues == []


def test_categories_enum_matches_the_real_data(records: list[dict]) -> None:
    """缺陷 ㊳ 的回归护栏：受控词表必须与真实数据、附录 A.2 三方一致（45 值）。

    修复前 `MEDICINE_CATEGORIES` 只有 44 个值，缺 `理气药`——而真实数据有 39 条
    记录用它、需求文档 A.2 也列了它。`validate_enums` 是**软校验**（放行但告警），
    因此漏值不会拦下写入，只会污染 `POST /api/maintenance/validate` 的结果。
    """
    from app.domain.resources.enums import ENUM_SETS, MEDICINE_CATEGORIES

    assert isinstance(MEDICINE_CATEGORIES, frozenset)
    assert len(MEDICINE_CATEGORIES) == CATEGORY_DISTINCT
    assert ENUM_SETS["medicine_categories"] is MEDICINE_CATEGORIES
    assert REGRESSION_CATEGORY in MEDICINE_CATEGORIES

    used = {member for r in records for member in (r.get("categories") or [])}
    assert len(used) == CATEGORY_DISTINCT
    assert used == set(MEDICINE_CATEGORIES), "枚举既不能漏值，也不该有多余值"
    assert sum(len(r.get("categories") or []) for r in records) == CATEGORY_MEMBERSHIPS


def test_category_distribution_matches_baseline(records: list[dict]) -> None:
    """分类分布基线：每味药 1~5 个分类，榜首与「理气药」条数固定。"""
    sizes = [len(r.get("categories") or []) for r in records]
    assert min(sizes) == CATEGORY_MIN_PER_RECORD
    assert max(sizes) == CATEGORY_MAX_PER_RECORD
    assert all(size >= 1 for size in sizes), "`categories` 是必填集合字段，不允许空数组"

    counts: dict[str, int] = {}
    for record in records:
        for member in record.get("categories") or []:
            counts[member] = counts.get(member, 0) + 1
    assert counts[TOP_CATEGORY] == TOP_CATEGORY_COUNT
    assert counts[REGRESSION_CATEGORY] == REGRESSION_CATEGORY_COUNT

    holders = [r["name"] for r in records if REGRESSION_CATEGORY in (r.get("categories") or [])]
    assert len(holders) == REGRESSION_CATEGORY_COUNT
    for sample in REGRESSION_CATEGORY_SAMPLES:
        assert sample in holders


def test_every_scalar_field_is_fully_populated(records: list[dict]) -> None:
    """10 个标量字段逐字非空——文档声称 397/397 完整度，这里逐条核验。"""
    for record in records:
        for field in REQUIRED_FIELDS:
            assert not validator.is_empty(record[field]), f"{record['name']}.{field} 为空"


def test_set_membership_matches_enum_sets(records: list[dict]) -> None:
    """`categories` 的每个成员都必须落在受控词表里，否则集合归属对比会失真。"""
    from app.domain.resources.enums import ENUM_SETS

    allowed = ENUM_SETS["medicine_categories"]
    assert isinstance(allowed, frozenset)
    for record in records:
        for member in record.get("categories") or []:
            assert member in allowed, f"{record['name']} 的 categories 含非法值 {member}"
        # 同一条记录内分类不得重复（集合语义）。
        members = record.get("categories") or []
        assert len(members) == len(set(members))


def test_lexicon_is_built_from_the_medicine_names(real_data_root: Path, records: list[dict]) -> None:
    """`HerbLexicon` 是方剂药味归一化的标准名基准，词表规模必须等于 397。"""
    from app.domain.composition import HerbLexicon

    lexicon = HerbLexicon.from_medicine_file(real_data_root / MODELS[TARGET].filename)
    assert len(lexicon) == TOTAL_RECORDS
    assert lexicon.names == {r["name"] for r in records}
    # 最长优先：`炙甘草` 必须归一到 `甘草` 而不是被截断。
    assert lexicon.match("炙甘草") == "甘草"
    assert lexicon.match("桂枝三两") == "桂枝"
    assert lexicon.match("完全未知的片段") is None
    # 缺陷 ㊶ 的回归护栏：等长候选时的归属必须与**进程哈希种子**无关。
    # 修复前 `_by_length` 只按长度排序，等长部分沿用 `set` 的迭代顺序，
    # 因此方剂药味归一化的覆盖率会在不同进程间于 380~383 之间抖动。
    assert lexicon.match("生地黄") == "生地黄", "整体命中优先于片段命中"
    assert lexicon.match("半生地黄") == "生地黄", "等长候选按名称升序，故先命中 `生地黄`"


def test_match_order_is_independent_of_hash_seed() -> None:
    """㊶ 的机械护栏：等长药名的匹配顺序必须完全由名称决定，不依赖 `set` 迭代顺序。"""
    from app.domain.composition import HerbLexicon

    given = ("生地黄", "生地", "地黄")
    from_list = HerbLexicon(names=given)
    from_set = HerbLexicon(names=set(given))
    assert from_list._by_length == ["生地黄", "地黄", "生地"], "先长度降序、同长按名称升序"
    assert from_set._by_length == from_list._by_length
    assert from_list.match("生地") == "生地"
    assert from_list.match("半生地黄") == "生地黄", "同长按名称升序，故先撞到 `生地黄`"
    assert from_list.match("生") is None


def test_lexicon_coverage_matches_documented_order(
    real_data_root: Path, records: list[dict], formulas: list[dict]
) -> None:
    """药名基准的实际利用率：三种口径的实测值，用来钉住文档与实现的差异。

    - **分词口径**（`split_herbs` + `lexicon.match`）：380 / 397；
    - 需求文档 §4.1.4.4 / §4.1.4.5 原先写 **368 / 397** 与 **369 / 397**（差 12 / 11，属口径漂移）；
    - 宽松子串口径（药名是否出现在任何 `composition` 文本里）：384 / 397。

    三个值都合理但不可混用。这里的断言只钉住**当前实现的实测值**，避免后续
    改动悄悄改变基准而不被发现。
    """
    from app.domain.composition import HerbLexicon, split_herbs

    lexicon = HerbLexicon.from_medicine_file(real_data_root / MODELS[TARGET].filename)
    blob = "\n".join(str(f.get("composition") or "") for f in formulas)
    substring = sum(1 for name in lexicon.names if name in blob)
    assert substring == LEXICON_SUBSTRING_COVERAGE, "宽松子串口径（仅参考，文档未采用）"

    members: set[str] = set()
    for formula in formulas:
        text = str(formula.get("composition") or "")
        if text:
            members.update(split_herbs(text, lexicon).members)
    coverage = len(members & lexicon.names)
    assert coverage == LEXICON_SPLIT_COVERAGE, "分词口径：方剂药味归一化后命中的中药名数"
    assert coverage >= LEXICON_DOCUMENTED_COVERAGE, (
        "旧文档值 368 与实测 380 相差 12 —— 口径漂移，两份文档已同步为 380（附录 D 的 D42、D44）"
    )
    assert coverage <= substring
    # 归一化确实收敛：成员名全部是中药名，不残留剂量或炮制注记。
    assert members <= lexicon.names


def test_medicine_layout_is_tab_crlf_without_trailing_newline(real_data_root: Path) -> None:
    """中药的排版声明：Tab 缩进 + CRLF + 无末尾换行（§7.2）。

    `test_layout_roundtrip.py` 已做逐字节还原，这里只钉住**中药特有**的声明，
    以及「缩进确实是 Tab」这一事实（否则模板派生的排版会被误判为通过）。
    """
    from app.infra import layout as layout_mod

    model = MODELS[TARGET]
    raw = (real_data_root / model.filename).read_bytes()
    described = layout_mod.describe(model.layout)
    assert described["compact"] is False
    assert described["indent"] == "\t"
    assert described["indent_label"] == "Tab"
    assert described["newline"] == "CRLF"
    assert described["trailing_newline"] is False
    assert described["encoding"] == "utf-8"
    assert described["bom"] is False

    assert raw.startswith(b"[\r\n")
    assert not raw.startswith(b"\xef\xbb\xbf"), "不得带 BOM"
    assert b"\n" not in raw.replace(b"\r\n", b""), "不得出现裸 LF"
    assert not raw.endswith(b"\n")
    assert b"\\u" not in raw, "中文不得被转义为 \\uXXXX"

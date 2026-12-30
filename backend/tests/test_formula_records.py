"""方剂真实数据体检（域层，不经过 HTTP）。

只读真实 `data/formula.json`（不写回的副本），断言真实数据的既有特征：
24 968 条 / 12 字段 / 紧凑单行（无缩进、无空格、无末尾换行）。

方剂是全库**结构最宽松**的数据集之一（`status="watch"`）：`category` /
`source_book` / `functions` 三项非空只有 567/24 968（2.27%），因此这里把
**声明完整度与实测空值数逐项对齐**作为基线，而不是要求零错误——真实数据的
67 条 `E_MISSING_FIELD` 是已达成的既成事实（§3.1），不是代码缺陷。

方剂也是全库**唯一**「集合字段是标量文本、必须先分词归一化」的模块
（`composition`），因此本文件还钉住 `domain/composition.py` 的解析口径。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.domain import composition, validator
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES

pytestmark = pytest.mark.formula

TARGET = "formula"
TOTAL_RECORDS = 24968
FILE_BYTES = 35_749_619
FILE_SHA256 = "90381ce48c0756cc930b071bac0e3d4c9a50fdbd5ff4898ab705c01e4271b0c7"

#: 键顺序即写回顺序（§7.2）；任何顺序漂移都会产生全量 diff。
FIELD_NAMES = (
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
)
REQUIRED_FIELDS = ("formula_name", "composition", "indications", "formula_analysis")
#: `compare_fields` 排除主键 `formula_name` 与别名数组 `alias_names`。
COMPARE_FIELDS = (
    "composition",
    "indications",
    "formula_analysis",
    "preparation_method",
    "dosage_administration",
    "precautions",
    "source_book",
    "functions",
)
SET_FIELDS = ("composition",)

#: 实测空值数——与 `FieldSpec.completeness` **逐项相等**（声明即事实）。
EMPTY_FIELDS = {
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

#: 真实数据的分类规模（与 `POST /api/maintenance/validate` 的 `categories` 一致）。
CATEGORY_DISTINCT = 64
CATEGORY_TOP = {
    "祛湿剂·清热祛湿": 37,
    "清热剂·清热解毒": 31,
    "解表剂·辛温解表": 31,
    "理血剂·活血祛瘀": 30,
    "补益剂·滋阴": 28,
    "理气剂·行气": 23,
}
#: `source_book` 的自由文本分布（100 个不同值），前三名用于发现成批漏解析。
SOURCE_BOOK_DISTINCT = 100
SOURCE_BOOK_TOP = {"《金匮要略》": 139, "《伤寒论》": 106, "《温病条辨》": 60}
ALIAS_NON_EMPTY = 17
ALIAS_SAMPLE = "局方至宝散"

#: 整库体检：67 条错误全部是「必填字段为空」，且只在两个字段上。
DATASET_ERRORS = 67
DATASET_ERROR_RECORDS = {"composition": 61, "indications": 6}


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
def lexicon(real_data_root: Path) -> composition.HerbLexicon:
    """中药标准名词典——方剂药味的归一化基准（§4.1.4.4）。"""
    return composition.HerbLexicon.from_medicine_file(real_data_root / "medicine.json")


@pytest.fixture(scope="module")
def parsed(records: list[dict], lexicon: composition.HerbLexicon) -> list[composition.ParsedComposition]:
    """全量组成文本的解析结果（24 968 条，只算一次）。"""
    return [
        composition.split_herbs(str(record.get("composition") or ""), lexicon)
        for record in records
    ]


def test_real_file_shape(real_data_root: Path, records: list[dict]) -> None:
    """顶层数组、35 749 619 字节、12 个字段名与顺序与模型声明一致。

    方剂是「紧凑单行」排版：整个 36 MB 文件里没有换行、Tab 或空格——若写回时
    带上缩进或末尾换行，会产生全量 diff（§7.2）。
    """
    model = MODELS[TARGET]
    raw = (real_data_root / model.filename).read_bytes()
    assert len(raw) == FILE_BYTES
    assert hashlib.sha256(raw).hexdigest() == FILE_SHA256, "真实数据被改写"
    assert model.top_level == "array"
    assert model.unique_key == "formula_name"
    assert model.record_count == TOTAL_RECORDS
    assert model.field_names == FIELD_NAMES
    assert model.layout.compact is True
    assert model.layout.trailing_newline is False

    assert raw.count(b"\n") == 0
    assert raw.count(b"\r") == 0
    assert raw.count(b"\t") == 0
    assert raw.count(b" ") == 0
    assert raw[:1] == b"[" and raw[-1:] == b"]"

    assert len(records) == TOTAL_RECORDS
    # 单层定位、无分类轴：合成字段恒为 `None`。
    assert {r.get(CATEGORY_FIELD) for r in records} == {None}
    for record in records:
        assert list(record) == list(FIELD_NAMES), "键顺序即写回顺序（§7.2）"


def test_every_record_has_the_unique_key(records: list[dict]) -> None:
    keys = [r["formula_name"] for r in records]
    assert len(keys) == TOTAL_RECORDS
    assert len(set(keys)) == TOTAL_RECORDS, "方剂名必须全局唯一"
    assert all(str(key).strip() for key in keys), "方剂名不得为空或纯空白"


def test_adapter_declares_formula_metadata() -> None:
    """单结构「统一结构」；4 项必填、8 项对比字段、1 个集合字段、无分类轴。

    `status="watch"` 与 `pending` 是方剂特有的：分类轴缺失导致查询命中率低，
    必须在文档里标注覆盖率（§4.1.4.5 待决事项 ①）。
    """
    adapter = MODULES[TARGET]
    assert len(adapter.shapes) == 1
    shape = adapter.shape_for(None)
    assert shape is not None
    assert shape.shape_id == "统一结构"
    assert shape.applies_to == ()
    assert shape.key_field == "formula_name"
    assert shape.required == REQUIRED_FIELDS
    assert shape.compare_fields == COMPARE_FIELDS
    assert adapter.compare_fields == COMPARE_FIELDS

    assert adapter.locate == "single"
    assert adapter.set_fields == SET_FIELDS
    assert adapter.primary_set_field is None, "只有一个集合字段，无需默认值"
    assert adapter.class_fields == ()
    assert adapter.category_axis is None, "方剂没有分类分区轴"
    assert adapter.reference_fields == {}
    assert adapter.set_labels_map == {}
    assert adapter.set_labels() == {}
    assert adapter.status == "watch"
    assert adapter.module_specific == ("唯一需要「分词 → 归一化」前置步骤的集合字段",)
    assert len(adapter.pending) == 1
    assert "567" in adapter.pending[0]
    assert adapter.label_of("composition", None) == "组成（需分词归一化）"
    # 未在 `label_map` 里声明的字段回落到模型里的中文标签。
    assert adapter.label_of("formula_name", None) == "方剂名称"
    assert adapter.label_of("alias_names", None) == "别名"


def test_declared_completeness_equals_measured_empties(records: list[dict]) -> None:
    """12 个字段的**声明完整度**必须与实测空值数逐项互补（声明即事实）。

    这是方剂最重要的基线：`category` / `source_book` / `functions` 三项都只有
    567 条非空（2.27%），若实现把「非空」算错，查询覆盖率提示就会失真。
    """
    model = MODELS[TARGET]
    measured: dict[str, int] = {}
    for name in FIELD_NAMES:
        empty = sum(1 for r in records if _is_empty(r.get(name)))
        measured[name] = empty
        spec = model.spec(name)
        assert spec is not None
        assert spec.completeness == TOTAL_RECORDS - empty, f"{name} 的声明完整度与实际不符"

    assert {k: v for k, v in measured.items() if v} == EMPTY_FIELDS
    # 必填字段里只有 `composition` / `indications` 存在空值——对应下面的 67 条错误。
    assert measured["formula_name"] == 0
    assert measured["formula_analysis"] == 0
    assert measured["precautions"] == 0


def test_validate_dataset_reports_only_real_gaps(records: list[dict]) -> None:
    """整库体检查：67 条错误、0 条告警，全部是「必填字段为空」。

    67 = `composition` 61 + `indications` 6，与上面的空值表一致。任何新增告警都
    意味着受控词表漂移（`category` 有 64 个值，若 `FORMULA_CATEGORY` 漏值，
    567 条会成批产生 `W_ENUM_UNKNOWN`）。
    """
    issues, stats = validator.validate_dataset(MODELS[TARGET], MODULES[TARGET], records)

    assert stats["target"] == TARGET
    assert stats["records"] == TOTAL_RECORDS
    assert stats["errors"] == DATASET_ERRORS
    assert stats["warnings"] == 0
    assert stats["categories"] == {"": TOTAL_RECORDS}
    assert stats["empty_fields"] == EMPTY_FIELDS

    assert len(issues) == DATASET_ERRORS
    assert {i.code for i in issues} == {"E_MISSING_FIELD"}
    assert {i.category for i in issues} == {"error"}
    counts: dict[str, int] = {}
    for issue in issues:
        counts[issue.field] = counts.get(issue.field, 0) + 1
    assert counts == DATASET_ERROR_RECORDS


def test_category_enum_matches_the_real_data(records: list[dict]) -> None:
    """受控词表必须与真实数据、附录 A.1 三方一致（64 值，双向无差）。"""
    from app.domain.resources.enums import ENUM_SETS, FORMULA_CATEGORY

    assert isinstance(FORMULA_CATEGORY, frozenset)
    assert len(FORMULA_CATEGORY) == CATEGORY_DISTINCT
    assert ENUM_SETS["formula_category"] is FORMULA_CATEGORY

    used = {r["category"] for r in records if r.get("category")}
    assert len(used) == CATEGORY_DISTINCT
    assert used == set(FORMULA_CATEGORY), "枚举既不能漏值，也不该有多余值"


def test_category_distribution_matches_baseline(records: list[dict]) -> None:
    """分类分布基线：前六名的条数固定（用于发现成批漏排或解析漂移）。"""
    counts: dict[str, int] = {}
    for record in records:
        category = record.get("category")
        if category:
            counts[category] = counts.get(category, 0) + 1
    for name, expected in CATEGORY_TOP.items():
        assert counts.get(name) == expected, f"{name} 的条数偏离基线"


def test_source_book_and_alias_baselines(records: list[dict]) -> None:
    """自由文本与别名数组的基线：`source_book` 100 个值，`alias_names` 17 条非空。"""
    books = [r["source_book"] for r in records if r.get("source_book")]
    assert len(books) == TOTAL_RECORDS - EMPTY_FIELDS["source_book"]
    assert len(set(books)) == SOURCE_BOOK_DISTINCT

    book_counts: dict[str, int] = {}
    for book in books:
        book_counts[book] = book_counts.get(book, 0) + 1
    for name, expected in SOURCE_BOOK_TOP.items():
        assert book_counts.get(name) == expected

    aliases = [r["alias_names"] for r in records if r.get("alias_names")]
    assert len(aliases) == ALIAS_NON_EMPTY
    assert all(isinstance(value, list) and value for value in aliases)
    assert any(ALIAS_SAMPLE in value for value in aliases)


# ---------------------------------------------------------------------------
# 组成分词与归一化（domain/composition.py）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def scripted() -> composition.HerbLexicon:
    """手工词典：把断言与真实 `medicine.json` 的变化解耦。"""
    return composition.HerbLexicon(names=["桂枝", "甘草", "生姜", "大枣", "麻黄", "杏仁"])


def test_normalize_dose_folds_fullwidth_and_chinese_numerals() -> None:
    """`甘草１` → `甘草1`；`一二三` → `3`（全角与中文数字都要归一化）。"""
    assert composition.normalize_dose("甘草１") == "甘草1"
    assert composition.normalize_dose("一二三") == "3"
    assert composition.normalize_dose("三两") == "3两"


def test_dose_pattern_peels_the_dose_off_but_keeps_the_name() -> None:
    """`_DOSE` 必须惰性匹配药名，否则量词本身会被吞进 `name`。

    服药名后置量词：`四物汤` 整体是药名（`dose=None`），`桂枝三两` 必须剥成
    `name=桂枝`、`dose=三两`。贪婪匹配下 `三两` 会得到 `name=三两`，剂量剥离失效。
    """
    assert composition._DOSE.match("四物汤").groupdict() == {"name": "四物汤", "dose": None}
    assert composition._DOSE.match("桂枝三两").groupdict() == {"name": "桂枝", "dose": "三两"}
    assert composition._DOSE.match("大枣十二枚").groupdict() == {"name": "大枣", "dose": "十二枚"}


def test_bare_dose_fragments_are_silently_dropped(scripted: composition.HerbLexicon) -> None:
    """缺陷 ㊷ 的回归护栏：裸剂量（`三两`、`半两`、`1钱`）不得计入 `unparsed`。

    计入 `unparsed` 会系统性拉低 `coverage`，把**本可正确解析**的方剂误判为降级
    （`degraded`），从而在对比里伪装成「无共同药味」。
    """
    for fragment in ("三两", "半两", "1钱", "各半两", "各等分", "1两半"):
        assert composition._DOSE_ONLY.match(fragment), f"{fragment} 未被识别为裸剂量"

        # 含中文数字的**真实药名**不得被误判成剂量注记——但 `百合`/`百部` 的形状确实
        # 与「空数字 + 量词」同构（`百`+`合`、`百`+`部`？`部` 不是量词所以不命中），
        # 因此 `split_herbs` 必须**先查词典再判裸剂量**（见下一个用例）。
        for herb in ("三七", "五味子", "五倍子", "三棱", "千年健"):
            assert not composition._DOSE_ONLY.match(herb), f"{herb} 是药名，不是剂量"

    parsed = composition.split_herbs("三两 半两 1钱", scripted)
    assert parsed.members == []
    assert parsed.unparsed == [], "裸剂量是药名注记，不是「未能解析的药味」"
    assert parsed.degraded is True


def test_split_herbs_peels_dose_and_preparation_notes(scripted: composition.HerbLexicon) -> None:
    """炮制注记与剂量都要剥离；未收录的药名进 `unparsed` 而不是凭空造名。"""
    parsed = composition.split_herbs(
        "桂枝（去皮）三两，芍药三两，甘草（炙）二两", scripted
    )
    assert parsed.members == ["桂枝", "甘草"]
    assert parsed.unparsed == ["芍药三两"], "`芍药` 不在手工词典里"
    assert parsed.coverage == pytest.approx(2 / 3, abs=1e-6)
    assert parsed.degraded is False

    # `各等分` 是剂量注记，必须静默丢弃：它既不是药名，也不该拉低 `coverage`。
    equals = composition.split_herbs("当归 川芎 白芍 熟干地黄 各等分", scripted)
    assert equals.unparsed == ["当归", "川芎", "白芍", "熟干地黄"]


def test_herb_names_containing_chinese_numerals_survive_normalization(
    lexicon: composition.HerbLexicon,
) -> None:
    """缺陷 ㊸ 的回归护栏：药名可能**自带**中文数字，先按原样匹配再退回归一化。

    `normalize_dose("三七")` → `7`、`normalize_dose("五味子")` → `5味子`、
    `normalize_dose("百部")` → `100部`——若只用归一化后的 token 去查词典，
    这 12 个标准药名永远识别不出（真实数据里出现 439 次）。

    其中 `百合` → `100合` 既可能被 `_DOSE_ONLY` 当成裸剂量**直接丢弃**（`百` 是数字、
    `合` 是量词），所以词典匹配必须排在裸剂量判定之前（缺陷 ㊽）。
    """
    numeral_names = (
        "三七", "三棱", "九香虫", "五倍子", "五加皮", "五味子",
        "五灵脂", "刺五加", "千年健", "千金子", "百合", "百部",
    )
    for name in numeral_names:
        assert name in lexicon.names, f"{name} 必须在中药品典里"
        assert composition.normalize_dose(name) != name, f"{name} 是 ㊸ 的触发场景"
        parsed = composition.split_herbs(name, lexicon)
        assert parsed.members == [name], f"{name} 未被识别为药味"
        assert parsed.unparsed == []
        assert parsed.degraded is False

    # 更严苛的形状：剂量与药名写在一起，药名仍须幸存。
    assert composition.split_herbs("百合三两", lexicon).members == ["百合"]
    assert composition.split_herbs("三七二钱", lexicon).members == ["三七"]


def test_full_composition_parsing_baseline(
    parsed: list[composition.ParsedComposition], lexicon: composition.HerbLexicon
) -> None:
    """24 968 条组成的解析基线：成员数、未解析片段的规模与降级比例。

    降级 4 389 条（`low_coverage` 2 198 + `no_members` 2 191）——对比功能必须显式
    标注这些条目，不得伪装成「无共同药味」（§4.1.4.5 对比功能第 ⑤ 条）。
    """
    members = [m for item in parsed for m in item.members]
    unparsed = [u for item in parsed for u in item.unparsed]
    assert len(members) == 111_675
    assert len(unparsed) == 46_463

    distinct = set(members)
    assert len(distinct) == 380
    assert distinct <= lexicon.names, "归一化后必须全部是中药标准名（不残留剂量或注记）"

    empty_members = sum(1 for item in parsed if not item.members)
    low_coverage = sum(1 for item in parsed if item.members and item.coverage < 0.5)
    assert empty_members == 2_191
    assert low_coverage == 2_198
    assert empty_members + low_coverage == 4_389
    assert sum(1 for item in parsed if item.degraded) == 4_389

    counts: dict[str, int] = {}
    for member in members:
        counts[member] = counts.get(member, 0) + 1
    assert counts["甘草"] == 6151, "榜首药味用于发现分词口径的成批漂移"
    assert counts["当归"] == 4079


def test_lexicon_substring_coverage_is_the_upper_bound(
    records: list[dict], lexicon: composition.HerbLexicon
) -> None:
    """宽松子串口径（384/397）是分词口径（380/397）的上界，两者不可混用。

    需求文档 §4.1.4.4 写的是 368/397——差异来自「剥剂量 + 去炮制注记 + 按标准名
    归一化」的分词步骤，已记入《架构设计文档》附录 D。
    """
    blob = "\n".join(str(record.get("composition") or "") for record in records)
    substring = sum(1 for name in lexicon.names if name in blob)
    assert substring == 384
    assert len(lexicon) == 397


def test_unparsed_is_dominated_by_aliases_not_by_dose_noise(
    parsed: list[composition.ParsedComposition],
) -> None:
    """未解析片段的榜首必须是**真实异名 / 缩写**，而不是剂量或炮制注记。

    `medicine.json` 没有别名 / 异名字段（11 个字段全部是正文属性），因此词典无法
    消解 `黄耆`（黄芪）、`麦门冬`（麦冬）、`生地` 这类写法——这是数据层的已知
    缺口，不是分词器的缺陷。修复 ㊷ 前榜首是 `1两5钱` 之类的裸剂量，说明当时
    `unparsed` 被注记噪声主导。
    """
    unparsed = [u for item in parsed for u in item.unparsed]
    counts: dict[str, int] = {}
    for fragment in unparsed:
        counts[fragment] = counts.get(fragment, 0) + 1
    assert len(counts) == 21_765

    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
    assert top[0][0] == "黄耆" and top[0][1] == 451
    assert {name for name, _ in top} == {"黄耆", "杏仁", "麦门冬", "桂", "芍药", "生地"}
    # 榜首不得再出现剂量片段：裸剂量注记必须已被静默丢弃（缺陷 ㊷）。
    assert not any(composition._DOSE_ONLY.match(fragment) for fragment in counts)


def test_set_members_degrades_to_empty_instead_of_fake_intersection() -> None:
    """`set_members` 是给 `differ` 用的抽取器：降级时返回空列表（显式降级）。

    返回空列表会让 `similarity_between` 走 `set_degraded` 分支并标注原因；
    若返回半个集合，就会出现「只有 1 个药味可解析，于是被判为完全不同」的假阴性。
    """
    lexicon = composition.HerbLexicon(names=["桂枝", "芍药", "甘草"])
    assert composition.set_members("桂枝三两，芍药三两，甘草二两", lexicon) == [
        "桂枝",
        "芍药",
        "甘草",
    ]
    assert composition.set_members("三两 半两 1钱", lexicon) == []
    # 覆盖率 0.4 < 0.5 → 降级。
    assert composition.set_members("桂枝三两 未知药一 未知药二 未知药三", lexicon) == []

    extractor = composition.make_member_extractor(lexicon)
    assert extractor("桂枝三两，甘草二两") == ["桂枝", "甘草"]


def _is_empty(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) == 0
    return False

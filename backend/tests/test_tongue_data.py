"""舌诊数据外观与结构基线（知识文件是**唯一多元素结构**的数据集）。

断言源自对 `data/tongue_diagnosis.json` 的实测（54,604 字节 / 11 分类 / 117 条）：

- 分类顺序与 `ModuleAdapter.category_axis.ordered` 完全一致；
- 11 个分类的键集合只有 **4 种**，且与 `ElementShape` 一一对应；
- 分类计数 11/7/16/11/9/9/6/18/18/7/5 = 117；
- `literature_sources` 与脉诊的 10 个分类**键集合相同**。

这些断言是索引层「按结构收窄字段」与写回顺序的前置事实。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.tongue

#: 分类 → 条目数（实测）。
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

#: 文件外观基线（逐字节）。
TONGUE_SHA256 = "1950cf19bf5d959a0d8e70c2585681836e7723cb7d3ed9b75bcb5fb5aa274d95"
TONGUE_BYTES = 54_604

#: 分类 → 元素结构的键集合（实测的 4 种结构）。
STRUCTURE_ONE = frozenset({"type", "feature", "significance", "pathogenesis"})
STRUCTURE_TWO = frozenset({"region", "correspondence", "significance", "pathogenesis"})
STRUCTURE_THREE = frozenset(
    {"type", "tongue_body", "coating", "significance", "pathogenesis"}
)
STRUCTURE_LITERATURE = frozenset({"name", "characte", "indications", "mechanism"})

SHAPE_ONE_CATEGORIES = (
    "normal_tongue",
    "tongue_color",
    "tongue_shape",
    "tongue_movement",
    "sublingual_veins",
    "coating_nature",
    "coating_color",
    "tongue_method",
)


@pytest.fixture
def payload(real_data_root: Path) -> dict:
    return json.loads((real_data_root / "tongue_diagnosis.json").read_text(encoding="utf-8"))


def test_file_appearance(payload: dict, real_data_root: Path) -> None:
    """定位 / 实测校验的字段名与结构顺序必须与实际数据一致。"""
    assert tuple(payload.keys()) == (
        "normal_tongue",
        "tongue_region",
        "tongue_combination",
        "tongue_color",
        "tongue_shape",
        "tongue_movement",
        "sublingual_veins",
        "coating_nature",
        "coating_color",
        "tongue_method",
        "literature_sources",
    )
    assert sum(len(items) for items in payload.values()) == TOTAL_RECORDS
    assert {k: len(v) for k, v in payload.items()} == CATEGORY_COUNTS


def test_category_axis_matches_file_order() -> None:
    from app.domain.modules import MODULES

    axis = MODULES["tongue"].category_axis
    assert axis is not None
    assert axis.field == "_category"
    assert tuple(CATEGORY_COUNTS) == axis.ordered
    assert set(axis.labels) == set(CATEGORY_COUNTS)


def test_four_element_shapes_cover_all_categories() -> None:
    """11 个分类必须被 4 个结构完整覆盖，且没有分类落在两个结构里。"""
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    assert [s.shape_id for s in adapter.shapes] == ["结构一", "结构二", "结构三", "文献出处"]

    covered: list[str] = []
    for shape in adapter.shapes:
        covered.extend(shape.applies_to)
    assert sorted(covered) == sorted(CATEGORY_COUNTS)

    assert adapter.shape_for("normal_tongue").shape_id == "结构一"
    assert adapter.shape_for("tongue_region").shape_id == "结构二"
    assert adapter.shape_for("tongue_combination").shape_id == "结构三"
    assert adapter.shape_for("literature_sources").shape_id == "文献出处"


def test_shape_field_sets_match_real_keys(payload: dict) -> None:
    """`ElementShape.required` 就是该分类条目的**全部**键（实测无多余、无缺失）。"""
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    expected = {
        "结构一": STRUCTURE_ONE,
        "结构二": STRUCTURE_TWO,
        "结构三": STRUCTURE_THREE,
        "文献出处": STRUCTURE_LITERATURE,
    }
    for shape in adapter.shapes:
        assert set(shape.required) == expected[shape.shape_id], shape.shape_id

    for category, items in payload.items():
        keys = {frozenset(item.keys()) for item in items}
        assert len(keys) == 1, f"{category} 内条目键集合不一致"
        assert keys.pop() == expected[adapter.shape_for(category).shape_id]


def test_key_field_varies_by_shape() -> None:
    """定位字段随结构变化：结构一/三用 `type`，结构二用 `region`，文献出处用 `name`。"""
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    assert adapter.locate == "composite"
    assert adapter.shape_for("coating_color").key_field == "type"
    assert adapter.shape_for("tongue_combination").key_field == "type"
    assert adapter.shape_for("tongue_region").key_field == "region"
    assert adapter.shape_for("literature_sources").key_field == "name"
    assert adapter.model.unique_key == "type"


def test_required_fields_are_never_empty(payload: dict) -> None:
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    for category, items in payload.items():
        shape = adapter.shape_for(category)
        for item in items:
            for field in shape.required:
                assert str(item[field]).strip(), f"{category}.{field} 为空"


def test_composite_keys_are_globally_unique(payload: dict) -> None:
    """110 个 `type` + 7 个 `region` + 5 个 `name` 会重名，复合键必须消歧到 117 个。"""
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    keys = {
        adapter.locate_key({**item, "_category": category}, category)
        for category, items in payload.items()
        for item in items
    }
    assert len(keys) == TOTAL_RECORDS
    assert all("\x1f" in key for key in keys)


def test_key_field_collisions_across_categories_are_real(payload: dict) -> None:
    """实测依据：裸 `type` 只有 105 个唯一值（105 + 7 `region` + 5 `name` = 117）。"""
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    typed = [item for items in payload.values() for item in items if "type" in item]
    bare_types = {str(item["type"]) for item in typed}
    assert len(typed) == 105
    assert len(bare_types) == 105
    assert len(bare_types) + len(payload["tongue_region"]) + len(payload["literature_sources"]) == (
        TOTAL_RECORDS
    )
    # 反向确认：跨分类同名是允许的，同分类内才唯一。
    for category, items in payload.items():
        if "type" not in items[0]:
            continue
        values = [str(item["type"]) for item in items]
        assert len(values) == len(set(values)), category
    assert adapter.locate_key({"type": "X"}, "coating_color") != adapter.locate_key(
        {"type": "X"}, "coating_nature"
    )


def test_literature_sources_matches_pulse_shape(payload: dict, real_data_root: Path) -> None:
    """舌诊的 `literature_sources` 与脉诊的 10 个分类键集合完全一致。"""
    from app.domain.modules import MODULES

    literature = {frozenset(item.keys()) for item in payload["literature_sources"]}
    assert literature == {STRUCTURE_LITERATURE}

    pulse = json.loads((real_data_root / "pulse_diagnosis.json").read_text(encoding="utf-8"))
    pulse_keys = {frozenset(item.keys()) for items in pulse.values() for item in items}
    assert pulse_keys == {STRUCTURE_LITERATURE}

    assert tuple(MODULES["tongue"].shape_for("literature_sources").required) == (
        "name",
        "characte",
        "indications",
        "mechanism",
    )


def test_source_hash_baseline(real_data_root: Path) -> None:
    """数据文件的字节级基线：任何写操作污染都会在这里失败。"""
    from app.infra import tree as tree_mod

    raw = (real_data_root / "tongue_diagnosis.json").read_bytes()
    assert len(raw) == TONGUE_BYTES
    assert tree_mod.source_hash(raw) == TONGUE_SHA256
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw.endswith(b"\n")


def test_label_map_covers_all_fields_and_offset() -> None:
    """标签必须覆盖 12 个字段；文献出处下 `significance`/`pathogenesis` 语义偏移。"""
    from app.domain.models import MODELS, TONGUE
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    assert set(adapter.label_map) == set(TONGUE.field_names)

    for field in TONGUE.field_names:
        assert adapter.label_of(field)
    assert adapter.label_of("significance") == "临床意义"
    assert adapter.label_of("significance", "literature_sources") == "价值意义"
    assert adapter.label_of("pathogenesis", "literature_sources") == "学术机理"
    assert adapter.label_of("region") == "舌面分区"
    assert adapter.label_of("coating") == "舌苔"

    labels = adapter.label_map_for("tongue_region")
    assert set(labels) == set(TONGUE.field_names)

    spec = MODELS["tongue"].spec("coating")
    assert spec is not None
    assert spec.searchable
    # 舌诊没有任何字段引用共享枚举集合（分类走 CategoryAxis）。
    assert all(s.enum_ref is None for s in TONGUE.fields)


def test_no_set_fields_and_scope_is_watch() -> None:
    """§4.1.4.1 对比第 ② 条：舌诊无集合字段，相似度退化为文本度量。"""
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    assert adapter.set_fields == ()
    assert adapter.status == "watch"
    assert len(adapter.pending) == 1
    assert len(adapter.module_specific) == 5


def test_compare_fields_union() -> None:
    """对比字段是 4 个结构 `compare_fields` 的并集（去重、保持声明顺序）。"""
    from app.domain.modules import MODULES

    adapter = MODULES["tongue"]
    assert adapter.compare_fields == (
        "feature",
        "significance",
        "pathogenesis",
        "correspondence",
        "tongue_body",
        "coating",
        "characte",
        "indications",
        "mechanism",
    )


def test_aliases_resolve() -> None:
    from app.domain.models import resolve_target
    from app.domain.modules import resolve_module

    for alias in ("tongue", "tongue_diagnosis", "tongue_diagnosis.json", "舌诊"):
        assert resolve_target(alias).key == "tongue"
        assert resolve_module(alias).target == "tongue"

    assert resolve_target("舌诊").record_count == TOTAL_RECORDS
    with pytest.raises(KeyError):
        resolve_target("tonguex")


def test_record_count_metadata_agrees_with_file(payload: dict) -> None:
    from app.domain.models import MODELS

    assert MODELS["tongue"].record_count == TOTAL_RECORDS == sum(CATEGORY_COUNTS.values())
    assert MODELS["tongue"].top_level == "object"
    assert MODELS["tongue"].category_field == "_category"

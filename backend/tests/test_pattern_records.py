"""证候真实数据体检（域层，不经过 HTTP）。

只读真实 `data/tcm_pattern.json`（不写回的副本），断言真实数据的既有特征：
`symptom` 空 71 条 / `qixuejinye_class` 空 611 条 / `prescription` 空 32 条、
`prescription` 的 6 754 个元素全部含 `pre_name` + `pre_reason`。
**这里不能断言 errors == 0**：71 条 `symptom` 为空是真实数据特征，不是缺陷；
文档称 8 项必填，实测数据恰好在这 8 项之一上不完整。

`references` 的两种用法都覆盖：不传（等同于写路径，零引用开销）与传真实方剂名集合
（等同于 `POST /api/maintenance/validate`）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain import validator
from app.domain.errors import E_MISSING_FIELD, W_DANGLING_REF
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES

pytestmark = pytest.mark.pattern

TARGET = "pattern"
TOTAL_RECORDS = 1953

#: 真实数据的空值分布（与 `POST /api/maintenance/validate` 的 `empty_fields` 一致）。
EMPTY_FIELDS = {
    "symptom": 71,
    "qixuejinye_class": 611,
    "prescription": 32,
    "standard_alias": 1921,
}

REQUIRED_FIELDS = (
    "pattern",
    "symptom",
    "tongue",
    "pulse",
    "bagang_class",
    "zangfu_class",
    "precautions",
    "treatment_advice",
)
SET_FIELDS = ("symptom", "bagang_class", "zangfu_class", "qixuejinye_class", "prescription")
CLASS_FIELDS = ("bagang_class", "zangfu_class", "qixuejinye_class")

#: 真实数据里的引用规模（`prescription.pre_name` → 方剂模块 `formula_name`）。
REFERENCE_ELEMENTS = 6754
REFERENCE_NAMES = 2437
DANGLING_NAMES = 1325
FORMULA_NAMES = 24968
#: 引用告警是**按记录汇总**的，因此条数等于「含悬空引用的记录数」。
DANGLING_WARNINGS = 936
EMPTY_PRESCRIPTION_RECORDS = 32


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
def formula_names(real_data_root: Path) -> set[str]:
    """方剂模块的已知名称集合，与 `maintenance._references_for` 同源。"""
    model = MODELS["formula"]
    return validator.collect_names(model.unique_key, _read_records(real_data_root, "formula"))


def test_real_file_shape(records: list[dict]) -> None:
    assert len(records) == TOTAL_RECORDS
    assert {r.get(CATEGORY_FIELD) for r in records} == {None}
    for record in records:
        assert set(record) - {CATEGORY_FIELD} == set(MODELS[TARGET].field_names)


def test_adapter_declares_pattern_metadata() -> None:
    """8 项必填（`qixuejinye_class` / `prescription` / `standard_alias` 都是可选的）。"""
    adapter = MODULES[TARGET]
    assert adapter.shape_for(None).required == REQUIRED_FIELDS
    assert adapter.set_fields == SET_FIELDS
    assert adapter.primary_set_field == "symptom"
    assert adapter.class_fields == CLASS_FIELDS
    assert adapter.class_reference_side == "right"
    assert adapter.label_of("prescription", None) == "推荐方剂"


def test_every_record_has_the_unique_key(records: list[dict]) -> None:
    keys = [r["pattern"] for r in records]
    assert len(keys) == TOTAL_RECORDS
    assert len(set(keys)) == TOTAL_RECORDS, "证候名称必须全局唯一"


def test_prescription_elements_are_structurally_complete(records: list[dict]) -> None:
    """6 754 个元素必须同时含 `pre_name` 与 `pre_reason`（元素级结构校验的零告警基线）。"""
    elements = [item for record in records for item in (record.get("prescription") or [])]
    assert len(elements) == REFERENCE_ELEMENTS
    assert all(set(item) == {"pre_name", "pre_reason"} for item in elements)
    assert all(str(item["pre_name"]).strip() and str(item["pre_reason"]).strip() for item in elements)


def test_validate_dataset_reports_only_real_gaps(records: list[dict]) -> None:
    """不传 `references` 时校验结果只有 `symptom` 缺失这一类问题。

    传了 `references` 才会额外产出 `W_DANGLING_REF`（方剂模块尚未收录的方剂名），
    那是告警不是错误，见 `test_dangling_references_are_warnings`。
    """
    issues, stats = validator.validate_dataset(MODELS[TARGET], MODULES[TARGET], records)

    assert stats["records"] == TOTAL_RECORDS
    assert stats["categories"] == {"": TOTAL_RECORDS}
    assert stats["empty_fields"] == EMPTY_FIELDS
    assert stats["errors"] == 71
    assert stats["warnings"] == 0
    assert {i.code for i in issues} == {E_MISSING_FIELD}
    assert {i.field for i in issues} == {"symptom"}
    assert all(i.is_error for i in issues)


def test_dangling_references_are_warnings(
    records: list[dict], formula_names: set[str]
) -> None:
    """传入真实方剂名集合后，每条悬空引用是**告警**而非错误（模块间引用允许尚未收录）。

    告警**按记录汇总**（每条记录最多一条 `W_DANGLING_REF`，`value` 只留首例），
    因此条数 936 远小于 6 754 次引用的规模 —— 这是刻意的，逐个报会淹没有效信息。
    """
    assert len(formula_names) == FORMULA_NAMES

    issues, stats = validator.validate_dataset(
        MODELS[TARGET], MODULES[TARGET], records, references={"formula": formula_names}
    )

    assert stats["errors"] == 71, "引用校验绝不放宽必填字段检查"
    assert stats["warnings"] == DANGLING_WARNINGS, "悬空引用按记录汇总，不是每个名称一条"
    dangling = [i for i in issues if i.code == W_DANGLING_REF]
    assert len(dangling) == DANGLING_WARNINGS
    assert all(not i.is_error and i.field == "prescription" for i in dangling)
    assert {i.value for i in dangling} <= _referenced_names(records)
    assert any(i.value == "温中散寒汤" for i in dangling), "真实数据里的已知悬空引用"
    assert len(_referenced_names(records) - formula_names) == DANGLING_NAMES


def test_empty_reference_set_flags_every_name(records: list[dict]) -> None:
    """空基准集下每条记录都悬空：条数等于「含 `prescription` 的记录数」，不是元素数。"""
    issues, _ = validator.validate_dataset(
        MODELS[TARGET], MODULES[TARGET], records, references={"formula": set()}
    )

    assert len(_referenced_names(records)) == REFERENCE_NAMES, "引用名去重后的总数"
    dangling = [i for i in issues if i.code == W_DANGLING_REF]
    assert len(dangling) == TOTAL_RECORDS - EMPTY_PRESCRIPTION_RECORDS, "每条含引用的记录一条告警"
    assert all(i.field == "prescription" for i in dangling)


def test_set_membership_matches_enum_sets(records: list[dict]) -> None:
    """三类辨证的成员必须全部落在受控词表里，否则分类归属对比会失真。"""
    from app.domain.resources.enums import ENUM_SETS

    allowed = {field: ENUM_SETS[field] for field in CLASS_FIELDS}
    assert all(isinstance(value, frozenset) for value in allowed.values())
    for record in records:
        for field, members in allowed.items():
            for member in record.get(field) or []:
                assert member in members, f"{record['pattern']} 的 {field} 含非法值 {member}"


def _referenced_names(records: list[dict]) -> set[str]:
    """`prescription.pre_name` 的全部不同取值（去空白）。"""
    return {
        str(item["pre_name"]).strip()
        for record in records
        for item in (record.get("prescription") or [])
    }

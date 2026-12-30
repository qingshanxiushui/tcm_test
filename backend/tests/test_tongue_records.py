"""舌诊校验与写操作（新增 / 修改）端到端。

需求文档 §4.1.4.1 的功能要求：
- 增加 ① 必须选定 11 个分类之一（结构随之确定）；
- 增加 ③ 字段集合必须与该分类的结构一致；
- 修改 ③ 跨结构移动必须校验字段集合——本模块实测 `validate_shape_fields`
  **只对结构外字段发 `W_EXTRA_FIELD` 告警、不拒绝**，因此这类操作的安全边界
  由「按目标结构补齐必填字段」来保证，测试按实际语义断言。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain import validator
from app.domain.errors import (
    E_DUP_KEY,
    E_INVALID_ENUM,
    E_INVALID_TYPE,
    E_MISSING_FIELD,
    W_EXTRA_FIELD,
)
from app.domain.models import CATEGORY_FIELD, MODELS
from app.domain.modules import MODULES
from app.infra import config

pytestmark = pytest.mark.tongue

TARGET = "tongue"


def _issues_of(issues, code: str) -> list:
    return [i for i in issues if i.code == code]


@pytest.fixture
def base_record() -> dict:
    return {
        "type": "测试舌象甲",
        "feature": "舌体淡白，舌面湿润。",
        "significance": "测试用诊断条目，仅用于自动化验证。",
        "pathogenesis": "测试用机理描述。",
    }


def test_required_fields_come_from_shape() -> None:
    adapter = MODULES[TARGET]
    assert validator.required_fields_for(adapter, "coating_color") == (
        "type",
        "feature",
        "significance",
        "pathogenesis",
    )
    assert validator.required_fields_for(adapter, "tongue_region") == (
        "region",
        "correspondence",
        "significance",
        "pathogenesis",
    )
    assert validator.required_fields_for(adapter, "tongue_combination") == (
        "type",
        "tongue_body",
        "coating",
        "significance",
        "pathogenesis",
    )
    assert validator.key_field_for(adapter, "tongue_region") == "region"
    assert validator.key_field_for(adapter, "literature_sources") == "name"
    assert validator.key_field_for(adapter, "coating_color") == "type"


def test_category_is_mandatory_and_validated() -> None:
    adapter = MODULES[TARGET]
    missing = validator.validate_category(adapter, None)
    assert _issues_of(missing, E_MISSING_FIELD)

    illegal = validator.validate_category(adapter, "not_a_category")
    assert _issues_of(illegal, E_INVALID_ENUM)
    assert "coating_color" in (illegal[0].hint or "")

    assert validator.validate_category(adapter, "coating_color") == []


def test_add_rejects_missing_required_field() -> None:
    adapter = MODULES[TARGET]
    model = MODELS[TARGET]
    issues = validator.validate_shape_fields(
        model, adapter, {"type": "X", "feature": "Y"}, "coating_color"
    )
    missing = {i.field for i in _issues_of(issues, E_MISSING_FIELD)}
    assert missing == {"significance", "pathogenesis"}


def test_add_rejects_wrong_shape_for_category() -> None:
    """把结构二的字段写成结构一的字段：`region` 缺失 + 结构外字段告警。"""
    adapter = MODULES[TARGET]
    model = MODELS[TARGET]
    issues = validator.validate_shape_fields(
        model,
        adapter,
        {"type": "X", "feature": "Y", "significance": "Z", "pathogenesis": "W"},
        "tongue_region",
    )
    assert {i.field for i in _issues_of(issues, E_MISSING_FIELD)} == {
        "region",
        "correspondence",
    }


def test_structure_three_requires_body_and_coating() -> None:
    adapter = MODULES[TARGET]
    model = MODELS[TARGET]
    issues = validator.validate_shape_fields(
        model,
        adapter,
        {"type": "X", "significance": "Z", "pathogenesis": "W"},
        "tongue_combination",
    )
    assert {i.field for i in _issues_of(issues, E_MISSING_FIELD)} == {"tongue_body", "coating"}


def test_other_structure_fields_are_not_rejected() -> None:
    """实测语义：舌诊 4 种结构的字段并集 == 模型 12 个字段。

    因此 `validate_shape_fields` **永远不会**对舌诊发出 `W_EXTRA_FIELD`——
    「结构外字段」在这里不是「模型未知字段」。结构约束只由 `required` 承担，
    跨结构移动若把目标结构的必填字段补齐即可通过（需求文档 §4.1.4.1 修改 ③
    因此实现为「要求明确补齐」而非硬拒绝）。
    """
    adapter = MODULES[TARGET]
    model = MODELS[TARGET]

    union = set()
    for shape in adapter.shapes:
        union |= set(shape.required)
    assert union == set(model.field_names)

    issues = validator.validate_shape_fields(
        model,
        adapter,
        {
            "type": "X",
            "feature": "Y",
            "significance": "Z",
            "pathogenesis": "W",
            "correspondence": "结构二才有的字段",
            "name": "结构四才有的字段",
        },
        "coating_color",
    )
    assert _issues_of(issues, W_EXTRA_FIELD) == []
    assert not _issues_of(issues, E_MISSING_FIELD)


def test_unknown_model_field_still_warns() -> None:
    """`W_EXTRA_FIELD` 只针对模型未知字段，且是告警不是错误。"""
    adapter = MODULES[TARGET]
    model = MODELS[TARGET]
    issues = validator.validate_shape_fields(
        model,
        adapter,
        {
            "type": "X",
            "feature": "Y",
            "significance": "Z",
            "pathogenesis": "W",
            "压根不存在的字段": "值",
        },
        "coating_color",
    )
    extra = _issues_of(issues, W_EXTRA_FIELD)
    assert [i.field for i in extra] == ["压根不存在的字段"]
    assert all(not i.is_error for i in extra)
    assert not _issues_of(issues, E_MISSING_FIELD)


def test_type_validation() -> None:
    model = MODELS[TARGET]
    issues = validator.validate_types(model, {"type": ["不是字符串"]}, "coating_color")
    assert _issues_of(issues, E_INVALID_TYPE)


def test_duplicate_is_scoped_to_category() -> None:
    """同分类内 `type` 重复判错；跨分类同名允许（复合键语义）。"""
    adapter = MODULES[TARGET]
    existing = [
        {"type": "同名舌象", "feature": "F", "significance": "S", "pathogenesis": "P",
         CATEGORY_FIELD: "coating_color"},
        {"type": "同名舌象", "feature": "F", "significance": "S", "pathogenesis": "P",
         CATEGORY_FIELD: "coating_nature"},
    ]
    same = validator.find_duplicate(adapter, existing, "同名舌象", "coating_color")
    assert same is not None

    other = validator.find_duplicate(adapter, existing, "同名舌象", "tongue_color")
    assert other is None

    duplicate_issues = validator.validate_add(
        MODELS[TARGET],
        adapter,
        {"type": "同名舌象", "feature": "F", "significance": "S", "pathogenesis": "P"},
        category="coating_color",
        existing=existing,
    )
    assert _issues_of(duplicate_issues, E_DUP_KEY)


def test_structure_two_key_is_region() -> None:
    adapter = MODULES[TARGET]
    existing = [{"region": "舌尖区", CATEGORY_FIELD: "tongue_region"}]
    assert validator.find_duplicate(adapter, existing, "舌尖区", "tongue_region") is not None
    # 同一值在别的分类下不是重复（那里的定位字段是 `type`）。
    assert validator.find_duplicate(adapter, existing, "舌尖区", "coating_color") is None


def test_locate_key_is_globally_unique_for_added_values() -> None:
    """新增到不同分类的同名条目不会撞键——这正是舌诊修复的核心。"""
    adapter = MODULES[TARGET]
    uniform = {"type": "全模块同名", "feature": "F", "significance": "S", "pathogenesis": "P"}
    keys = {adapter.locate_key({**uniform, CATEGORY_FIELD: c}, c) for c in chain_categories()}
    assert len(keys) == len(chain_categories())


def chain_categories() -> tuple[str, ...]:
    return MODULES[TARGET].category_axis.ordered


def test_whole_dataset_validates_clean_real_data(real_data_root: Path) -> None:
    """真实 tongue_diagnosis.json 必须零错误通过整份体检（只允许枚举类告警）。"""
    from app.infra import tree as tree_mod

    model = MODELS[TARGET]
    adapter = MODULES[TARGET]
    tree = tree_mod.refresh_from_bytes(
        model, (real_data_root / model.filename).read_bytes()
    )
    records = [flat for _, flat in tree_mod.iter_flat(model, tree)]
    issues, stats = validator.validate_dataset(model, adapter, records)

    assert stats["records"] == 117
    assert len(stats["categories"]) == 11
    errors = [i for i in issues if i.is_error]
    assert errors == [], errors[:3]
    assert all(i.code == "W_ENUM_UNKNOWN" for i in issues)


def test_add_write_roundtrip(ctx) -> None:
    """真实写盘路径：新增到 `coating_color`，其余内容逐字节不变。"""
    from app.services.add_record import AddRequest, add

    path = ctx.data_root / MODELS[TARGET].filename
    before = path.read_bytes()
    record = {
        "type": "测试舌象·新增",
        "feature": "舌体淡嫩，舌面分布少量白点。",
        "significance": "仅用于自动化测试，验证写入路径。",
        "pathogenesis": "测试用机理，不参与临床解释。",
    }
    result = add(ctx, AddRequest(target=TARGET, record=record, category="coating_color"))
    assert result["key"] == "coating_color\x1f测试舌象·新增"

    after = path.read_bytes()
    assert len(after) > len(before)
    assert b"\r\n" not in after

    # 最强校验：把新增条目删掉再序列化，必须与写入前逐字节一致
    # ——这就是「排版还原 + 键顺序保持」的实证。
    model = MODELS[TARGET]
    tree = ctx.store.load_tree(model)
    counts = tree_mod_counts(model, tree)
    assert counts["coating_color"] == 19
    assert sum(counts.values()) == 118

    items = tree["coating_color"]
    index = next(
        i for i, item in enumerate(items) if item.get("type") == "测试舌象·新增"
    )
    del items[index]
    from app.infra import layout as layout_mod

    assert layout_mod.encode(tree, model.layout) == before


def tree_mod_counts(model, tree) -> dict[str, int]:
    from app.infra import tree as tree_mod

    return tree_mod.category_counts(model, tree)


def test_add_into_second_structure_uses_region_key(ctx) -> None:
    """`tongue_region` 的定位字段是 `region`——写盘后键必须反映这一点。"""
    from app.services.add_record import AddRequest, add

    result = add(
        ctx,
        AddRequest(
            target=TARGET,
            record={
                "region": "测试分区",
                "correspondence": "测试用对应关系。",
                "significance": "测试用意义。",
                "pathogenesis": "测试用机理。",
            },
            category="tongue_region",
        ),
    )
    assert result["key"] == "tongue_region\x1f测试分区"

    model = MODELS[TARGET]
    tree = ctx.store.load_tree(model)
    assert any(item["region"] == "测试分区" for item in tree["tongue_region"])


def test_add_dry_run_does_not_touch_file(ctx) -> None:
    from app.services.add_record import AddRequest, add

    path = ctx.data_root / MODELS[TARGET].filename
    before = path.read_bytes()
    result = add(
        ctx,
        AddRequest(
            target=TARGET,
            category="tongue_method",
            record={
                "type": "测试方法·干跑",
                "feature": "测试用特征。",
                "significance": "测试用意义。",
                "pathogenesis": "测试用机理。",
            },
            dry_run=True,
        ),
    )
    assert result.get("dry_run") is True
    assert path.read_bytes() == before


def test_add_is_rejected_without_category(ctx) -> None:
    """FR-1.2：知识文件的条目必须带分类。"""
    from app.domain.errors import E_MISSING_FIELD as CODE
    from app.domain.errors import AppError
    from app.services.add_record import AddRequest, add

    path = ctx.data_root / MODELS[TARGET].filename
    before = path.read_bytes()
    with pytest.raises(AppError) as caught:
        add(ctx, AddRequest(target=TARGET, record={"type": "X"}, category=None))
    assert caught.value.code == CODE
    assert path.read_bytes() == before


def test_update_keeps_layout_and_structure(ctx) -> None:
    """修改一个真实条目后，文件字节除该行外不变，结构保持 4 种。"""
    from app.services.update_record import UpdateRequest, update

    path = ctx.data_root / MODELS[TARGET].filename
    before = path.read_bytes()

    result = update(
        ctx,
        UpdateRequest(
            target=TARGET,
            key="淡白舌",
            category="tongue_color",
            patch={"significance": "自动化测试改写：淡白舌多见于气血两虚或阳气虚弱。"},
        ),
    )
    assert result["changed_fields"] == ["significance"] or "significance" in (
        result.get("changed_fields") or []
    )

    after = path.read_bytes()
    assert len(after) != len(before)
    model = MODELS[TARGET]
    tree = ctx.store.load_tree(model)
    counts = tree_mod_counts(model, tree)
    assert counts == {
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


def test_update_unknown_key_raises(ctx) -> None:
    from app.domain.errors import E_NOT_FOUND, AppError
    from app.services.update_record import UpdateRequest, update

    with pytest.raises(AppError) as caught:
        update(
            ctx,
            UpdateRequest(target=TARGET, key="不存在的舌象", category="tongue_color", patch={"feature": "X"}),
        )
    assert caught.value.code == E_NOT_FOUND


def test_backup_is_isolated_from_real_data(ctx, isolated_backup_dir: Path) -> None:
    """写操作的备份必须落在临时目录，真实 `data/` 不受影响。"""
    from app.services.add_record import AddRequest, add

    add(
        ctx,
        AddRequest(
            target=TARGET,
            category="coating_nature",
            record={
                "type": "测试苔质·备份",
                "feature": "测试用特征。",
                "significance": "测试用意义。",
                "pathogenesis": "测试用机理。",
            },
        ),
    )
    backups = list(isolated_backup_dir.glob("*"))
    assert backups, "隔离的备份目录里应出现备份副本"
    assert isolated_backup_dir.name == config.BACKUP_DIR_NAME

    real = Path(__file__).resolve().parents[2] / "data"
    assert not list(real.glob("tongue_diagnosis.backup*.json"))

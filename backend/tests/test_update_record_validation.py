"""修改接口「最终记录 / 目标分类 / 最终键」统一校验的回归测试。

覆盖《前后端代码审查与优化建议》P0-1 的缺陷：
- patch 不得修改定位字段（改键只走 new_key）；
- 空白 new_key 不得绕过必填；
- 空变更在实写（非 dry-run）下同样拒绝；
- 跨结构移动必须提供 new_key，且按目标结构补齐必填；
- 改键 / 移动的目标键唯一性按目标分类判定。

舌诊是复合键（分类 + 定位字段随结构变化），最能暴露「目标分类 / 目标 shape /
目标键」不一致的问题；中药是单键（locate=single），用于验证单键路径同样受保护。
"""

from __future__ import annotations

import pytest

from app.domain.errors import E_DUP_KEY, E_MISSING_FIELD, E_USAGE, AppError
from app.services.update_record import UpdateRequest, update


def test_patch_cannot_modify_locating_field(ctx) -> None:
    """patch 里带定位字段 `type` 必须被拒绝（复合键模块）。"""
    with pytest.raises(AppError) as caught:
        update(
            ctx,
            UpdateRequest(
                target="tongue",
                key="薄白苔",
                category="coating_color",
                patch={"type": "篡改苔名"},
            ),
        )
    assert caught.value.code == E_USAGE
    assert caught.value.field == "type"


def test_single_locate_patch_cannot_modify_key(ctx) -> None:
    """patch 里带定位字段 `name` 必须被拒绝（单键模块）。"""
    with pytest.raises(AppError) as caught:
        update(
            ctx,
            UpdateRequest(target="medicine", key="麻黄", patch={"name": "篡改药名"}),
        )
    assert caught.value.code == E_USAGE
    assert caught.value.field == "name"


def test_blank_new_key_is_rejected(ctx) -> None:
    """空白 new_key 不得绕过必填：最终键非空是硬校验。"""
    with pytest.raises(AppError) as caught:
        update(
            ctx,
            UpdateRequest(
                target="tongue", key="薄白苔", category="coating_color", patch={}, new_key=""
            ),
        )
    assert caught.value.code == E_MISSING_FIELD
    assert caught.value.field == "type"


def test_empty_change_rejected_on_real_write(ctx) -> None:
    """空变更在实写（非 dry-run）下同样拒绝，而不是静默重写整份文件。"""
    with pytest.raises(AppError) as caught:
        update(
            ctx,
            UpdateRequest(target="tongue", key="薄白苔", category="coating_color", patch={}),
        )
    assert caught.value.code == E_USAGE


def test_rename_to_existing_key_is_duplicate(ctx) -> None:
    """同分类内改键到已占用名称 → E_DUP_KEY。"""
    with pytest.raises(AppError) as caught:
        update(
            ctx,
            UpdateRequest(
                target="tongue", key="薄白苔", category="coating_color", patch={}, new_key="厚白苔"
            ),
        )
    assert caught.value.code == E_DUP_KEY
    assert caught.value.field == "type"


def test_cross_structure_move_requires_new_key(ctx) -> None:
    """结构一（key=type）移到结构二（key=region）不提供 new_key → 缺失目标定位字段。"""
    with pytest.raises(AppError) as caught:
        update(
            ctx,
            UpdateRequest(
                target="tongue",
                key="薄白苔",
                category="coating_color",
                new_category="tongue_region",
                patch={"correspondence": "测试对应关系。"},
            ),
        )
    assert caught.value.code == E_MISSING_FIELD
    assert caught.value.field == "region"


def test_cross_structure_move_with_new_key(ctx) -> None:
    """提供 new_key 并补齐目标结构必填字段后，跨结构移动应成功且键反映目标结构。"""
    result = update(
        ctx,
        UpdateRequest(
            target="tongue",
            key="薄白苔",
            category="coating_color",
            new_category="tongue_region",
            new_key="测试舌尖区",
            patch={"correspondence": "测试对应关系。"},
        ),
    )
    assert result["moved"] is True
    assert result["key"] == "tongue_region\x1f测试舌尖区"
    assert result["record"]["region"] == "测试舌尖区"
    assert result["record"]["correspondence"] == "测试对应关系。"

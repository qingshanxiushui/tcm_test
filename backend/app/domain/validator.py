"""校验器：唯一键、必填、类型、枚举软校验。

规则来源《需求说明文档》§5.1：

| 规则 | 要求 | 本模块实现 |
| --- | --- | --- |
| 唯一性 | 知识文件**同一分类内** `name` 唯一；主数据文件全局唯一 | 复合键 (分类, 条目名) |
| 必填 | 空字符串视为未填写 | `""` / `[]` / `None` 均判为缺失 |
| 类型 | 数组字段须为字符串数组 | `str[]` / `obj[]` 分别校验 |
| 枚举 | **软校验**——未知值告警但放行 | `W_ENUM_UNKNOWN` |
| 结构 | 写回后顶层结构不变 | 由 `json_store` + `tree` 保证 |

脉诊模块的额外约束（§4.1.4.2）：
1. 必须选定 10 个分类之一；
2. 同分类内 `name` 判重（跨分类同名允许）；
3. `literature_sources` 语义偏移不改变字段名与必填性，仅在展示层切换标签。
"""

from __future__ import annotations

import collections
from collections.abc import Iterable, Mapping
from typing import Any

from . import errors
from .errors import Issue
from .models import CATEGORY_FIELD, DatasetModel
from .modules import ModuleAdapter
from .resources import enums


def required_fields_for(adapter: ModuleAdapter, category: str | None) -> tuple[str, ...]:
    shape = adapter.shape_for(category)
    if shape is not None:
        return shape.required
    return adapter.model.required_fields


def key_field_for(adapter: ModuleAdapter, category: str | None) -> str:
    shape = adapter.shape_for(category)
    if shape is not None:
        return shape.key_field
    return adapter.model.unique_key or "name"


def is_empty(value: Any) -> bool:
    """§5.1：空字符串视为未填写；空数组、空对象同样视为未填写。"""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def validate_value(
    spec_type: str, value: Any, field: str, category: str | None
) -> list[Issue]:
    """类型校验。返回结构化问题（空列表表示通过）。"""
    nullable = spec_type.endswith("|null")
    base = spec_type[:-5] if nullable else spec_type

    if value is None:
        if nullable:
            return []
        return [
            Issue(
                errors.E_INVALID_TYPE,
                f"字段 {field} 不允许为 null",
                field=field,
                category_key=category,
            )
        ]

    if base == "str":
        if not isinstance(value, str):
            return [_type_issue(field, "字符串", value, category)]
        return []

    if base == "str[]":
        if not isinstance(value, list):
            return [_type_issue(field, "字符串数组", value, category)]
        bad = [i for i, item in enumerate(value) if not isinstance(item, str)]
        if bad:
            return [
                Issue(
                    errors.E_INVALID_TYPE,
                    f"字段 {field} 是字符串数组，但下标 {bad[0]} 的元素为 "
                    f"{type(value[bad[0]]).__name__}",
                    field=f"{field}[{bad[0]}]",
                    value=value[bad[0]],
                    category_key=category,
                )
            ]
        return []

    if base == "obj[]":
        if not isinstance(value, list):
            return [_type_issue(field, "对象数组", value, category)]
        bad = [i for i, item in enumerate(value) if not isinstance(item, dict)]
        if bad:
            return [
                Issue(
                    errors.E_INVALID_TYPE,
                    f"字段 {field} 是对象数组，但下标 {bad[0]} 的元素为 "
                    f"{type(value[bad[0]]).__name__}",
                    field=f"{field}[{bad[0]}]",
                    value=value[bad[0]],
                    category_key=category,
                )
            ]
        return []

    return []


def validate_element_shape(
    model: DatasetModel, record: dict[str, Any], category: str | None
) -> list[Issue]:
    """`obj[]` 字段的**元素级结构校验**（§4.1.4.3 增加功能第 ③ 条）。

    证候 `prescription` 的元素必须同时含 `pre_name`（方剂名）与 `pre_reason`
    （选用理由），否则前端无法渲染、悬空引用检查也无从下手。
    对真实数据 6 754 个元素实测零告警。

    只产出**错误**（缺键属于结构不完整，不是可放行的风格问题），
    且对每个字段只报第一条越界元素，避免畸形数据把报告撑爆。
    """
    issues: list[Issue] = []
    for spec in model.fields:
        if spec.type != "obj[]":
            continue
        value = record.get(spec.name)
        if not isinstance(value, list):
            continue
        required_keys = ELEMENT_REQUIRED_KEYS.get(spec.name)
        if not required_keys:
            continue
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                continue
            missing = [k for k in required_keys if is_empty(item.get(k))]
            if missing:
                issues.append(
                    Issue(
                        errors.E_MISSING_FIELD,
                        f"字段 {spec.name} 下标 {index} 的元素缺少必填键："
                        + "、".join(missing),
                        field=f"{spec.name}[{index}].{missing[0]}",
                        hint=f"元素结构要求：{('、'.join(required_keys))}",
                        category_key=category,
                    )
                )
                break
    return issues


#: `obj[]` 字段的元素必填键。证候 `prescription` 要求 `pre_name` + `pre_reason`。
ELEMENT_REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    "prescription": ("pre_name", "pre_reason"),
}


def _type_issue(field: str, expected: str, value: Any, category: str | None) -> Issue:
    return Issue(
        errors.E_INVALID_TYPE,
        f"字段 {field} 应为{expected}，实际为 {type(value).__name__}",
        field=field,
        value=value if isinstance(value, (str, int, float, list, dict)) else repr(value),
        category_key=category,
    )


def validate_enums(
    model: DatasetModel, adapter: ModuleAdapter, record: dict[str, Any], category: str | None
) -> list[Issue]:
    """枚举软校验：未知值产生 `W_ENUM_UNKNOWN` 告警但不阻断（§5.1）。"""
    issues: list[Issue] = []
    for field, value in record.items():
        spec = model.spec(field)
        if spec is None or spec.enum_ref is None or is_empty(value):
            continue
        known = enums.ENUM_SETS.get(spec.enum_ref, frozenset())
        values = value if isinstance(value, list) else [value]
        for item in values:
            if not isinstance(item, str) or item in known:
                continue
            issues.append(
                Issue(
                    errors.W_ENUM_UNKNOWN,
                    f"字段 {field} 的取值「{item}」不在已知枚举集合内（共 {len(known)} 个值），"
                    "已放行",
                    category="warning",
                    field=field,
                    value=item,
                    hint="可能为新增分类；如确为笔误请修正。当前已知值见需求文档附录 A",
                    category_key=category,
                )
            )
    return issues


def validate_category(adapter: ModuleAdapter, category: str | None) -> list[Issue]:
    """知识文件必须选定合法分类（§4.1.4.2 增加功能第 ① 条）。"""
    axis = adapter.category_axis
    if axis is None:
        return []
    if category is None or category == "":
        return [
            Issue(
                errors.E_MISSING_FIELD,
                f"模块 {adapter.target} 的条目必须选定分类",
                field=axis.field,
                hint="合法分类：" + "、".join(axis.ordered),
            )
        ]
    if not axis.is_valid(category):
        return [
            Issue(
                errors.E_INVALID_ENUM,
                f"未知分类「{category}」",
                field=axis.field,
                value=category,
                hint="合法分类：" + "、".join(axis.ordered),
                category_key=category,
            )
        ]
    return []


def validate_shape_fields(
    model: DatasetModel, adapter: ModuleAdapter, record: dict[str, Any], category: str | None
) -> list[Issue]:
    """按元素结构校验字段集合：必填齐全 + 无结构外字段。

    脉诊只有一种结构，四个字段全必填，因此任何缺项都是 `E_MISSING_FIELD`。
    """
    issues: list[Issue] = []
    required = required_fields_for(adapter, category)
    known = set(model.field_names)

    for field in required:
        if field not in record or is_empty(record[field]):
            spec = model.spec(field)
            label = spec.label if spec else field
            issues.append(
                Issue(
                    errors.E_MISSING_FIELD,
                    f"缺少必填字段（或值为空）：{field}（{label}）",
                    field=field,
                    hint=(
                        f"{adapter.label_of(field, category)}：{label}"
                        if adapter.label_of(field, category) != label
                        else None
                    ),
                    category_key=category,
                )
            )

    for field in record:
        if field == CATEGORY_FIELD or field in known:
            continue
        issues.append(
            Issue(
                errors.W_EXTRA_FIELD,
                f"字段 {field} 不属于 {model.filename} 的元素结构，已忽略",
                category="warning",
                field=field,
                value=record[field],
                category_key=category,
            )
        )

    return issues

def validate_types(
    model: DatasetModel, record: dict[str, Any], category: str | None
) -> list[Issue]:
    issues: list[Issue] = []
    for field, value in record.items():
        if field == CATEGORY_FIELD:
            continue
        spec = model.spec(field)
        if spec is None:
            continue
        issues.extend(validate_value(spec.type, value, field, category))
    return issues


def find_duplicate(
    adapter: ModuleAdapter, records: Iterable[dict[str, Any]], key: str, category: str | None
) -> dict[str, Any] | None:
    """按复合键查找已存在的条目。

    §4.1.4.2 待决事项：同一脉名可能出现在多个分类，故**同分类内**才算重复，
    跨分类同名允许（实测当前数据全局无重复，但设计上仍按复合键判定）。
    """
    key_field = key_field_for(adapter, category)
    for record in records:
        if adapter.locate == "composite" and record.get(CATEGORY_FIELD) != category:
            continue
        value = record.get(key_field)
        if value is not None and str(value) == str(key):
            return record
    return None


def key_index(
    adapter: ModuleAdapter, records: Iterable[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """构建 (分类, 条目名) → 条目 的索引，供批量重复检测与查询复用。"""
    index: dict[str, dict[str, Any]] = {}
    for record in records:
        category = record.get(CATEGORY_FIELD)
        index[adapter.locate_key(record, category)] = record
    return index


def validate_add(
    model: DatasetModel,
    adapter: ModuleAdapter,
    record: dict[str, Any],
    *,
    category: str | None,
    existing: Iterable[dict[str, Any]],
    references: Mapping[str, set[str]] | None = None,
) -> list[Issue]:
    """新增校验，返回全部错误与告警（调用方据 `is_error` 判定是否放行）。"""
    issues: list[Issue] = []
    issues.extend(validate_category(adapter, category))
    issues.extend(validate_types(model, record, category))
    issues.extend(validate_element_shape(model, record, category))
    issues.extend(validate_shape_fields(model, adapter, record, category))
    issues.extend(validate_enums(model, adapter, record, category))
    issues.extend(validate_references(model, adapter, record, category=category, references=references))

    key_field = key_field_for(adapter, category)
    key_value = record.get(key_field)
    if not is_empty(key_value) and not any(i.is_error for i in issues):
        duplicate = find_duplicate(adapter, existing, str(key_value), category)
        if duplicate is not None:
            issues.append(
                Issue(
                    errors.E_DUP_KEY,
                    f"唯一键已存在：{adapter.locate_key(duplicate, category)}",
                    field=key_field,
                    value=key_value,
                    hint="可用 on_duplicate=replace 覆盖，或改用 update",
                    category_key=category,
                )
            )
    return issues


def validate_patch(
    model: DatasetModel,
    adapter: ModuleAdapter,
    patch: dict[str, Any],
    *,
    category: str | None,
    replace: bool,
    merged: dict[str, Any],
    references: Mapping[str, set[str]] | None = None,
) -> list[Issue]:
    """修改校验：先校验补丁字段本身，再校验合并后的完整条目仍满足结构与必填。"""
    issues: list[Issue] = []
    issues.extend(validate_category(adapter, category))
    issues.extend(validate_types(model, patch, category))
    issues.extend(validate_element_shape(model, patch, category))

    unknown = [f for f in patch if f != CATEGORY_FIELD and model.spec(f) is None]
    issues.extend(
        Issue(
            errors.W_EXTRA_FIELD,
            f"字段 {field} 不属于 {model.filename} 的元素结构，已忽略",
            category="warning",
            field=field,
            value=patch[field],
            category_key=category,
        )
        for field in unknown
    )

    issues.extend(validate_shape_fields(model, adapter, merged, category))
    issues.extend(validate_enums(model, adapter, merged, category))
    issues.extend(
        validate_references(model, adapter, merged, category=category, references=references)
    )

    if replace:
        key_field = key_field_for(adapter, category)
        issues.extend(
            Issue(
                errors.E_MISSING_FIELD,
                f"--replace 模式下缺少必填字段：{field}",
                field=field,
                hint="改用局部合并（去掉 replace）可保留原值",
                category_key=category,
            )
            for field in required_fields_for(adapter, category)
            if field not in merged or is_empty(merged[field])
        )
        if key_field not in merged or is_empty(merged[key_field]):
            issues.append(
                Issue(
                    errors.E_MISSING_FIELD,
                    f"--replace 模式下缺少唯一键字段：{key_field}",
                    field=key_field,
                    category_key=category,
                )
            )
    return issues


def validate_references(
    model: DatasetModel,
    adapter: ModuleAdapter,
    record: dict[str, Any],
    *,
    category: str | None,
    references: Mapping[str, set[str]] | None,
    max_examples: int = 5,
) -> list[Issue]:
    """跨模块引用一致性软校验（§4.1.5）。

    证候的 `prescription.pre_name` 指向方剂模块的 `formula_name`。**悬空引用是常态**：
    真实数据 6 754 个元素中有 1 325 个不同方剂名（1 811 次）不在方剂模块里，
    因此这里：

    1. 只产出 `W_DANGLING_REF` **告警**，绝不阻断写入（`_revalidate_after_write`
       会把任何 `is_error` 变成写失败）；
    2. **汇总成一条问题**而不是每个名字一条，并只附前 `max_examples` 个示例——
       否则一次 `/api/maintenance/validate` 会吐出上万条记录；
    3. `references` 为 `None` 时整体跳过——写路径不为此多加载一个 35 MB 数据集。
    """
    if references is None:
        return []
    issues: list[Issue] = []
    for field, target in adapter.reference_fields.items():
        if model.spec(field) is None:
            continue
        known = references.get(target)
        if known is None:
            continue
        ref_key = REFERENCE_KEYS.get(field, "name")
        value = record.get(field)
        if not isinstance(value, list):
            continue
        dangling = [
            str(item[ref_key]).strip()
            for item in value
            if isinstance(item, dict)
            and isinstance(item.get(ref_key), str)
            and item[ref_key].strip()
            and item[ref_key].strip() not in known
        ]
        if not dangling:
            continue
        unique = sorted(set(dangling))
        issues.append(
            Issue(
                errors.W_DANGLING_REF,
                f"字段 {field} 有 {len(unique)} 个{ref_key}不在 {target} 模块中"
                f"（共 {len(dangling)} 次引用），已放行",
                category="warning",
                field=field,
                value=unique[0],
                hint="示例：" + "、".join(unique[:max_examples])
                + f"；悬空引用不代表错误，{target} 模块尚未收录时属正常",
                category_key=category,
            )
        )
    return issues


#: `obj[]` 字段 → 其中承担「跨模块引用」的键。
REFERENCE_KEYS: dict[str, str] = {"prescription": "pre_name"}


def collect_names(
    unique_key: str | None, records: Iterable[Mapping[str, Any]]
) -> set[str]:
    """收集一个数据集的全部唯一键取值，作为跨模块引用的「已知名称」基准。

    用唯一键而不是硬编码字段名：方剂是 `formula_name`、中药是 `name`，
    差异由 `models.py` 声明一次即可。
    """
    if not unique_key:
        return set()
    return {
        str(record[unique_key]).strip()
        for record in records
        if isinstance(record.get(unique_key), str) and record[unique_key].strip()
    }


def validate_dataset(
    model: DatasetModel,
    adapter: ModuleAdapter,
    records: list[dict[str, Any]],
    *,
    references: Mapping[str, set[str]] | None = None,
) -> tuple[list[Issue], dict[str, Any]]:
    """整份数据体检（需求文档 §8.8 `validate`）。返回 (问题清单, 统计)。"""
    issues: list[Issue] = []
    seen: dict[str, list[int]] = collections.defaultdict(list)
    stats: dict[str, Any] = {
        "target": model.key,
        "records": len(records),
        "errors": 0,
        "warnings": 0,
        "categories": {},
        "empty_fields": {},
    }

    for ordinal, record in enumerate(records, start=1):
        category = record.get(CATEGORY_FIELD)
        issues.extend(
            validate_types(model, record, category)
            + validate_element_shape(model, record, category)
            + validate_shape_fields(model, adapter, record, category)
            + validate_enums(model, adapter, record, category)
            + validate_references(
                model, adapter, record, category=category, references=references
            )
        )
        seen[adapter.locate_key(record, category)].append(ordinal)
        stats["categories"][str(category or "")] = (
            stats["categories"].get(str(category or ""), 0) + 1
        )
        for field in model.field_names:
            if field in record and is_empty(record[field]):
                stats["empty_fields"][field] = stats["empty_fields"].get(field, 0) + 1

    for key, ordinals in seen.items():
        if len(ordinals) > 1:
            category, name = _split(key)
            issues.append(
                Issue(
                    errors.E_DUP_KEY,
                    f"唯一键重复：{key}（第 {ordinals[0]} 条与第 {ordinals[1]} 条）",
                    field=key_field_for(adapter, category),
                    value=name,
                    category_key=category or None,
                )
            )

    stats["errors"] = sum(1 for i in issues if i.is_error)
    stats["warnings"] = sum(1 for i in issues if not i.is_error)
    return issues, stats


def _split(key: str) -> tuple[str, str]:
    from .modules import split_composite_key

    return split_composite_key(key)

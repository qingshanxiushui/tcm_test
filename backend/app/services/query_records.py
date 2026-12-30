"""查询服务（FR-3 / FR-4 的读取侧）：多条件查询、计数、字段目录。"""

from __future__ import annotations

import dataclasses
from typing import Any

from ..domain import query_engine
from ..domain.errors import W_TRUNCATED
from ..domain.models import CATEGORY_FIELD
from ..domain.resources import enums
from ..infra import config
from .context import Dataset, ServiceContext


@dataclasses.dataclass
class QueryRequest:
    """一次查询请求。对应架构文档 §7.1.3 的 `/api/query` 请求体。"""

    target: str
    tree: dict[str, Any] | None = None
    condition: Any | None = None
    order_by: str | None = None
    order: str = "asc"
    page: int = 1
    page_size: int = config.DEFAULT_PAGE_SIZE
    fields: list[str] | None = None
    loose: bool = False
    exact: bool = False
    count_only: bool = False


def _clamp_page_size(value: int) -> int:
    if value is None or value <= 0:
        return config.DEFAULT_PAGE_SIZE
    return min(int(value), config.MAX_PAGE_SIZE)


def _category_axis(adapter: Any) -> tuple[str, ...] | None:
    return adapter.category_axis.ordered if adapter.category_axis else None


#: 字段类型 → 前端可读描述。
_TYPE_LABELS = {
    "str": "文本",
    "str|null": "文本（可空）",
    "str[]": "文本数组",
    "str[]|null": "文本数组（可空）",
    "obj[]": "对象数组",
}


def _synthetic(record: dict[str, Any], adapter: Any) -> dict[str, Any]:
    """合成字段：`_key` 屏蔽单键/复合键差异，`_category` 供前端消歧。"""
    category = record.get(CATEGORY_FIELD)
    return {
        "_key": adapter.locate_key(record, category),
        CATEGORY_FIELD: category,
        "category_label": (
            adapter.category_axis.label_of(str(category))
            if adapter.category_axis and category is not None
            else None
        ),
    }


def _project(record: dict[str, Any], adapter: Any, fields: list[str] | None) -> dict[str, Any]:
    """投影 + 分类消歧：始终带上 `_category`，否则同名条目无法区分。

    投影结果**剥掉原始 `_category`**（它由 `_synthetic` 统一补回），避免出现
    「先按 `_category` 投影、再加回同名键」时把真实 `None` 值覆盖掉的歧义。
    """
    out = query_engine.project(record, fields)
    if fields:
        for synthetic in ("_key", CATEGORY_FIELD):
            out.pop(synthetic, None)
    for key, value in _synthetic(record, adapter).items():
        out.setdefault(key, value)
    return out


def query(ctx: ServiceContext, request: QueryRequest) -> dict[str, Any]:
    """执行多条件查询，返回分页结果 + 告警 + 耗时。

    `request.tree` 接受**原始条件字典**（HTTP 请求体形状）；若上游已经
    `parse_condition` 完，可传 `QueryRequest` 的 `condition` 字段直接复用。
    """
    dataset: Dataset = ctx.dataset(request.target)
    adapter = dataset.adapter
    model = dataset.model
    timer = query_engine.Timer()

    condition = request.condition
    if condition is None and request.tree is not None:
        condition = query_engine.parse_condition(request.tree)
    if condition is not None:
        unknown = query_engine.validate_field_names(condition, model.field_names)
        if unknown:
            from ..domain.errors import E_QUERY_SYNTAX, AppError

            raise AppError(
                E_QUERY_SYNTAX,
                "条件中使用了未知字段：" + "、".join(unknown),
                field=unknown[0],
                hint="可用字段：" + "、".join(model.field_names),
            )

        condition = _apply_loose(condition, request.loose)

    warnings: list[str] = list(query_engine.category_hint(adapter, condition))

    # 索引预筛：只在能得到**安全超集**时使用，否则退化为全量精筛（§7.3）。
    known: set[str] | None = None
    if not request.exact:
        known, index_warnings = ctx.index.candidates(
            ctx.data_root, adapter, condition, all_records=dataset.records
        )
        warnings.extend(index_warnings)

    if known is None:
        pool = dataset.records
    else:
        pool = [
            record
            for record in dataset.records
            if adapter.locate_key(record, record.get(CATEGORY_FIELD)) in known
        ]

    hits = query_engine.filter_records(condition, pool)
    hits = query_engine.sort_records(
        hits, request.order_by, request.order, category_axis=_category_axis(adapter)
    )

    if request.count_only:
        return {
            "status": "ok",
            "target": adapter.target,
            "tree": query_engine.describe(condition) if condition else None,
            "hits": len(hits),
            "elapsed_ms": timer.elapsed_ms(),
            "warnings": sorted(set(warnings)),
        }

    page_size = _clamp_page_size(request.page_size)
    page = query_engine.paginate(hits, request.page, page_size)
    if page.truncated:
        warnings.append(
            f"{W_TRUNCATED}: 结果已截断，共 {page.hits} 条，"
            f"当前第 {page.page}/{page.pages} 页"
        )

    items = [
        {
            "key": adapter.locate_key(record, record.get(CATEGORY_FIELD)),
            "category": record.get(CATEGORY_FIELD),
            "category_label": (
                adapter.category_axis.label_of(str(record.get(CATEGORY_FIELD)))
                if adapter.category_axis and record.get(CATEGORY_FIELD) is not None
                else None
            ),
            "record": _project(record, adapter, request.fields),
        }
        for record in page.items
    ]

    return {
        "status": "ok",
        "target": adapter.target,
        "tree": query_engine.describe(condition) if condition else None,
        **page.to_dict(),
        "items": items,
        "fields": model.field_names,
        "elapsed_ms": timer.elapsed_ms(),
        "warnings": sorted(set(warnings)),
        "index_used": known is not None,
    }


def _apply_loose(condition: Any, loose: bool) -> Any:
    """把 `--loose` 下推到每个叶子（`Leaf`/`Group` 均为 frozen dataclass，故重建）。"""
    if not loose:
        return condition
    from ..domain import query_engine as qe

    if isinstance(condition, qe.Leaf):
        return dataclasses.replace(condition, loose=True)
    return dataclasses.replace(
        condition,
        children=tuple(_apply_loose(child, loose) for child in condition.children),
        loose=True,
    )


def _describe(spec: Any, record_count: int | None) -> str:
    """给前端用的字段说明：类型 / 必填 / 完整度（对齐需求文档附录 A）。"""
    type_label = _TYPE_LABELS.get(spec.type, spec.type)
    parts = [f"类型 {type_label}", "必填" if spec.required else "可选"]
    if spec.set_field:
        parts.append("集合字段（对比按集合相似度）")
    if not spec.searchable:
        parts.append("不参与检索")
    if spec.completeness is not None and record_count:
        parts.append(f"完整度 {spec.completeness}/{record_count}")
    return "；".join(parts)


def _shape_fields(model: Any, adapter: Any, shape: Any) -> list[dict[str, Any]]:
    """某个元素结构的字段清单（按声明顺序），供前端按结构切换表单。

    舌诊是唯一多结构模块：结构一 4 字段、结构二 4 字段、结构三 5 字段、
    文献出处 4 字段。字段的**顺序即写回顺序**（`mutation.order_fields`），
    因此这里必须保持 `required` 的声明顺序而不是字典顺序。

    **集合字段必须补进来**：证候的 `prescription` / `qixuejinye_class` 完整度
    只有 1 921 / 1 342，因此没有出现在 `required` 里；但缺了它们，
    前端既渲染不出「推荐方剂」编辑器，也构造不出 §4.1.4.3 的集合条件树。
    `standard_alias` 完整度仅 32 且 `searchable=False`，只作展示字段列出。
    """
    out: list[dict[str, Any]] = []
    names = list(shape.required)
    names += [f for f in adapter.set_fields if f in model.field_names and f not in names]
    category = shape.applies_to[0] if shape.applies_to else None
    for name in names:
        spec = model.spec(name)
        out.append(
            {
                "name": name,
                "type": spec.type if spec else "str",
                "label": adapter.label_of(name, category),
                "key_field": name == shape.key_field,
                "shape": shape.shape_id,
                "required": name in shape.required,
                "set_field": bool(spec and spec.set_field),
            }
        )
    return out


def field_catalog(ctx: ServiceContext, target: str) -> dict[str, Any]:
    """字段目录：类型、必填、标签（按分类）、枚举值。供前端渲染表单与条件树。"""
    model = ctx.model(target)
    adapter = ctx.adapter(target)
    axis = adapter.category_axis

    #: 字段 → 要求它的结构 id 列表。多结构模块下 `required` 由结构决定，
    #: 字段级 `required` 只表示「至少在一个结构里必填」。
    required_in: dict[str, list[str]] = {}
    for shape in adapter.shapes:
        for name in shape.required:
            required_in.setdefault(name, []).append(shape.shape_id)

    fields: list[dict[str, Any]] = []
    for spec in model.fields:
        entry: dict[str, Any] = {
            "name": spec.name,
            "type": spec.type,
            "required": bool(required_in.get(spec.name)) if adapter.shapes else spec.required,
            "searchable": spec.searchable,
            "set_field": spec.set_field,
            "completeness": spec.completeness,
            "label": adapter.label_of(spec.name),
            "description": _describe(spec, model.record_count),
            "required_in_shapes": required_in.get(spec.name, []),
        }
        if spec.enum_ref:
            entry["enum"] = spec.enum_ref
            entry["values"] = sorted(enums.ENUM_SETS.get(spec.enum_ref, ()))
        fields.append(entry)

    if axis is not None:
        fields.insert(
            0,
            {
                "name": CATEGORY_FIELD,
                "type": "str",
                "required": True,
                "searchable": True,
                "label": "分类",
                "description": "知识文件的顶层分类，参与复合唯一键与检索轴",
                "values": list(axis.ordered),
                "value_labels": {k: axis.label_of(k) for k in axis.ordered},
            },
        )

    return {
        "target": adapter.target,
        "dataset": model.key,
        "filename": model.filename,
        "top_level": model.top_level,
        "unique_key": model.unique_key,
        "locate": adapter.locate,
        "fields": fields,
        "field_names": model.field_names,
        "category_axis": (
            {
                "field": axis.field,
                "ordered": list(axis.ordered),
                "labels": {k: axis.label_of(k) for k in axis.ordered},
            }
            if axis
            else None
        ),
        "shapes": [
            {
                "shape_id": shape.shape_id,
                "applies_to": list(shape.applies_to),
                "key_field": shape.key_field,
                "required": list(shape.required),
                "compare_fields": list(shape.compare_fields),
                "fields": _shape_fields(model, adapter, shape),
                "categories": [
                    {
                        "key": key,
                        "label": adapter.category_axis.label_of(key) if adapter.category_axis else key,
                        "labels": adapter.label_map_for(key),
                    }
                    for key in (shape.applies_to or ())
                ],
            }
            for shape in adapter.shapes
        ],
        "set_fields": list(adapter.set_fields),
        "operators": query_engine.operator_catalog(),
        "labels": adapter.label_map_for(
            axis.ordered[0] if axis and axis.ordered else None
        ),
        "labels_by_category": (
            {key: adapter.label_map_for(key) for key in axis.ordered} if axis else {}
        ),
        "module_specific": list(adapter.module_specific),
        "pending": list(adapter.pending),
        "status": adapter.status,
    }


__all__ = ["QueryRequest", "field_catalog", "query"]

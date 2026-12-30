"""查询：多条件查询与命中计数（FR-3，架构文档 §7.1.3）。

两条统一原则（架构文档 §4.6 与 §7.3）：

1. **条件树形状归一化在接口层完成**（`QueryBody.normalized_tree()`），服务层只认
   嵌套树。若直接把需求文档 §4.4.2 的扁平行状透传下去，会得到一个空 children 的
   group —— 求值结果为「全命中」的静默错误。
2. **分类字段名归一化只在分类字典模块做**（`normalize_category_field`）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ...domain.errors import E_USAGE, AppError
from ...infra import config
from ...services import query_records
from ..deps import Context
from ..schemas.query import QueryBody, normalize_category_field

router = APIRouter(prefix="/api", tags=["query"])

#: 顶层为分类字典的模块，其分类是合成字段 `_category`。
_OBJECT_TOP_LEVEL = "object"


def _build_request(context: Context, body: QueryBody) -> query_records.QueryRequest:
    model = context.model(body.target)
    if body.join is not None:
        raise AppError(
            E_USAGE,
            "跨文件联合查询（join）尚未实现",
            field="join",
            value=f"{body.join.with_}:{body.join.on}",
            hint="联表查询属于 FR-3.12，当前版本请在客户端对两次查询结果做内存拼接",
        )

    tree = body.normalized_tree()
    if tree is not None and model.top_level == _OBJECT_TOP_LEVEL:
        tree = normalize_category_field(tree, top_level_object=True)

    return query_records.QueryRequest(
        target=body.target,
        tree=tree,
        order_by=body.order_by,
        order=body.order,
        page=body.page,
        page_size=_page_size(body),
        fields=body.fields,
        loose=body.loose,
        exact=body.exact,
        count_only=body.count_only,
    )


def _page_size(body: QueryBody) -> int:
    """`page_size` 缺省取 `config.DEFAULT_PAGE_SIZE`（§7.1.3 默认值表）。"""
    return body.page_size if body.page_size is not None else config.DEFAULT_PAGE_SIZE


@router.post("/query")
def run_query(body: QueryBody, context: Context) -> dict[str, Any]:
    """多条件查询（FR-3.1~FR-3.11）。

    `page_size` 缺省走 `config.DEFAULT_PAGE_SIZE`，上限 `config.MAX_PAGE_SIZE`；
    `exact=True` 时跳过索引预筛（FR-3.7「精确匹配不依赖索引」）。
    """
    request = _build_request(context, body)
    result = query_records.query(context, request)
    result["count_only"] = False
    return result


@router.post("/query/count")
def count_query(body: QueryBody, context: Context) -> dict[str, Any]:
    """只返回命中条数（FR-3.8）。

    请求体形状与 `/api/query` 完全一致，因此 `QueryBody` 的归一化与校验也都生效；
    差别只在响应里不含 `items`（避免为一次计数加载整页数据）。
    """
    request = _build_request(context, body)
    request.count_only = True
    result = query_records.query(context, request)
    result["count_only"] = True
    return result


__all__ = ["count_query", "router", "run_query"]

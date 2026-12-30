"""接口层路由（架构文档 §5.2）。

模块划分：`datasets`（元数据 / schema / 备份）、`records`（写操作）、`query`（读）、
`compare`（对比与任务）、`maintenance`（体检 / 索引 / 健康检查）。
"""

from . import compare, datasets, maintenance, query, records

#: `app/main.py` 按此顺序注册，保证 OpenAPI 里的分组顺序与架构文档 §7.1 一致。
ALL_ROUTERS = (
    datasets.router,
    records.router,
    query.router,
    compare.router,
    maintenance.router,
)

__all__ = ["ALL_ROUTERS", "compare", "datasets", "maintenance", "query", "records"]


"""HTTP 入口（架构文档 §5.1 的 `app/main.py`）。

装配顺序刻意固定：**中间件 → 异常处理器 → 路由**。
异常处理器必须在路由注册前安装，否则路由内抛出的 `AppError` 会退化成 500 的默认响应。

`uvicorn app.main:app --reload` 启动；`frontend/vite.config.ts` 的 `/api` 代理指向 `:8000`。
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api.deps import REQUEST_ID_HEADER, RequestIdMiddleware
from .api.errors import install_error_handlers
from .api.routers import ALL_ROUTERS
from .infra import config

#: 前端 Vite 开发服务器的默认来源（`localhost` 与 `127.0.0.1` 都要放行）。
DEV_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)

DESCRIPTION = """\
中医药知识库的读写与对比服务。

- **模块元数据**：`GET /api/modules`、`GET /api/datasets/{target}/schema`
  —— 前端**不得硬编码**模块差异（架构文档 §4.6），字段集合、必填项、唯一键、
  分类标签全部从这里取。
- **多条件查询**：`POST /api/query` 接受条件树或「逻辑 + 条件数组」扁平写法；
  `category` 会自动归一化为合成字段 `_category`（仅分类字典模块）。
- **对比**：`pair` / `draft` / `batch` / `jobs`（含 SSE 进度）/ `export`。
- **错误体统一**：`{"status","code","message","target","field","hint","request_id"}`，
  并回写 `X-Request-ID` 响应头用于追溯。
"""


def create_app() -> FastAPI:
    """构建应用。测试用 `httpx.ASGITransport` 直接消费它的返回值。"""
    app = FastAPI(
        title="中医药知识库 API",
        version="0.1.0",
        description=DESCRIPTION,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
    )

    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(DEV_ORIGINS),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER],
    )

    install_error_handlers(app)
    for router in ALL_ROUTERS:
        app.include_router(router)

    @app.get("/", include_in_schema=False)
    def root() -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "tcm-knowledge-base",
                "data_root": str(config.DEFAULT_DATA_ROOT),
                "docs": "/api/docs",
                "health": "/api/health",
            }
        )

    return app


app = create_app()

__all__ = ["app", "create_app"]

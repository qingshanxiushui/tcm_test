"""依赖注入：请求级 `ServiceContext`、进程级 `CompareJobRegistry`、`request_id`。"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from ..infra import config
from ..services.compare_jobs import CompareJobRegistry
from ..services.context import ServiceContext

#: 数据根目录环境变量。测试通过它指向临时副本，从而绝不触碰真实数据（§9.5）。
DATA_ROOT_ENV = "TCM_DATA_ROOT"

#: 请求标识响应头，对齐架构文档 §9.1 的「统一错误体 + 请求可追溯」。
REQUEST_ID_HEADER = "X-Request-ID"

#: 后台对比任务注册表。进程级单例：任务状态需跨请求可见（§7.1 `jobs` 端点）。
_JOB_REGISTRY = CompareJobRegistry()


def data_root() -> Path:
    """解析数据根目录：环境变量优先，默认 `config.DEFAULT_DATA_ROOT`。"""
    override = os.environ.get(DATA_ROOT_ENV)
    if override:
        return Path(override).resolve()
    return Path(config.DEFAULT_DATA_ROOT).resolve()


def get_context() -> ServiceContext:
    """每请求新建上下文 —— `ServiceContext` 只持有路径与无状态仓储，构造代价极低。"""
    return ServiceContext(data_root())


def get_jobs() -> CompareJobRegistry:
    return _JOB_REGISTRY


def get_request_id(request: Request) -> str:
    """沿用调用方带来的 `X-Request-ID`，缺失时生成，保证链路可追溯。"""
    existing = request.headers.get(REQUEST_ID_HEADER)
    if existing:
        return existing
    return uuid.uuid4().hex[:16]


class RequestIdMiddleware(BaseHTTPMiddleware):
    """把 `request_id` 写入 `request.state` 并回写到响应头与错误体。"""

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        request_id = uuid.uuid4().hex[:16]
        incoming = request.headers.get(REQUEST_ID_HEADER)
        if incoming:
            request_id = incoming
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response


def request_id_of(request: Request) -> str:
    """安全读取 `request.state` 里的 `request_id`（异常处理器与路由共用）。"""
    value = getattr(request.state, "request_id", None)
    return value if isinstance(value, str) and value else uuid.uuid4().hex[:16]


async def context_dependency() -> ServiceContext:
    return get_context()


async def jobs_dependency() -> CompareJobRegistry:
    return get_jobs()


Context = Annotated[ServiceContext, Depends(context_dependency)]
Jobs = Annotated[CompareJobRegistry, Depends(jobs_dependency)]


def error_response(payload: dict[str, Any], status_code: int, request_id: str) -> JSONResponse:
    """统一错误响应出口：注入 `request_id` 与 `X-Request-ID` 响应头。"""
    return JSONResponse(
        content=payload,
        status_code=status_code,
        headers={REQUEST_ID_HEADER: request_id},
    )


__all__ = [
    "DATA_ROOT_ENV",
    "REQUEST_ID_HEADER",
    "Context",
    "Jobs",
    "RequestIdMiddleware",
    "context_dependency",
    "data_root",
    "error_response",
    "get_context",
    "get_jobs",
    "get_request_id",
    "jobs_dependency",
    "request_id_of",
]

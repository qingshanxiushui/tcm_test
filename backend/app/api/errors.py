"""异常 → HTTP 状态与错误体映射（架构文档 §5.4 的错误映射表）。

处理顺序：

1. `AppError`：错误码已在 `domain/errors.py` 定义，这里只负责补上 `target`
   与 `request_id`（`AppError.to_dict()` 本身不含 `target`，因为它属于领域对象）；
2. `RequestValidationError`：Pydantic 层的形状错误 → `E_USAGE`（400），
   而不是 FastAPI 默认的 422 —— 对外只有一套错误码，便于前端按 `code` 分支；
3. `StarletteHTTPException`：404 / 405 等，统一成同一个错误体；
4. 兜底 `Exception` → `E_INTERNAL`（500）。该码不在 §5.2 的错误码表内，
   故由接口层自定，并在文档差异附录记录。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..domain.errors import E_NOT_FOUND, E_USAGE, HTTP_STATUS, AppError
from .deps import REQUEST_ID_HEADER, request_id_of

logger = logging.getLogger(__name__)

#: 接口层补充的错误码（§5.2 未定义，见文档差异附录）。
E_INTERNAL = "E_INTERNAL"
E_CANCELLED = "E_CANCELLED"

#: 补充错误码 → HTTP 状态。取消是「与当前状态冲突」，按 409 返回。
EXTRA_HTTP_STATUS: dict[str, int] = {
    E_INTERNAL: 500,
    E_CANCELLED: 409,
}


def status_for(code: str) -> int:
    return HTTP_STATUS.get(code, EXTRA_HTTP_STATUS.get(code, 500))


def error_body(
    code: str,
    message: str,
    *,
    target: str | None = None,
    field: str | None = None,
    value: Any = None,
    hint: str | None = None,
    request_id: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造对外错误体。`target` 与 `request_id` 由接口层补齐（§5.4 `ErrorBody`）。"""
    out: dict[str, Any] = {"status": "error", "code": code, "message": message}
    if target is not None:
        out["target"] = target
    if field is not None:
        out["field"] = field
    if value is not None:
        out["value"] = value
    if hint is not None:
        out["hint"] = hint
    if request_id is not None:
        out["request_id"] = request_id
    if extra:
        out.update(extra)
    return out


def _target_for(request: Request, exc: Exception) -> str | None:
    """`target` 来源：路径参数优先，其次异常自身携带的属性。"""
    path_target = request.path_params.get("target")
    if isinstance(path_target, str) and path_target:
        return path_target
    attr = getattr(exc, "target", None)
    return attr if isinstance(attr, str) and attr else None


def _normalize(error: dict[str, Any]) -> dict[str, Any]:
    """把 Pydantic 的错误项压成前端可读形状（`ctx` 含不可序列化对象，必须剔除）。"""
    return {
        "loc": [str(part) for part in error.get("loc", ())],
        "msg": str(error.get("msg", "")),
        "type": str(error.get("type", "")),
    }


def _reply(body: dict[str, Any], status_code: int) -> JSONResponse:
    return JSONResponse(
        content=body,
        status_code=status_code,
        headers={REQUEST_ID_HEADER: str(body.get("request_id") or "")},
    )


def install_error_handlers(app: FastAPI) -> None:
    """注册全部异常处理器。在 `main.py` 建 app 时调用一次。"""

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        request_id = request_id_of(request)
        body = error_body(
            exc.code,
            exc.message,
            target=_target_for(request, exc),
            field=exc.field,
            value=exc.value,
            hint=exc.hint,
            request_id=request_id,
        )
        logger.info(
            "app_error code=%s target=%s request_id=%s",
            exc.code,
            body.get("target"),
            request_id,
        )
        return _reply(body, status_for(exc.code))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        request_id = request_id_of(request)
        errors = exc.errors()
        first = errors[0] if errors else {}
        location = ".".join(str(part) for part in first.get("loc", ()) if part != "body")
        body = error_body(
            E_USAGE,
            f"请求参数不合法：{first.get('msg', '不满足接口契约')}",
            target=request.path_params.get("target"),
            field=location or None,
            hint="缺少或非法的请求字段，请对照 GET /api/datasets/{target}/schema",
            request_id=request_id,
            extra={"errors": [_normalize(e) for e in errors[:10]]},
        )
        return _reply(body, HTTP_STATUS[E_USAGE])

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        request_id = request_id_of(request)
        code = E_NOT_FOUND if exc.status_code == 404 else E_USAGE
        body = error_body(
            code,
            str(exc.detail),
            target=request.path_params.get("target"),
            request_id=request_id,
        )
        return _reply(body, exc.status_code)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        request_id = request_id_of(request)
        logger.exception("unhandled error request_id=%s", request_id)
        body = error_body(
            E_INTERNAL,
            f"服务内部错误：{exc}",
            target=request.path_params.get("target"),
            hint="请携带 request_id 反馈；该错误码为接口层补充定义",
            request_id=request_id,
        )
        return _reply(body, EXTRA_HTTP_STATUS[E_INTERNAL])


__all__ = [
    "EXTRA_HTTP_STATUS",
    "E_CANCELLED",
    "E_INTERNAL",
    "error_body",
    "install_error_handlers",
    "status_for",
]

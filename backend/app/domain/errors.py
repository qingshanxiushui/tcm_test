"""错误码与结构化问题对象。

错误码以《需求说明文档》§5.2 为准（架构文档 §5.4 已说明：对外契约以 §5.2 为准，
§8.9 示例中的 `ERR_*` 为同一 `code` 的另一套书写形式，本实现统一采用 §5.2 的短码）。
"""

from __future__ import annotations

import dataclasses
from typing import Any, Literal

#: 校验类错误（需求文档 §5.2）。
E_DUP_KEY = "E_DUP_KEY"
E_MISSING_FIELD = "E_MISSING_FIELD"
E_INVALID_ENUM = "E_INVALID_ENUM"
E_INVALID_TYPE = "E_INVALID_TYPE"
E_NOT_FOUND = "E_NOT_FOUND"
E_WRITE_FAILED = "E_WRITE_FAILED"
E_PARSE_FAILED = "E_PARSE_FAILED"
E_USAGE = "E_USAGE"
E_QUERY_SYNTAX = "E_QUERY_SYNTAX"

#: 告警（非错误）。
W_ENUM_UNKNOWN = "W_ENUM_UNKNOWN"
W_EXTRA_FIELD = "W_EXTRA_FIELD"
W_MISSING_FIELD = "W_MISSING_FIELD"
W_CATEGORY_UNSPECIFIED = "W_CATEGORY_UNSPECIFIED"
W_UNKNOWN_FIELD = "W_UNKNOWN_FIELD"
W_INDEX_STALE = "W_INDEX_STALE"
W_TRUNCATED = "W_TRUNCATED"
#: 引用一致性告警（§4.1.5）：证候 `prescription.pre_name` 指向的方剂不在方剂模块中。
W_DANGLING_REF = "W_DANGLING_REF"

#: 全部错误码。
ERROR_CODES: tuple[str, ...] = (
    E_DUP_KEY,
    E_MISSING_FIELD,
    E_INVALID_ENUM,
    E_INVALID_TYPE,
    E_NOT_FOUND,
    E_WRITE_FAILED,
    E_PARSE_FAILED,
    E_USAGE,
    E_QUERY_SYNTAX,
)

#: 全部告警码。
WARNING_CODES: tuple[str, ...] = (
    W_ENUM_UNKNOWN,
    W_EXTRA_FIELD,
    W_MISSING_FIELD,
    W_CATEGORY_UNSPECIFIED,
    W_UNKNOWN_FIELD,
    W_INDEX_STALE,
    W_TRUNCATED,
    W_DANGLING_REF,
)

Category = Literal["error", "warning"]

#: 错误码 → HTTP 状态，对应架构文档 §5.4 的映射表。
HTTP_STATUS: dict[str, int] = {
    E_DUP_KEY: 409,
    E_MISSING_FIELD: 422,
    E_INVALID_ENUM: 422,
    E_INVALID_TYPE: 422,
    E_QUERY_SYNTAX: 422,
    E_USAGE: 400,
    E_NOT_FOUND: 404,
    E_WRITE_FAILED: 500,
    E_PARSE_FAILED: 500,
}

#: 错误码 → CLI 退出码，对应需求文档 §8.9。
EXIT_CODE: dict[str, int] = {
    E_QUERY_SYNTAX: 4,
    E_USAGE: 4,
    E_DUP_KEY: 2,
    E_MISSING_FIELD: 2,
    E_INVALID_ENUM: 2,
    E_INVALID_TYPE: 2,
    E_NOT_FOUND: 1,
    E_WRITE_FAILED: 3,
    E_PARSE_FAILED: 3,
}


@dataclasses.dataclass(frozen=True)
class Issue:
    """单条校验结果。`field` 为字段路径，便于前端定位到具体输入项。"""

    code: str
    message: str
    category: Category = "error"
    field: str | None = None
    value: Any = None
    hint: str | None = None
    category_key: str | None = None

    @property
    def is_error(self) -> bool:
        return self.category == "error"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "category": self.category,
        }
        if self.field is not None:
            out["field"] = self.field
        if self.value is not None:
            out["value"] = self.value
        if self.hint is not None:
            out["hint"] = self.hint
        if self.category_key is not None:
            out["category_key"] = self.category_key
        return out


class AppError(Exception):
    """带错误码的领域异常，由接口层映射为 HTTP 状态与错误体。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field: str | None = None,
        value: Any = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.value = value
        self.hint = hint

    @property
    def http_status(self) -> int:
        return HTTP_STATUS.get(self.code, 500)

    @property
    def exit_code(self) -> int:
        return EXIT_CODE.get(self.code, 3)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": "error",
            "code": self.code,
            "message": self.message,
        }
        if self.field is not None:
            out["field"] = self.field
        if self.value is not None:
            out["value"] = self.value
        if self.hint is not None:
            out["hint"] = self.hint
        return out


class NotFoundError(AppError):
    def __init__(self, message: str, **kwargs: Any) -> None:
        super().__init__(E_NOT_FOUND, message, **kwargs)

"""对比 DTO（FR-4 对比，架构文档 §7.1.4）。

`left` / `right` 接受两种写法：

* 字符串 —— 完整主键。脉诊 / 舌诊的主键是**复合键** `分类\\x1f名称`；
* 对象 `{"name": ..., "category": ...}` —— 由接口层用
  `domain.modules.make_composite_key` 组装成复合键。

这样既兼容「前端从查询结果里拿到 `key` 直接贴过来」，也兼容
「用户手填名称 + 分类」两种用法。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, Field, model_validator

from .common import StrictModel

#: `domain.differ.ALGORITHMS`。
Similarity = Literal["auto", "edit_distance", "jaccard", "dice", "overlap"]

#: 导出格式（`services.compare_records.export` 只接受这三种）。`md` 是 `markdown` 的别名。
ExportFormat = Literal["json", "markdown", "md"]


class CompareRef(StrictModel):
    """一个对比目标：完整主键，或「名称 + 分类」。"""

    key: str | None = None
    name: str | None = None
    category: str | None = None

    @model_validator(mode="after")
    def _check(self) -> CompareRef:
        if not self.key and not self.name:
            raise ValueError("必须给出 key，或 name（可配合 category）")
        return self

    def resolved(self) -> str:
        """服务层要的「位置表达式」：复合键或裸名称。

        分类优先取 `category`；若 `key` 已自带分类前缀（含分隔符）则原样返回。
        """
        if self.key:
            return self.key
        assert self.name is not None
        return self.name


class ComparePairRequest(StrictModel):
    """`POST /api/compare/pair`（FR-4.1~FR-4.4 / FR-4.7）。"""

    target: str
    left: str | CompareRef
    right: str | CompareRef
    left_category: str | None = None
    right_category: str | None = None
    fields: list[str] | None = None
    set_field: str | None = None
    similarity: Similarity = "auto"
    with_distance: bool = True


class DraftCompareRequest(StrictModel):
    """`POST /api/compare/draft`（FR-4.5 草案查重）。"""

    target: str
    draft: dict[str, Any]
    top: int = Field(default=10, ge=1, le=200)
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    fields: list[str] | None = None
    set_field: str | None = None
    similarity: Similarity = "auto"
    exclude_key: str | None = None
    path: str | None = Field(default=None, exclude=True, deprecated=True)


class BatchCompareRequest(StrictModel):
    """`POST /api/compare/batch`（FR-4.6 两两对比）。

    `async_run` 为 `None` 时由 `compare_jobs.should_run_async` 按组合数自动决策。
    """

    target: str
    top: int = Field(default=20, ge=1, le=200)
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    fields: list[str] | None = None
    set_field: str | None = None
    similarity: Similarity = "auto"
    category: str | None = None
    async_run: bool | None = Field(
        default=None,
        alias="async",
        serialization_alias="async",
        validation_alias=AliasChoices("async", "async_run"),
    )


class ExportPairSpec(StrictModel):
    """导出请求里的一对。"""

    left: str | CompareRef
    right: str | CompareRef
    left_category: str | None = None
    right_category: str | None = None


class ExportCompareRequest(StrictModel):
    """`POST /api/compare/export`（FR-4.8 导出 JSON / Markdown）。

    三种表达方式（优先级从高到低）：`pairs` → `baseline × right_keys` → `left_keys × right_keys`。
    """

    target: str
    pairs: list[ExportPairSpec] = Field(default_factory=list)
    left_keys: list[str] = Field(default_factory=list)
    right_keys: list[str] = Field(default_factory=list)
    baseline: str | CompareRef | None = None
    fields: list[str] | None = None
    set_field: str | None = None
    similarity: Similarity = "auto"
    format: ExportFormat = "json"


__all__ = [
    "BatchCompareRequest",
    "ComparePairRequest",
    "CompareRef",
    "DraftCompareRequest",
    "ExportCompareRequest",
    "ExportFormat",
    "ExportPairSpec",
    "Similarity",
]

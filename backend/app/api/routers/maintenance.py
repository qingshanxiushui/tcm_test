"""维护：全库体检、索引重建、健康检查（架构文档 §7.1.5 与 §10.1）。

`/api/maintenance/validate` 与 `/api/maintenance/reindex` 都是**可能长时间运行**的
运维操作，因此返回体里带上耗时的条目数与索引规模，便于判断是否需要改走异步。
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from ...domain import validator
from ...domain.models import MODELS
from ...domain.modules import ModuleAdapter
from ..deps import Context

router = APIRouter(prefix="/api", tags=["maintenance"])


def _references_for(
    context: Context,
    adapter: ModuleAdapter,
    cache: dict[str, set[str]],
) -> dict[str, set[str]]:
    """按需为跨模块引用字段收集「已知名称」基准（§4.1.5）。

    只加载确实被引用的数据集，且整个请求内只加载一次 —— 证候模块引用方剂，
    而 `formula.json` 有 35 MB，不能为了体检而把它变成每次请求的固定开销。
    """
    if not adapter.reference_fields:
        return {}
    known: dict[str, set[str]] = {}
    for target in sorted(adapter.reference_fields.values()):
        model = MODELS.get(target)
        if model is None:
            continue
        if target not in cache:
            cache[target] = validator.collect_names(
                model.unique_key, context.dataset(target).records
            )
        known[target] = cache[target]
    return known


@router.post("/maintenance/validate")
def validate_all(context: Context) -> dict[str, Any]:
    """对全部数据集跑一遍字段级校验，汇总错误与告警（FR-4.9、§8.4）。"""
    started = time.perf_counter()
    reports: list[dict[str, Any]] = []
    total_errors = 0
    total_warnings = 0
    reference_cache: dict[str, set[str]] = {}

    for model in MODELS.values():
        adapter = context.adapter(model.key)
        dataset = context.dataset(model.key)
        issues, stats = validator.validate_dataset(
            model,
            adapter,
            dataset.records,
            references=_references_for(context, adapter, reference_cache),
        )
        errors = [i.to_dict() for i in issues if i.is_error]
        warnings = [i.to_dict() for i in issues if not i.is_error]
        total_errors += len(errors)
        total_warnings += len(warnings)
        reports.append(
            {
                "target": adapter.target,
                "label": model.label or model.key,
                "status": "error" if errors else ("warning" if warnings else "ok"),
                "stats": stats,
                "errors": errors,
                "warnings": warnings,
                "index": context.index_status().get("datasets", {}).get(model.key),
            }
        )

    return {
        "status": "ok",
        "action": "validate",
        "datasets": len(reports),
        "total_errors": total_errors,
        "total_warnings": total_warnings,
        "items": reports,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
    }


@router.post("/maintenance/reindex")
def reindex(
    context: Context,
    force: bool = True,
    target: str | None = None,
) -> dict[str, Any]:
    """重建索引（架构文档 §6.3「索引构建与失效」）。

    `target` 只用于**报告**该模块的索引状态：`IndexDb.build` 的粒度是整库 ——
    索引是跨数据集的单一 SQLite 文件，缺少单表重建的收益（§6.2 选型理由）。
    """
    started = time.perf_counter()
    if target is not None:
        context.model(target)
    result = context.ensure_index(force=force)
    result["action"] = "reindex"
    result["target"] = target
    result["status"] = context.index_status()
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
    return result


@router.get("/health")
def health(context: Context) -> dict[str, Any]:
    """健康检查：数据文件可用性 + 索引可用性 + 是否为陈旧索引。"""
    index = context.index_status()
    datasets: list[dict[str, Any]] = []
    healthy = True
    for model in MODELS.values():
        try:
            describe = context.store.describe(model)
        except Exception as exc:  # 单个数据集损坏不应让整个探针失败
            healthy = False
            datasets.append(
                {"target": model.key, "available": False, "error": str(exc)}
            )
            continue
        datasets.append(
            {
                "target": model.key,
                "available": True,
                "records": describe["records"],
                "bytes": describe["bytes"],
                "mtime": describe["mtime"],
            }
        )
    return {
        "status": "ok" if healthy else "degraded",
        "healthy": healthy,
        "version": _version(),
        "data_root": str(context.data_root),
        "index": index,
        "datasets": datasets,
    }


def _version() -> str:
    try:
        from importlib.metadata import PackageNotFoundError, version

        return version("tcm-knowledge-base")
    except (PackageNotFoundError, ValueError):
        return "0.1.0"


__all__ = ["router"]

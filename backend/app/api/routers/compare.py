"""对比：两条目对比、草案查重、批量两两、任务状态与事件流、导出（FR-4，架构文档 §7.1.4）。

三条与文档存在差异的实现约定（已记入《架构设计文档》附录 D）：

1. **批次规模自动决定同步 / 异步**（`compare_jobs.should_run_async`）：候选对数超过
   `config.COMPARE_ASYNC_PAIRS` 时改走后台任务，避免同步请求长期占用连接（§9.5）。
   `async=false` 可强制同步，`async=true` 可强制异步。
2. **SSE 用 `StreamingResponse` 手拼 `event:`/`data:` 帧**：`CompareJobRegistry.stream()`
   产出的是 `{"event", "data"}` 结构，本层只做序列化，不改变服务层的事件语义。
3. **导出直接回文件流 + `Content-Disposition`**：`services.export` 返回的是内存里的
   文本快照，接口层负责补上下载头（需求文档 §8.11 的「导出」）。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, Response, status
from fastapi.responses import StreamingResponse

from ...domain.errors import E_USAGE, AppError
from ...services import compare_records as svc
from ...services.compare_jobs import should_run_async
from ..deps import Context, Jobs
from ..schemas.compare import (
    BatchCompareRequest,
    ComparePairRequest,
    CompareRef,
    DraftCompareRequest,
    ExportCompareRequest,
)

router = APIRouter(prefix="/api/compare", tags=["compare"])

#: SSE 响应头：关掉代理缓冲，否则事件会被攒到最后一起发（§10.2）。
_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _ref(value: str | CompareRef | None) -> str:
    if value is None:
        raise AppError(E_USAGE, "缺少对比目标", field="key")
    if isinstance(value, str):
        return value
    return value.resolved()


@router.post("/pair")
def compare_pair(body: ComparePairRequest, context: Context) -> dict[str, Any]:
    """两条目逐字段对比（FR-4.1~FR-4.4、FR-4.7）。

    左右目标都接受「完整主键」或「名称 + category」；复合键模块仅给名称且
    同名跨分类重复时返回 `E_USAGE` 并列出候选分类（需求文档 §4.1.4.2）。
    """
    request = svc.PairRequest(
        target=body.target,
        left=_ref(body.left),
        right=_ref(body.right),
        left_category=body.left_category,
        right_category=body.right_category,
        fields=body.fields,
        set_field=body.set_field,
        similarity=body.similarity,
        with_distance=body.with_distance,
    )
    return svc.compare_pair(context, request)


@router.post("/draft")
def compare_draft(body: DraftCompareRequest, context: Context) -> dict[str, Any]:
    """新增前查重（FR-4.5、§8.7）：草案 vs 库内全体，返回 Top-N 近邻。"""
    request = svc.DraftRequest(
        target=body.target,
        draft=body.draft,
        top=body.top,
        threshold=body.threshold,
        fields=body.fields,
        set_field=body.set_field,
        similarity=body.similarity,
        exclude_key=body.exclude_key,
    )
    return svc.compare_draft(context, request)


@router.post("/batch")
def compare_batch(body: BatchCompareRequest, context: Context, jobs: Jobs) -> Response:
    """批量两两对比（FR-4.6）。

    `async` 缺省时按 `should_run_async(条数)` 决策：默认阈值下舌诊（117 条 → 6,786 对）
    仍走同步，而证候（1 953 条 → 1 905 978 对）必然是后台任务。
    """
    request = svc.BatchRequest(
        target=body.target,
        top=body.top,
        threshold=body.threshold,
        fields=body.fields,
        set_field=body.set_field,
        similarity=body.similarity,
        category=body.category,
    )

    run_async = body.async_run
    if run_async is None:
        run_async = should_run_async(_record_count(context, request))
    if not run_async:
        return _json(svc.compare_batch(context, request))

    job = svc.start_batch_job(context, request, jobs)
    payload = job.summary()
    payload["async"] = True
    return _json(payload, status_code=status.HTTP_202_ACCEPTED)


@router.get("/jobs")
def list_jobs(jobs: Jobs) -> dict[str, Any]:
    """任务列表（含终态任务，直到超出 TTL 才回收）。"""
    items = jobs.list_jobs()
    return {"status": "ok", "count": len(items), "items": items}


@router.get("/jobs/{job_id}")
def get_job(job_id: str, jobs: Jobs) -> dict[str, Any]:
    """轮询任务状态。`available=true` 时结果已经就绪，随响应一并返回。"""
    job = jobs.get(job_id)
    summary = job.summary()
    if job.result is not None:
        summary["result"] = job.result
    return {"status": "ok", **summary}


@router.post("/jobs/{job_id}:cancel")
def cancel_job(job_id: str, jobs: Jobs) -> dict[str, Any]:
    """取消后台任务。计算本身无法中断（纯函数无检查点），因此只阻止结果被采纳。"""
    job = jobs.cancel(job_id)
    return {"status": "ok", **job.summary()}


@router.get("/jobs/{job_id}/events")
def stream_job(job_id: str, jobs: Jobs) -> StreamingResponse:
    """SSE 进度流（FR-4.6 的进度反馈）。

    首帧是任务快照，随后是 `progress`，终帧为 `done` / `error`；长时间无进展时插
    `ping` 保活（`max_pings` 限制空转次数，避免客户端断开后线程长期驻留）。
    """
    jobs.get(job_id)
    return StreamingResponse(
        _sse(jobs.stream(job_id)),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/export")
def export(body: ExportCompareRequest, context: Context) -> Response:
    """导出对比结果（FR-4.8）。

    `format=json` 回 `application/json` 附件，`format=markdown` / `md` 回 `text/markdown`。
    文件名由服务层生成（`compare-{target}-{时间戳}.{ext}`）。
    """
    pairs = [
        svc.PairRequest(
            target=body.target,
            left=_ref(spec.left),
            right=_ref(spec.right),
            left_category=spec.left_category,
            right_category=spec.right_category,
            fields=body.fields,
            set_field=body.set_field,
            similarity=body.similarity,
        )
        for spec in body.pairs
    ]
    request = svc.ExportRequest(
        target=body.target,
        pairs=pairs,
        left_keys=list(body.left_keys),
        right_keys=list(body.right_keys),
        baseline=_ref(body.baseline) if body.baseline is not None else None,
        fields=body.fields,
        set_field=body.set_field,
        similarity=body.similarity,
        format=body.format,
    )
    result = svc.export(context, request)
    return Response(
        content=result["content"],
        media_type=result["media_type"],
        headers={"Content-Disposition": f'attachment; filename="{result["filename"]}"'},
    )


def _record_count(context: Context, request: svc.BatchRequest) -> int:
    """只数条数，不构建候选对 —— 决策异步与否的成本必须远低于任务本身。"""
    dataset = context.dataset(request.target)
    if request.category is None:
        return len(dataset.records)
    axis = dataset.adapter.category_axis
    if axis and request.category not in axis.ordered:
        raise AppError(
            E_USAGE,
            f"未知分类：{request.category}",
            field="category",
            value=request.category,
            hint="可用分类：" + "、".join(axis.ordered),
        )
    return sum(
        1 for record in dataset.records if record.get("_category") == request.category
    )


def _sse(events: Iterator[dict[str, Any]]) -> Iterator[bytes]:
    """把 `{"event","data"}` 结构序列化成 SSE 帧（`data` 必为单行 JSON）。"""
    for item in events:
        payload = json.dumps(item["data"], ensure_ascii=False, separators=(",", ":"))
        yield f"event: {item['event']}\ndata: {payload}\n\n".encode()
    yield b": stream closed\n\n"


def _json(payload: dict[str, Any], *, status_code: int = 200) -> Response:
    return Response(
        content=json.dumps(payload, ensure_ascii=False),
        media_type="application/json; charset=utf-8",
        status_code=status_code,
    )


__all__ = ["router"]

"""批量对比的后台任务与进度（架构文档 §5.2 的 `services/compare_jobs.py`）。

设计要点：

- **进程内注册表**。单进程部署（Uvicorn 单 worker）足够；横向扩容为多 worker 时
  换成 Redis / 数据库支撑的注册表，本类对外接口无需变化。
- **事件双通道**：既保留队列供 SSE 重放，也在任务对象上保存最终结果供轮询
  （`GET /api/compare/jobs/{job_id}`），避免前端错过流式事件后拿不到结果。
- **线程而非进程**：对比是纯 CPU 密集的字符运算，GIL 下多进程收益有限，
  而进程池会让 `ServiceContext` 无法共享；任务入口全部走异步接口，不阻塞请求线程。
"""

from __future__ import annotations

import dataclasses
import threading
import time
import uuid
from collections.abc import Iterator
from queue import Empty, Queue
from typing import Any

from ..domain.errors import E_NOT_FOUND, AppError
from ..infra import config


@dataclasses.dataclass
class CompareJob:
    """一次批量对比任务的状态与结果。"""

    job_id: str
    target: str
    status: str = "running"
    progress: float = 0.0
    message: str = ""
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    created_at: float = 0.0
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "job_id": self.job_id,
            "target": self.target,
            "status": self.status,
            "progress": round(self.progress, 6),
            "created_at": _iso(self.created_at),
        }
        if self.message:
            out["message"] = self.message
        if self.finished_at:
            out["finished_at"] = _iso(self.finished_at)
            out["elapsed_ms"] = round((self.finished_at - self.created_at) * 1000, 3)
        if self.result is not None:
            out["result"] = self.result
        if self.error is not None:
            out["error"] = self.error
        return out

    def summary(self) -> dict[str, Any]:
        """`GET /api/compare/jobs/{job_id}` 的轻量视图：不含大结果集。"""
        return {
            "job_id": self.job_id,
            "target": self.target,
            "status": self.status,
            "progress": round(self.progress, 6),
            "created_at": _iso(self.created_at),
            "finished_at": _iso(self.finished_at) if self.finished_at else None,
            "message": self.message or None,
            "error": self.error,
            "available": self.result is not None,
        }


def _iso(stamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(stamp))


class CompareJobRegistry:
    """批量对比任务的注册表与事件流。"""

    def __init__(self, *, ttl_seconds: float = config.COMPARE_JOB_TTL_SECONDS) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, CompareJob] = {}
        self._queues: dict[str, Queue[dict[str, Any]]] = {}
        self._ttl = ttl_seconds

    # -- 生命周期 -----------------------------------------------------------

    def create(self, target: str) -> CompareJob:
        job = CompareJob(
            job_id=f"cmp-{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:6]}",
            target=target,
            created_at=time.time(),
        )
        with self._lock:
            self._purge_locked()
            self._jobs[job.job_id] = job
            self._queues[job.job_id] = Queue()
        return job

    def get(self, job_id: str) -> CompareJob:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise AppError(
                E_NOT_FOUND,
                f"任务不存在或已过期：{job_id}",
                field="job_id",
                value=job_id,
                hint=f"批量任务结果保留 {int(self._ttl)} 秒，可重新提交",
            )
        return job

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self._jobs.values())
        return [job.summary() for job in sorted(jobs, key=lambda j: j.created_at, reverse=True)]

    def cancel(self, job_id: str) -> CompareJob:
        """标记任务已取消。已进入 `differ` 的计算无法中断（纯函数、无检查点），
        因此这里只阻止结果被采纳，并让前端立即收到终态。"""
        job = self.get(job_id)
        if job.status == "running":
            job.status = "cancelled"
            job.message = "已取消。若计算已开始，其结果将被丢弃。"
            job.finished_at = time.time()
            self.publish(job_id, "error", {"status": "error", "code": "E_CANCELLED", "message": job.message})
        return job

    def _purge_locked(self) -> None:
        now = time.time()
        expired = [
            job_id
            for job_id, job in self._jobs.items()
            if job.status != "running" and now - job.created_at > self._ttl
        ]
        for job_id in expired:
            self._jobs.pop(job_id, None)
            self._queues.pop(job_id, None)

    # -- 事件 ---------------------------------------------------------------

    def publish(self, job_id: str, event: str, data: dict[str, Any]) -> None:
        with self._lock:
            queue = self._queues.get(job_id)
        if queue is not None:
            queue.put({"event": event, "data": data})

    def stream(
        self, job_id: str, *, timeout: float = 15.0, max_pings: int = 20
    ) -> Iterator[dict[str, Any]]:
        """产出 SSE 事件：先发一次快照，再转发进度，以 `done` / `error` 收束。

        `max_pings` 限制空转次数，避免客户端断开后线程长期驻留。
        """
        yield {"event": "snapshot", "data": self.get(job_id).summary()}
        with self._lock:
            queue = self._queues.get(job_id)
        if queue is None:
            return
        pings = 0
        while True:
            try:
                item = queue.get(timeout=timeout)
            except Empty:
                pings += 1
                status = self.get(job_id).status
                if status != "running" or pings > max_pings:
                    return
                yield {"event": "ping", "data": {"job_id": job_id}}
                continue
            yield item
            if item["event"] in ("done", "error"):
                return


def should_run_async(record_count: int) -> bool:
    """候选对数超过阈值时改走异步任务，避免同步请求长时间占用连接（§9.5）。"""
    return record_count * max(record_count - 1, 0) // 2 > config.COMPARE_ASYNC_PAIRS


__all__ = ["CompareJob", "CompareJobRegistry", "should_run_async"]

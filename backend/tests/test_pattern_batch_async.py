"""批量对比的同步 / 异步决策测试（标记 `api`）。

覆盖 `POST /api/compare/batch` 在**不传 `async`** 时的规模决策（`should_run_async`）：
舌诊 117 条 → 6,786 对走同步，证候 1,953 条 → 1,905,978 对走后台任务。

**为什么 worker 被桩掉**：证候批次的候选对是**全量 O(n²) 扫描且无早退**
（`differ.batch_pairs` —— `top` / `threshold` / `fields` 都只减小每对成本、不减少对数，
`top` 仅在收集后截断）。因此一次真实批次要跑两分钟以上，且 `start_batch_job` 用的是
`daemon=True` **线程**，`api_client` 夹具销毁**不会**终止它。实测后果：紧随其后的用例
fixture（索引重建 + 35 MB 方剂副本）被 CPU 挤占，setup 从 9 秒恶化到 **149 秒**。
这里只替换 worker 的 CPU 计算，**请求体、真实数据条数、决策函数、任务注册表、线程与
响应契约全部走真实路径**。

本文件只读真实数据副本（`api_client` 夹具），不写任何数据文件。
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

pytestmark = [pytest.mark.api, pytest.mark.pattern]

PATTERN = "pattern"
PATTERN_RECORDS = 1953
TONGUE = "tongue"
TONGUE_RECORDS = 117
#: `config.COMPARE_ASYNC_PAIRS` 的默认值（候选对数超过它才转后台）。
DEFAULT_ASYNC_PAIRS = 40000
#: `compare_job.summary()` 的键集合；`async` 是路由额外补上的标记。
JOB_SUMMARY_KEYS = {
    "job_id",
    "target",
    "status",
    "progress",
    "created_at",
    "finished_at",
    "message",
    "error",
    "available",
    "async",
}


def _candidate_pairs(records: int) -> int:
    return records * (records - 1) // 2


def _await_terminal(
    client: Any, job_id: str, release: threading.Event, *, timeout: float = 10.0
) -> dict[str, Any]:
    """放行被闸住的 worker，再轮询到终态。

    `202` 只表示任务已建立，不代表计算已经开始；`status` 必须在放行之后才可能变成
    `done`，因此这里对「终态是否已被采纳」是**确定性**的，不依赖线程调度时序。
    """
    release.set()
    deadline = time.monotonic() + timeout
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = client.get(f"/api/compare/jobs/{job_id}").json()
        if status["status"] != "running":
            return status
        time.sleep(0.01)
    raise AssertionError(f"任务 {job_id} 在 {timeout}s 内未到终态：{status}")


def test_batch_small_scope_runs_synchronously(api_client) -> None:
    """舌诊 117 条 → 6,786 对，低于阈值，必须**同步**返回 200 而不是 202。"""
    resp = api_client.post("/api/compare/batch", json={"target": TONGUE, "top": 1})
    assert resp.status_code == 200

    body = resp.json()
    assert body["status"] == "ok"
    assert body["action"] == "batch"
    assert body["target"] == TONGUE
    assert body["records"] == TONGUE_RECORDS
    assert body["candidate_pairs"] == _candidate_pairs(TONGUE_RECORDS)
    assert body["candidate_pairs"] <= DEFAULT_ASYNC_PAIRS
    # 同步分支只回服务层结果，没有 `async` 标记（异步分支才会加上它）。
    assert "async" not in body


def test_async_decision_follows_candidate_pairs() -> None:
    """阈值附近的对数决策必须两侧都覆盖：舌诊低于阈值、证候高于阈值。"""
    from app.services.compare_jobs import should_run_async

    assert should_run_async(TONGUE_RECORDS) is False
    assert _candidate_pairs(TONGUE_RECORDS) <= DEFAULT_ASYNC_PAIRS
    assert should_run_async(PATTERN_RECORDS) is True
    assert _candidate_pairs(PATTERN_RECORDS) > DEFAULT_ASYNC_PAIRS


def test_batch_defaults_to_async_for_large_scope(
    api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """候选对数超过阈值时，不传 `async` 也必须转后台任务并回报 202。

    worker 里的 `_run_batch` 被换成**带闸门**的桩：它记录收到的请求后阻塞，直到测试
    放行。这样 `202` 的响应体必然还是 `running` 初态，放行后再断言终态 ——
    既不付出 O(n²) 计算代价，也不依赖线程调度时序。
    """
    from app.services import compare_records as svc

    release = threading.Event()
    entered = threading.Event()
    seen: list[Any] = []

    def _gated(dataset: Any, entries: list[Any], request: Any) -> dict[str, Any]:
        seen.append(request)
        entered.set()
        assert release.wait(10.0), "worker 未被放行"
        assert request.target == PATTERN
        assert len(entries) == PATTERN_RECORDS, "worker 拿到的是真实条数"
        return {
            "stubbed": True,
            "candidate_pairs": _candidate_pairs(PATTERN_RECORDS),
            "returned": 0,
        }

    monkeypatch.setattr(svc, "_run_batch", _gated, raising=True)

    resp = api_client.post("/api/compare/batch", json={"target": PATTERN, "top": 1})
    assert resp.status_code == 202

    job = resp.json()
    assert set(job) == JOB_SUMMARY_KEYS
    assert job["job_id"].startswith("cmp-")
    assert job["target"] == PATTERN
    assert job["status"] == "running"
    assert job["progress"] == 0.0
    assert job["available"] is False
    assert job["finished_at"] is None
    assert job["message"] is None
    assert job["error"] is None
    # 决策来源是 `should_run_async(large_scope)`，不是请求显式要求。
    assert job["async"] is True

    assert entered.wait(10.0), "worker 线程未启动"
    assert len(seen) == 1
    assert seen[0].target == PATTERN
    assert seen[0].top == 1

    status = _await_terminal(api_client, job["job_id"], release)
    assert status["status"] == "done"
    assert status["progress"] == 1.0
    assert status["available"] is True
    # 桩的返回值被真正采纳（说明结果走的是注册表而非其它通道）。
    assert status["result"]["stubbed"] is True
    assert status["result"]["candidate_pairs"] == _candidate_pairs(PATTERN_RECORDS)
    assert status["error"] is None
    assert "完成" in status["message"]
    assert str(_candidate_pairs(PATTERN_RECORDS)) in status["message"]

    listing = api_client.get("/api/compare/jobs").json()
    assert listing["count"] >= 1
    assert any(item["job_id"] == job["job_id"] for item in listing["items"])

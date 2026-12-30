"""方剂模块批量对比的同步 / 异步决策测试（标记 `api` + `formula`）。

覆盖 `POST /api/compare/batch` 在**不传 `async`** 时的规模决策（`should_run_async`）：
方剂 24 968 条 → 311 688 028 对，远超阈值 40 000，因此**默认转后台任务**并回报 `202`。

**为什么这里必须把 worker 桩掉**：`differ.batch_pairs` 是**全量 O(n²) 扫描且无早退**
（`top` / `threshold` / `fields` 都只减小每对成本、不减少对数）。方剂 3.1 亿对的真实
计算是**分钟级甚至更久**，绝不能在测试里真跑。这里只替换 worker 的 CPU 计算，
**请求体、真实数据条数、决策函数、任务注册表、线程与响应契约全部走真实路径**；
桩内部再断言 worker 拿到的是真实条数，保证「被替换的只有计算」这一点本身也被验证。

方剂**没有**同步全量用例：3.1 亿对没有可接受的真实耗时，而规模只影响耗时、不影响
语义——单对对比的语义（含 `composition` 的分词归一化与集合相似度）由
`test_api_formula.py` 的 `compare/pair` / `compare/export` 用例已覆盖。

worker 是 `daemon=True` 的**线程**，`api_client` 夹具销毁不会终止它；本文件的桩全部
受闸门控制、且测试结束前必然放行，因此不会留下残余 CPU 挤占后续用例的 fixture
（索引重建 + 35 MB 方剂副本）。

本文件只读真实数据副本（`api_client` 夹具），不写任何数据文件。
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

pytestmark = [pytest.mark.api, pytest.mark.formula]

FORMULA = "formula"
FORMULA_RECORDS = 24968
#: `config.COMPARE_ASYNC_PAIRS` 的默认值（候选对数超过它才转后台）。
DEFAULT_ASYNC_PAIRS = 40000
#: `CompareJob.summary()` 的键集合（9 键）。`async` 只在 202 响应体上额外补一个。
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
}
#: `GET /api/compare/jobs` 的顶层键集合。
JOB_LISTING_KEYS = {"status", "count", "items"}


def _candidate_pairs(records: int) -> int:
    return records * (records - 1) // 2


def _await_terminal(
    client: Any, job_id: str, release: threading.Event, *, timeout: float = 20.0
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


def test_async_decision_boundary_and_formula_scope() -> None:
    """阈值决策的边界：跨过 40 000 对就必须转后台，方剂 3.1 亿对远在阈值之上。"""
    from app.services.compare_jobs import should_run_async

    assert DEFAULT_ASYNC_PAIRS == 40000
    # 阈值两侧的相邻规模：283 条 → 39 903 对（同步），284 条 → 40 186 对（后台）。
    assert _candidate_pairs(283) == 39903
    assert should_run_async(283) is False
    assert _candidate_pairs(284) == 40186
    assert should_run_async(284) is True

    pairs = _candidate_pairs(FORMULA_RECORDS)
    assert pairs == 311688028
    assert pairs > DEFAULT_ASYNC_PAIRS
    assert should_run_async(FORMULA_RECORDS) is True
    # 退化规模不产生候选对，绝不能因为 `n - 1` 为负而误判为「转后台」。
    assert _candidate_pairs(1) == 0
    assert should_run_async(1) is False
    assert should_run_async(0) is False


def test_batch_defaults_to_async_for_large_scope(
    api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """候选对数超过阈值时，不传 `async` 也必须转后台任务并回报 202。

    worker 里的 `_run_batch` 被换成**带闸门**的桩：它记录收到的请求后阻塞，直到测试
    放行。这样 `202` 的响应体必然还是 `running` 初态，放行后再断言终态——既不付出
    3.1 亿对的计算代价，也不依赖线程调度时序。
    """
    from app.services import compare_records as svc

    release = threading.Event()
    entered = threading.Event()
    seen: list[Any] = []

    def _gated(dataset: Any, entries: list[Any], request: Any) -> dict[str, Any]:
        seen.append(request)
        entered.set()
        assert release.wait(20.0), "worker 未被放行"
        assert request.target == FORMULA
        assert len(entries) == FORMULA_RECORDS, "worker 拿到的是真实条数"
        return {
            "stubbed": True,
            "candidate_pairs": _candidate_pairs(FORMULA_RECORDS),
            "returned": 0,
        }

    monkeypatch.setattr(svc, "_run_batch", _gated, raising=True)

    resp = api_client.post("/api/compare/batch", json={"target": FORMULA, "top": 1})
    assert resp.status_code == 202

    job = resp.json()
    assert set(job) == JOB_SUMMARY_KEYS | {"async"}
    assert job["job_id"].startswith("cmp-")
    assert job["target"] == FORMULA
    assert job["status"] == "running"
    assert job["progress"] == 0.0
    assert job["available"] is False
    assert job["finished_at"] is None
    assert job["message"] is None
    assert job["error"] is None
    # 决策来源是 `should_run_async(large_scope)`，不是请求显式要求。
    assert job["async"] is True

    assert entered.wait(20.0), "worker 线程未启动"
    assert len(seen) == 1
    assert seen[0].target == FORMULA
    assert seen[0].top == 1
    assert seen[0].similarity == "auto"

    status = _await_terminal(api_client, job["job_id"], release)
    assert set(status) == JOB_SUMMARY_KEYS | {"result"}
    assert status["status"] == "done"
    assert status["progress"] == 1.0
    assert status["available"] is True
    # 桩的返回值被真正采纳（说明结果走的是注册表而非其它通道）。
    assert status["result"]["stubbed"] is True
    assert status["result"]["candidate_pairs"] == _candidate_pairs(FORMULA_RECORDS)
    assert status["error"] is None
    assert "完成" in status["message"]
    assert str(_candidate_pairs(FORMULA_RECORDS)) in status["message"]

    listing = api_client.get("/api/compare/jobs").json()
    assert set(listing) == JOB_LISTING_KEYS
    assert listing["count"] == 1
    item = listing["items"][0]
    assert set(item) == JOB_SUMMARY_KEYS, "列表是摘要视图，不带 `async` 标记"
    assert item["job_id"] == job["job_id"]
    assert item["status"] == "done"
    assert item["available"] is True


def test_cancelled_job_discards_the_result(
    api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`jobs/{id}:cancel` 只阻止结果被采纳：方剂 3.1 亿对无法中断，但结果必须丢弃。"""
    from app.services import compare_records as svc

    release = threading.Event()
    entered = threading.Event()

    def _gated(dataset: Any, entries: list[Any], request: Any) -> dict[str, Any]:
        entered.set()
        assert release.wait(20.0), "worker 未被放行"
        return {"stubbed": True, "candidate_pairs": 0, "returned": 0}

    monkeypatch.setattr(svc, "_run_batch", _gated, raising=True)

    resp = api_client.post("/api/compare/batch", json={"target": FORMULA, "top": 1})
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]

    assert entered.wait(20.0), "worker 线程未启动"

    cancelled = api_client.post(f"/api/compare/jobs/{job_id}:cancel").json()
    assert set(cancelled) == JOB_SUMMARY_KEYS
    assert cancelled["status"] == "cancelled"
    assert cancelled["available"] is False
    assert cancelled["finished_at"] is not None
    assert cancelled["error"] is None
    assert "已取消" in cancelled["message"]

    release.set()
    # worker 醒来后看到 `cancelled`，必须直接返回而不写 `job.result`。
    time.sleep(0.3)
    after = api_client.get(f"/api/compare/jobs/{job_id}").json()
    assert after["status"] == "cancelled"
    assert after["available"] is False
    assert "result" not in after

    unknown = api_client.get("/api/compare/jobs/cmp-nope")
    assert unknown.status_code == 404
    body = unknown.json()
    assert body["code"] == "E_NOT_FOUND"
    assert body["field"] == "job_id"
    assert body["value"] == "cmp-nope"
    assert body["hint"] == "批量任务结果保留 3600 秒，可重新提交"

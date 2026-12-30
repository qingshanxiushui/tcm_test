"""中药模块批量对比的同步 / 异步决策测试（标记 `api` + `medicine`）。

覆盖 `POST /api/compare/batch` 在**不传 `async`** 时的规模决策（`should_run_async`）：
中药 397 条 → 78,606 对，高于阈值 40,000，因此**默认转后台任务**并回报 `202`。

**为什么大范围用例把 worker 桩掉**：`differ.batch_pairs` 是**全量 O(n²) 扫描且无早退**
（`top` / `threshold` / `fields` 都只减小每对成本、不减少对数）。中药要比证候（1,953 条 /
1,905,978 对）便宜得多，但一次真实批次仍要 9 秒以上；且 `start_batch_job` 用的是
`daemon=True` **线程**，`api_client` 夹具销毁**不会**终止它，残余 CPU 会挤占紧随其后的
用例 fixture（索引重建 + 35 MB 方剂副本）。这里只替换 worker 的 CPU 计算，
**请求体、真实数据条数、决策函数、任务注册表、线程与响应契约全部走真实路径**。

同步分支（`async: false`）另有一个**真实计算**用例：78,606 对实测约 9 秒，
用来固化「单集合字段模块的批量对比结果形状与 Top-N 稳定性」。

本文件只读真实数据副本（`api_client` 夹具），不写任何数据文件。
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

pytestmark = [pytest.mark.api, pytest.mark.medicine]

MEDICINE = "medicine"
MEDICINE_RECORDS = 397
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
#: 同步批量对比响应的键集合（14 键，无 `async` 标记）。
SYNC_BATCH_KEYS = {
    "status",
    "action",
    "target",
    "records",
    "candidate_pairs",
    "algorithm",
    "set_field",
    "fields",
    "threshold",
    "top",
    "returned",
    "category",
    "elapsed_ms",
    "pairs",
}
#: 单对结果的键集合（`score` / `text` / `set` 三个分数槽位，见 D39）。
PAIR_KEYS = {
    "left",
    "right",
    "left_name",
    "right_name",
    "score",
    "text",
    "set",
    "set_scores",
    "algorithm",
}
#: 真实数据下分数最高的三对（`algorithm="auto"` → 文本 + 集合 jaccard）。
TOP_RECORD_NAMES = ["川乌", "稻芽", "小蓟"]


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


def test_async_decision_follows_candidate_pairs() -> None:
    """阈值决策：中药 397 条的 78,606 对必须判定为「转后台」。"""
    from app.services.compare_jobs import should_run_async

    pairs = _candidate_pairs(MEDICINE_RECORDS)
    assert pairs == 78606
    assert pairs > DEFAULT_ASYNC_PAIRS
    assert should_run_async(MEDICINE_RECORDS) is True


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
        assert request.target == MEDICINE
        assert len(entries) == MEDICINE_RECORDS, "worker 拿到的是真实条数"
        return {
            "stubbed": True,
            "candidate_pairs": _candidate_pairs(MEDICINE_RECORDS),
            "returned": 0,
        }

    monkeypatch.setattr(svc, "_run_batch", _gated, raising=True)

    resp = api_client.post("/api/compare/batch", json={"target": MEDICINE, "top": 1})
    assert resp.status_code == 202

    job = resp.json()
    assert set(job) == JOB_SUMMARY_KEYS
    assert job["job_id"].startswith("cmp-")
    assert job["target"] == MEDICINE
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
    assert seen[0].target == MEDICINE
    assert seen[0].top == 1

    status = _await_terminal(api_client, job["job_id"], release)
    assert status["status"] == "done"
    assert status["progress"] == 1.0
    assert status["available"] is True
    # 桩的返回值被真正采纳（说明结果走的是注册表而非其它通道）。
    assert status["result"]["stubbed"] is True
    assert status["result"]["candidate_pairs"] == _candidate_pairs(MEDICINE_RECORDS)
    assert status["error"] is None
    assert "完成" in status["message"]
    assert str(_candidate_pairs(MEDICINE_RECORDS)) in status["message"]

    listing = api_client.get("/api/compare/jobs").json()
    assert listing["count"] >= 1
    assert any(item["job_id"] == job["job_id"] for item in listing["items"])


def test_batch_explicit_sync_runs_the_real_scan(api_client) -> None:
    """`async: false` 必须走真实计算：13 个响应键、9 个对比字段、Top-N 稳定。"""
    resp = api_client.post(
        "/api/compare/batch",
        json={"target": MEDICINE, "async": False, "top": 3},
    )
    assert resp.status_code == 200

    body = resp.json()
    assert set(body) == SYNC_BATCH_KEYS
    assert body["action"] == "batch"
    assert body["target"] == MEDICINE
    assert body["records"] == MEDICINE_RECORDS
    assert body["candidate_pairs"] == _candidate_pairs(MEDICINE_RECORDS)
    # 中药只有一个集合字段 `categories`（D39）。
    assert body["set_field"] == "categories"
    assert body["threshold"] is None
    assert body["top"] == 3
    assert body["category"] is None

    pairs = body["pairs"]
    assert body["returned"] == len(pairs) == 3
    assert [pair["left_name"] for pair in pairs] == TOP_RECORD_NAMES
    assert all(set(pair) == PAIR_KEYS for pair in pairs)

    top = pairs[0]
    assert top["left"] == "川乌"
    assert top["right"] == "草乌"
    # `algorithm="auto"` 且集合可解析 → 综合分 = 0.4 × 文本 + 0.6 × 集合
    # （`differ._pair_similarity(text_weight=0.4)`：集合成员是结构化事实，故占 60%）。
    assert top["algorithm"] == "jaccard"
    assert top["set"] == 1.0
    assert top["score"] == pytest.approx(0.4 * top["text"] + 0.6 * top["set"], abs=1e-6)
    assert set(top["set_scores"]) == {"jaccard", "dice", "overlap"}
    # 分数必须单调不增（Top-N 是「最高的 N 对」）。
    scores = [pair["score"] for pair in pairs]
    assert scores == sorted(scores, reverse=True)

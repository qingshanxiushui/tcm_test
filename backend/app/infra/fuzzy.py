"""模糊查询辅助：中文子串匹配 + 相似度打分。

**为什么需要本模块**（实测发现，架构文档附录 D #12）：

SQLite FTS5 的两种分词器对 2 字中文查询都不可靠：

| 分词器 | 「正常脉」（3 字） | 「浮脉」（2 字） | 「脉象」 |
| --- | --- | --- | --- |
| `trigram` | 命中 | **未命中** | **未命中** |
| `unicode61` | **未命中** | **未命中** | **未命中** |

`trigram` 按 3 字符切分，因此 2 字查询必然落空；`unicode61` 把连续汉字视作单一
token，完全无法做子串匹配。脉诊模块的核心查询场景恰是「按 `characte` 查『浮』」
（§4.1.4.2 查询第 ③ 条），所以全文检索**必须**同时提供：

1. SQLite FTS5 —— 仅作为快路径，且只对 ≥3 字的查询启用；
2. Python 子串扫描 —— 正确性兜底，覆盖全部查询长度。

脉诊仅 108 条，兜底扫描成本可忽略；方剂 24,968 条时由 FTS5 先剪枝再精筛。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from ..domain import similarity
from . import config

#: 可交给 FTS5 trigram 的最短查询长度。
MIN_FTS_CHARS = 3


def fts_eligible(query: str) -> bool:
    """查询是否可安全交给 FTS5 trigram 快路径。"""
    if not query:
        return False
    stripped = query.strip()
    # 含空白时 FTS5 会做分词（AND 语义），与子串语义不一致，故排除。
    if any(ch.isspace() for ch in stripped):
        return False
    return len(stripped) >= MIN_FTS_CHARS


def needs_scan(query: str) -> bool:
    """是否需要 Python 子串扫描兜底（即 FTS5 覆盖不到的查询）。"""
    return not fts_eligible(query)


def fold(text: str, loose: bool = False) -> str:
    from ..domain.naming import normalize

    return normalize(text, loose)


def substring_hit(haystack: str, needle: str, *, loose: bool = False) -> bool:
    """子串命中判定，`loose` 时做 NFKC + 大小写折叠。"""
    if not needle:
        return True
    return fold(needle, loose) in fold(haystack, loose)


def scan_texts(
    entries: Iterable[tuple[str, str]],
    needle: str,
    *,
    loose: bool = False,
) -> list[tuple[str, int]]:
    """在 `(key, text)` 序列上做子串扫描，返回 `(key, 命中位置)`。"""
    out: list[tuple[str, int]] = []
    folded_needle = fold(needle, loose)
    for key, text in entries:
        position = fold(text, loose).find(folded_needle)
        if position >= 0:
            out.append((key, position))
    return out


_QUERY_TERM = re.compile(r"[^\s,，;；、]+")


def terms(query: str) -> list[str]:
    """把查询串切成关键词（空格 / 中英文逗号 / 分号 / 顿号分隔）。"""
    return [term for term in _QUERY_TERM.findall(query or "") if term]


def fuzzy_rank(
    candidates: Iterable[tuple[str, str]],
    query: str,
    *,
    top: int = 20,
    min_score: float = config.FUZZY_MIN_SCORE,
) -> list[dict[str, object]]:
    """模糊查询排序：先精确子串，再按相似度分。

    §8.6 的 `--fuzzy` 语义是「名称近似而非仅子串」，因此结果按
    `(子串命中, 相似度分)` 降序排列，便于「浮脉 / 浮紧脉 / 浮缓脉」这类
    同族脉名聚在一起。
    """
    out: list[dict[str, object]] = []
    for key, text in candidates:
        if not text:
            continue
        score = similarity.score100(query, text)
        hit = substring_hit(text, query)
        if not hit and score < min_score:
            continue
        out.append(
            {
                "key": key,
                "text": text,
                "substring": hit,
                "score": round(score, 3),
            }
        )
    out.sort(key=lambda item: (not item["substring"], -float(item["score"]), str(item["key"])))
    for rank, item in enumerate(out[: max(1, top)], start=1):
        item["rank"] = rank
    return out[: max(1, top)]


def phrase_like(query: str) -> Sequence[str]:
    """把查询折叠为可用于 FTS5 `MATCH` 的字面项（转义双引号）。"""
    return [term.replace('"', '""') for term in terms(query)]

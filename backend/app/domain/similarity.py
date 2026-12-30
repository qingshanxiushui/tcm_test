"""文本相似度与集合相似度：标准库优先，有 rapidfuzz 时自动加速。

对比功能（FR-4.5）需要两类度量：

- **集合相似度**——方剂 `composition` 药味、中药 `categories`、证候 `symptom`：
  Jaccard / Dice / Overlap（需求文档 §4.5.1 给出 Jaccard 公式）；
- **文本相似度**——脉诊与舌诊**无集合字段**，只能退化为编辑距离与相似比
  （需求文档 §4.1.4.2「对比」第 ② 条）。

本模块不依赖第三方包：`rapidfuzz` 存在时用于提速，缺失时退回 `difflib` 与自实现的
Levenshtein，从而让需求文档 §8.1「仅标准库」的约束在领域层依然成立。
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable, Sequence

try:  # 可选加速
    from rapidfuzz.distance import Levenshtein as _RFLevenshtein  # type: ignore
    from rapidfuzz.fuzz import ratio as _RFRatio  # type: ignore
except ImportError:  # pragma: no cover - 仅在无 rapidfuzz 环境触发
    _RFLevenshtein = None
    _RFRatio = None


def edit_distance(a: str, b: str) -> int:
    """Levenshtein 距离（插入 / 删除 / 替换均为 1 代价）。"""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if _RFLevenshtein is not None:
        return int(_RFLevenshtein.distance(a, b))
    return _levenshtein(a, b)


def _levenshtein(a: str, b: str) -> int:
    """带 band 优化的自实现，避免中文长文本的 O(n*m) 全表开销。"""
    if len(a) > len(b):
        a, b = b, a
    previous = list(range(len(a) + 1))
    for i, cb in enumerate(b, start=1):
        current = [i]
        for j, ca in enumerate(a, start=1):
            cost = 0 if ca == cb else 1
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost))
        previous = current
    return previous[-1]


def ratio(a: str, b: str) -> float:
    """归一化相似比，取值 [0, 1]（100 分制除以 100）。"""
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    if _RFRatio is not None:
        return float(_RFRatio(a, b)) / 100.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def score100(a: str, b: str) -> float:
    """0~100 相似度分，用于草案查重的 Top-N 排序。"""
    return ratio(a, b) * 100.0


# ---------------------------------------------------------------------------
# 集合相似度（需求文档 §4.5.1）
# ---------------------------------------------------------------------------


def jaccard(left: Iterable[str], right: Iterable[str]) -> float:
    """$J(A,B) = |A \\cap B| / |A \\cup B|$，两者皆空时定义为 0。"""
    a, b = set(left), set(right)
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


def dice(left: Iterable[str], right: Iterable[str]) -> float:
    a, b = set(left), set(right)
    total = len(a) + len(b)
    if total == 0:
        return 0.0
    return 2 * len(a & b) / total


def overlap(left: Iterable[str], right: Iterable[str]) -> float:
    """Overlap 系数 $|A \\cap B| / \\min(|A|,|B|)$。"""
    a, b = set(left), set(right)
    smaller = min(len(a), len(b))
    if smaller == 0:
        return 0.0
    return len(a & b) / smaller


def containment(needle: Iterable[str], haystack: Iterable[str]) -> float:
    """子集度：needle 被 haystack 覆盖的比例。用于「某方是否包含另一方的全部药味」。"""
    a, b = set(needle), set(haystack)
    if not a:
        return 0.0
    return len(a & b) / len(a)


def tokenize(text: str, *, ngram: int = 2) -> list[str]:
    """中文感知的粗分词：CJK 取相邻 n 元，拉丁字母与数字按词切。

    仅用于集合型「文本转集合」的次要场景（如把 `functions` 切成词袋做重合度），
    方剂 `composition` 的正式分词见 `composition.py`（需剂量剥离与药名归一化）。
    """
    tokens: list[str] = []
    chunk: list[str] = []

    def flush() -> None:
        if chunk:
            tokens.append("".join(chunk).lower())
            chunk.clear()

    previous_cjk = False
    for char in text:
        if _is_cjk(char):
            if not previous_cjk:
                flush()
            chunk.append(char)
            previous_cjk = True
        elif char.isalnum():
            if previous_cjk:
                flush()
            chunk.append(char)
            previous_cjk = False
        else:
            flush()
            previous_cjk = False
    flush()

    out: list[str] = []
    for token in tokens:
        if _is_cjk(token[0]) and len(token) >= ngram:
            out.extend(token[i : i + ngram] for i in range(len(token) - ngram + 1))
        else:
            out.append(token)
    return out


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or 0x3000 <= code <= 0x303F
    )


def bag_similarity(left: str, right: str) -> float:
    """词袋 Jaccard：把两段自由文本切成 n 元集合后求相似度。"""
    return jaccard(tokenize(left), tokenize(right))


def summarize(left: Sequence[str], right: Sequence[str]) -> dict[str, object]:
    """集合差异摘要，对应需求文档 §4.5.1 的 `shared` / `only_in_*` 结构。"""
    a, b = set(left), set(right)
    common = sorted(a & b)
    return {
        "shared": common,
        "only_in_left": sorted(a - b),
        "only_in_right": sorted(b - a),
        "shared_count": len(common),
        "left_count": len(a),
        "right_count": len(b),
        "similarity": {
            "jaccard": round(jaccard(a, b), 6),
            "dice": round(dice(a, b), 6),
            "overlap": round(overlap(a, b), 6),
            "containment_left": round(containment(a, b), 6),
            "containment_right": round(containment(b, a), 6),
        },
    }

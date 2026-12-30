"""方剂组成分词与药名归一化（FR-4.1 的前置步骤，需求文档 §4.1.4.4 待决事项 ①②）。

问题背景（实测）：

1. 组成文本形如「桂枝三两（去皮） 芍药三两 甘草二两（炙） 生姜三两（切） 大枣十二枚（擘）」，
   直接按标点切分会把**剂量**混进药材名；
2. 存在全角数字剂量（如 `甘草１`），不归一化会产出 `甘草1`、`当归1` 等**伪药材名**；
3. 存在**不带药名的裸剂量片段**（`三两`、`半两`、`1钱`）——若计入 `unparsed` 会把
   `coverage` 拉低，使能正确解析的方剂被误判为降级，必须**静默丢弃**；
4. 实测 24,968 条方剂中有 **4,389 条（17.58%）** 组成的药味无法解析——对比功能必须
   把这类条目**显式标记为降级文本比对**，不得伪装成「无共同药味」。

因此本模块输出三元信息：`members`（归一化药名）、`unparsed`（未能解析的片段）、
`coverage`（解析覆盖率），由 `differ` 决定是否降级。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: 剂量后置的常见量词与单位（含中药特殊计量与近现代公制）。
_UNITS = (
    "毫克|克|两|钱|分|斤|升|合|斗|寸|尺|枚|个|粒|片|条|只|握|把|束|茎|节|颗|丸|锭|块|杯|盏"
    "|碗|锱|铢|厘|毫|kg|ml|mL|μg|g"
)

#: 炮制 / 用法说明，形如 `（去皮）`、`（炙）`、`(炒)`。
_PREP = re.compile(r"[（(][^）)]*[）)]")

#: 裸剂量片段里的数字/前缀部分（`三两`、`各1两`、`35.4克`；`半`/`各` 也是数量前缀）。
_NUMBER = r"[0-9０-９一二三四五六七八九十百千万半各.]*"

#: 「药材 + 剂量」模式：`桂枝三两`、`甘草二两`、`大枣十二枚`；数字含全角与中文数字。
#:
#: `name` 必须惰性：量词本身也是汉字，贪婪匹配会把末尾的单位吞进 `name`
#: （`三两` → name=`三两`、`四物汤` → name=`四物汤`），使剂量剥离失效。
#: `(?:半)?` 兜住「单位后置半」（`1两半`）。
_DOSE = re.compile(
    rf"(?P<name>[\u4e00-\u9fff]+?)(?P<dose>(?:{_NUMBER})?(?:{_UNITS})(?:半)?)?$"
)

#: 裸剂量片段（**不含药名**）：`三两`、`半两`、`1两半`、`各等分`、以及被切开的裸量词 `两`。
#: 计入 `unparsed` 会污染 `coverage`，使可解析的方剂被误判为降级。
#:
#: 注意 `_NUMBER` 允许空串，所以 `百合`/`百部` 这类**药名**在形状上与「裸量词」不可区分；
#: 因此裸剂量判定必须**晚于**词典匹配（见 `split_herbs` 的注释）。
_DOSE_ONLY = re.compile(rf"^各?(?:(?:{_NUMBER})(?:{_UNITS})(?:半)?|等分)$")

#: 组成文本的分隔符：空格、逗号（全/半角）、分号、换行、顿号、加号。
_SPLIT = re.compile(r"[\s,，;；、。\n\t+]+")

#: 中文数字 → 阿拉伯数字，用于剂量归一化。
_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
    "百": 100, "千": 1000, "万": 10000,
}

_FULLWIDTH = {chr(0xFF10 + i): chr(0x30 + i) for i in range(10)}


@dataclass
class ParsedComposition:
    """组成解析结果。`members` 供集合对比，`unparsed` 供降级提示。"""

    raw: str
    members: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)

    @property
    def coverage(self) -> float:
        total = len(self.members) + len(self.unparsed)
        return len(self.members) / total if total else 0.0

    @property
    def degraded(self) -> bool:
        """是否必须降级为原文比对（按 §4.1.4.4 待决事项 ② 的显式标记要求）。"""
        return not self.members or self.coverage < 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "members": self.members,
            "unparsed": self.unparsed,
            "coverage": round(self.coverage, 6),
            "degraded": self.degraded,
        }


class HerbLexicon:
    """中药标准名集合（需求文档 §4.1.3：中药是方剂药味的**标准名基准**）。

    词典来源为 `medicine.json` 的 `name` 字段；也接受手工附加别名。
    """

    def __init__(self, names: Iterable[str] = (), aliases: dict[str, str] | None = None) -> None:
        self.names: set[str] = set(names)
        self.aliases: dict[str, str] = dict(aliases or {})
        # 最长优先，避免「甘草」抢先匹配「炙甘草」中的片段。
        # 长度相同时必须再按名称排序：`set` 的迭代顺序依赖进程哈希种子，
        # 只按长度排序会让「同一 token 里同时出现多个等长药名」的归属在
        # 不同进程间漂移（实测方剂药味归一化的覆盖率会在 369~372 间抖动）。
        self._by_length = sorted(self.names, key=lambda name: (-len(name), name))

    @classmethod
    def from_medicine_file(cls, path: Path | str, aliases: dict[str, str] | None = None) -> HerbLexicon:
        try:
            raw = Path(path).read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return cls(aliases=aliases)
        names = [item.get("name") for item in data if isinstance(item, dict)]
        return cls(names=[n for n in names if isinstance(n, str)], aliases=aliases)

    def match(self, token: str) -> str | None:
        """在 token 中寻找最长的已知药名（处理 `炙甘草`、`桂枝尖` 等带修饰写法）。"""
        if token in self.aliases:
            return self.aliases[token]
        if token in self.names:
            return token
        for name in self._by_length:
            if name in token:
                return name
        return None

    def __len__(self) -> int:
        return len(self.names)


#: 归一化后仍无法识别为药名的片段特征：夹杂拉丁字、数字或长度异常。
_SUSPICIOUS = re.compile(r"[A-Za-z0-9]|^.{0,1}$")


def normalize_dose(text: str) -> str:
    """全角数字 → 半角，中文数字 → 阿拉伯数字（`甘草１` → `甘草1`）。"""
    out = unicodedata.normalize("NFKC", text)
    for src, dst in _FULLWIDTH.items():
        out = out.replace(src, dst)

    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        value = _parse_cn_number(token)
        return str(value) if value is not None else token

    return re.sub(r"[一二三四五六七八九十百千万]+", replace, out)


def _parse_cn_number(token: str) -> int | None:
    if not token:
        return None
    total = 0
    section = 0
    digit: int | None = None
    for char in token:
        if char not in _CN_DIGITS:
            return None
        value = _CN_DIGITS[char]
        if value < 10:
            digit = value
        elif value < 10000:
            section += (digit or 1) * value
            digit = None
        else:
            total += (section + (digit or 0)) * value
            section = 0
            digit = None
    return total + section + (digit or 0)


def normc(text: str) -> str:
    """标准形态：NFKC + 去空白 + 全角标点折叠。"""
    out = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", "", out)


def _peel_dose(token: str) -> tuple[str | None, str | None]:
    """把 `桂枝三两` 拆成 `("桂枝", "三两")`；无剂量时 `dose` 为 `None`。"""
    match = _DOSE.match(token)
    if match is None:
        return token, None
    return match.group("name"), match.group("dose")


def split_herbs(
    text: str,
    lexicon: HerbLexicon | None = None,
    *,
    keep_dose: bool = False,
) -> ParsedComposition:
    """把组成文本切分为药名集合。

    步骤：去炮制注记 → 按分隔符切割 → 剥离剂量 → 词典匹配（可选）→ 归一化去重。
    未能识别的片段进入 `unparsed`，由调用方决定是否降级（§4.1.4.4 待解决事项 ②）。
    """
    result = ParsedComposition(raw=text)
    if not text or not isinstance(text, str):
        return result

    cleaned = _PREP.sub(" ", text)
    for piece in _SPLIT.split(cleaned):
        raw = piece.strip()
        if not raw:
            continue
        token = normalize_dose(raw)

        if lexicon is not None:
            # 药名可能自带中文数字（`三七`、`五味子`、`百部`）：**先按原样匹配**。
            # 归一化会把它变成 `7`、`5味子`、`100合`，使标准药名永远识别不出；
            # 而且必须在裸剂量判定之前匹配——`百合` → `100合` 会被误判为裸剂量而丢弃。
            hit = lexicon.match(raw)
            if hit is not None:
                result.members.append(hit)
                continue

        # 裸剂量片段（`三两`、`半两`、`1钱`）是药名的注记，不是「未能解析的药味」；
        # 计入 `unparsed` 会让 `coverage` 系统性偏低，把可解析的方剂误判为降级。
        if _DOSE_ONLY.match(token):
            continue

        name, dose = _peel_dose(token)
        if keep_dose and dose:
            name = token

        if lexicon is not None:
            hit = lexicon.match(name)
            if hit is None and token != name:
                hit = lexicon.match(token)
            # 剥离剂量后仍是裸剂量片段（`各半两`）：同样按注记丢弃，不降级。
            if hit is None and not keep_dose and _DOSE_ONLY.match(raw):
                continue
            if hit is None:
                result.unparsed.append(raw)
                continue
            name = hit

        if _SUSPICIOUS.search(name) and lexicon is None:
            result.unparsed.append(raw)
            continue

        result.members.append(name)

    # 同方内去重（同一药味可能因炮制不同重复出现），保持出现顺序。
    seen: list[str] = []
    for member in result.members:
        if member not in seen:
            seen.append(member)
    result.members = seen
    return result


def set_members(text: str, lexicon: HerbLexicon | None = None) -> list[str]:
    """给 `differ.compare_pair` 用的成员抽取器签名。"""
    parsed = split_herbs(text, lexicon)
    if parsed.degraded:
        return []
    return parsed.members


def make_member_extractor(lexicon: HerbLexicon | None) -> Any:
    def extractor(text: str) -> list[str]:
        return set_members(text, lexicon)

    return extractor

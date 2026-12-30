"""对比引擎：两条目差异（FR-4）与草案查重（FR-4.5 / §8.7）。

对齐《需求说明文档》§4.5 与《架构设计文档》§7.1.4：

- 输出的 `field_diffs` 形状为 `{field, left, right, same}`；
- 有集合字段的模块额外输出 `set_diff`（`shared` / `only_in_*` / `similarity`）；
- **多集合字段模块（证候）**：`set_diffs` 给出全部集合字段的差异，主集合字段的差异
  仍写在 `set_diff` 里（向后兼容），并在主集合字段为 `symptom` 时额外写 `symptom_diff`；
- **分类归属对比**：`class_diff` 给出每个分类字段相对 `class_reference_side`
  的「新增 / 缺失 / 共有」，对应 §4.1.4.3 对比功能第 ② 条；
- **脉诊与舌诊无集合字段**（§4.1.4.2 对比第 ② 条），相似度退化为文本度量；
- 批量对比以「基准 vs 多候选」为主（FR-4.6），并按相似度降序给出 Top-N。
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from . import naming, similarity
from .models import CATEGORY_FIELD
from .modules import ModuleAdapter, make_composite_key

#: 字段差异的四种状态，对应 FR-4.4。
STATUS_SAME = "same"
STATUS_CHANGED = "changed"
STATUS_ONLY_LEFT = "only_in_left"
STATUS_ONLY_RIGHT = "only_in_right"


@dataclasses.dataclass(frozen=True)
class FieldDiff:
    field: str
    label: str
    left: Any
    right: Any
    status: str
    label_left: str | None = None
    distance: int | None = None
    ratio: float | None = None

    @property
    def same(self) -> bool:
        return self.status == STATUS_SAME

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "field": self.field,
            "label": self.label,
            "left": self.left,
            "right": self.right,
            "same": self.same,
            "status": self.status,
        }
        if self.label_left is not None:
            out["label_left"] = self.label_left
        if self.distance is not None:
            out["edit_distance"] = self.distance
            out["similarity"] = self.ratio
        return out


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def _display(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return list(value)
    return value


def diff_fields(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    fields: Sequence[str],
    *,
    adapter: ModuleAdapter | None = None,
    left_category: str | None = None,
    right_category: str | None = None,
    with_distance: bool = True,
) -> list[FieldDiff]:
    """逐字段比对。文本字段附带编辑距离与相似比（脉诊等无集合字段模块的核心输出）。

    分类语义偏移（如脉诊 `literature_sources`）会影响标签文字：`FieldDiff.label` 取
    **右条目所在分类**的语义，当左右分类不同时额外给出 `label_left`，
    避免把「脉象特征」与「著作内容」显示成同一个词（§4.1.4.2 增加功能第 ③ 条）。
    """
    out: list[FieldDiff] = []
    for field in fields:
        lv = naming.collect(dict(left), field)
        rv = naming.collect(dict(right), field)

        label = field
        label_left = None
        if adapter is not None:
            head = naming.head_field(field)
            label = adapter.label_of(head, right_category)
            if left_category != right_category:
                label_left = adapter.label_of(head, left_category)

        left_value = _side_value(lv)
        right_value = _side_value(rv)

        if _is_empty(left_value) and _is_empty(right_value):
            status = STATUS_SAME
        elif _is_empty(left_value):
            status = STATUS_ONLY_RIGHT
        elif _is_empty(right_value):
            status = STATUS_ONLY_LEFT
        else:
            status = STATUS_SAME if _equal(left_value, right_value) else STATUS_CHANGED

        distance: int | None = None
        ratio: float | None = None
        if with_distance and status == STATUS_CHANGED:
            left_text = _flatten(left_value)
            right_text = _flatten(right_value)
            distance = similarity.edit_distance(left_text, right_text)
            ratio = round(similarity.ratio(left_text, right_text), 6)

        out.append(
            FieldDiff(
                field=field,
                label=label,
                label_left=label_left,
                left=left_value,
                right=right_value,
                status=status,
                distance=distance,
                ratio=ratio,
            )
        )
    return out


def _side_value(value: naming.FieldValue) -> Any:
    if value.shape == "array":
        return list(value.values)
    return naming.as_scalar(value)


def _equal(left: Any, right: Any) -> bool:
    if isinstance(left, list) and isinstance(right, list):
        return sorted(str(v) for v in left) == sorted(str(v) for v in right)
    if isinstance(left, str) and isinstance(right, str):
        return left.strip() == right.strip()
    return left == right


def _flatten(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "、".join(_element_text(v) for v in value)
    return "" if value is None else str(value)


def _element_text(value: Any) -> str:
    """数组元素的文本形式。

    证候 `prescription` 的元素是 `{pre_name, pre_reason}` 字典，
    `str(dict)` 会得到 Python 字面量并污染后续的成员切分（对比功能第 ③ 条），
    因此复合元素统一取**第一个非空标量**（即 `pre_name`）。
    """
    if isinstance(value, dict):
        for item in value.values():
            if isinstance(item, (str, int, float)) and str(item).strip():
                return str(item)
        return ""
    if isinstance(value, (list, tuple)):
        return "、".join(_element_text(v) for v in value)
    return "" if value is None else str(value)


def _declared_set_fields(set_field: Any) -> list[str]:
    """归一化集合字段声明（接受单个名字或名字序列）。"""
    if set_field is None:
        return []
    if isinstance(set_field, str):
        return [set_field]
    return [str(name) for name in set_field]


def _member_set(value: Any) -> set[str]:
    if isinstance(value, str):
        return {part.strip() for part in value.split("、") if part.strip()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return {str(item).strip() for item in value if str(item).strip()}
    if value is None:
        return set()
    return {str(value).strip()} if str(value).strip() else set()


def _members_for(record: Mapping[str, Any], set_field: str) -> list[str]:
    """集合字段的成员候选取值。

    数组形态取数组元素（复合元素压成标量，见 `_element_text`）；
    标量字段（如方剂 `composition`）则先压成标量文本再交给抽取器分词。
    """
    found = naming.collect(dict(record), set_field)
    if not found.present:
        return []
    if found.shape == "array":
        return [_element_text(v) for v in found.values]
    scalar = naming.as_scalar(found)
    return [] if scalar is None else [scalar]


def _members_of(
    record: Mapping[str, Any],
    set_field: str,
    extractors: Mapping[str, Callable[[Any], list[str]]] | None,
) -> list[str]:
    """抽取集合成员。声明了抽取器（如组成分词）就用它，否则按元素取候选。"""
    raw = _members_for(record, set_field)
    if extractors and set_field in extractors:
        extract = extractors[set_field]
        out: list[str] = []
        for item in raw:
            for member in extract(item):
                member = member.strip()
                if member and member not in out:
                    out.append(member)
        return out
    return raw


def set_difference(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    set_fields: Sequence[str],
    *,
    extractors: Mapping[str, Callable[[Any], list[str]]] | None = None,
    labels: Mapping[str, Sequence[str] | None] | None = None,
) -> dict[str, dict[str, Any]]:
    """逐集合字段的差异（`shared` / `only_in_*` / `similarity`）。

    `labels` 只对**受控词表**字段（八纲 / 脏腑 / 气血津液辨证）有意义：
    成员天然落在枚举全集里，因此不再产出 `unmapped`——避免出现
    「症状词永远不是分类名」造成的恒 100% 假告警。
    """
    out: dict[str, dict[str, Any]] = {}
    for name in set_fields:
        left_members = _members_of(left, name, extractors)
        right_members = _members_of(right, name, extractors)
        info = similarity.summarize(left_members, right_members)
        info["left_members"] = sorted(left_members)
        info["right_members"] = sorted(right_members)
        allowed = labels.get(name) if labels else None
        if allowed:
            unknown = {
                "left": sorted(set(left_members) - set(allowed)),
                "right": sorted(set(right_members) - set(allowed)),
            }
            info["unmapped"] = unknown
            info["unmapped_ratio"] = {
                "left": round(len(unknown["left"]) / max(1, len(left_members)), 6),
                "right": round(len(unknown["right"]) / max(1, len(right_members)), 6),
            }
        out[name] = info
    return out


def class_difference(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    class_fields: Sequence[str],
    *,
    reference_side: str = "right",
    extractors: Mapping[str, Callable[[Any], list[str]]] | None = None,
) -> dict[str, dict[str, list[str]]]:
    """分类归属差异（§4.1.4.3 对比功能第 ② 条）。

    以 `reference_side`（默认右条目）为参照：`only_in_right` = 右侧拥有而左侧缺失
    的分类（**新增**）；`only_in_left` = 左侧拥有而右侧缺失的分类（**删除**）。
    这样并列展示时「表虚证 → 表实证」读作「删虚证 / 增实证」。
    """
    out: dict[str, dict[str, list[str]]] = {}
    for name in class_fields:
        left_members = set(_members_of(left, name, extractors))
        right_members = set(_members_of(right, name, extractors))
        summary = similarity.summarize(sorted(left_members), sorted(right_members))
        out[name] = {
            "shared": list(summary["shared"]),
            "only_in_left": list(summary["only_in_left"]),
            "only_in_right": list(summary["only_in_right"]),
            "added": list(summary["only_in_right"]),
            "removed": list(summary["only_in_left"]),
            "reference": reference_side,
        }
    return out


def _set_summary(info: Mapping[str, Any] | None, key: str) -> list[str]:
    return list((info or {}).get(key) or [])


@dataclasses.dataclass
class CompareResult:
    target: str
    left_key: str
    right_key: str
    left_category: str | None
    right_category: str | None
    field_diffs: list[FieldDiff]
    set_diff: dict[str, Any] | None
    set_field: str | None
    similarity: dict[str, Any]
    summary: dict[str, Any]
    elapsed_ms: float
    #: 全部集合字段的差异（键为字段名）。默认空 → 无集合字段模块零回归。
    set_diffs: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    #: 分类归属差异（键为分类字段名）。
    class_diff: dict[str, dict[str, Any]] = dataclasses.field(default_factory=dict)
    #: 声明了多个集合字段时，给出本次实际使用的字段清单，便于前端切换。
    set_fields: tuple[str, ...] = ()
    #: 分类归属对比的参照侧（`left` / `right`）。
    class_reference_side: str = "right"

    def to_dict(self) -> dict[str, Any]:
        left_name, right_name = _split(self.left_key), _split(self.right_key)
        out: dict[str, Any] = {
            "status": "ok",
            "target": self.target,
            "left": {"key": self.left_key, "name": left_name, "category": self.left_category},
            "right": {"key": self.right_key, "name": right_name, "category": self.right_category},
            "field_diffs": [d.to_dict() for d in self.field_diffs],
            "similarity": self.similarity,
            "summary": self.summary,
            "elapsed_ms": self.elapsed_ms,
            # 兼容《需求说明文档》§4.5.1 的输出结构命名
            "shared": _set_summary(self.set_diff, "shared"),
            "only_in_left": _set_summary(self.set_diff, "only_in_left"),
            "only_in_right": _set_summary(self.set_diff, "only_in_right"),
            "field_diff": [
                {"field": d.field, "left": d.left, "right": d.right}
                for d in self.field_diffs
                if not d.same
            ],
        }
        if self.set_diff is not None:
            out["set_diff"] = self.set_diff
            out["set_field"] = self.set_field
        if self.set_diffs:
            out["set_diffs"] = self.set_diffs
            # §4.5.2 的输出结构把症状集合单列：主集合字段是 `symptom` 时同步写一份。
            symptom = self.set_diffs.get("symptom")
            if symptom is not None:
                out["symptom_diff"] = {
                    "shared": symptom.get("shared", []),
                    "only_in_left": symptom.get("only_in_left", []),
                    "only_in_right": symptom.get("only_in_right", []),
                    "similarity": symptom.get("similarity", {}),
                }
        if len(self.set_fields) > 1:
            out["set_fields"] = list(self.set_fields)
        if self.class_diff:
            out["class_diff"] = self.class_diff
            out["class_reference_side"] = self.class_reference_side
        return out


def _split(key: str) -> str:
    if "\x1f" in key:
        return key.split("\x1f", 1)[1]
    return key


def compare_pair(
    adapter: ModuleAdapter,
    *,
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    left_key: str,
    right_key: str,
    fields: Sequence[str] | None = None,
    set_field: Any = None,
    set_members: Mapping[str, Callable[[Any], list[str]]] | None = None,
    set_labels: Mapping[str, Sequence[str]] | None = None,
    class_fields: Sequence[str] | None = None,
    set_candidates: Sequence[str] | None = None,
    class_reference_side: str = "right",
    with_distance: bool = True,
    algorithm: str = "auto",
) -> CompareResult:
    """两条目对比。

    `set_field` 可以是单个字段名，也可以是字段名序列：序列时**第一个**作为主集合
    字段（其差异写入 `set_diff` 以保持既有响应形状），全部字段的差异写入 `set_diffs`。
    证候的 5 个集合字段正是这种多集合场景（§4.1.4.3 对比功能）。

    `set_members` 按字段名解析成员抽取器（方剂组成需要分词，证候的数组字段直接取
    元素），缺失的字段按元素本身取值。

    脉诊 / 舌诊的 `adapter.set_fields` 为空且显式传 `set_field=None`，因此走
    「文本编辑距离」分支而不是集合分支。

    `algorithm` 允许请求方覆盖自动选择的结果（需求文档 §8.7 的 `--similarity`）：
    `auto` 按是否存在集合字段决定，`jaccard` / `dice` / `overlap` / `edit_distance`
    为显式指定。
    """
    started = time.perf_counter()
    left_category = _category_of(adapter, left_key, left)
    right_category = _category_of(adapter, right_key, right)

    field_list = list(fields) if fields else list(adapter.compare_fields)
    diffs = diff_fields(
        left,
        right,
        field_list,
        adapter=adapter,
        left_category=left_category,
        right_category=right_category,
        with_distance=with_distance,
    )
    same_count = sum(1 for d in diffs if d.same)
    changed = [d for d in diffs if d.status == STATUS_CHANGED]
    only_left = [d for d in diffs if d.status == STATUS_ONLY_LEFT]
    only_right = [d for d in diffs if d.status == STATUS_ONLY_RIGHT]

    text_similarities = [d.ratio for d in diffs if d.ratio is not None]
    overall_text = (
        sum(text_similarities) / len(text_similarities) if text_similarities else 1.0
    )

    set_names = _declared_set_fields(set_field)
    primary_set = set_names[0] if set_names else None
    primary_out: dict[str, Any] | None = None
    declared = [str(name) for name in (set_candidates or ())]
    # 主集合字段不在「本模块声明的集合字段」里时说明调用方显式要求了跨形态比对，
    # 此时仍按显式字段计算，但不把它列进 `set_fields`。
    if primary_set is not None and primary_set in declared:
        declared = [primary_set, *[n for n in declared if n != primary_set]]

    similarity_out: dict[str, Any] = {
        "algorithm": _resolve_algorithm(algorithm, primary_set),
        "text": round(overall_text, 6),
    }

    set_diffs = (
        set_difference(left, right, set_names, extractors=set_members, labels=set_labels)
        if set_names
        else {}
    )
    if primary_set is not None and primary_set in set_diffs:
        primary_out = set_diffs[primary_set]
        similarity_out.update(
            {
                "set_field": primary_set,
                "jaccard": primary_out["similarity"]["jaccard"],
                "dice": primary_out["similarity"]["dice"],
                "overlap": primary_out["similarity"]["overlap"],
            }
        )
        if "unmapped_ratio" in primary_out:
            similarity_out["unmapped_ratio"] = primary_out["unmapped_ratio"]

    classification = (
        class_difference(
            left,
            right,
            class_fields,
            reference_side=class_reference_side,
            extractors=set_members,
        )
        if class_fields
        else {}
    )

    elapsed = round((time.perf_counter() - started) * 1000, 3)
    return CompareResult(
        target=adapter.target,
        left_key=left_key,
        right_key=right_key,
        left_category=left_category,
        right_category=right_category,
        field_diffs=diffs,
        set_diff=primary_out,
        set_field=primary_set,
        similarity=similarity_out,
        summary={
            "fields": len(diffs),
            "same": same_count,
            "changed": len(changed),
            "only_in_left": len(only_left),
            "only_in_right": len(only_right),
            "changed_fields": [d.field for d in changed],
            "max_edit_distance": max(
                (d.distance for d in changed if d.distance is not None), default=0
            ),
        },
        elapsed_ms=elapsed,
        set_diffs=set_diffs,
        class_diff=classification,
        set_fields=tuple(declared) if len(declared) > 1 else (),
        class_reference_side=class_reference_side,
    )


def _category_of(adapter: ModuleAdapter, key: str, record: Mapping[str, Any]) -> str | None:
    if adapter.locate == "composite":
        if "\x1f" in key:
            return key.split("\x1f", 1)[0]
        value = record.get(CATEGORY_FIELD)
        return str(value) if value is not None else None
    return None


#: `similarity` 的合法取值。`auto` 为默认：按是否存在集合字段自动选择。
ALGORITHMS: tuple[str, ...] = ("auto", "edit_distance", "jaccard", "dice", "overlap")


def _resolve_algorithm(requested: str, set_field: str | None) -> str:
    """把请求里的 `similarity` 解析成实际使用的算法名。"""
    if requested and requested != "auto" and requested in ALGORITHMS:
        return requested
    return "edit_distance" if set_field is None else "jaccard"


# ---------------------------------------------------------------------------
# 草案查重（FR-4.5）与批量近邻（FR-4.6）
# ---------------------------------------------------------------------------


def record_signature(
    adapter: ModuleAdapter,
    record: Mapping[str, Any],
    fields: Sequence[str] | None = None,
    set_field: Any = None,
    set_members: Mapping[str, Callable[[Any], list[str]]] | None = None,
) -> dict[str, Any]:
    """把条目压成可比较的特征（各字段文本 + 可选集合成员）。

    多集合字段时取全部字段的成员并集：查重只关心「是否与库内条目实质相近」，
    不需要区分是症状还是辨证分类重合。
    """
    field_list = list(fields) if fields else list(adapter.compare_fields)
    text_parts = [
        _flatten(_side_value(naming.collect(dict(record), field))) for field in field_list
    ]

    members: list[str] = []
    for name in _declared_set_fields(set_field):
        for member in _members_of(record, name, set_members):
            if member and member not in members:
                members.append(member)
    return {"text": "\n".join(text_parts), "members": members}


def similarity_between(
    left_sig: Mapping[str, Any],
    right_sig: Mapping[str, Any],
    *,
    algorithm: str = "auto",
    text_weight: float = 0.4,
) -> dict[str, Any]:
    """两条目特征的综合相似度。

    `algorithm`：
    - `jaccard` / `dice` / `overlap`——只在集合成员可用时有意义；
    - `text`——只用文本相似比（脉诊等无集合字段模块）；
    - `auto`——成员非空时用「文本 + 集合」加权，否则纯文本。

    权重默认 `text_weight=0.4`：集合成员是**结构化事实**（如共有药味），
    比自由文本的字符相似更能反映实质相近程度，故集合占 60%。
    """
    text_score = similarity.ratio(str(left_sig["text"]), str(right_sig["text"]))
    left_members = set(left_sig.get("members") or ())
    right_members = set(right_sig.get("members") or ())

    use_sets = algorithm in ("jaccard", "dice", "overlap") or (
        algorithm == "auto" and bool(left_members or right_members)
    )
    if not use_sets:
        return {
            "algorithm": "text",
            "text": round(text_score, 6),
            "score": round(text_score, 6),
        }

    set_scores = {
        "jaccard": similarity.jaccard(left_members, right_members),
        "dice": similarity.dice(left_members, right_members),
        "overlap": similarity.overlap(left_members, right_members),
    }
    metric = algorithm if algorithm in set_scores else "jaccard"
    set_score = set_scores[metric]

    # 任一侧集合解析失败（如方剂里无法解析的名贵异味药、异名药）时不得伪装为
    # 「无共同成员」——退化为纯文本并显式标注降级原因（§4.1.4.4 待决事项 ②）。
    if not left_members or not right_members:
        return {
            "algorithm": "text",
            "text": round(text_score, 6),
            "score": round(text_score, 6),
            "set_degraded": True,
            "set_degraded_reason": "左侧或右侧的集合字段无法解析为成员列表",
        }

    score = text_weight * text_score + (1 - text_weight) * set_score
    return {
        "algorithm": metric,
        "text": round(text_score, 6),
        "set": round(set_score, 6),
        "set_scores": {k: round(v, 6) for k, v in set_scores.items()},
        "score": round(score, 6),
    }


def nearest(
    adapter: ModuleAdapter,
    draft: Mapping[str, Any],
    candidates: Iterable[tuple[str, Mapping[str, Any]]],
    *,
    top: int = 10,
    threshold: float | None = None,
    algorithm: str = "auto",
    fields: Sequence[str] | None = None,
    set_field: Any = None,
    set_members: Mapping[str, Callable[[Any], list[str]]] | None = None,
    exclude_key: str | None = None,
) -> list[dict[str, Any]]:
    """草案与库内全体比较，返回按相似度降序的 Top-N 近邻（§8.7）。"""
    draft_sig = record_signature(adapter, draft, fields, set_field, set_members)
    out: list[dict[str, Any]] = []
    for key, record in candidates:
        if exclude_key is not None and key == exclude_key:
            continue
        sig = record_signature(adapter, record, fields, set_field, set_members)
        info = similarity_between(draft_sig, sig, algorithm=algorithm)
        score = float(info["score"])
        if threshold is not None and score < threshold:
            continue
        out.append(
            {
                "key": key,
                "name": _split(key),
                "category": _category_of(adapter, key, record),
                "score": round(score, 6),
                "score100": round(score * 100, 3),
                **info,
            }
        )
    out.sort(key=lambda item: (-item["score"], item["key"]))
    return out[: max(1, top)]


def batch_pairs(
    adapter: ModuleAdapter,
    entries: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    top: int = 20,
    threshold: float | None = None,
    algorithm: str = "auto",
    fields: Sequence[str] | None = None,
    set_field: Any = None,
    set_members: Mapping[str, Callable[[Any], list[str]]] | None = None,
) -> list[dict[str, Any]]:
    """库内两两对比，返回相似度最高的 Top-N 对（FR-4.6）。"""
    signatures = [
        (key, record_signature(adapter, record, fields, set_field, set_members))
        for key, record in entries
    ]
    out: list[dict[str, Any]] = []
    for i in range(len(signatures)):
        for j in range(i + 1, len(signatures)):
            key_a, sig_a = signatures[i]
            key_b, sig_b = signatures[j]
            info = similarity_between(sig_a, sig_b, algorithm=algorithm)
            score = float(info["score"])
            if threshold is not None and score < threshold:
                continue
            out.append(
                {
                    "left": key_a,
                    "right": key_b,
                    "left_name": _split(key_a),
                    "right_name": _split(key_b),
                    "score": round(score, 6),
                    **info,
                }
            )
    out.sort(key=lambda item: (-item["score"], item["left"], item["right"]))
    return out[: max(1, top)]


def key_for(adapter: ModuleAdapter, record: Mapping[str, Any], category: str | None = None) -> str:
    """对外统一的键表示：复合键为 `分类\\x1f名称`，单键为名称本身。"""
    if adapter.locate == "composite":
        value = record.get(adapter.shape_for(category).key_field if adapter.shape_for(category) else "name")
        return make_composite_key(str(category or ""), str(value or ""))
    return adapter.locate_key(dict(record), None)

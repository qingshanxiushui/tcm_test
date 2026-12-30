"""对比服务（FR-4）：两条目对比、草案查重、批量两两、导出、后台任务启动。

本模块只做**编排**：相似度与字段差异的算法全部在 `domain/differ.py`
（纯标准库），因此 CLI 与 HTTP 两条通道的行为完全一致。

集合类模块把 `adapter.set_fields` 里的字段交给字段专属的成员抽取器：

- 标量文本字段（中药 `categories`）按标点分词；
- 方剂 `composition` 走**分词归一化**（`domain/composition.py`）：先剥剂量与炮制
  注记、再按中药标准名归一化，否则「桂枝三两」与「桂枝」会被当成两个不同药味，
  使 `桂枝汤 ↔ 麻黄汤` 的 Jaccard 恒为 0；
- 数组字段（证候 `symptom` / `bagang_class` ...）**直接取数组元素**，
  不能先拼接成字符串再切分——`symptom` 中的「恶寒，无汗」会被错误地当成两个症状；
- `obj[]` 字段（证候 `prescription`）取元素的 `pre_name`，而不是把字典字符串化。

脉诊 / 舌诊 `set_fields` 为空，走文本编辑距离分支
（需求文档 §4.1.4.2：「本模块无集合型字段，相似度改用文本编辑距离」）。

多集合字段模块（证候）默认使用 `adapter.primary_set_field` 作为主集合字段——
§4.1.4.3 对比功能第 ⑤ 条要求相似度取症状集合 Jaccard。

后台任务的状态与事件流在 `compare_jobs.py`（架构文档 §5.2 的模块划分）。
"""

from __future__ import annotations

import dataclasses
import json
import threading
import time
from pathlib import Path
from typing import Any

from ..domain import composition as composition_mod
from ..domain import differ
from ..domain.errors import E_NOT_FOUND, E_USAGE, AppError
from ..domain.models import CATEGORY_FIELD, MODELS
from ..infra import config
from .compare_jobs import CompareJob, CompareJobRegistry, should_run_async
from .context import Dataset, ServiceContext

#: 集合字段的成员分隔符（全角/半角逗号、分号、顿号、竖线、空白）。
_MEMBER_SEPS = "，,；;、|/\n\r\t "

#: 复合键分隔符（`modules.make_composite_key` 的同源常量）。
_COMPOSITE_SEP = "\x1f"


# ---------------------------------------------------------------------------
# 请求对象（与架构文档 §7.1.4 的请求体一一对应）
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class PairRequest:
    """`POST /api/compare/pair`：两条目对比（FR-4.1~FR-4.4、FR-4.7）。"""

    target: str
    left: str
    right: str
    left_category: str | None = None
    right_category: str | None = None
    fields: list[str] | None = None
    set_field: str | None = None
    similarity: str = "auto"
    with_distance: bool = True


@dataclasses.dataclass
class DraftRequest:
    """`POST /api/compare/draft`：新增前查重（FR-4.5、§8.7）。"""

    target: str
    draft: dict[str, Any]
    top: int = 10
    threshold: float | None = None
    fields: list[str] | None = None
    set_field: str | None = None
    similarity: str = "auto"
    exclude_key: str | None = None


@dataclasses.dataclass
class BatchRequest:
    """`POST /api/compare/batch`：批量两两对比（FR-4.6）。"""

    target: str
    top: int = config.DEFAULT_COMPARE_TOP
    threshold: float | None = None
    fields: list[str] | None = None
    set_field: str | None = None
    similarity: str = "auto"
    category: str | None = None


@dataclasses.dataclass
class ExportRequest:
    """`POST /api/compare/export`：导出 JSON / Markdown（FR-4.8）。"""

    target: str
    pairs: list[PairRequest] = dataclasses.field(default_factory=list)
    left_keys: list[str] = dataclasses.field(default_factory=list)
    right_keys: list[str] = dataclasses.field(default_factory=list)
    baseline: str | None = None
    fields: list[str] | None = None
    set_field: str | None = None
    similarity: str = "auto"
    format: str = "json"


# ---------------------------------------------------------------------------
# 条目定位
# ---------------------------------------------------------------------------


def _index_by_key(dataset: Dataset) -> dict[str, dict[str, Any]]:
    """按对外键建立条目索引（复合键模块的键为 `分类\\x1f名称`）。"""
    return {
        dataset.adapter.locate_key(record, record.get(CATEGORY_FIELD)): record
        for record in dataset.records
    }


def _key_field(adapter: Any, category: str | None) -> str:
    """指定分类下的定位字段。"""
    shape = adapter.shape_for(category)
    return shape.key_field if shape else (adapter.model.unique_key or "name")


def _primary_key_field(adapter: Any) -> str:
    """未指定分类时的首选定位字段：单结构模块即该结构的 `key_field`。"""
    if len(adapter.shapes) == 1:
        return adapter.shapes[0].key_field
    return adapter.model.unique_key or "name"


def _keys_by_field(
    adapter: Any, records: dict[str, dict[str, Any]], key: str
) -> list[str]:
    """按裸名匹配：先按首选定位字段，未命中再逐个分类按该分类的 `key_field` 回退。

    「分类即检索轴」的模块（`locate=composite`）对外键是 `分类\\x1f定位字段值`，
    最终以复合键返回，因此回退不会产生歧义。
    """
    fields: list[str] = [_primary_key_field(adapter)]
    for shape in adapter.shapes:
        if shape.key_field not in fields:
            fields.append(shape.key_field)
    for field in fields:
        hits = [
            candidate
            for candidate, record in records.items()
            if str(record.get(field, "")) == key
        ]
        if hits:
            return hits
    return []


def locate(
    dataset: Dataset, key: str, category: str | None = None
) -> tuple[str, dict[str, Any]]:
    """按 key 定位条目，必要时用 `category` 消歧。

    复合键模块接受两种写法：完整复合键（含 `\\x1f`）与「名称 + `category`」。
    仅给名称且**同名跨分类重复**时必须报错——这正是脉诊适配器 `pending` 中记的
    「分类即检索轴：同一脉名可能出现在多个分类，查询必须携带分类以消歧」。
    """
    adapter = dataset.adapter
    records = _index_by_key(dataset)

    if key in records:
        return key, records[key]

    if adapter.locate == "composite":
        if category is not None:
            composite = f"{category}{_COMPOSITE_SEP}{key}"
            if composite in records:
                return composite, records[composite]
            name_field = _key_field(adapter, category)
            for candidate, record in records.items():
                if (
                    category_of(adapter, candidate, record) == category
                    and str(record.get(name_field, "")) == key
                ):
                    return candidate, record
            raise AppError(
                E_NOT_FOUND,
                f"未找到条目：{key}",
                field="key",
                value=key,
                hint=f"分类 {category} 下没有名为「{key}」的条目",
            )

        # 多结构模块（如舌诊）每个结构各有自己的定位字段，`model.unique_key`
        # 只在其中之一里出现。必须逐字段回退，否则结构二（`region`）的「舌尖」
        # 会被判为不存在（实测缺陷）。
        matches = _keys_by_field(adapter, records, key)
        if len(matches) == 1:
            return matches[0], records[matches[0]]
        if len(matches) > 1:
            categories = sorted(
                candidate.split(_COMPOSITE_SEP, 1)[0] for candidate in matches
            )
            raise AppError(
                E_USAGE,
                f"「{key}」在多个分类下存在，无法唯一定位",
                field="key",
                value=key,
                hint="请同时指定 category：" + "、".join(categories),
            )

    raise AppError(
        E_NOT_FOUND,
        f"未找到条目：{key}",
        field="key",
        value=key,
        hint="先用 POST /api/query 确认真实名称（复合键为「分类 + 名称」）",
    )


def category_of(adapter: Any, key: str, record: dict[str, Any]) -> str | None:
    """从键或条目里取出分类。复合键模块的键首段即分类。"""
    if adapter.locate == "composite":
        if _COMPOSITE_SEP in key:
            return key.split(_COMPOSITE_SEP, 1)[0]
        value = record.get(CATEGORY_FIELD)
        return str(value) if value is not None else None
    return None


def _category_label(adapter: Any, key: str, record: dict[str, Any]) -> str | None:
    category = category_of(adapter, key, record)
    if category is None or adapter.category_axis is None:
        return None
    return adapter.category_axis.label_of(category)


# ---------------------------------------------------------------------------
# 集合字段与字段校验
# ---------------------------------------------------------------------------


def member_extractor() -> Any:
    """标量集合字段的成员抽取器：按标点把一段文本切成成员。

    只适用于「值本身是一段逗号/顿号分隔文本」的字段（中药 `categories`、
    方剂 `composition`）。数组字段与 `obj[]` 字段走 `array_extractor` /
    `nested_key_extractor`，否则「恶寒，无汗」会被误切成两个症状。
    """

    def extract(text: Any) -> list[str]:
        if not isinstance(text, str) or not text:
            return []
        out: list[str] = []
        buffer: list[str] = []
        for char in text:
            if char in _MEMBER_SEPS:
                token = "".join(buffer).strip()
                if token:
                    out.append(token)
                buffer = []
            else:
                buffer.append(char)
        token = "".join(buffer).strip()
        if token:
            out.append(token)
        return out

    return extract


def array_extractor() -> Any:
    """数组字段的成员抽取器：**不切分**，数组元素即成员。

    证候 `symptom` 的元素可能自带逗号（如「脉浮细，按之无力」式的短语），
    若按标点再切一次会凭空拆出并不存在的症状，直接抬高 Jaccard 分母。
    """

    def extract(value: Any) -> list[str]:
        if isinstance(value, str):
            token = value.strip()
            return [token] if token else []
        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        if value is None:
            return []
        token = str(value).strip()
        return [token] if token else []

    return extract


def nested_key_extractor(key: str) -> Any:
    """`obj[]` 字段的成员抽取器：取元素的指定键（如证候 `prescription.pre_name`）。

    元素本身不是字典（历史数据里出现过裸字符串）时退化为取该值本身，
    避免因个别畸形元素整条记录被判为「无法解析成员」。
    """

    def extract(value: Any) -> list[str]:
        if value is None:
            return []
        items = value if isinstance(value, (list, tuple)) else [value]
        out: list[str] = []
        for item in items:
            if isinstance(item, dict):
                raw = item.get(key)
                text = "" if raw is None else str(raw).strip()
            elif isinstance(item, (list, tuple)):
                text = next(
                    (str(v).strip() for v in item if isinstance(v, (str, int, float)) and str(v).strip()),
                    "",
                )
            else:
                text = str(item).strip()
            if text and text not in out:
                out.append(text)
        return out

    return extract


#: `obj[]` 字段的元素名称键。证候 `prescription` 用 `pre_name`（§4.1.4.3 增加功能第 ③ 条）。
_ELEMENT_KEY_CANDIDATES: dict[str, str] = {"prescription": "pre_name"}

#: 需要「分词 → 药名归一化」前置步骤的标量集合字段（需求文档 §4.1.4.4）。
#: 定值而非按类型判定：中药 `categories` 也是标量文本，但它本身就是分隔好的分类名。
_DOSED_SCALAR_FIELDS: frozenset[str] = frozenset({"composition"})

_LEXICON_LOCK = threading.Lock()
_LEXICON_CACHE: dict[str, composition_mod.HerbLexicon] = {}


def herb_lexicon(data_root: Path | str) -> composition_mod.HerbLexicon | None:
    """按 `data_root` 惰性加载中药标准名词典（中药是方剂药味的基准，§4.1.3）。

    文件缺失或损坏时返回 `None`，调用方退回标点分词，保证其它模块不受影响。
    """
    key = str(Path(data_root).resolve())
    with _LEXICON_LOCK:
        if key in _LEXICON_CACHE:
            return _LEXICON_CACHE[key]
        lexicon = composition_mod.HerbLexicon.from_medicine_file(
            Path(key) / MODELS["medicine"].filename
        )
        if not lexicon.names:
            return None
        _LEXICON_CACHE[key] = lexicon
    return lexicon


def _extractors_for(adapter: Any, set_fields: Any, *, data_root: Path | str | None = None) -> dict[str, Any]:
    """按字段的**实际形态**给出成员抽取器。

    形态来自 `FieldSpec.type`（§3.4 的字段类型表），因此模块差异仍然只声明一次：
    `str[]` → 元素即成员；`obj[]` → 取元素内的名称键；`str` → 标点分词。
    方剂 `composition` 是「药材 + 剂量」文本，另外走分词归一化（§4.1.4.4 对比功能第 ② 条）。
    """
    model = adapter.model
    out: dict[str, Any] = {}
    for name in set_fields:
        spec = model.spec(name)
        field_type = spec.type if spec is not None else "str"
        if field_type == "obj[]":
            out[name] = nested_key_extractor(_ELEMENT_KEY_CANDIDATES.get(name, "name"))
        elif field_type in ("str[]", "str[]|null"):
            out[name] = array_extractor()
        elif name in _DOSED_SCALAR_FIELDS and field_type == "str":
            root = data_root if data_root is not None else config.DEFAULT_DATA_ROOT
            lexicon = herb_lexicon(root)
            out[name] = (
                member_extractor()
                if lexicon is None
                else composition_mod.make_member_extractor(lexicon)
            )
        else:
            out[name] = member_extractor()
    return out


def _set_field_plan(adapter: Any, requested: str | None) -> tuple[str | None, list[str]]:
    """解析集合字段，返回（主集合字段, 本次参与计算的字段顺序）。

    主集合字段的差异写进 `set_diff`（既有响应形状），全部字段的差异写进 `set_diffs`。

    - 显式指定：必须是该模块的集合字段，否则 400（`tongue` 等文本字段不可当集合字段），
      并且**显式指定优先成为主字段**——请求方要 `prescription` 差异时不该被默认占位挤掉；
    - 未指定且模块有 `primary_set_field`（证候 → `symptom`）→ 取它。这条规则修掉了
      「多集合字段模块静默退化为文本编辑距离」的缺口（§4.1.4.3 对比功能第 ⑤ 条）；
    - 未指定且 `set_fields` 恰一个 → 取它；
    - 脉诊 / 舌诊 `set_fields` 为空 → `None` → `differ` 走文本编辑距离分支。
    """
    declared = list(adapter.set_fields)
    if requested is not None:
        if not declared or requested not in declared:
            raise AppError(
                E_USAGE,
                f"字段 {requested!r} 不是该模块的集合字段",
                field="set_field",
                value=requested,
                hint="可用集合字段："
                + ("、".join(declared) if declared else "（本模块无集合字段）"),
            )
        primary = requested
    elif adapter.primary_set_field:
        primary = adapter.primary_set_field
    elif len(declared) == 1:
        primary = declared[0]
    else:
        return None, declared
    ordered = [primary, *[n for n in declared if n != primary]]
    return primary, ordered


def _check_fields(adapter: Any, fields: list[str] | None) -> list[str] | None:
    if not fields:
        return None
    known = adapter.model.field_names
    unknown = [f for f in fields if f not in known]
    if unknown:
        raise AppError(
            E_USAGE,
            "对比字段不在该模块中：" + "、".join(unknown),
            field="fields",
            value=unknown[0],
            hint="可用字段：" + "、".join(known),
        )
    return fields


def _labels_for(
    adapter: Any,
    left_key: str,
    left: dict[str, Any],
    right_key: str,
    right: dict[str, Any],
    fields: Any,
) -> dict[str, Any]:
    """并排视图的列标签：左右分类不同则各取本侧语义。

    脉诊 `literature_sources` 下 `characte` / `indications` / `mechanism`
    语义偏移为「著作内容 / 价值意义 / 学术机理」；与「脉象特征 / 主病 / 机理」
    并排时若共用一个词会产生误导（需求文档 §4.1.4.2 对比功能第 ③ 条）。
    """
    left_category = category_of(adapter, left_key, left)
    right_category = category_of(adapter, right_key, right)
    out: dict[str, Any] = {}
    for field in fields:
        left_label = adapter.label_of(field, left_category)
        right_label = adapter.label_of(field, right_category)
        if left_label == right_label:
            out[field] = {"label": left_label}
        else:
            out[field] = {
                "label": right_label,
                "left_label": left_label,
                "right_label": right_label,
            }
    return out


# ---------------------------------------------------------------------------
# 两条目对比（FR-4.1~FR-4.4、FR-4.7）
# ---------------------------------------------------------------------------


def compare_pair(ctx: ServiceContext, request: PairRequest) -> dict[str, Any]:
    dataset = ctx.dataset(request.target)
    adapter = dataset.adapter

    left_key, left = locate(dataset, request.left, request.left_category)
    right_key, right = locate(dataset, request.right, request.right_category)
    if left_key == right_key:
        raise AppError(
            E_USAGE,
            "左右条目为同一条，无法对比",
            field="right",
            value=request.right,
            hint="请选择两条不同的条目",
        )

    set_field, set_names = _set_field_plan(adapter, request.set_field)
    fields = _check_fields(adapter, request.fields)
    extractors = _extractors_for(adapter, set_names, data_root=ctx.data_root) if set_names else None

    started = time.perf_counter()
    result = differ.compare_pair(
        adapter,
        left=left,
        right=right,
        left_key=left_key,
        right_key=right_key,
        fields=fields,
        set_field=set_field,
        set_members=extractors,
        set_labels=adapter.set_labels(),
        class_fields=adapter.class_fields,
        set_candidates=set_names,
        class_reference_side=adapter.class_reference_side,
        with_distance=request.with_distance,
        algorithm=request.similarity,
    )
    labels = _labels_for(
        adapter, left_key, left, right_key, right, fields or adapter.compare_fields
    )
    out = result.to_dict()
    out["left"]["category_label"] = _category_label(adapter, left_key, left)
    out["left"]["record"] = _display(left)
    out["right"]["category_label"] = _category_label(adapter, right_key, right)
    out["right"]["record"] = _display(right)
    out["labels"] = labels
    out["algorithm"] = request.similarity
    out["threshold"] = config.COMPARE_THRESHOLD
    # 差异行：非相同字段。标签按左右分类各自解析，供并排视图直接渲染（FR-4.7）。
    out["diff_rows"] = [
        {
            "field": d.field,
            "label": labels.get(d.field, {}).get("label", d.field),
            "left_label": labels.get(d.field, {}).get("left_label"),
            "right_label": labels.get(d.field, {}).get("right_label"),
            "left": d.left,
            "right": d.right,
            "edit_distance": d.distance,
            "similarity": d.ratio,
        }
        for d in result.field_diffs
        if not d.same
    ]
    out["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
    return out


def _display(record: dict[str, Any]) -> dict[str, Any]:
    """去掉合成字段后的原始条目，供前端做完整并排展示。"""
    return {k: v for k, v in record.items() if k != CATEGORY_FIELD}


# ---------------------------------------------------------------------------
# 草案查重（FR-4.5、§8.7）
# ---------------------------------------------------------------------------


def compare_draft(ctx: ServiceContext, request: DraftRequest) -> dict[str, Any]:
    """待新增条目 vs 库内全体，返回按相似度降序的 Top-N 近邻。"""
    dataset = ctx.dataset(request.target)
    adapter = dataset.adapter

    set_field, set_names = _set_field_plan(adapter, request.set_field)
    fields = _check_fields(adapter, request.fields)
    extractors = _extractors_for(adapter, set_names, data_root=ctx.data_root) if set_names else None

    entries = list(_index_by_key(dataset).items())
    started = time.perf_counter()
    neighbors = differ.nearest(
        adapter,
        request.draft,
        entries,
        top=max(1, request.top),
        threshold=request.threshold,
        algorithm=request.similarity,
        fields=fields,
        set_field=set_names or set_field,
        set_members=extractors,
        exclude_key=request.exclude_key,
    )
    return {
        "status": "ok",
        "target": adapter.target,
        "action": "draft",
        "algorithm": request.similarity,
        "set_field": set_field,
        "fields": fields or list(adapter.compare_fields),
        "compared": len(entries),
        "neighbors": neighbors,
        "duplicates": [
            item["key"]
            for item in neighbors
            if float(item["score"]) >= config.DUPLICATE_SCORE
        ],
        "duplicate_threshold": config.DUPLICATE_SCORE,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
    }


# ---------------------------------------------------------------------------
# 批量两两对比（FR-4.6）
# ---------------------------------------------------------------------------


def _batch_entries(
    ctx: ServiceContext, request: BatchRequest
) -> tuple[Dataset, list[tuple[str, dict[str, Any]]]]:
    dataset = ctx.dataset(request.target)
    adapter = dataset.adapter
    entries = list(_index_by_key(dataset).items())
    if request.category is not None:
        valid = adapter.category_axis.ordered if adapter.category_axis else ()
        if valid and request.category not in valid:
            raise AppError(
                E_USAGE,
                f"未知分类：{request.category}",
                field="category",
                value=request.category,
                hint="可用分类：" + "、".join(valid),
            )
        entries = [
            (key, record)
            for key, record in entries
            if category_of(adapter, key, record) == request.category
        ]
    return dataset, entries


def compare_batch(ctx: ServiceContext, request: BatchRequest) -> dict[str, Any]:
    """同步执行两两对比。条目数较大时改走 `start_batch_job`。"""
    dataset, entries = _batch_entries(ctx, request)
    return _run_batch(dataset, entries, request)


def _run_batch(
    dataset: Dataset,
    entries: list[tuple[str, dict[str, Any]]],
    request: BatchRequest,
) -> dict[str, Any]:
    adapter = dataset.adapter
    set_field, set_names = _set_field_plan(adapter, request.set_field)
    fields = _check_fields(adapter, request.fields)
    extractors = _extractors_for(adapter, set_names, data_root=dataset.source_path) if set_names else None

    started = time.perf_counter()
    pairs = differ.batch_pairs(
        adapter,
        entries,
        top=max(1, request.top),
        threshold=request.threshold,
        algorithm=request.similarity,
        fields=fields,
        set_field=set_names or set_field,
        set_members=extractors,
    )
    total = len(entries) * (len(entries) - 1) // 2
    return {
        "status": "ok",
        "target": adapter.target,
        "action": "batch",
        "records": len(entries),
        "candidate_pairs": total,
        "algorithm": request.similarity,
        "set_field": set_field,
        "fields": fields or list(adapter.compare_fields),
        "threshold": request.threshold,
        "top": request.top,
        "returned": len(pairs),
        "pairs": pairs,
        "category": request.category,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
    }


def start_batch_job(
    ctx: ServiceContext,
    request: BatchRequest,
    registry: CompareJobRegistry,
    *,
    thread_factory: Any = threading.Thread,
) -> CompareJob:
    """在后台线程执行批量对比，把进度与结果推入注册表。"""
    dataset, entries = _batch_entries(ctx, request)
    job = registry.create(dataset.adapter.target)

    def worker() -> None:
        try:
            registry.publish(
                job.job_id, "progress", {"progress": 0.0, "records": len(entries)}
            )
            result = _run_batch(dataset, entries, request)
            if job.status == "cancelled":
                return
            job.result = result
            job.progress = 1.0
            job.status = "done"
            job.message = (
                f"完成：候选 {result['candidate_pairs']} 对，返回 {result['returned']} 对"
            )
            job.finished_at = time.time()
            registry.publish(job.job_id, "done", job.to_dict())
        except AppError as exc:
            job.status = "error"
            job.error = exc.to_dict()
            job.finished_at = time.time()
            registry.publish(job.job_id, "error", job.to_dict())
        except Exception as exc:  # 后台线程内部错误必须回收到任务状态，不能静默丢失
            job.status = "error"
            job.error = {"status": "error", "code": "E_INTERNAL", "message": str(exc)}
            job.finished_at = time.time()
            registry.publish(job.job_id, "error", job.to_dict())

    thread = thread_factory(target=worker, name=f"compare-{job.job_id}", daemon=True)
    thread.start()
    return job


# ---------------------------------------------------------------------------
# 导出（FR-4.8）
# ---------------------------------------------------------------------------

_MARKDOWN_COLUMN_LIMIT = 200


def export(ctx: ServiceContext, request: ExportRequest) -> dict[str, Any]:
    """把若干对比结果导出为 JSON 或 Markdown。

    `baseline` 提供时按「基准 vs 每个候选」展开，否则按 `left_keys × right_keys`
    配对。导出内容是**当前数据的快照**，是否落盘由 API 层决定。
    """
    if request.format not in ("json", "markdown", "md"):
        raise AppError(
            E_USAGE,
            f"不支持的导出格式：{request.format}",
            field="format",
            value=request.format,
            hint="可用格式：json、markdown",
        )

    pairs = _expand_pairs(request)
    if not pairs:
        raise AppError(
            E_USAGE,
            "没有可导出的对比组合",
            field="pairs",
            hint="提供 pairs，或 left_keys/right_keys，或 baseline + right_keys",
        )

    results: list[dict[str, Any]] = []
    for left, right in pairs:
        results.append(
            compare_pair(
                ctx,
                PairRequest(
                    target=request.target,
                    left=left,
                    right=right,
                    fields=request.fields,
                    set_field=request.set_field,
                    similarity=request.similarity,
                ),
            )
        )

    fmt = "markdown" if request.format == "md" else request.format
    target = ctx.adapter(request.target).target
    payload = {"target": target, "format": fmt, "pairs": len(results), "results": results}
    stamp = time.strftime("%Y%m%dT%H%M%S")
    if fmt == "json":
        return {
            "status": "ok",
            "format": "json",
            "filename": f"compare-{target}-{stamp}.json",
            "media_type": "application/json; charset=utf-8",
            "content": json.dumps(payload, ensure_ascii=False, indent=2),
        }
    return {
        "status": "ok",
        "format": "markdown",
        "filename": f"compare-{target}-{stamp}.md",
        "media_type": "text/markdown; charset=utf-8",
        "content": _to_markdown(payload),
    }


def _expand_pairs(request: ExportRequest) -> list[tuple[str, str]]:
    if request.pairs:
        return [(p.left, p.right) for p in request.pairs]
    if request.baseline:
        return [(request.baseline, right) for right in request.right_keys]
    return [
        (left, right)
        for left in request.left_keys
        for right in request.right_keys
        if left != right
    ]


def _cell(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, list):
        text = "、".join(str(v) for v in value)
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    text = text.replace("|", "\\|").replace("\n", "<br>")
    if len(text) > _MARKDOWN_COLUMN_LIMIT:
        text = text[:_MARKDOWN_COLUMN_LIMIT] + "…"
    return text or "—"


def _to_markdown(payload: dict[str, Any]) -> str:
    lines: list[str] = [f"# 对比导出：{payload['target']}", ""]
    lines.append(f"- 条目对数：{payload['pairs']}")
    lines.append("")
    for index, result in enumerate(payload["results"], 1):
        left = result["left"]
        right = result["right"]
        lines.append(f"## {index}. {left['name']} ↔ {right['name']}")
        lines.append("")
        lines.append(
            f"- 左：`{left['key']}`"
            + (f"（{left['category_label']}）" if left.get("category_label") else "")
        )
        lines.append(
            f"- 右：`{right['key']}`"
            + (f"（{right['category_label']}）" if right.get("category_label") else "")
        )
        summary = result.get("summary", {})
        lines.append(
            f"- 字段：{summary.get('fields', 0)} 项，"
            f"相同 {summary.get('same', 0)}，不同 {summary.get('changed', 0)}"
        )
        lines.append(f"- 文本相似度：{result.get('similarity', {}).get('text', '—')}")
        if result.get("set_diff"):
            set_diff = result["set_diff"]
            lines.append(
                "- 集合相似度：Jaccard {jaccard}，Dice {dice}，Overlap {overlap}".format(
                    **set_diff["similarity"]
                )
            )
        lines.append("")
        lines.append("| 字段 | 左 | 右 | 状态 | 编辑距离 |")
        lines.append("| --- | --- | --- | --- | --- |")
        labels = result.get("labels", {})
        for row in result.get("field_diffs", []):
            label = labels.get(row["field"], {}).get("label", row["field"])
            if row.get("label_left") and label != row.get("label_left"):
                label = f"{row['label_left']} / {label}"
            lines.append(
                "| {label} | {left} | {right} | {status} | {dist} |".format(
                    label=_cell(label),
                    left=_cell(row.get("left")),
                    right=_cell(row.get("right")),
                    status=_cell(row.get("status")),
                    dist=_cell(row.get("edit_distance")),
                )
            )
        lines.append("")
    return "\n".join(lines)


__all__ = [
    "BatchRequest",
    "CompareJob",
    "CompareJobRegistry",
    "DraftRequest",
    "ExportRequest",
    "PairRequest",
    "array_extractor",
    "category_of",
    "compare_batch",
    "compare_draft",
    "compare_pair",
    "export",
    "locate",
    "member_extractor",
    "nested_key_extractor",
    "should_run_async",
    "start_batch_job",
]

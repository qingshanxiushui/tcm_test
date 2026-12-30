"""SQLite 派生索引：查询预筛通道（架构文档 §6.2 / §6.3 / §6.4）。

**核心原则**（§6.4 的落地验证）：索引是**可派生**的，JSON 为唯一真源。
任何索引故障都不得导致数据丢失或查询返回错误结果——索引不可用时查询
降级为内存线性扫描，并通过 `warnings[]` 告知前端。

表结构按架构文档 §6.2：

| 表 | 作用 |
| --- | --- |
| `dataset_meta` | 源文件哈希 + 条目数 + 构建时间；过期检测 |
| `record` | 条目定位（`target` + `key` + `ordinal` + `category`） |
| `record_field` | 标量字段的等值 / 前缀 / 存在性判定；`num_value` 支撑 `gt`/`lt` |
| `record_element` | 数组字段的逐元素倒排（`contains` / `in` 预筛） |
| `record_field_fts` | FTS5 长文本检索（见 `fts.py`） |
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import os
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from ..domain import naming
from ..domain.errors import W_INDEX_STALE
from ..domain.models import CATEGORY_FIELD, DatasetModel
from ..domain.modules import ModuleAdapter, split_composite_key
from ..domain.naming import FieldValue
from . import config, fts, fuzzy
from . import tree as tree_mod

logger = logging.getLogger(__name__)

#: 复合元素字段（`obj[]`）在倒排层使用的**成员键**：`record_field` 存整个元素
#: 是浪费（与 `MAX_INDEXED_VALUE_CHARS` 相冲，18 KB 的 `pre_reason` 会把
#: `pre_name` 一起顶掉），`record_element` 存整元素则会让
#: `prescription.pre_name eq 桂枝汤` 无从预筛。因此这里改用「字段名点成员键」作为
#: 倒排字段名，与查询路径 `prescription.pre_name` 的 `head_field` 完全一致。
#: 对应 `compare_records._ELEMENT_KEY_CANDIDATES`（服务层抽取成员用的同一约定）。
ELEMENT_KEY_FIELDS: dict[str, str] = {"prescription": "pre_name"}


def element_member_key(field: str) -> str | None:
    """复合元素字段的成员键；普通字段返回 `None`。"""
    return ELEMENT_KEY_FIELDS.get(field)


def element_field_for(query_field: str) -> str:
    """查询路径 → `record_element.field` 的倒排字段名（与写入侧对称）。

    必须与 `collect_index_rows` 写入的名字一致，否则元素倒排查不到行、
    长查询的 `MATCH` 会返回**空集**而被误会成「无命中」——静默漏报是索引层
    最危险的失效方式。

    - `symptom`（普通数组）→ `symptom`；
    - `prescription`（复合元素字段的裸名）→ `prescription.pre_name`，
      与 `prescription.pre_name` 走同一组倒排行；
    - `prescription.pre_name` → `prescription.pre_name`；
    - `prescription.pre_reason`（未声明的成员键）→ `prescription.pre_reason`，
      调用方查不到元素行后会放弃约束（返回 `None`），而不是判成空集。
    """
    base = naming.size_base(query_field) if naming.is_size_path(query_field) else query_field
    parts = naming.split_path(base)
    if not parts:
        return query_field
    member = element_member_key(parts[0])
    if member is None:
        return parts[0]
    if len(parts) >= 2:
        return f"{parts[0]}.{parts[1]}"
    return f"{parts[0]}.{member}"


@dataclasses.dataclass
class IndexRows:
    """一条记录展开后的索引行（字段行 / 元素行 / FTS 行 + 截断计数）。"""

    fields: list[tuple[str, str, str, str | None, float | None, int]] = dataclasses.field(
        default_factory=list
    )
    elements: list[tuple[str, str, str, str]] = dataclasses.field(default_factory=list)
    fts: list[tuple[str, str, str]] = dataclasses.field(default_factory=list)
    capped_fields: int = 0
    capped_elements: int = 0
    fts_bytes: int = 0


def _indexed_fields(
    adapter: ModuleAdapter, model: DatasetModel, category: str | None
) -> list[str]:
    """写入索引的字段集合（§6.2 精简原则）。

    以该分类所属元素结构的 `required` 为主 —— 多结构模块的分类之间字段集合互斥，
    用全局字段名会为无关分类插入大量空行。**再补上集合字段**：证候的
    `qixuejinye_class` / `prescription` 不在 `required` 里（完整度仅 1 342 / 1 921），
    但 §4.1.4.3 的三类辨证多值匹配与「反查引用某方剂的证候」都依赖它们；
    缺了倒排行，`qixuejinye_class contains 气虚` 会被预筛直接判成空集
    （实测漏掉 281 条真实命中），破坏「预筛不改变语义」的不变量（§7.3）。
    """
    shape = adapter.shape_for(category)
    base = list(shape.required) if shape else list(model.field_names)
    extra = [f for f in adapter.set_fields if f in model.field_names and f not in base]
    return base + extra


def _member_values(element: Any, member_key: str) -> list[str]:
    """从 `obj[]` 元素里取出成员值（`prescription` → `pre_name`）。

    容忍裸字符串与嵌套数组元素，取不到值时返回空列表（该元素不产出行）。
    """
    if isinstance(element, dict):
        value = element.get(member_key)
        return [value] if isinstance(value, str) and value.strip() else []
    if isinstance(element, str):
        return [element] if element.strip() else []
    if isinstance(element, (list, tuple)):
        out: list[str] = []
        for item in element:
            out.extend(_member_values(item, member_key))
        return out
    return []


def collect_index_rows(
    adapter: ModuleAdapter,
    model: DatasetModel,
    key: str,
    record: Mapping[str, Any],
    category: str | None,
) -> IndexRows:
    """把一条记录展开成索引行。

    整库构建（`_build_one`）与增量更新（`_insert_one`）**共用本函数**：此前两条
    路径各写一份展开逻辑，已经漂移出「增量写入的数组字段进 FTS、整库构建的不进」
    这样的一致性缺陷。
    """
    rows = IndexRows()
    counter = dict(record) if not isinstance(record, dict) else record

    for field in _indexed_fields(adapter, model, category):
        if field not in counter:
            continue
        raw = counter[field]
        member_key = element_member_key(field)
        # 元素行的倒排字段名：复合元素字段用「字段名点成员键」，与查询路径
        # `prescription.pre_name` 的 `head_field` 一致；普通数组字段用字段名本身。
        element_field = f"{field}.{member_key}" if member_key else field
        is_element_dict = member_key is not None and isinstance(raw, list)

        # 数组元素文本：复合元素（`obj[]`）取成员键，普通数组取元素本身。
        if is_element_dict:
            element_texts = _member_values(raw, member_key)
        elif isinstance(raw, list):
            element_texts = [str(item) for item in raw]
        else:
            element_texts = []

        if is_element_dict:
            # `record_field.value` 存成员名而不是元素字典的 Python 字面量：
            # 后者必然超过 `MAX_INDEXED_VALUE_CHARS` 而被丢弃，白白占位。
            text: Any = "、".join(element_texts) if element_texts else None
            numeric = None
            empty = 0 if element_texts else 1
        else:
            value = naming.collect(counter, field)
            text = naming.as_scalar(value)
            numeric = _as_number(text)
            empty = 1 if value.is_empty else 0
            if _is_long_text(value) and text is not None:
                rows.fts.append((key, field, str(text)))
                rows.fts_bytes += len(str(text).encode("utf-8"))

        full = None if text is None else str(text)
        stored = full
        if full is not None and len(full) > config.MAX_INDEXED_VALUE_CHARS:
            # 长自由文本不入 B-tree 等值列（§6.2 精简原则）；`is_empty` 仍准确，
            # 长文本查询由 FTS / 线性精筛负责。
            stored = None
            rows.capped_fields += 1
        rows.fields.append((model.key, key, field, stored, numeric, empty))

        for item_text in element_texts:
            if len(item_text) > config.MAX_INDEXED_ELEMENT_CHARS:
                rows.capped_elements += 1
                continue
            rows.elements.append((model.key, key, element_field, item_text))
            # 数组元素同样进 FTS：`contains` 允许「元素是句子且包含该子串」，
            # 若元素的完整文本不在 FTS 里，长查询的 `MATCH` 会返回**空集**，
            # 被误会成「无命中」而漏掉 substring 命中（§7.3 的语义陷阱）。
            rows.fts.append((key, element_field, item_text))
            rows.fts_bytes += len(item_text.encode("utf-8"))

    return rows

SCHEMA = """
CREATE TABLE IF NOT EXISTS dataset_meta (
    target       TEXT PRIMARY KEY,
    filename     TEXT NOT NULL,
    top_level    TEXT NOT NULL,
    unique_key   TEXT,
    record_count INTEGER NOT NULL DEFAULT 0,
    source_hash  TEXT NOT NULL,
    built_at     TEXT NOT NULL,
    elapsed_ms   REAL NOT NULL DEFAULT 0,
    stale        INTEGER NOT NULL DEFAULT 0,
    fts_enabled  INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS record (
    target   TEXT NOT NULL,
    key      TEXT NOT NULL,
    ordinal  INTEGER NOT NULL,
    category TEXT,
    PRIMARY KEY (target, key)
);
CREATE INDEX IF NOT EXISTS idx_record_category ON record(target, category);

CREATE TABLE IF NOT EXISTS record_field (
    target    TEXT NOT NULL,
    key       TEXT NOT NULL,
    field     TEXT NOT NULL,
    value     TEXT,
    num_value REAL,
    is_empty  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (target, key, field)
);
CREATE INDEX IF NOT EXISTS idx_record_field_value ON record_field(target, field, value);

CREATE TABLE IF NOT EXISTS record_element (
    target  TEXT NOT NULL,
    key     TEXT NOT NULL,
    field   TEXT NOT NULL,
    element TEXT NOT NULL,
    PRIMARY KEY (target, key, field, element)
);
CREATE INDEX IF NOT EXISTS idx_record_element ON record_element(target, field, element);
"""


@dataclasses.dataclass
class IndexStatus:
    """索引状态，用于 `GET /api/datasets` 与 `GET /api/health`。"""

    available: bool
    tokenizer: str | None
    datasets: dict[str, dict[str, Any]]
    stale: bool
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "available": self.available,
            "tokenizer": self.tokenizer,
            "stale": self.stale,
            "datasets": self.datasets,
        }
        if self.reason:
            out["reason"] = self.reason
        return out


class IndexDb:
    """派生索引的连接与操作。每个调用开一个短连接，避免线程亲和问题。"""

    def __init__(self, index_dir: Path | str | None = None) -> None:
        self.index_dir = Path(index_dir) if index_dir else None

    # -- 连接与建表 ---------------------------------------------------------

    def db_path(self, data_root: Path) -> Path:
        base = self.index_dir or (Path(data_root) / config.INDEX_DIR_NAME)
        return base / config.INDEX_DB_NAME

    def meta_path(self, data_root: Path) -> Path:
        base = self.index_dir or (Path(data_root) / config.INDEX_DIR_NAME)
        return base / config.INDEX_META_NAME

    @contextlib.contextmanager
    def connect(self, data_root: Path, *, create: bool = False) -> Iterator[sqlite3.Connection]:
        """打开索引库。`create=False` 且库不存在时抛 `FileNotFoundError`。"""
        path = self.db_path(data_root)
        if not path.exists() and not create:
            raise FileNotFoundError(path)
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            if create:
                conn.executescript(SCHEMA)
            yield conn
        finally:
            conn.close()

    # -- 构建 ---------------------------------------------------------------

    def build(
        self,
        data_root: Path,
        models: Iterable[DatasetModel],
        *,
        store: Any,
        adapters: dict[str, ModuleAdapter],
        force: bool = True,
    ) -> dict[str, Any]:
        """重建全部（或指定）数据集的索引。构建过程**只读源文件，绝不写回**。"""
        data_root = Path(data_root)
        started = time.perf_counter()
        built: dict[str, Any] = {}

        with self.connect(data_root, create=True) as conn:
            tokenizer = fts.ensure_table(conn)
            if force:
                conn.executescript(
                    "DELETE FROM record; DELETE FROM record_field; "
                    "DELETE FROM record_element; DELETE FROM dataset_meta;"
                )
                if tokenizer:
                    conn.execute("DELETE FROM record_field_fts")

            for model in models:
                info = self._build_one(conn, data_root, store, adapters.get(model.key), model)
                built[model.key] = info

            conn.commit()
            if tokenizer:
                fts.optimize(conn)

        elapsed = round((time.perf_counter() - started) * 1000, 3)
        self._write_meta(
            data_root,
            {
                "tokenizer": tokenizer,
                "built_at": datetime.now().isoformat(timespec="seconds"),
                "elapsed_ms": elapsed,
                "datasets": {
                    key: dict(info) for key, info in built.items()
                },
            },
        )
        return {"tokenizer": tokenizer, "elapsed_ms": elapsed, "datasets": built}

    def _build_one(
        self,
        conn: sqlite3.Connection,
        data_root: Path,
        store: Any,
        adapter: ModuleAdapter,
        model: DatasetModel,
    ) -> dict[str, Any]:
        raw = store.read_bytes(model)
        payload = tree_mod.refresh_from_bytes(model, raw)
        source_hash = tree_mod.source_hash(raw)

        record_rows: list[tuple[str, str, int, str | None]] = []
        field_rows: list[tuple[str, str, str, str | None, float | None, int]] = []
        element_rows: list[tuple[str, str, str, str]] = []
        fts_rows: list[tuple[str, str, str]] = []
        fts_bytes = 0
        capped_fields = 0
        capped_elements = 0

        for element, flat in tree_mod.iter_flat(model, payload):
            key = adapter.locate_key(flat, element.category)
            # `iter_elements` 给出的 `ordinal` 已是「整份文件内的序号」（知识文件跨分类
            # 连续编号，数组型数据集即数组下标），无需再做分类间累加。
            ordinal = element.ordinal
            record_rows.append((model.key, key, ordinal, element.category))

            rows = collect_index_rows(adapter, model, key, flat, element.category)
            field_rows.extend(rows.fields)
            element_rows.extend(rows.elements)
            fts_rows.extend(rows.fts)
            fts_bytes += rows.fts_bytes
            capped_fields += rows.capped_fields
            capped_elements += rows.capped_elements

        # 正文预算检查：超预算的数据集不建 FTS，避免索引体积膨胀（§6.2 精简原则）。
        fts_enabled = fts_bytes <= config.FTS_TEXT_BUDGET_BYTES
        if not fts_enabled:
            logger.info(
                "跳过 FTS 建表：%s 正文 %d 字节超出预算 %d 字节，将走线性扫描",
                model.key,
                fts_bytes,
                config.FTS_TEXT_BUDGET_BYTES,
            )
            fts_rows = []

        conn.executemany(
            "INSERT OR REPLACE INTO record(target, key, ordinal, category) VALUES (?, ?, ?, ?)",
            record_rows,
        )
        conn.executemany(
            "INSERT OR REPLACE INTO record_field"
            "(target, key, field, value, num_value, is_empty) VALUES (?, ?, ?, ?, ?, ?)",
            field_rows,
        )
        conn.executemany(
            "INSERT OR REPLACE INTO record_element(target, key, field, element) VALUES (?, ?, ?, ?)",
            element_rows,
        )
        conn.executemany(
            "INSERT INTO dataset_meta"
            "(target, filename, top_level, unique_key, record_count, source_hash, built_at, "
            "elapsed_ms, stale, fts_enabled) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            [
                (
                    model.key,
                    model.filename,
                    model.top_level,
                    model.unique_key,
                    len(record_rows),
                    source_hash,
                    datetime.now().isoformat(timespec="seconds"),
                    0.0,
                    1 if fts_enabled else 0,
                )
            ],
        )
        if fts_enabled and fts.detect_tokenizer(conn) is not None:
            fts.replace_rows(conn, model.key, fts_rows)

        return {
            "records": len(record_rows),
            "fields": len(field_rows),
            "elements": len(element_rows),
            "fts_rows": len(fts_rows),
            "fts_enabled": fts_enabled,
            "text_bytes": fts_bytes,
            "capped_fields": capped_fields,
            "capped_elements": capped_elements,
            "source_hash": source_hash,
            "path": str(Path(data_root) / model.filename),
        }

    def _write_meta(self, data_root: Path, payload: dict[str, Any]) -> None:
        path = self.meta_path(data_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        # Windows 上写入后立刻 replace 会被随机判为「拒绝访问」，必须带退避重试。
        _replace_with_retry(tmp, path)

    # -- 状态与过期检测 -----------------------------------------------------

    def status(
        self, data_root: Path, models: Iterable[DatasetModel], *, store: Any
    ) -> IndexStatus:
        data_root = Path(data_root)
        db = self.db_path(data_root)
        if not db.exists():
            return IndexStatus(False, None, {}, True, "索引库不存在")

        datasets: dict[str, dict[str, Any]] = {}
        stale = False
        try:
            with self.connect(data_root) as conn:
                tokenizer = fts.detect_tokenizer(conn)
                rows = conn.execute(
                    "SELECT target, record_count, source_hash, built_at, stale, fts_enabled "
                    "FROM dataset_meta"
                ).fetchall()
        except sqlite3.Error as exc:
            return IndexStatus(False, None, {}, True, f"索引库不可读：{exc}")

        for row in rows:
            datasets[str(row["target"])] = {
                "records": int(row["record_count"]),
                "source_hash": str(row["source_hash"]),
                "built_at": str(row["built_at"]),
                "stale_flag": bool(row["stale"]),
                "fts": bool(row["fts_enabled"]),
            }

        for model in models:
            entry = datasets.setdefault(
                model.key,
                {
                    "records": 0,
                    "source_hash": None,
                    "built_at": None,
                    "stale_flag": True,
                    "fts": False,
                },
            )
            try:
                raw = store.read_bytes(model)
            except OSError:
                entry["current_hash"] = None
                entry["up_to_date"] = False
                stale = True
                continue
            current = tree_mod.source_hash(raw)
            entry["current_hash"] = current
            entry["up_to_date"] = current == entry.get("source_hash")
            if not entry["up_to_date"] or entry["stale_flag"]:
                stale = True

        return IndexStatus(
            available=bool(datasets),
            tokenizer=tokenizer,
            datasets=datasets,
            stale=stale,
            reason="存在哈希不一致的数据集" if stale else None,
        )

    def is_stale(self, data_root: Path, model: DatasetModel, *, store: Any) -> bool:
        try:
            with self.connect(data_root) as conn:
                row = conn.execute(
                    "SELECT source_hash FROM dataset_meta WHERE target = ?", (model.key,)
                ).fetchone()
        except (FileNotFoundError, sqlite3.Error):
            return True
        if row is None:
            return True
        try:
            raw = store.read_bytes(model)
        except OSError:
            return True
        return tree_mod.source_hash(raw) != str(row["source_hash"])

    # -- 预筛 ---------------------------------------------------------------

    def candidates(
        self,
        data_root: Path,
        adapter: ModuleAdapter,
        condition: Any,
        *,
        all_records: list[dict[str, Any]] | None = None,
    ) -> tuple[set[str] | None, list[str]]:
        """按条件树给出候选 key 集合。

        返回 `(候选集合 or None, 告警)`。`None` 表示索引无法给出约束，
        调用方应对**全部条目**做精筛（不是「无命中」）。

        **安全边界**：只使用 `query_engine.hunts_terms`（AND 链）的条件做预筛；
        OR / NOT 分支不参与，否则会漏掉真实命中。候选集合还会与内存中的完整
        记录集合求交，确保索引落后于数据文件时也不会漏报。
        """
        from ..domain import query_engine

        warnings: list[str] = []
        try:
            with self.connect(data_root) as conn:
                if not fts.is_available(conn):
                    warnings.append(f"{W_INDEX_STALE}: FTS5 不可用，已降级为内存扫描")
                    return None, warnings
                if not fts.dataset_indexed(conn, adapter.dataset):
                    warnings.append(
                        f"{W_INDEX_STALE}: {adapter.target} 的正文超出 FTS 预算"
                        f"（{config.FTS_TEXT_BUDGET_BYTES} 字节），全文条件走线性扫描"
                    )
                terms = query_engine.hunts_terms(condition)
                if not terms:
                    return None, warnings

                keys: set[str] | None = None
                for field, op, value in terms:
                    hit = self._term_candidates(conn, adapter, field, op, value)
                    if hit is None:
                        # 该条件无法被索引安全表达：放弃它的约束，继续用其他条件剪枝。
                        continue
                    keys = hit if keys is None else keys & hit
                    if not keys:
                        return set(), warnings
        except (FileNotFoundError, sqlite3.Error) as exc:
            warnings.append(f"{W_INDEX_STALE}: 索引不可用（{exc}），已降级为内存扫描")
            return None, warnings

        if keys is None:
            return None, warnings
        if all_records is not None:
            known = {
                adapter.locate_key(record, record.get(CATEGORY_FIELD)) for record in all_records
            }
            keys &= known
        else:
            # 没有内存完整集合可比对时，候选集必须被当作**可能漏报**：
            # `record` 表在索引落后于数据文件时缺行，直接信任它会漏命中。
            warnings.append(
                f"{W_INDEX_STALE}: 未提供内存记录集合，索引预筛结果无法校验完整性，"
                "已降级为内存扫描"
            )
            return None, warnings
        return keys, warnings

    def _field_indexed(
        self,
        conn: sqlite3.Connection,
        adapter: ModuleAdapter,
        field: str,
    ) -> bool:
        """该字段是否在 `record_field` 里建过倒排。

        **这是预筛的正确性底线**：`record_field` 的字段集合比 `model.field_names`
        窄两处——单结构模块只写入该结构 `required` 的字段（§6.2 精简原则，
        实测 `formula.category` 24,968 条无一行），且可被子类覆写形状定义。
        这类「无行」**不等于「全部条目都缺该值」**，必须放弃约束；否则等值 /
        存在性 / 数值条件会把真实命中全部滤掉（真实缺陷：`formula` 的
        `category exists` 预筛命中 0，精确求值为 567）。
        """
        row = conn.execute(
            "SELECT 1 FROM record_field WHERE target = ? AND field = ? LIMIT 1",
            (adapter.dataset, field),
        ).fetchone()
        return row is not None

    def _term_candidates(
        self,
        conn: sqlite3.Connection,
        adapter: ModuleAdapter,
        field: str,
        op: str,
        value: Any,
    ) -> set[str] | None:
        """单个叶子条件的候选集。

        **返回 `None` 的语义是「条件无法被索引安全表达」，必须对该条件放弃约束**
        ——不是「无命中」。任何可能漏报的分支都必须返回 `None`，否则会破坏
        「预筛不改变语义」的不变量（架构文档 §7.3）。

        实测结论（`_work/probe_fts.py`，真实脉诊数据 3,128 条查询）：FTS5
        `trigram` 对 **≥3 字符**查询与 Python 子串扫描**逐条一致**（0 漏报 0 误报），
        对 2 字符查询**恒漏报**。故 `contains` 只在 `fuzzy.fts_eligible` 成立时使用。
        """
        head = naming.head_field(field)
        # 合成字段（`_key` / `_category` 等）不是数据文件里的字段名，全等不符即
        # 不可能命中，只能放弃约束；`.size` 派生路径同理（`record_field` 存的是数组，
        # 没有长度行）。两者都不参与「字段是否已建倒排」的判定。
        if (
            head not in naming.SYNTHETIC_FIELDS
            and not naming.is_size_path(field)
            and not self._field_indexed(conn, adapter, head)
        ):
            return None

        if op == "exists":
            return self._exists_candidates(conn, adapter, field, value)

        if op in ("gt", "lt"):
            return self._numeric_candidates(conn, adapter, field, op, value)

        if op in ("startsWith", "endsWith"):
            # 前缀语义可用 FTS 表达（trigram 前缀仍是子串），后缀不能——一律交给精筛。
            return None

        if op == "contains":
            return self._contains_candidates(conn, adapter, field, value)

        if op == "eq":
            return self._eq_candidates(conn, adapter, field, value)

        if op == "in":
            values = [value] if isinstance(value, str) else list(value or [])
            if not values:
                return None
            hit: set[str] = set()
            for item in values:
                part = self._eq_candidates(conn, adapter, field, item)
                if part is None:
                    return None
                hit |= part
            return hit

        return None

    def _elements_indexed(
        self, conn: sqlite3.Connection, adapter: ModuleAdapter, field: str
    ) -> bool:
        """`record_element` 里是否存在该倒排字段的行（即该字段是数组/元素形态）。

        用途是让 `_eq_candidates` 区分「标量字段」与「数组字段」：后者的
        `record_field.value` 是 `、` 连接的合并串，不能当作单个值使用。
        """
        row = conn.execute(
            "SELECT 1 FROM record_element WHERE target = ? AND field = ? LIMIT 1",
            (adapter.dataset, field),
        ).fetchone()
        return row is not None

    def _eq_candidates(
        self,
        conn: sqlite3.Connection,
        adapter: ModuleAdapter,
        field: str,
        value: Any,
    ) -> set[str] | None:
        """等值条件的候选集。

        **数组字段的陷阱**（本轮实测缺陷）：`record_field.value` 对数组存的是
        `naming.as_scalar` 产出的「、」连接合并串，**它不是单个元素**。若只看这一列
        就提前返回，多元素条目会整批漏掉——实测 `zangfu_class in ["心","肝"]`
        精确求值 312 条，只看合并串只得 140 条（`心、肝` ≠ `心`）；
        `prescription.pre_name eq 桂枝汤` 精确 13 条，合并串只得 1 条。
        因此该字段在 `record_element` 里有行时，必须以元素倒排为准（取并集，
        宁可多筛也不可漏报）。
        """
        head = naming.head_field(field)
        if head == CATEGORY_FIELD:
            if not isinstance(value, str):
                return None
            return {
                str(row[0])
                for row in conn.execute(
                    "SELECT key FROM record WHERE target = ? AND category = ?",
                    (adapter.dataset, value),
                )
            }
        if naming.is_size_path(field):
            return None
        if not isinstance(value, (str, int, float, bool)):
            return None
        if len(str(value)) > config.MAX_INDEXED_VALUE_CHARS:
            # 超长值未入 `record_field.value`，索引无从判定。
            return None
        element_field = element_field_for(field)
        scalar_hit = self._scalar_hit(conn, adapter.dataset, head, str(value))
        if not self._elements_indexed(conn, adapter, element_field):
            # 纯标量字段：`record_field.value` 列就是权威判据；无命中时再试元素
            # 倒排（该字段可能是数组但只在 `record_element` 里留了行）。
            if scalar_hit:
                return scalar_hit
            return self._elements_for(conn, adapter.dataset, element_field, str(value))
        elements = self._elements_for(conn, adapter.dataset, element_field, str(value))
        if elements is None:
            # 元素无法被索引安全表达（过长 / 短查询且无元素行）：数组字段的 `eq`
            # 是「任一元素相等」，合并串给不出保证，只能放弃约束。
            return None
        return scalar_hit | elements

    @staticmethod
    def _scalar_hit(
        conn: sqlite3.Connection, target: str, field: str, value: str
    ) -> set[str]:
        """`record_field.value` 的等值命中（用倒排列本身，两个分支共用）。"""
        rows = conn.execute(
            "SELECT key FROM record_field WHERE target = ? AND field = ? AND value = ?",
            (target, field, value),
        ).fetchall()
        return {str(row[0]) for row in rows}

    def _contains_candidates(
        self,
        conn: sqlite3.Connection,
        adapter: ModuleAdapter,
        field: str,
        value: Any,
    ) -> set[str] | None:
        """`contains` 的候选集：元素全等（数组）或子串（标量 / 长句元素）。

        子串分支只在 `fuzzy.fts_eligible` 成立时可用——短查询在 trigram 下会漏报。
        """
        if not isinstance(value, str):
            return None
        head = naming.head_field(field)
        element_field = element_field_for(field)
        probe = value if len(value) <= config.MAX_INDEXED_ELEMENT_CHARS else None

        exact: set[str] = set()
        if probe is not None:
            exact = {
                str(row[0])
                for row in conn.execute(
                    "SELECT key FROM record_element WHERE target = ? AND field = ? AND element = ?",
                    (adapter.dataset, element_field, probe),
                )
            }
        # 标量字段也可能整值等于查询串，`record_field` 能给出精确命中。
        if len(value) <= config.MAX_INDEXED_VALUE_CHARS:
            exact |= self._scalar_hit(conn, adapter.dataset, head, str(value))

        if not fuzzy.fts_eligible(value):
            # 短查询：FTS 不可用，只能放弃约束（由调用方全量精筛）。
            return None

        fts_keys = fts.match(conn, adapter.dataset, value, fields=[head, element_field])
        if fts_keys is None:
            return None
        return exact | fts_keys

    def _elements_for(
        self, conn: sqlite3.Connection, target: str, field: str, element: str
    ) -> set[str] | None:
        if len(element) <= config.MAX_INDEXED_ELEMENT_CHARS:
            rows = conn.execute(
                "SELECT key FROM record_element WHERE target = ? AND field = ? AND element = ?",
                (target, field, element),
            ).fetchall()
            if rows:
                return {str(row[0]) for row in rows}
        # 元素级无命中：`contains` 允许「句子元素包含该子串」，需 FTS 兜底；
        # 短查询或 FTS 不可用时无法保证可靠，放弃约束。
        if not fuzzy.fts_eligible(element):
            return None
        return fts.match(conn, target, element, fields=[field])

    def _exists_candidates(
        self, conn: sqlite3.Connection, adapter: ModuleAdapter, field: str, value: Any
    ) -> set[str]:
        """`exists` 条件的候选集。

        `is_empty` 的重载语义是这里最容易出错的地方，实测两次得出正确判据：

        - **缺行**（`record_field` 里没有该 `(key, field)`）：该字段**不在**
          这个分类的元素结构里（§4.1.4.1 的按结构收窄）。精筛把这类条目判为
          `naming.collect(record, field)` → `present=False` → `is_empty=True`
          → **`exists=false`**。
        - **`is_empty=1`**：字段存在但值为空。同样判为 `exists=false`。
        - **`is_empty=0`**：字段有值 → `exists=true`。

        因此 `exists=false` 必须同时覆盖「缺行」与「`is_empty=1`」，即
        与精筛 `not FieldValue.is_empty` 等价的 SQL 是
        `is_empty IS NULL OR is_empty <> 0`——`is_empty IS NOT NULL` 会漏掉
        缺行的条目（实测：真实舌诊 110 条 `region` 缺行者被误判为「region 存在」）。
        """
        head = naming.head_field(field)
        want = value is not False
        if head == CATEGORY_FIELD:
            operator = "AND category IS NOT NULL" if want else "AND category IS NULL"
            rows = conn.execute(
                f"SELECT key FROM record WHERE target = ? {operator}", (adapter.dataset,)
            ).fetchall()
            return {str(row[0]) for row in rows}
        present = {
            str(row[0])
            for row in conn.execute(
                "SELECT key FROM record_field WHERE target = ? AND field = ? AND is_empty = 0",
                (adapter.dataset, head),
            )
        }
        if want:
            return present
        all_keys = {
            str(row[0])
            for row in conn.execute(
                "SELECT key FROM record WHERE target = ?", (adapter.dataset,)
            )
        }
        return all_keys - present

    def _numeric_candidates(
        self,
        conn: sqlite3.Connection,
        adapter: ModuleAdapter,
        field: str,
        op: str,
        value: Any,
    ) -> set[str] | None:
        head = naming.head_field(field)
        comparator = ">" if op == "gt" else "<"
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None

        # 数组长度（含 `symptom.size`）无法用标量列表达；应当带 `_size` 后缀生成
        # 长度不存在的独立概念，这里直接放弃约束交由精筛。
        if naming.is_size_path(field):
            return None

        rows = conn.execute(
            f"SELECT key FROM record_field WHERE target = ? AND field = ? "
            f"AND is_empty = 0 AND num_value IS NOT NULL AND num_value {comparator} ?",
            (adapter.dataset, head, number),
        ).fetchall()
        return {str(row[0]) for row in rows}

    # -- 增量更新 -----------------------------------------------------------

    def upsert_records(
        self,
        data_root: Path,
        adapter: ModuleAdapter,
        model: DatasetModel,
        records: list[tuple[str, dict[str, Any]]],
        *,
        source_hash: str | None = None,
    ) -> dict[str, Any]:
        """落盘成功后的增量索引更新（架构文档 §6.4）。

        失败**不抛出**——数据已正确落盘，索引标记 `stale=1`，查询自动降级。
        """
        try:
            with self.connect(data_root, create=True) as conn:
                fts.ensure_table(conn)
                for key, record in records:
                    self._delete_one(conn, adapter.dataset, key)
                    self._insert_one(conn, adapter, model, key, record)
                if source_hash:
                    conn.execute(
                        "UPDATE dataset_meta SET source_hash = ?, built_at = ?, stale = 0 "
                        "WHERE target = ?",
                        (source_hash, datetime.now().isoformat(timespec="seconds"), model.key),
                    )
                conn.commit()
            return {"updated": len(records), "stale": False}
        except (OSError, sqlite3.Error) as exc:
            logger.warning("索引增量更新失败（数据已落盘，仅索引过期）：%s", exc)
            self._mark_stale(data_root, model)
            return {"updated": 0, "stale": True, "reason": str(exc)}

    def _delete_one(self, conn: sqlite3.Connection, target: str, key: str) -> None:
        for table in ("record", "record_field", "record_element"):
            conn.execute(f"DELETE FROM {table} WHERE target = ? AND key = ?", (target, key))
        fts.delete_rows(conn, target, key)

    def delete_keys(self, data_root: Path, target: str, keys: list[str]) -> int:
        """从索引中移除若干条目（跨分类移动、删除时使用）。失败只标记 stale。"""
        if not keys:
            return 0
        try:
            with self.connect(data_root, create=True) as conn:
                for key in keys:
                    self._delete_one(conn, target, key)
                conn.execute(
                    "UPDATE dataset_meta SET stale = 1 WHERE target = ?", (target,)
                )
                conn.commit()
            return len(keys)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("索引删除失败（数据已落盘，仅索引过期）：%s", exc)
            return 0

    def _insert_one(
        self,
        conn: sqlite3.Connection,
        adapter: ModuleAdapter,
        model: DatasetModel,
        key: str,
        record: dict[str, Any],
    ) -> None:
        category, _ = split_composite_key(key)
        ordinal_row = conn.execute(
            "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM record WHERE target = ?",
            (adapter.dataset,),
        ).fetchone()
        ordinal = int(ordinal_row[0]) if ordinal_row else 1

        conn.execute(
            "INSERT OR REPLACE INTO record(target, key, ordinal, category) VALUES (?, ?, ?, ?)",
            (adapter.dataset, key, ordinal, category or None),
        )
        # 与 `_build_one` **共用**展开逻辑（`collect_index_rows`）：两条路径各写一份
        # 已经漂移出「增量把数组字段进 FTS、整库构建的不进」这类不一致。
        rows = collect_index_rows(adapter, model, key, record, category or None)
        conn.executemany(
            "INSERT OR REPLACE INTO record_field"
            "(target, key, field, value, num_value, is_empty) VALUES (?, ?, ?, ?, ?, ?)",
            rows.fields,
        )
        conn.executemany(
            "INSERT OR REPLACE INTO record_element(target, key, field, element) VALUES (?, ?, ?, ?)",
            rows.elements,
        )
        fts.insert_rows(
            conn,
            adapter.dataset,
            key,
            [(field, text) for _, field, text in rows.fts],
        )
        conn.execute(
            "INSERT INTO dataset_meta"
            "(target, filename, top_level, unique_key, record_count, source_hash, built_at, "
            "elapsed_ms, stale) VALUES (?, ?, ?, ?, ?, '', ?, 0, 0) "
            "ON CONFLICT(target) DO UPDATE SET record_count = record_count + 1",
            (
                model.key,
                model.filename,
                model.top_level,
                model.unique_key,
                1,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    def _mark_stale(self, data_root: Path, model: DatasetModel) -> None:
        try:
            with self.connect(data_root, create=True) as conn:
                conn.execute(
                    "INSERT INTO dataset_meta"
                    "(target, filename, top_level, unique_key, record_count, source_hash, "
                    "built_at, elapsed_ms, stale) VALUES (?, ?, ?, ?, 0, '', '', 0, 1) "
                    "ON CONFLICT(target) DO UPDATE SET stale = 1",
                    (model.key, model.filename, model.top_level, model.unique_key),
                )
                conn.commit()
        except sqlite3.Error as exc:
            logger.warning("标记索引过期失败：%s", exc)

    def drop(self, data_root: Path) -> None:
        """删除整个索引目录（架构文档 §6.4：索引可安全删除）。"""
        base = self.index_dir or (Path(data_root) / config.INDEX_DIR_NAME)
        for name in (
            config.INDEX_DB_NAME,
            f"{config.INDEX_DB_NAME}-wal",
            f"{config.INDEX_DB_NAME}-shm",
        ):
            with contextlib.suppress(OSError):
                (base / name).unlink()


def _replace_with_retry(source: Path, target: Path, *, attempts: int = 5, base: float = 0.02) -> None:
    """原子替换，带指数退避重试。

    Windows 上 `os.replace` 在目标文件刚被读写过时会随机抛
    `PermissionError: [WinError 5]`（实测约每 3 次 1 次）。索引是可派生数据，
    这里沿用与 `json_store` 相同的重试策略，避免随机失败把索引标记为过期。

    成功的分支必须**立刻返回**：`os.replace` 是「移动」语义，改名成功后源路径
    已消失，若继续下一轮重试只会拿到 `FileNotFoundError`，把一次成功误报成失败。
    """
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(base * (2**attempt))


def _as_number(text: Any) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _is_long_text(value: FieldValue) -> bool:
    """长自由文本是否应入 FTS5。

    `MAX_INDEXED_VALUE_CHARS` 只约束 B-tree 等值列；此前长文本因此被**同时**挡在
    FTS 之外，导致 `contains` 对长文本查询失去索引支撑、退化为内存全表扫描
    （舌诊 117 条中 47 条如此）。FTS5 本就是为长文本设计的，这里放行。
    """
    return not value.is_empty and value.shape in ("scalar", "multi")


def text_fields(model: DatasetModel, adapter: ModuleAdapter | None = None) -> list[str]:
    """**声明层**的可检索文本字段清单（≠ 实际建 FTS 的行）。

    这里取的是 `FieldSpec` 标注了 `searchable` 的字符串字段：多结构模块（舌诊）
    必须再按 `ElementShape`（`adapter.compare_fields`）收窄，否则会把无关结构的
    字段当成可检索字段。数组字段与 `obj[]` 元素的实际入 FTS 判定由
    `_is_long_text` / `collect_index_rows` 负责——那里的口径比这份标量清单宽
    （数组元素也进 FTS，见 `collect_index_rows` 的元素分支）。
    """
    searchable = {
        spec.name for spec in model.fields if spec.type.startswith("str") and spec.searchable
    }
    if adapter is None:
        return sorted(searchable)
    return sorted(searchable & set(adapter.compare_fields))


def pulse_text_fields(model: DatasetModel) -> list[str]:
    """可检索的长文本字段（供 FTS 行构造复用）。"""
    return text_fields(model)

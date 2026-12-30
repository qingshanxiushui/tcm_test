"""FTS5 全文索引封装：可用性探测、建表、查询。

架构文档 §6.2 把 `record_field_fts`（FTS5 虚拟表）列为长自由文本
（`formula_analysis`、`indications`）的检索通道。本模块负责：

1. **探测** `trigram` 分词器是否可用——`trigram` 支持中文子串（≥3 字），
   `unicode61` 完全无法做中文子串匹配（见 `fuzzy.py` 的实测结论）；
2. 建表并维护 `(target, key, field, text)` 四列；
3. 提供 `match()` 查询，只返回 `(target, key)` 候选，**不参与最终判定**——
   判定一律回到 `query_engine`，保证「预筛不改变语义」。

不可用时全部方法安全降级（返回 `None` / 空列表），由调用方走 Python 扫描兜底。
"""

from __future__ import annotations

import logging
import sqlite3

logger = logging.getLogger(__name__)

FTS_TABLE = "record_field_fts"

#: 优先尝试的分词器：trigram 能正确处理中文 3 字子串。
TOKENIZERS: tuple[str, ...] = ("trigram", "unicode61", "porter")

#: 已探测到的分词器（按连接缓存的进程级结论）。
_detected: dict[str, str | None] = {}


def detect_tokenizer(conn: sqlite3.Connection, table: str = FTS_TABLE) -> str | None:
    """探测 FTS5 与可用分词器；结果按表名缓存。

    返回可用的分词器名，或 `None`（FTS5 完全不可用）。
    """
    if table in _detected:
        return _detected[table]

    for tokenizer in TOKENIZERS:
        try:
            conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS {table}_{tokenizer}_probe "
                f"USING fts5(body, tokenize='{tokenizer}')"
            )
        except sqlite3.OperationalError as exc:  # 分词器缺失或 FTS5 未编译
            logger.debug("FTS5 分词器 %s 不可用：%s", tokenizer, exc)
            continue
        conn.execute(f"DROP TABLE IF EXISTS {table}_{tokenizer}_probe")
        _detected[table] = tokenizer
        return tokenizer

    _detected[table] = None
    return None


def ensure_table(
    conn: sqlite3.Connection, table: str = FTS_TABLE
) -> str | None:
    """确保虚拟表存在并返回实际使用的分词器（`None` 表示不可用）。"""
    tokenizer = detect_tokenizer(conn, table)
    if tokenizer is None:
        return None
    try:
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5("
            "target UNINDEXED, key UNINDEXED, field UNINDEXED, text, "
            f"tokenize='{tokenizer}')"
        )
    except sqlite3.OperationalError as exc:
        logger.warning("创建 FTS5 表失败，将降级为内存扫描：%s", exc)
        return None
    return tokenizer


def is_available(conn: sqlite3.Connection, table: str = FTS_TABLE) -> bool:
    tokenizer = detect_tokenizer(conn, table)
    if tokenizer is None:
        return False
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def dataset_indexed(conn: sqlite3.Connection, target: str, table: str = FTS_TABLE) -> bool:
    """该数据集是否真的进了 FTS。

    超预算的数据集会被刻意跳过（见 `config.FTS_TEXT_BUDGET_BYTES`）。此时
    `MATCH` 返回空集**不能被解释为「无命中」**——必须让调用方退回线性扫描，
    否则查询会静默丢结果。
    """
    if not is_available(conn, table):
        return False
    row = conn.execute(
        f"SELECT 1 FROM {table} WHERE target = ? LIMIT 1", (target,)
    ).fetchone()
    return row is not None


def fields_indexed(
    conn: sqlite3.Connection, target: str, fields: list[str], table: str = FTS_TABLE
) -> set[str]:
    """`fields` 中**确实在 FTS 表里有行**的子集。

    用途与 `dataset_indexed` 同源：`match()` 返回**空集**时必须能区分「确实无命中」
    与「这些字段根本没进 FTS」。把后者当成空集就会静默丢掉全部命中——字段名不
    匹配时正是这种情形（元素行的倒排字段名是 `prescription.pre_name`，而调用方
    可能传的是 `prescription`）。
    """
    if not fields or not is_available(conn, table):
        return set()
    wanted = list(dict.fromkeys(fields))
    placeholders = ",".join("?" for _ in wanted)
    rows = conn.execute(
        f"SELECT DISTINCT field FROM {table} WHERE target = ? AND field IN ({placeholders})",
        (target, *wanted),
    ).fetchall()
    return {str(row[0]) for row in rows}


def replace_rows(
    conn: sqlite3.Connection,
    target: str,
    rows: list[tuple[str, str, str]],
    table: str = FTS_TABLE,
) -> int:
    """整体替换某数据集的 FTS 行。`rows` 为 `(key, field, text)`。"""
    if not is_available(conn, table):
        return 0
    conn.execute(f"DELETE FROM {table} WHERE target = ?", (target,))
    payload = [(target, key, field, text) for key, field, text in rows if text]
    conn.executemany(
        f"INSERT INTO {table}(target, key, field, text) VALUES (?, ?, ?, ?)", payload
    )
    return len(payload)


def delete_rows(conn: sqlite3.Connection, target: str, key: str, table: str = FTS_TABLE) -> None:
    if not is_available(conn, table):
        return
    conn.execute(f"DELETE FROM {table} WHERE target = ? AND key = ?", (target, key))


def insert_rows(
    conn: sqlite3.Connection,
    target: str,
    key: str,
    rows: list[tuple[str, str]],
    table: str = FTS_TABLE,
) -> int:
    if not is_available(conn, table):
        return 0
    payload = [(target, key, field, text) for field, text in rows if text]
    conn.executemany(
        f"INSERT INTO {table}(target, key, field, text) VALUES (?, ?, ?, ?)", payload
    )
    return len(payload)


def match(
    conn: sqlite3.Connection,
    target: str,
    query: str,
    *,
    fields: list[str] | None = None,
    table: str = FTS_TABLE,
) -> set[str] | None:
    """FTS5 短语查询，返回候选 key 集合。

    `None` 表示「本查询不可交给 FTS5」（不可用 / 查询过短 / 含空白 / 该数据集
    未建 FTS），调用方必须走 Python 扫描；返回**空集合**表示 FTS5 明确判定无命中。

    传入 `fields` 时还会校验这些字段是否真的建过 FTS 行：**任一字段缺席即返回
    `None`**。缺行时 `MATCH` 的零结果与「无命中」在 SQL 层无法区分，直接当作空集
    会静默丢掉该字段的全部命中。
    """
    from . import fuzzy

    if not dataset_indexed(conn, target, table) or not fuzzy.fts_eligible(query):
        return None

    escaped = query.replace('"', '""')
    if fields:
        if set(fields) - fields_indexed(conn, target, fields, table):
            return None
        placeholders = ",".join("?" for _ in fields)
        sql = (
            f"SELECT DISTINCT key FROM {table} WHERE target = ? AND text MATCH ?"
            f" AND field IN ({placeholders})"
        )
        params: list[object] = [target, f'"{escaped}"', *fields]
    else:
        sql = f"SELECT DISTINCT key FROM {table} WHERE target = ? AND text MATCH ?"
        params = [target, f'"{escaped}"']

    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        logger.warning("FTS5 查询失败，降级为内存扫描：%s", exc)
        return None
    return {str(row[0]) for row in rows}


def optimize(conn: sqlite3.Connection, table: str = FTS_TABLE) -> None:
    if not is_available(conn, table):
        return
    try:
        conn.execute(f"INSERT INTO {table}({table}) VALUES('optimize')")
    except sqlite3.OperationalError as exc:
        logger.debug("FTS5 optimize 跳过：%s", exc)

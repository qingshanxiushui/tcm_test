"""设置与策略常量。所有数值集中于此，便于对照《需求说明文档》§6 的非功能指标。"""

from __future__ import annotations

import os
from pathlib import Path

#: 仓库根目录（backend/app/infra/config.py -> tcm/）
REPO_ROOT = Path(__file__).resolve().parents[3]

#: 默认数据根目录，对应需求文档 §8.3 的 `--root` 默认值。
DEFAULT_DATA_ROOT = REPO_ROOT / "data"

#: 索引目录名（相对数据根）。以 `.` 前缀置于 data/ 内，与需求文档 §2 的语境一致。
INDEX_DIR_NAME = ".index"
INDEX_DB_NAME = "index.sqlite3"
INDEX_META_NAME = "meta.json"

#: 备份目录名（相对数据根），对应架构文档 §6.1。
#: 可用 `TCM_BACKUP_DIR_NAME` 覆盖，便于测试把备份隔离到临时目录而不污染真实数据。
BACKUP_DIR_NAME = os.environ.get("TCM_BACKUP_DIR_NAME", ".backups")

#: 备份保留份数（需求文档 §6「保留最近 N 份」）。
BACKUP_KEEP = int(os.environ.get("TCM_BACKUP_KEEP", "5"))

#: 查询默认页大小与上限（需求文档 §8.6）。
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 1000

#: 写入锁阻塞超时（秒），对应架构文档 §6.5。
LOCK_TIMEOUT_SECONDS = 5.0

#: 模糊查询的默认相似度下限（0~100，RapidFuzz 口径）。
FUZZY_MIN_SCORE = 55.0

#: 草案查重判定为「疑似重复」的相似度下限（0~1 口径），对应架构文档 §8.5：
#: 对比阈值 0.5、批量近邻阈值 0.8，查重取后者。
DUPLICATE_SCORE = 0.8

#: 两条目差异显著性的展示阈值（0~1 口径），对应架构文档 §8.5 的对比阈值。
COMPARE_THRESHOLD = 0.5

#: 批量两两对比的默认输出条数（架构文档 §8.5 的 `top`）。
DEFAULT_COMPARE_TOP = 20

#: 批量任务结果的保留时间（秒）。
COMPARE_JOB_TTL_SECONDS = float(os.environ.get("TCM_JOB_TTL", "3600"))

#: 批量对比自动转异步任务的候选对数阈值。
#:
#: 实测依据（架构文档附录 C.4）：全库两两（24,968 个锚点）约 6.7 s，超出同步
#: 交互预算，故改为后台任务 + SSE 进度。脉诊仅 108 条（5,778 对），无需异步。
COMPARE_ASYNC_PAIRS = int(os.environ.get("TCM_COMPARE_ASYNC_PAIRS", "40000"))

#: 索引不可用时允许降级为内存线性扫描。
ALLOW_LINEAR_FALLBACK = True

#: 单个数据集允许进入 FTS5 的**正文预算**（字节）。
#:
#: 实测（`data/.index` 构建对照）：SQLite FTS5 的 `trigram` 分词器对密集中文
#: 按「每个字符一个三元组」建倒排，索引体积约为正文的 **6~10 倍**。若把
#: `formula.json`（35.7 MB 正文）整体灌入，索引库会膨胀到 363 MB——直接违反
#: 架构文档 §6.2 的「精简原则：索引只存判定所需的最小信息、避免索引体积膨胀」。
#:
#: 因此对超过预算的数据集**不建 FTS**，其 `contains` 查询由 `query_engine`
#: 直接线性精筛（语义完全一致，只是少了剪枝快路径），并在响应 `warnings[]` 中
#: 以 `W_INDEX_STALE` 告知前端。预算按正文 UTF-8 字节数计。
FTS_TEXT_BUDGET_BYTES = int(os.environ.get("TCM_FTS_BUDGET", str(4 * 1024 * 1024)))

#: 进入关系型索引的**单值长度上限**（字符）。
#:
#: 实测（`_work/probe_index_cost.py`）：`record_field(target, field, value)` 上的
#: B-tree 索引会为每个值**再存一份副本**，而 `record_field.value` 实测总长 14.2M 字符，
#: 其中 `pattern.prescription` 单值可达 19,866 字符。这些长文本既不可能用于等值
#: 判定（`eq` / `in`），又被 FTS 或线性扫描覆盖，留在索引里纯属双份膨胀。
#: 超限值以 `NULL` 入库（`is_empty` 仍准确），等值查询会自然地放弃约束并退回精筛。
MAX_INDEXED_VALUE_CHARS = int(os.environ.get("TCM_INDEX_VALUE_CHARS", "256"))

#: 进入 `record_element` 的**单元素长度上限**（字符）。
#:
#: 同上：`record_element` 的主键与 `idx_record_element` 各存一份元素副本。
#: 超限元素不入倒排表，其 `contains` / `in` 查询退回 FTS 超集或线性精筛。
MAX_INDEXED_ELEMENT_CHARS = int(os.environ.get("TCM_INDEX_ELEMENT_CHARS", "256"))

#: 单条目文本字段的最大长度（防护性上限，避免误写入超长内容）。
MAX_FIELD_LENGTH = 20000

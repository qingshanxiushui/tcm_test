"""JSON 仓储：加载、原子写、备份、单写者串行。

严格遵循《需求说明文档》§7.1 的写入流程与 §7.3 的流程图：

1. 读取整份文件 → 2. 内存中执行增改 → 3. `ensure_ascii=False` 序列化并还原排版
→ 4. 写 `${file}.tmp` → 5. 校验临时文件可再次解析 → 6. 备份为 `${file}.bak`
→ 7. 原子重命名。

任何一步失败都不得让源文件处于半写状态（§6 非功能需求：写入原子化）。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ..domain.errors import E_PARSE_FAILED, E_USAGE, E_WRITE_FAILED, AppError
from ..domain.models import DatasetModel
from . import config
from . import layout as layout_mod
from . import tree as tree_mod

logger = logging.getLogger(__name__)


class JsonStore:
    """按 dataset 读写 `data/` 下的 JSON 文件。

    `data_root` 可被测试替换为临时目录，从而**不触碰真实数据**。
    """

    def __init__(self, data_root: Path | str = config.DEFAULT_DATA_ROOT) -> None:
        self.data_root = Path(data_root).resolve()

    # -- 路径 ---------------------------------------------------------------

    def path_of(self, model: DatasetModel) -> Path:
        return self.data_root / model.filename

    def ensure_safe_path(self, path: Path) -> Path:
        """写入路径必须落在数据根目录内，防目录穿越（架构文档 §9.5 安全）。"""
        resolved = Path(path).resolve()
        root = self.data_root
        if resolved != root and root not in resolved.parents:
            raise AppError(
                E_USAGE,
                f"目标路径不在数据根目录内：{resolved}",
                hint=f"写入路径必须位于 {root} 之下",
            )
        return resolved

    def backup_dir(self) -> Path:
        return self.data_root / config.BACKUP_DIR_NAME

    def index_dir(self) -> Path:
        return self.data_root / config.INDEX_DIR_NAME

    # -- 读 -----------------------------------------------------------------

    def read_bytes(self, model: DatasetModel) -> bytes:
        path = self.ensure_safe_path(self.path_of(model))
        if not path.exists():
            raise AppError(
                E_PARSE_FAILED,
                f"数据文件不存在：{path}",
                hint="检查 --root 是否指向正确的数据目录",
            )
        try:
            return path.read_bytes()
        except OSError as exc:
            raise AppError(E_PARSE_FAILED, f"读取失败：{exc}") from exc

    def load_tree(self, model: DatasetModel) -> Any:
        return self.parse(model, self.read_bytes(model))

    def parse(self, model: DatasetModel, data: bytes) -> Any:
        try:
            return json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AppError(
                E_PARSE_FAILED,
                f"{model.filename} 不是合法的 UTF-8 JSON：{exc}",
                hint="文件可能被外部工具改写；可用备份恢复",
            ) from exc

    def load_records(
        self, model: DatasetModel, tree: Any | None = None
    ) -> list[dict[str, Any]]:
        """返回全部条目（知识文件下已注入 `_category`）。"""
        tree = self.load_tree(model) if tree is None else tree
        return [flat for _, flat in tree_mod.iter_flat(model, tree)]

    # -- 写 -----------------------------------------------------------------

    def persist(
        self,
        model: DatasetModel,
        tree: Any,
        *,
        backup: bool = True,
        keep: int | None = None,
    ) -> dict[str, Any]:
        """按 §7.1 流程原子写回，返回文件 / 字节数 / 备份 / 耗时描述。"""
        started = time.perf_counter()
        path = self.ensure_safe_path(self.path_of(model))
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = layout_mod.encode(tree, model.layout)

        tmp_path = path.with_name(path.name + ".tmp")
        try:
            tmp_path.write_bytes(payload)
        except OSError as exc:
            _cleanup(tmp_path)
            raise AppError(E_WRITE_FAILED, f"写临时文件失败：{exc}") from exc

        # 第 5 步：临时文件必须能再次解析，否则放弃替换，源文件保持不变。
        try:
            with tmp_path.open("r", encoding="utf-8") as handle:
                json.load(handle)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            _cleanup(tmp_path)
            raise AppError(
                E_WRITE_FAILED,
                f"临时文件校验失败，已放弃写入：{exc}",
                hint="源文件未被修改",
            ) from exc

        backup_path: Path | None = None
        if backup and path.exists():
            backup_path = self.backup(model, keep=keep)

        try:
            _replace_with_retry(tmp_path, path)
        except OSError as exc:
            _cleanup(tmp_path)
            raise AppError(E_WRITE_FAILED, f"原子重命名失败：{exc}") from exc

        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        logger.info(
            "persist %s bytes=%d backup=%s elapsed_ms=%.3f",
            model.filename,
            len(payload),
            backup_path,
            elapsed_ms,
        )
        return {
            "file": str(path),
            "bytes": len(payload),
            "backup": str(backup_path) if backup_path else None,
            "elapsed_ms": elapsed_ms,
        }

    # -- 备份 ---------------------------------------------------------------

    def backup(self, model: DatasetModel, *, keep: int | None = None) -> Path:
        """生成备份并按保留策略轮转。

        同时维护带时间戳的副本与固定名 `${file}.bak`——后者是需求文档 §8.3 与
        §8.8 `restore` 对外承诺的路径。
        """
        path = self.ensure_safe_path(self.path_of(model))
        if not path.exists():
            raise AppError(E_WRITE_FAILED, f"无可备份的源文件：{path}")

        directory = self.backup_dir()
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        target = directory / f"{model.key}-{stamp}.json"

        # 同一秒内多次备份时加序号，避免互相覆盖。
        counter = 1
        while target.exists():
            target = directory / f"{model.key}-{stamp}-{counter}.json"
            counter += 1

        try:
            _copy_atomic(path, target)
            _copy_atomic(path, path.with_name(path.name + ".bak"))
        except OSError as exc:
            raise AppError(E_WRITE_FAILED, f"备份失败：{exc}") from exc

        self._rotate(model, keep if keep is not None else config.BACKUP_KEEP)
        return target

    def _rotate(self, model: DatasetModel, keep: int) -> None:
        if keep <= 0:
            return
        directory = self.backup_dir()
        candidates = sorted(
            directory.glob(f"{model.key}-*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in candidates[keep:]:
            try:
                stale.unlink()
            except OSError:
                logger.warning("清理旧备份失败：%s", stale)

    def list_backups(self, model: DatasetModel) -> list[dict[str, Any]]:
        directory = self.backup_dir()
        if not directory.exists():
            return []
        out: list[dict[str, Any]] = []
        for item in sorted(
            directory.glob(f"{model.key}-*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            stat = item.stat()
            out.append(
                {
                    "id": item.name,
                    "path": str(item),
                    "bytes": stat.st_size,
                    "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(
                        timespec="seconds"
                    ),
                }
            )
        return out

    def backup_path(self, model: DatasetModel, backup_id: str) -> Path:
        """解析并校验备份文件路径。`backup_id` 必须落在备份目录内（防目录穿越）。"""
        directory = self.backup_dir().resolve()
        source = (directory / backup_id).resolve()
        if source.parent != directory or not source.exists():
            raise AppError(
                E_USAGE,
                f"备份不存在：{backup_id}",
                field="backup_id",
                value=backup_id,
                hint="可用 GET /api/datasets/{target}/backups 列出当前备份",
            )
        return source

    def restore(self, model: DatasetModel, backup_id: str | None = None) -> dict[str, Any]:
        """从备份恢复（需求文档 §8.8 `restore`），恢复的是**整份文件**。"""
        if backup_id:
            source = self.backup_path(model, backup_id)
        else:
            listing = self.list_backups(model)
            if not listing:
                raise AppError(E_USAGE, f"{model.key} 没有可用备份")
            source = Path(listing[0]["path"])

        path = self.ensure_safe_path(self.path_of(model))
        try:
            _copy_atomic(source, path)
        except OSError as exc:
            raise AppError(E_WRITE_FAILED, f"恢复失败：{exc}") from exc
        return {"target": model.key, "file": str(path), "restored_from": str(source)}

    # -- 元信息 -------------------------------------------------------------

    def describe(self, model: DatasetModel) -> dict[str, Any]:
        path = self.path_of(model)
        raw = self.read_bytes(model)
        payload = tree_mod.refresh_from_bytes(model, raw)
        return {
            "target": model.key,
            "filename": model.filename,
            "path": str(path),
            "bytes": len(raw),
            "top_level": model.top_level,
            "records": tree_mod.count_records(model, payload),
            "categories": tree_mod.category_counts(model, payload),
            "layout": layout_mod.describe(model.layout),
            "sha256": tree_mod.source_hash(raw),
            "mtime": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
        }


def _replace_with_retry(src: Path, dst: Path, *, attempts: int = 5) -> None:
    """原子替换：`os.replace` + Windows 下的退避重试。

    实测（Windows + 实时防护 / 索引器）下，刚写完的 `.tmp` 会被外部进程短暂持有，
    `os.replace` 会随机抛 `PermissionError`（WinError 5，本机 3 次中有 1 次）。
    此时重试是安全的：源文件仍是旧内容，重试只是再尝试一次改名，不会产生半写状态。
    """
    _retry(os.replace, src, dst, attempts=attempts)


def _copy_atomic(src: Path, dst: Path) -> None:
    """备份 / 恢复用的整份复制，带同样的退避重试。"""
    _retry(shutil.copy2, src, dst)


def _retry(fn: Any, *args: Any, attempts: int = 5) -> None:
    delay = 0.02
    for attempt in range(1, attempts + 1):
        try:
            fn(*args)
            return
        except PermissionError:
            if attempt == attempts:
                raise
            logger.debug("文件操作第 %d 次被拒，%.0fms 后重试", attempt, delay * 1000)
            time.sleep(delay)
            delay *= 2


def _cleanup(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        logger.warning("清理临时文件失败：%s", path)

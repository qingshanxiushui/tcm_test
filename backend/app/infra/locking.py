"""跨进程文件锁与进程内写锁：单写者串行（架构文档 §6.5）。

需求文档 §7.1 的写入流程是「读整份 → 内存改 → 整份序列化 → 原子重命名」。
两个并发写者各自基于旧快照产出完整文件，**后写者会静默覆盖前写者的变更**。
串行化是唯一能保证不丢更新的简单方案，因此：

- **进程内**：按 `target` 维度的 `threading.Lock`，防止同进程并发写；
- **跨进程**：对 `${file}.lock` 加 OS 独占锁（Windows `msvcrt`，POSIX `fcntl`）；
- **阻塞超时**：默认 5 s，超时抛 `E_WRITE_FAILED` 并提示存在其他写入者。
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO

from ..domain.errors import E_WRITE_FAILED, AppError
from . import config

logger = logging.getLogger(__name__)

_IS_WINDOWS = os.name == "nt"

#: 按锁文件路径维度的进程内锁表。用模块级字典以免随调用栈创建新锁。
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


def lock_path_for(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


@contextlib.contextmanager
def file_lock(
    path: Path | str,
    *,
    timeout: float = config.LOCK_TIMEOUT_SECONDS,
    poll_interval: float = 0.05,
) -> Iterator[None]:
    """获取 `${path}.lock` 的独占 OS 锁。

    Windows 下 `msvcrt.locking` 需要一个已打开的字节流，且要求先写入至少 1 字节
    才能锁定该区域；POSIX 下用 `fcntl.flock` 对整个 fd 加锁。
    """
    lock_file = lock_path_for(Path(path))
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    handle = _open_lock_file(lock_file)
    acquired = False
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        while True:
            if _try_lock(handle):
                acquired = True
                break
            if time.monotonic() >= deadline:
                raise AppError(
                    E_WRITE_FAILED,
                    f"等待文件锁超时（{timeout}s）：{lock_file.name}",
                    hint="存在其他写入者；稍后重试或检查是否有进程卡死",
                )
            time.sleep(poll_interval)
        yield
    finally:
        if acquired:
            _unlock(handle)
        with contextlib.suppress(OSError):
            handle.close()


def _open_lock_file(path: Path) -> IO[bytes]:
    try:
        handle = open(path, "a+b")  # noqa: SIM115 - 生命周期由上下文管理器持有
        if handle.tell() == 0 or os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"\0")
            handle.flush()
            os.fsync(handle.fileno())
        handle.seek(0)
        return handle
    except OSError as exc:
        raise AppError(E_WRITE_FAILED, f"无法创建锁文件 {path.name}：{exc}") from exc


def _try_lock(handle: IO[bytes]) -> bool:
    try:
        if _IS_WINDOWS:
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(handle: IO[bytes]) -> None:
    try:
        handle.seek(0)
        if _IS_WINDOWS:
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        logger.warning("释放文件锁失败：%s", handle.name)


@contextlib.contextmanager
def exclusive_write(path: Path | str, *, timeout: float = config.LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """进程内锁 + 跨进程锁的组合入口（架构文档 §6.5 的 `exclusive_write`）。"""
    resolved = str(Path(path).resolve())
    inproc = _lock_for(resolved)
    if not inproc.acquire(timeout=timeout):
        raise AppError(
            E_WRITE_FAILED,
            "同进程内已有写入者持有该数据文件",
            hint="并发的写请求必须串行执行",
        )
    try:
        with file_lock(resolved, timeout=timeout):
            yield
    finally:
        inproc.release()


__all__ = ["exclusive_write", "file_lock", "lock_path_for"]

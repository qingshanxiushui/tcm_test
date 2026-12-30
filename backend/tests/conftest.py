"""Pytest 公共夹具：临时数据根目录，保证任何写操作都不触碰真实 `data/`。

《架构设计文档》§9.5 与需求文档 §6 都要求「测试写入必须隔离」。这里在会话级
为每个测试建一份**临时副本**，并把备份目录也重定向到临时根之下，使
`data/.backups` 与 `data/*.json` 全部保持零改动。
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
DATA_ROOT = REPO_ROOT / "data"

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

#: 参与副本的数据文件（索引目录是可派生的，不进副本）。
DATA_FILES = (
    "formula.json",
    "medicine.json",
    "tcm_pattern.json",
    "tongue_diagnosis.json",
    "pulse_diagnosis.json",
)


@pytest.fixture(scope="session")
def real_data_root() -> Path:
    """只读地指向真实 `data/`，用于外观 / 哈希基线断言。"""
    assert DATA_ROOT.is_dir(), f"真实数据目录不存在：{DATA_ROOT}"
    return DATA_ROOT


@pytest.fixture(scope="session")
def _data_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """会话级副本模板：只复制数据文件，跳过索引与历史备份残留。"""
    template = tmp_path_factory.mktemp("tcm-template")
    for name in DATA_FILES:
        source = DATA_ROOT / name
        if source.exists():
            shutil.copy2(source, template / name)
    return template


@pytest.fixture
def data_root(_data_template: Path, tmp_path: Path) -> Path:
    """每个测试独占一份可写副本。"""
    target = tmp_path / "data"
    shutil.copytree(_data_template, target)
    return target


@pytest.fixture
def _isolated_backup_config(monkeypatch: pytest.MonkeyPatch) -> str:
    """把备份目录名 / 保留份数改到临时值，避免在真实 `data/` 里留备份。

    单独拆出是因为 `api_data_root` 也需要这层隔离，但不需要为此多复制一份
    数据副本（它自己的副本已经由 `_indexed_template` 提供）。
    """
    from app.infra import config

    name = ".test-backups"
    monkeypatch.setattr(config, "BACKUP_DIR_NAME", name)
    monkeypatch.setattr(config, "BACKUP_KEEP", 3)
    return name


@pytest.fixture
def isolated_backup_dir(data_root: Path, _isolated_backup_config: str) -> Path:
    """把备份目录重定向到临时根之下，避免在真实 `data/` 里留备份。"""
    return data_root / _isolated_backup_config


@pytest.fixture
def ctx(data_root: Path, isolated_backup_dir: Path) -> object:
    """指向临时副本、且备份已隔离的服务上下文（**未建索引**）。"""
    from app.services.context import ServiceContext

    return ServiceContext(data_root)


@pytest.fixture
def indexed_ctx(_indexed_template: Path, _isolated_backup_config: str, tmp_path: Path) -> object:
    """指向**已建索引**临时副本的服务上下文。

    早期实现是在每个用例里现场 `ctx.index.build(...)`，单次约 8.5 秒；而本夹具的
    消费者（`test_query_engine.py` 的多条件查询用例）都是**只读**索引，不写也不
    重建。因此这里改为复制会话级预建索引模板：语义等价，成本从 8.5 秒降到 0.1 秒。

    需要验证「从零构建」行为的用例仍走 `test_index_db_*.py` 各自的 `built_index`
    夹具，那里保留真实的 `IndexDb.build()` 调用。
    """
    from app.services.context import ServiceContext

    target = tmp_path / "data"
    shutil.copytree(_indexed_template, target)
    return ServiceContext(target)


def build_index(data_root: Path) -> None:
    """在给定数据根上构建索引。`api_*` 夹具与脚本共用。"""
    from app.services.context import ServiceContext

    context = ServiceContext(data_root)
    context.ensure_index(force=True)


@pytest.fixture(scope="session")
def _indexed_template(_data_template: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """会话级**已建索引**的副本模板：整个会话只构建一次索引。

    为什么需要它：`api_*` 夹具每次都要一个「数据+索引都已就绪」的临时根。若每个
    用例都现场 `ensure_index(force=True)`，方剂 35 MB + 证候 12 MB 的解析与倒排
    写入约需 8 秒，乘以 157 个 `api_client` 用例就是 20 分钟以上。索引的新鲜度
    判定只比对 `source_hash`（`IndexDb.status` / `is_stale`），不依赖绝对路径，
    因此「先建好索引再整份复制」与「先复制再建索引」对被测代码完全等价。
    """
    template = tmp_path_factory.mktemp("tcm-indexed-template")
    shutil.copytree(_data_template, template, dirs_exist_ok=True)
    build_index(template)
    return template


@pytest.fixture
def api_data_root(
    _indexed_template: Path,
    _isolated_backup_config: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """接口层测试的数据根：**已建索引**的临时副本 + 已隔离备份目录。

    `TCM_DATA_ROOT` 在**请求时**才被 `deps.data_root()` 读取（不在 import 期求值），
    因此 `monkeypatch` 在这里设置环境变量即可让本轮的所有请求都落到副本上。
    """
    from app.api import deps

    target = tmp_path / "data"
    shutil.copytree(_indexed_template, target)
    monkeypatch.setenv(deps.DATA_ROOT_ENV, str(target))
    return target


@pytest.fixture
def api_client(api_data_root: Path):
    """`TestClient`：全程指向临时副本，绝不触碰真实 `data/`。"""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.fixture(autouse=True)
def _clear_job_registry() -> object:
    """每个测试前后清空进程级任务注册表，避免用例之间通过 `jobs` 端点互相可见。"""
    from app.api import deps

    registry = deps.get_jobs()
    with registry._lock:  # 测试需要重置这个进程级单例
        registry._jobs.clear()
        registry._queues.clear()
    yield
    with registry._lock:
        registry._jobs.clear()
        registry._queues.clear()

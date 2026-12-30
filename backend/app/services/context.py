"""服务上下文：把仓储、索引、模块适配器装配成一次请求的执行环境。"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

from ..domain.errors import E_USAGE, AppError
from ..domain.models import MODELS, DatasetModel, resolve_target
from ..domain.modules import MODULES, ModuleAdapter, resolve_module
from ..infra import config
from ..infra import tree as tree_mod
from ..infra.index_db import IndexDb
from ..infra.json_store import JsonStore


@dataclasses.dataclass
class Dataset:
    """数据集 + 模块 + 已加载条目的组合。"""

    model: DatasetModel
    adapter: ModuleAdapter
    tree: Any
    records: list[dict[str, Any]]
    source_path: Path | None = None

    @property
    def target(self) -> str:
        return self.adapter.target


class ServiceContext:
    """一次请求的装配入口。测试可传入临时 `data_root`，从而不触碰真实数据。"""

    def __init__(self, data_root: Path | str = config.DEFAULT_DATA_ROOT) -> None:
        self.data_root = Path(data_root).resolve()
        self.store = JsonStore(self.data_root)
        self.index = IndexDb()

    # -- 基础解析 -----------------------------------------------------------

    def model(self, target: str) -> DatasetModel:
        try:
            return resolve_target(target)
        except KeyError:
            raise self._unknown_target(target, MODELS) from None

    def adapter(self, target: str) -> ModuleAdapter:
        try:
            return resolve_module(target)
        except KeyError:
            raise self._unknown_target(target, MODULES) from None

    def _unknown_target(self, target: str, known: Any) -> AppError:
        return AppError(
            E_USAGE,
            f"未知的数据集 / 模块：{target!r}",
            field="target",
            value=target,
            hint="可用值：" + "、".join(sorted(known)),
        )

    # -- 加载 ---------------------------------------------------------------

    def dataset(self, target: str, *, tree: Any | None = None) -> Dataset:
        model = self.model(target)
        adapter = self.adapter(target)
        payload = self.store.load_tree(model) if tree is None else tree
        records = [flat for _, flat in tree_mod.iter_flat(model, payload)]
        return Dataset(
            model=model,
            adapter=adapter,
            tree=payload,
            records=records,
            source_path=self.data_root / model.filename,
        )

    def all_datasets(self) -> list[Dataset]:
        return [self.dataset(model.key) for model in MODELS.values()]

    # -- 索引 ---------------------------------------------------------------

    def index_status(self) -> dict[str, Any]:
        return self.index.status(self.data_root, MODELS.values(), store=self.store).to_dict()

    def ensure_index(self, *, force: bool = False) -> dict[str, Any]:
        """构建索引。`force=False` 时若索引新鲜则跳过（架构文档 §6.3）。"""
        if not force:
            status = self.index.status(self.data_root, MODELS.values(), store=self.store)
            if status.available and not status.stale:
                return {
                    "rebuilt": False,
                    "reason": "索引已是最新",
                    "datasets": status.datasets,
                    "tokenizer": status.tokenizer,
                }
        result = self.index.build(
            self.data_root,
            MODELS.values(),
            store=self.store,
            adapters=MODULES,
        )
        return {"rebuilt": True, **result}


__all__ = ["Dataset", "ServiceContext"]

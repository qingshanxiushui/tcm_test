"""条目写操作：校验 / 新增 / 局部修改 / 整体替换 / 回滚（FR-1、FR-2，架构文档 §7.1.2）。

写路径全部经 `services.mutation` 的文件锁与「序列化预检 → 原子写 → 索引增量更新」，
接口层只负责 DTO 转换与响应整形。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ...services import add_record, update_record
from ..deps import Context
from ..schemas.records import (
    RecordCreateRequest,
    RecordPatchRequest,
    RecordValidateRequest,
    RollbackRequest,
)

router = APIRouter(prefix="/api/datasets", tags=["records"])


@router.post("/{target}/records:validate")
def validate_record(
    target: str, body: RecordValidateRequest, context: Context
) -> dict[str, Any]:
    """只校验不落盘（FR-1.6）。

    实现上复用 `add_record.add` 的 `dry_run` 分支：它会完整跑一遍校验**与序列化**，
    因此「校验通过」等价于「写入后排版仍可还原」（§7.1 第 5 步）。
    """
    request = add_record.AddRequest(
        target=target,
        record=body.record,
        category=body.category,
        on_duplicate=body.on_duplicate,
        dry_run=True,
        backup=False,
    )
    result = add_record.add(context, request)
    result["action"] = "validate"
    return result


@router.post("/{target}/records")
def create_record(
    target: str, body: RecordCreateRequest, context: Context
) -> dict[str, Any]:
    """新增一个条目（FR-1.1~FR-1.8）。"""
    request = add_record.AddRequest(
        target=target,
        record=body.record,
        category=body.category,
        position=body.position,
        index=body.index,
        on_duplicate=body.on_duplicate,
        dry_run=body.dry_run,
        backup=body.backup,
    )
    return add_record.add(context, request)


@router.patch("/{target}/records/{key}")
def patch_record(
    target: str, key: str, body: RecordPatchRequest, context: Context
) -> dict[str, Any]:
    """局部修改（默认只覆盖补丁里出现的字段，FR-2.4）。

    支持改键（`new_key`）与跨分类移动（`new_category`）；两者都是原地生效，
    因此响应里给出 `previous_key` 与 `moved` 供前端刷新选中项。
    """
    request = update_record.UpdateRequest(
        target=target,
        key=key,
        patch=body.patch,
        category=body.category,
        replace=body.replace,
        new_key=body.new_key,
        new_category=body.new_category,
        dry_run=body.dry_run,
        backup=body.backup,
    )
    return update_record.update(context, request)


@router.put("/{target}/records/{key}")
def replace_record(
    target: str, key: str, body: RecordPatchRequest, context: Context
) -> dict[str, Any]:
    """整体替换（FR-2.2）：补丁必须含全部必填字段，未出现的字段被清空。

    与 PATCH 共用 DTO —— `replace` 由本路由强制置为 `True`，避免调用方忘记传参
    得到「看起来成功了但只改了一个字段」的结果。
    """
    request = update_record.UpdateRequest(
        target=target,
        key=key,
        patch=body.patch,
        category=body.category,
        replace=True,
        new_key=body.new_key,
        new_category=body.new_category,
        dry_run=body.dry_run,
        backup=body.backup,
    )
    return update_record.update(context, request)


@router.post("/{target}/records/{key}:rollback")
def rollback_record(
    target: str, key: str, context: Context, body: RollbackRequest | None = None
) -> dict[str, Any]:
    """回滚到备份版本。

    `key` 在实现中只用于**确认该条目确实存在于当前文件中**（避免对不存在的条目
    做一次无意义的整文件恢复），随后按 `json_store.restore` 恢复整份文件。
    这一点在两份文档中都没有定义，已记入《架构设计文档》附录 D。
    """
    body = body or RollbackRequest()
    model = context.model(target)
    adapter = context.adapter(target)

    if body.dry_run:
        listing = context.store.list_backups(model)
        return {
            "status": "ok",
            "target": model.key,
            "action": "rollback",
            "scope": "file",
            "key": key,
            "backup_id": body.backup_id,
            "dry_run": True,
            "applied": False,
            "available": listing,
        }

    dataset = context.dataset(target)
    known = _key_exists(adapter, dataset.records, key)
    snapshot = context.store.backup(model)
    restored = context.store.restore(model, body.backup_id)
    index = context.ensure_index(force=True)
    return {
        "status": "ok",
        "target": model.key,
        "action": "rollback",
        "scope": "file",
        "key": key,
        "key_existed_before": known,
        "backup_id": body.backup_id,
        "dry_run": False,
        "applied": True,
        "snapshot": str(snapshot),
        "restored": restored,
        "index": index,
    }


def _key_exists(adapter: Any, records: list[dict[str, Any]], key: str) -> bool:
    """`key` 允许两种写法：完整复合键，或「分类名 + 定位值」之外的裸定位值。

    裸定位值时同名跨分类会命中多条 —— 这里只判断「至少存在一条」，因为回滚的
    作用域是整份文件，条目级歧义不影响结果。
    """
    for record in records:
        category = record.get("_category") or ""
        located = adapter.locate_key({**record, "_category": category}, category)
        if located == key or key in located or located.endswith(f"\x1f{key}"):
            return True
    return False

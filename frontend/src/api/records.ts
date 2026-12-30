/** 写路径接口（`POST/PATCH/PUT /api/datasets/{target}/records*`）。 */

import type { DatasetKey } from '@/types/dataset'
import type {
  CreateRecordRequest,
  PatchRecordRequest,
  RecordMutationResponse,
  RecordUpdateResponse,
  RestoreResponse,
  RollbackRequest,
  ValidateRecordRequest,
  BackupListResponse,
} from '@/types/records'
import { LONG_TIMEOUT_MS, getJson, patchJson, postJson, putJson } from './http'

function base(target: DatasetKey): string {
  return `/datasets/${encodeURIComponent(target)}`
}

/** 只校验不落盘（会完整跑一遍校验与序列化预检）。 */
export function validateRecord(
  target: DatasetKey,
  body: ValidateRecordRequest,
): Promise<RecordMutationResponse> {
  return postJson<RecordMutationResponse>(`${base(target)}/records:validate`, body)
}

/** 新增条目。`dry_run` 为 true 时仅预演。 */
export function createRecord(
  target: DatasetKey,
  body: CreateRecordRequest,
): Promise<RecordMutationResponse> {
  return postJson<RecordMutationResponse>(`${base(target)}/records`, body, {
    timeout: LONG_TIMEOUT_MS,
  })
}

/** 局部修改（只覆盖补丁里出现的字段）。 */
export function patchRecord(
  target: DatasetKey,
  key: string,
  body: PatchRecordRequest,
): Promise<RecordUpdateResponse> {
  return patchJson<RecordUpdateResponse>(
    `${base(target)}/records/${encodeURIComponent(key)}`,
    body,
    { timeout: LONG_TIMEOUT_MS },
  )
}

/** 整体替换（未出现的字段被清空）。 */
export function replaceRecord(
  target: DatasetKey,
  key: string,
  body: PatchRecordRequest,
): Promise<RecordUpdateResponse> {
  return putJson<RecordUpdateResponse>(
    `${base(target)}/records/${encodeURIComponent(key)}`,
    body,
    { timeout: LONG_TIMEOUT_MS },
  )
}

/** 备份列表。 */
export function listBackups(target: DatasetKey): Promise<BackupListResponse> {
  return getJson<BackupListResponse>(`${base(target)}/backups`)
}

/** 从备份恢复整份文件。 */
export function restoreBackup(
  target: DatasetKey,
  backupId: string,
  body: RollbackRequest = {},
): Promise<RestoreResponse> {
  return postJson<RestoreResponse>(
    `${base(target)}/backups/${encodeURIComponent(backupId)}:restore`,
    body,
    { timeout: LONG_TIMEOUT_MS },
  )
}

/** 条目级回滚（实现为整份文件恢复，见 `records.py` 的说明）。 */
export function rollbackRecord(
  target: DatasetKey,
  key: string,
  body: RollbackRequest = {},
): Promise<RestoreResponse> {
  return postJson<RestoreResponse>(
    `${base(target)}/records/${encodeURIComponent(key)}:rollback`,
    body,
    { timeout: LONG_TIMEOUT_MS },
  )
}

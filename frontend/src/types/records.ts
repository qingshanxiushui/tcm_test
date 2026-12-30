/** 写路径 DTO（`backend/app/api/schemas/records.py` 与各服务的 `_result`）。 */

import type { DatasetKey, LayoutInfo } from './dataset'
import type { FieldDiff } from './compare'

/** 插入位置。 */
export type Position = 'append' | 'prepend'

/** 主键冲突策略。 */
export type OnDuplicate = 'error' | 'skip' | 'replace'

/** 单条校验 / 写入的问题项（`domain/errors.py` 的 `Issue.to_dict`）。 */
export interface RecordIssue {
  code: string
  message: string
  category: 'error' | 'warning'
  field?: string
  value?: unknown
  hint?: string
  category_key?: string
}

/** 索引更新结果（写入后返回，字段随实现变化，保留宽松类型）。 */
export type IndexUpdateInfo = Record<string, unknown>

/**
 * `POST /api/datasets/{target}/records` 与 `:validate` 的响应。
 *
 * 注意 `index` 的双重含义（后端 `add_record._result` L231/L237）：先写入插入位置
 * (`int | null`)，索引同步成功时又被字典覆盖。前端只把它当「诊断信息」展示。
 */
export interface RecordMutationResponse {
  status: 'ok'
  target: DatasetKey
  /** `:validate` 时被服务层改为 `validate`。 */
  action: 'add' | 'validate'
  key: string
  category: string | null
  dry_run: boolean
  applied: boolean
  on_duplicate: OnDuplicate
  record: Record<string, unknown>
  record_keys: string[]
  issues: RecordIssue[]
  warnings: RecordIssue[]
  fields: string[]
  labels: Record<string, string>
  position: Position
  index: number | IndexUpdateInfo | null
  elapsed_ms: number
  /** 仅实写时有：落盘后的记录。 */
  written?: Record<string, unknown>
}

/** 新增请求体。 */
export interface CreateRecordRequest {
  record: Record<string, unknown>
  category?: string | null
  position?: Position
  index?: number | null
  on_duplicate?: OnDuplicate
  dry_run?: boolean
  backup?: boolean
}

/** 只校验请求体。 */
export interface ValidateRecordRequest {
  record: Record<string, unknown>
  category?: string | null
  on_duplicate?: OnDuplicate
}

/** 修改请求体（PATCH 与 PUT 共用）。 */
export interface PatchRecordRequest {
  patch: Record<string, unknown>
  category?: string | null
  replace?: boolean
  new_key?: string | null
  new_category?: string | null
  dry_run?: boolean
  backup?: boolean
}

/** `PATCH` / `PUT` 的响应。 */
export interface RecordUpdateResponse {
  status: 'ok'
  target: DatasetKey
  action: 'update'
  key: string
  previous_key: string
  category: string | null
  moved: boolean
  replace: boolean
  dry_run: boolean
  applied: boolean
  record: Record<string, unknown>
  before: Record<string, unknown>
  /** 只含非相同字段。 */
  field_diffs: FieldDiff[]
  changed_fields: string[]
  issues: RecordIssue[]
  warnings: RecordIssue[]
  labels: Record<string, string>
  elapsed_ms: number
  written?: Record<string, unknown>
  index?: IndexUpdateInfo
}

/** 备份列表的一项（`json_store.list_backups`）。 */
export interface BackupItem {
  id: string
  path: string
  bytes: number
  created_at: string
}

/** `GET /api/datasets/{target}/backups` 的响应。 */
export interface BackupListResponse {
  status: 'ok'
  target: DatasetKey
  count: number
  keep: number
  directory: string
  items: BackupItem[]
}

/** 恢复 / 回滚请求体。 */
export interface RollbackRequest {
  backup_id?: string | null
  dry_run?: boolean
}

/** 恢复 / 回滚的响应（干跑与实跑字段不同，统一为宽松形状）。 */
export interface RestoreResponse {
  status: 'ok'
  target: DatasetKey
  action: 'restore' | 'rollback'
  scope: 'file'
  backup_id: string | null
  dry_run: boolean
  applied: boolean
  key?: string
  key_existed_before?: boolean
  snapshot?: string
  restored?: Record<string, unknown>
  backup?: BackupItem | null
  available?: BackupItem[]
  index?: Record<string, unknown>
}

/** 单条记录的校验问题汇总（`validator.validate_dataset` 的 `stats`）。 */
export interface ValidationStats {
  records: number
  fields?: number
  errors?: number
  warnings?: number
  [key: string]: unknown
}

/** `/api/maintenance/validate` 的单模块报告。 */
export interface ValidationReport {
  target: DatasetKey
  label: string
  status: 'ok' | 'warning' | 'error'
  stats: ValidationStats
  errors: RecordIssue[]
  warnings: RecordIssue[]
  index: IndexUpdateInfo | null
}

/** `POST /api/maintenance/validate` 的响应（7 键）。 */
export interface MaintenanceValidateResponse {
  status: 'ok'
  action: 'validate'
  /** 注意：这是**整数**（数据集个数），不是数组。 */
  datasets: number
  total_errors: number
  total_warnings: number
  items: ValidationReport[]
  elapsed_ms: number
}

/** `POST /api/maintenance/reindex` 的响应。 */
export interface MaintenanceReindexResponse {
  status: 'ok' | string
  action: 'reindex'
  target: string | null
  rebuilt?: boolean
  reason?: string
  tokenizer?: string | null
  elapsed_ms: number
  datasets?: Record<string, IndexUpdateInfo>
  index?: Record<string, unknown>
}

/** 排版信息再次导出，供预览组件使用。 */
export type { LayoutInfo }

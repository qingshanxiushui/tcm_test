/** 维护接口（体检 / 索引重建）与备份入口的再导出。 */

import type {
  MaintenanceReindexResponse,
  MaintenanceValidateResponse,
} from '@/types/records'
import { getJson, postJson } from './http'
import { LONG_TIMEOUT_MS } from './http'

export {
  listBackups,
  restoreBackup,
  rollbackRecord,
} from './records'

/** 全库体检。方剂 24 968 条目约 10 s，故用长超时。 */
export function validateAll(): Promise<MaintenanceValidateResponse> {
  return postJson<MaintenanceValidateResponse>('/maintenance/validate', {}, {
    timeout: LONG_TIMEOUT_MS,
  })
}

/**
 * 重建索引。
 *
 * `force=true` 会整库重建（索引是跨数据集的单一 SQLite 文件，没有单表重建）。
 * `target` 只用于在响应里报告该模块的索引状态。
 */
export function reindex(force = true, target?: string | null): Promise<MaintenanceReindexResponse> {
  const params = new URLSearchParams({ force: String(force) })
  if (target) params.set('target', target)
  return postJson<MaintenanceReindexResponse>(
    `/maintenance/reindex?${params.toString()}`,
    {},
    { timeout: LONG_TIMEOUT_MS },
  )
}

/** 健康检查（维护页复用 `datasets` 模块的实现）。 */
export { fetchHealth } from './datasets'
export { getJson }

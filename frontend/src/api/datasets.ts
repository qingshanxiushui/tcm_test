/** 数据集 / 模块元数据接口（`GET /api/modules`、`/api/datasets`、schema、health）。 */

import type {
  DatasetKey,
  DatasetListResponse,
  HealthResponse,
  ModuleListResponse,
  SchemaCatalog,
} from '@/types/dataset'
import { getJson } from './http'

/** 模块清单：唯一的前端元数据来源（架构设计文档 §4.6）。 */
export function fetchModules(): Promise<ModuleListResponse> {
  return getJson<ModuleListResponse>('/modules')
}

/** 数据集概览：条目数、体积、排版、索引状态。 */
export function fetchDatasets(): Promise<DatasetListResponse> {
  return getJson<DatasetListResponse>('/datasets')
}

/** 单个模块的字段 / 枚举 / 结构 / 操作符。 */
export function fetchSchema(target: DatasetKey): Promise<SchemaCatalog> {
  return getJson<SchemaCatalog>(`/datasets/${encodeURIComponent(target)}/schema`)
}

/** 健康检查：数据文件与索引可用性。 */
export function fetchHealth(): Promise<HealthResponse> {
  return getJson<HealthResponse>('/health')
}

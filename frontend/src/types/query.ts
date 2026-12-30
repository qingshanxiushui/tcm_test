/**
 * 查询 DTO。
 *
 * 契约来源：`backend/app/api/schemas/query.py` 与 `services/query_records.py`
 * 的实测响应（14 键 / `items` 4 键 / `count` 7 键）。
 */

import type { DatasetKey, FieldSchema, LayoutInfo, Logic, Operator, OperatorCatalog } from './dataset'

/** 叶子条件。`exists` 的 `value` 编码判定方向（`false` 取补集），不可省略。 */
export interface LeafCondition {
  kind: 'leaf'
  field: string
  op: Operator
  value?: string | number | boolean | string[] | null
}

/** 分组条件。`negate` 由后端归一化为 `logic: 'NOT'`。 */
export interface GroupCondition {
  kind: 'group'
  logic: Logic
  children: ConditionNode[]
}

export type ConditionNode = LeafCondition | GroupCondition

/** 排序方向。 */
export type Order = 'asc' | 'desc'

/**
 * `POST /api/query` 与 `POST /api/query/count` 的请求体。
 *
 * **只用 `tree`**：后端在 `tree` 存在时会静默忽略 `filters`（审查文档 P0-3），
 * 因此本前端不发送 `filters`，也不发送扁平的 `logic`/`conditions` 写法。
 * `join` 未实现，同样不发送。
 */
export interface QueryRequest {
  target: DatasetKey
  tree?: GroupCondition | null
  fields?: string[] | null
  order_by?: string | null
  order?: Order
  page?: number
  page_size?: number
  loose?: boolean
  exact?: boolean
  count_only?: boolean
}

/** 命中条目里的 `record`：数据字段 + 三个合成字段（读时忽略、写时绝不回传）。 */
export interface QueryRecord extends Record<string, unknown> {
  _key?: string
  _category?: string | null
  category_label?: string | null
}

/** 命中条目（4 键）。 */
export interface QueryItem {
  key: string
  category: string | null
  category_label: string | null
  record: QueryRecord
}

/** 分页字段。 */
export interface PageInfo {
  hits: number
  page: number
  page_size: number
  pages: number
  truncated: boolean
}

/** `POST /api/query` 的响应（14 键）。 */
export interface QueryResponse extends PageInfo {
  status: 'ok'
  target: DatasetKey
  tree: ConditionNode | null
  items: QueryItem[]
  fields: string[]
  elapsed_ms: number
  warnings: string[]
  index_used: boolean
  count_only: false
}

/** `POST /api/query/count` 的响应（7 键，无 `items` / `pages`）。 */
export interface QueryCountResponse {
  status: 'ok'
  target: DatasetKey
  tree: ConditionNode | null
  hits: number
  elapsed_ms: number
  warnings: string[]
  count_only: true
}

/** 前端内部使用的完整 schema 缓存条目。 */
export interface SchemaCacheEntry {
  schema: import('./dataset').SchemaCatalog
  loadedAt: number
}

/** 条件树编辑器需要的字段选项（由 schema 派生，不硬编码）。 */
export interface FieldOption {
  field: FieldSchema
  /** 该字段支持的操作符：由类型与 `nullary`/`numeric` 目录共同决定。 */
  operators: Operator[]
}

export type { LayoutInfo, OperatorCatalog }

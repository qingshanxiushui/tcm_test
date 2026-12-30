/**
 * 数据集 / 模块元数据类型。
 *
 * 对齐后端真实响应（`GET /api/modules`、`GET /api/datasets`、
 * `GET /api/datasets/{target}/schema`、`GET /api/health`）。
 * 后端路由普遍没有 `response_model`，这些类型是按实测响应键集手写的镜像
 * （审查文档 P1-9），改动后端响应时必须同步此文件。
 */

/** 五个知识模块的稳定标识，与 `domain.models.MODELS` 的键一致。 */
export type DatasetKey = 'formula' | 'medicine' | 'pattern' | 'pulse' | 'tongue'

/** 条件操作符（`domain.operators.OPERATORS`，9 个）。 */
export type Operator =
  | 'eq'
  | 'ne'
  | 'contains'
  | 'startsWith'
  | 'endsWith'
  | 'in'
  | 'exists'
  | 'gt'
  | 'lt'

/** 分组逻辑（`NOT` 必须恰有一个子节点，否则后端退化为 `AND`）。 */
export type Logic = 'AND' | 'OR' | 'NOT'

/** `GET /api/modules` 与 schema 响应里附带的操作符清单。 */
export interface OperatorCatalog {
  operators: Operator[]
  numeric: Operator[]
  nullary: Operator[]
  logic: Logic[]
}

/** 字段类型字面量（`domain.models.FieldSpec.type`）。 */
export type FieldType = 'str' | 'str|null' | 'str[]' | 'str[]|null' | 'obj[]'

/** schema 里的字段条目。 */
export interface FieldSchema {
  name: string
  type: FieldType
  required: boolean
  searchable: boolean
  set_field?: boolean
  completeness?: number | null
  label: string
  description?: string
  required_in_shapes?: string[]
  /** 枚举引用名（如 `FORMULA_CATEGORY`），仅枚举字段有。 */
  enum?: string
  /** 枚举取值，仅枚举字段与分类轴字段有。 */
  values?: string[]
  /** 枚举取值的展示名，仅分类轴字段有。 */
  value_labels?: Record<string, string>
}

/** 分类轴（仅脉诊 / 舌诊有：顶层是分类字典，分类是合成字段 `_category`）。 */
export interface CategoryAxis {
  field: string
  ordered: string[]
  labels: Record<string, string>
}

/** 某个元素结构里的字段（`query_records._shape_fields`）。 */
export interface ShapeField {
  name: string
  type: FieldType
  label: string
  key_field: boolean
  shape: string
  required: boolean
  set_field: boolean
}

/** 元素结构的分类归属。 */
export interface ShapeCategory {
  key: string
  label: string
  labels: Record<string, string>
}

/** 元素结构。舌诊是唯一多结构模块（4 个结构）。 */
export interface ShapeSchema {
  shape_id: string
  /** 该结构适用的分类键；空数组表示「统一结构」（适用于全部）。 */
  applies_to: string[]
  key_field: string
  required: string[]
  compare_fields: string[]
  fields: ShapeField[]
  categories: ShapeCategory[]
}

/** `GET /api/datasets/{target}/schema` 的响应（19 键）。 */
export interface SchemaCatalog {
  target: DatasetKey
  dataset: string
  filename: string
  top_level: 'array' | 'object'
  unique_key: string
  locate: 'single' | 'composite'
  fields: FieldSchema[]
  field_names: string[]
  category_axis: CategoryAxis | null
  shapes: ShapeSchema[]
  set_fields: string[]
  operators: OperatorCatalog
  labels: Record<string, string>
  labels_by_category: Record<string, Record<string, string>>
  module_specific: string[]
  pending: string[]
  status: string
  layout: LayoutInfo
  shape: SchemaShapeSummary
}

/** 文件排版（`infra.layout.describe`）。写回时按此还原格式。 */
export interface LayoutInfo {
  compact: boolean
  indent: string
  indent_label: string
  newline: string
  trailing_newline: boolean
  encoding: string
  bom: boolean
}

/** schema 里 `shape` 键的摘要（注意 `record_count` 在这里，不在顶层）。 */
export interface SchemaShapeSummary {
  top_level: string
  locate: string
  unique_key: string
  record_count: number
  element_names: string[]
}

/** `GET /api/modules` 的单项。 */
export interface ModuleSummary {
  target: DatasetKey
  label: string
  priority: number
  status: 'stable' | 'watch' | 'draft' | string
  dataset: string
  filename: string
  top_level: string
  locate: 'single' | 'composite'
  unique_key: string
  record_count: number
  field_names: string[]
  shapes: Omit<ShapeSchema, 'fields' | 'categories'>[]
  set_fields: string[]
  category_axis: CategoryAxis | null
  labels: Record<string, string>
  labels_by_category: Record<string, Record<string, string>>
  module_specific: string[]
  pending: string[]
}

/** `GET /api/modules` 的响应。 */
export interface ModuleListResponse {
  status: 'ok'
  count: number
  operators: OperatorCatalog
  items: ModuleSummary[]
}

/** 单个数据集的索引状态（`health.index.datasets[key]`）。 */
export interface IndexEntry {
  records: number
  source_hash: string
  built_at: string
  stale_flag: boolean
  fts: boolean
  current_hash: string
  up_to_date: boolean
}

/** 索引总状态。 */
export interface IndexStatus {
  available: boolean
  tokenizer: string
  stale: boolean
  datasets: Partial<Record<DatasetKey, IndexEntry>>
}

/** `GET /api/datasets` 的单项。 */
export interface DatasetSummary {
  target: DatasetKey
  module: string
  label: string
  filename: string
  bytes: number
  top_level: string
  locate: 'single' | 'composite'
  unique_key: string
  records: number
  fields: number
  categories: Record<string, number>
  layout: LayoutInfo
  sha256: string
  mtime: string
  priority: number | null
  status: string | null
  index: IndexEntry | null
}

/** `GET /api/datasets` 的响应。 */
export interface DatasetListResponse {
  status: 'ok'
  count: number
  index: IndexStatus
  items: DatasetSummary[]
}

/** `GET /api/health` 的单项。 */
export interface HealthDataset {
  target: DatasetKey
  available: boolean
  records?: number
  bytes?: number
  mtime?: string
  error?: string
}

/** `GET /api/health` 的响应。 */
export interface HealthResponse {
  status: 'ok' | 'degraded'
  healthy: boolean
  version: string
  data_root: string
  index: IndexStatus
  datasets: HealthDataset[]
}

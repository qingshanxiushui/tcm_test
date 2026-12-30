/**
 * 对比 DTO。
 *
 * 契约来源：`backend/app/api/schemas/compare.py`、`services/compare_records.py`、
 * `domain/differ.py`、`domain/similarity.py` 的实测响应。
 *
 * 注意与《架构设计文档》§4.3 的差异（审查文档 P1-9）：真实 `pair` 响应 **19 键**，
 * `set_diff` 是 `similarity.summarize` 的产物（含 `shared_count` 等），
 * 且 `field_diffs` 只含非相同字段。类型以实测为准。
 */

import type { DatasetKey } from './dataset'

/** 相似度算法（`api/schemas/compare.py` 的 `Similarity`）。 */
export type SimilarityAlgorithm = 'auto' | 'edit_distance' | 'jaccard' | 'dice' | 'overlap'

/** 字段差异的四种状态（`domain.differ.STATUS_*`）。 */
export type DiffStatus = 'same' | 'changed' | 'only_in_left' | 'only_in_right'

/** 导出格式。 */
export type ExportFormat = 'json' | 'markdown'

/** 对比目标：完整主键，或「名称 + 分类」。 */
export interface CompareRef {
  key?: string
  name?: string
  category?: string
}

/** 一条字段差异（`differ.FieldDiff.to_dict`）。 */
export interface FieldDiff {
  field: string
  label: string
  left: unknown
  right: unknown
  same: boolean
  status: DiffStatus
  label_left?: string
  /** 仅文本字段有。 */
  edit_distance?: number
  similarity?: number
}

/** 集合相似度的多指标（`similarity.summarize` 的 `similarity` 子对象）。 */
export interface SetSimilarityScores {
  jaccard: number
  dice: number
  overlap: number
  containment_left: number
  containment_right: number
}

/** 单个集合字段的差异（`differ.set_difference` 的单项）。 */
export interface SetFieldDiff {
  shared: string[]
  only_in_left: string[]
  only_in_right: string[]
  shared_count: number
  left_count: number
  right_count: number
  similarity: SetSimilarityScores
  left_members: string[]
  right_members: string[]
  /** 仅受控词表字段有：不在枚举内的成员。 */
  unmapped?: { left: string[]; right: string[] }
  unmapped_ratio?: { left: number; right: number }
}

/** 分类归属差异（`differ.class_difference` 的单项）。 */
export interface ClassFieldDiff {
  shared: string[]
  only_in_left: string[]
  only_in_right: string[]
  added: string[]
  removed: string[]
  reference: string
}

/** 文本 + 集合的加权相似度（`differ.similarity_between`）。 */
export interface PairSimilarity {
  algorithm: string
  text: number
  set_field?: string
  set?: number
  set_scores?: Record<string, number>
  jaccard?: number
  dice?: number
  overlap?: number
  unmapped_ratio?: { left: number; right: number }
  /** 集合无法解析时的降级标记：此时 `algorithm` 退化为 `text`。 */
  set_degraded?: boolean
  set_degraded_reason?: string
}

/** 对比汇总（`differ.CompareResult.summary`）。 */
export interface CompareSummary {
  fields: number
  same: number
  changed: number
  only_in_left: number
  only_in_right: number
  changed_fields: string[]
  max_edit_distance: number
}

/** `diff_rows` 的一项：并排视图直接渲染用（只含非相同字段）。 */
export interface DiffRow {
  field: string
  label: string
  left_label: string | null
  right_label: string | null
  left: unknown
  right: unknown
  edit_distance: number | null
  similarity: number | null
}

/** 对比的一侧。 */
export interface CompareSide {
  key: string
  name: string
  category: string | null
  category_label: string | null
  record: Record<string, unknown>
}

/** `POST /api/compare/pair` 的响应（实测 19 键）。 */
export interface ComparePairResponse {
  status: 'ok'
  target: DatasetKey
  left: CompareSide
  right: CompareSide
  field_diffs: FieldDiff[]
  similarity: PairSimilarity
  summary: CompareSummary
  elapsed_ms: number
  /** 主集合字段的差异（`set_field` 由 `set_diffs` 的键决定）。 */
  set_diff?: SetFieldDiff
  set_field?: string
  /** 全部集合字段的差异，键为字段名。 */
  set_diffs?: Record<string, SetFieldDiff>
  /** 声明了多个集合字段时给出实际使用的清单（证候 / 方剂）。 */
  set_fields?: string[]
  /** `symptom` 集合的独立摘要（需求文档 §4.5.2）。 */
  symptom_diff?: {
    shared: string[]
    only_in_left: string[]
    only_in_right: string[]
    similarity: SetSimilarityScores
  }
  class_diff?: Record<string, ClassFieldDiff>
  class_reference_side?: string
  /** 需求文档 §4.5.1 命名兼容的三个扁平键。 */
  shared: string[]
  only_in_left: string[]
  only_in_right: string[]
  /** 兼容键：只含非相同字段的 `{field,left,right}`。 */
  field_diff: { field: string; left: unknown; right: unknown }[]
  diff_rows: DiffRow[]
  labels: Record<string, { label?: string; left_label?: string; right_label?: string }>
  /** 请求里传入的算法名（可能是 `auto`）。 */
  algorithm: SimilarityAlgorithm
  threshold: number
}

/** 草案查重的一个近邻（`differ.nearest` 的单项，9 键起）。 */
export interface NearestItem {
  key: string
  name: string
  category: string | null
  score: number
  score100: number
  algorithm: string
  text: number
  set?: number
  set_scores?: Record<string, number>
  jaccard?: number
  dice?: number
  overlap?: number
  set_degraded?: boolean
  set_degraded_reason?: string
}

/** `POST /api/compare/draft` 的响应（11 键）。 */
export interface CompareDraftResponse {
  status: 'ok'
  target: DatasetKey
  action: 'draft'
  algorithm: SimilarityAlgorithm
  set_field: string | null
  fields: string[]
  compared: number
  neighbors: NearestItem[]
  /** 相似度 ≥ `duplicate_threshold` 的键。 */
  duplicates: string[]
  duplicate_threshold: number
  elapsed_ms: number
}

/** 批量两两对比的一对（`differ.batch_pairs` 的单项）。 */
export interface BatchPairItem {
  left: string
  right: string
  left_name: string
  right_name: string
  score: number
  algorithm: string
  text: number
  set?: number
  set_scores?: Record<string, number>
  set_degraded?: boolean
  set_degraded_reason?: string
}

/** 同步批量对比的结果体（`compare_batch`）。 */
export interface CompareBatchResult {
  status: 'ok'
  target: DatasetKey
  action: 'batch'
  records: number
  candidate_pairs: number
  algorithm: SimilarityAlgorithm
  set_field: string | null
  fields: string[]
  threshold: number | null
  top: number
  returned: number
  pairs: BatchPairItem[]
  category: string | null
  elapsed_ms: number
}

/** 任务状态字面量（`services/compare_jobs.py`）。 */
export type JobStatus = 'pending' | 'running' | 'done' | 'cancelled' | 'error'

/** 任务摘要（`CompareJob.summary`，9 键）。 */
export interface CompareJobSummary {
  job_id: string
  target: DatasetKey
  status: JobStatus
  progress: number
  created_at: string
  finished_at: string | null
  message: string | null
  error: string | null
  available: boolean
}

/** `POST /api/compare/batch` 异步返回（202，摘要 + `async`）。 */
export interface CompareBatchAsyncResponse extends CompareJobSummary {
  async: true
}

/** `GET /api/compare/jobs/{id}`：摘要 + 可选的完整结果。 */
export interface CompareJobDetail extends CompareJobSummary {
  result?: CompareBatchResult
}

/** `GET /api/compare/jobs` 的响应。 */
export interface CompareJobListResponse {
  status: 'ok'
  count: number
  items: CompareJobSummary[]
}

/**
 * SSE 事件（`compare_jobs.CompareJobRegistry.stream` + `compare.py` 的 `_sse` 帧）。
 *
 * 首帧固定是 `snapshot`，随后是 `progress`，以 `done` / `error` 收束，空闲时插 `ping`。
 */
export interface CompareJobEvent {
  event: 'snapshot' | 'progress' | 'done' | 'error' | 'ping'
  data: Record<string, unknown>
}

/** `POST /api/compare/export` 的请求体。 */
export interface ExportCompareRequest {
  target: DatasetKey
  pairs?: { left: string | CompareRef; right: string | CompareRef }[]
  left_keys?: string[]
  right_keys?: string[]
  baseline?: string | CompareRef | null
  fields?: string[] | null
  set_field?: string | null
  similarity?: SimilarityAlgorithm
  format?: ExportFormat
}

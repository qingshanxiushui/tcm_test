/** 对比接口（`/api/compare/*`）。 */

import type { DatasetKey } from '@/types/dataset'
import type {
  CompareBatchAsyncResponse,
  CompareBatchResult,
  CompareDraftResponse,
  CompareJobDetail,
  CompareJobListResponse,
  ComparePairResponse,
  ExportCompareRequest,
  SimilarityAlgorithm,
} from '@/types/compare'
import { downloadFile, getJson, postJson } from './http'

/** 两条目对比。 */
export function comparePair(
  target: DatasetKey,
  left: string,
  right: string,
  options: {
    leftCategory?: string | null
    rightCategory?: string | null
    fields?: string[] | null
    setField?: string | null
    similarity?: SimilarityAlgorithm
    withDistance?: boolean
  } = {},
): Promise<ComparePairResponse> {
  return postJson<ComparePairResponse>('/compare/pair', {
    target,
    left,
    right,
    left_category: options.leftCategory ?? null,
    right_category: options.rightCategory ?? null,
    fields: options.fields ?? null,
    set_field: options.setField ?? null,
    similarity: options.similarity ?? 'auto',
    with_distance: options.withDistance ?? true,
  })
}

/** 草案查重：草案 vs 库内全体，返回 Top-N 近邻。 */
export function compareDraft(
  target: DatasetKey,
  draft: Record<string, unknown>,
  options: {
    top?: number
    threshold?: number | null
    fields?: string[] | null
    setField?: string | null
    similarity?: SimilarityAlgorithm
    excludeKey?: string | null
  } = {},
): Promise<CompareDraftResponse> {
  return postJson<CompareDraftResponse>('/compare/draft', {
    target,
    draft,
    top: options.top ?? 10,
    threshold: options.threshold ?? null,
    fields: options.fields ?? null,
    set_field: options.setField ?? null,
    similarity: options.similarity ?? 'auto',
    exclude_key: options.excludeKey ?? null,
  })
}

/**
 * 批量两两对比。
 *
 * 后端按候选对数自动决定同步 / 异步；异步时返回 202 与任务摘要。这里用联合类型
 * 表达两种结果，调用方用 `'async' in result` 区分。
 */
export function compareBatch(
  target: DatasetKey,
  options: {
    top?: number
    threshold?: number | null
    fields?: string[] | null
    setField?: string | null
    similarity?: SimilarityAlgorithm
    category?: string | null
    async?: boolean | null
  } = {},
): Promise<CompareBatchResult | CompareBatchAsyncResponse> {
  return postJson<CompareBatchResult | CompareBatchAsyncResponse>('/compare/batch', {
    target,
    top: options.top ?? 20,
    threshold: options.threshold ?? null,
    fields: options.fields ?? null,
    set_field: options.setField ?? null,
    similarity: options.similarity ?? 'auto',
    category: options.category ?? null,
    async: options.async ?? null,
  })
}

/** 任务列表（含终态任务，直到超出 TTL 才回收）。 */
export function listJobs(): Promise<CompareJobListResponse> {
  return getJson<CompareJobListResponse>('/compare/jobs')
}

/** 轮询单个任务。`available=true` 时结果已就绪。 */
export function getJob(jobId: string): Promise<CompareJobDetail> {
  return getJson<CompareJobDetail>(`/compare/jobs/${encodeURIComponent(jobId)}`)
}

/** 取消任务（只阻止结果被采纳）。 */
export function cancelJob(jobId: string): Promise<CompareJobDetail> {
  return postJson<CompareJobDetail>(`/compare/jobs/${encodeURIComponent(jobId)}:cancel`)
}

/** SSE 进度流地址，供 `useCompareJob` 建立 `EventSource`。 */
export function jobEventsUrl(jobId: string): string {
  return `/api/compare/jobs/${encodeURIComponent(jobId)}/events`
}

/** 导出对比结果（浏览器直接下载）。 */
export async function exportCompare(request: ExportCompareRequest): Promise<void> {
  const stamp = new Date().toISOString().replace(/[:.]/g, '-')
  await downloadFile(
    '/compare/export',
    request,
    `compare-${request.target}-${stamp}.${request.format === 'markdown' ? 'md' : 'json'}`,
  )
}

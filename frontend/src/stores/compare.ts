/**
 * 对比状态（架构设计文档 §4.4「对比结果」）。
 *
 * 保存最近一次 pair / draft / batch 的入参与结果，以及后台任务清单。
 * 批量任务以「任务 ID」为准：刷新页面后靠 `GET /api/compare/jobs` 恢复
 * （审查文档第五节阶段三的要求）。
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import type {
  BatchPairItem,
  CompareBatchResult,
  CompareDraftResponse,
  CompareJobSummary,
  ComparePairResponse,
  ExportFormat,
  FieldDiff,
  SimilarityAlgorithm,
} from '@/types/compare'
import type { DatasetKey } from '@/types/dataset'

export type CompareMode = 'pair' | 'draft' | 'batch'

export const useCompareStore = defineStore('compare', () => {
  const target = ref<DatasetKey | null>(null)
  const mode = ref<CompareMode>('pair')
  const similarity = ref<SimilarityAlgorithm>('auto')
  const setField = ref<string | null>(null)
  const threshold = ref<number | null>(null)
  const top = ref(20)
  const category = ref<string | null>(null)
  const exportFormat = ref<ExportFormat>('json')

  const leftKey = ref('')
  const rightKey = ref('')
  const draftRecord = ref<Record<string, unknown>>({})

  const pair = ref<ComparePairResponse | null>(null)
  const draft = ref<CompareDraftResponse | null>(null)
  const batch = ref<CompareBatchResult | null>(null)
  const jobs = ref<CompareJobSummary[]>([])
  const activeJobId = ref<string | null>(null)

  const loading = ref(false)
  const error = ref<string | null>(null)

  const pairDiffs = computed<FieldDiff[]>(() => pair.value?.field_diffs ?? [])
  const hasResult = computed(() => Boolean(pair.value || draft.value || batch.value))

  /**
   * 集合字段降级提示（审查文档 P0-6）。
   *
   * 「合法空集合」与「解析失败」必须区分：解析失败时后端把 `algorithm` 退化为
   * `text` 并给出 `set_degraded_reason`，此时不能把相似度读成 0。
   */
  const degraded = computed<{ field: string; reason: string }[]>(() => {
    const out: { field: string; reason: string }[] = []
    const similarityBlock = pair.value?.similarity
    if (similarityBlock?.set_degraded) {
      out.push({
        field: similarityBlock.set_field ?? '—',
        reason: similarityBlock.set_degraded_reason ?? '集合无法解析',
      })
    }
    for (const [field, diff] of Object.entries(pair.value?.set_diffs ?? {})) {
      const block = diff as { set_degraded?: boolean; set_degraded_reason?: string }
      if (block.set_degraded) {
        out.push({ field, reason: block.set_degraded_reason ?? '集合无法解析' })
      }
    }
    for (const neighbor of draft.value?.neighbors ?? []) {
      if (neighbor.set_degraded) {
        out.push({
          field: neighbor.set_degraded_reason ?? '集合无法解析',
          reason: `近邻 ${neighbor.key}`,
        })
      }
    }
    return out
  })

  const activeJob = computed<CompareJobSummary | null>(
    () => jobs.value.find((job) => job.job_id === activeJobId.value) ?? null,
  )

  function switchTarget(next: DatasetKey): void {
    if (target.value === next) return
    target.value = next
    leftKey.value = ''
    rightKey.value = ''
    draftRecord.value = {}
    clearResults()
  }

  function clearResults(): void {
    pair.value = null
    draft.value = null
    batch.value = null
    error.value = null
  }

  function pairItems(): BatchPairItem[] {
    return batch.value?.pairs ?? []
  }

  return {
    target,
    mode,
    similarity,
    setField,
    threshold,
    top,
    category,
    exportFormat,
    leftKey,
    rightKey,
    draftRecord,
    pair,
    draft,
    batch,
    jobs,
    activeJobId,
    activeJob,
    loading,
    error,
    pairDiffs,
    hasResult,
    degraded,
    switchTarget,
    clearResults,
    pairItems,
  }
})

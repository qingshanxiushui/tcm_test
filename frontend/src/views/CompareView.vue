<script setup lang="ts">
/**
 * 对比（需求文档 §4.5 / FR-4；架构设计文档 §4.2、§4.5）。
 *
 * 三种模式共用一套对象选择与导出：
 * - **pair**：两条目逐字段 + 集合差异；
 * - **draft**：草案 vs 库内全体，返回 Top-N 近邻（新增前查重）；
 * - **batch**：库内两两对比，候选对多时后端自动转后台任务。
 *
 * 三处按审查文档规避的实现细节：
 * - **P0-6**：`set_degraded` 与「合法空集合」区分展示，降级时不把相似度读成 0；
 * - **P1-7**：pair 与 draft/batch 的算法口径不同，页面显式提示；
 * - **P1-8**：SSE 每个任务只有一个队列，`useCompareJob` 同时用轮询兜底。
 */
import { computed, onMounted, ref, watch } from 'vue'

import FieldDiffList from '@/components/FieldDiffList.vue'
import JsonPreview from '@/components/JsonPreview.vue'
import RecordForm from '@/components/RecordForm.vue'
import SetDiffTable from '@/components/SetDiffTable.vue'
import { compareBatch, compareDraft, comparePair, describeError, exportCompare, listJobs } from '@/api'
import { useCompareJob } from '@/composables/useCompareJob'
import { useDatasetSchema } from '@/composables/useDatasetSchema'
import { useCompareStore, type CompareMode } from '@/stores/compare'
import { useDatasetStore } from '@/stores/dataset'
import { useQueryStore } from '@/stores/query'
import type {
  BatchPairItem,
  CompareBatchResult,
  CompareJobSummary,
  SimilarityAlgorithm,
} from '@/types/compare'
import type { DatasetKey } from '@/types/dataset'
import { formatMs, formatPercent, formatTime, formatValue } from '@/utils/format'

const dataset = useDatasetStore()
const compare = useCompareStore()
const queryStore = useQueryStore()
const { fields, shapes, categoryAxis, setFields, labelOf } = useDatasetSchema()

const keyword = ref('')
const jobsLoading = ref(false)
const exportLoading = ref(false)
const notice = ref<string | null>(null)

const similarityOptions: { value: SimilarityAlgorithm; label: string }[] = [
  { value: 'auto', label: 'auto（文本 40% + 集合 60%）' },
  { value: 'edit_distance', label: 'edit_distance（纯文本）' },
  { value: 'jaccard', label: 'jaccard（集合）' },
  { value: 'dice', label: 'dice（集合）' },
  { value: 'overlap', label: 'overlap（集合）' },
]

/** 上一次查询结果可作为左右候选（避免手抄复合键）。 */
const candidates = computed(() => queryStore.items.map((item) => ({
  key: item.key,
  label: `${item.category_label ?? item.category ?? '—'} · ${formatValue(item.record[Object.keys(item.record)[0]])}`,
})))

const pair = computed(() => compare.pair)
const draft = computed(() => compare.draft)
const batchResult = computed(() => compare.batch)

const setDiffEntries = computed(() => Object.entries(pair.value?.set_diffs ?? {}))

/** pair 响应顶层的扁平集合键（单集合字段模块）与 `set_diffs` 合并去重后展示。 */
const legacySetDiff = computed(() => {
  const value = pair.value
  if (!value?.set_diff) return null
  return setDiffEntries.value.length > 0 ? null : { field: value.set_field ?? 'set', diff: value.set_diff }
})

const degradedByField = computed<Record<string, string>>(() => {
  const out: Record<string, string> = {}
  for (const [field, diff] of Object.entries(pair.value?.set_diffs ?? {})) {
    const block = diff as { set_degraded?: boolean; set_degraded_reason?: string }
    if (block.set_degraded) out[field] = block.set_degraded_reason ?? '集合无法解析'
  }
  if (pair.value?.similarity.set_degraded && pair.value.set_field) {
    out[pair.value.set_field] = pair.value.similarity.set_degraded_reason ?? '集合无法解析'
  }
  return out
})

const summaryRows = computed(() => {
  const value = pair.value
  if (!value) return []
  const summary = value.summary
  return [
    { label: '参与字段', value: String(summary.fields) },
    { label: '相同', value: String(summary.same) },
    { label: '不同', value: String(summary.changed) },
    { label: '仅左', value: String(summary.only_in_left) },
    { label: '仅右', value: String(summary.only_in_right) },
    { label: '最大编辑距离', value: String(summary.max_edit_distance) },
  ]
})

const duplicateHits = computed(() => {
  const value = draft.value
  if (!value) return []
  const set = new Set(value.duplicates)
  return value.neighbors.filter((item) => set.has(item.key))
})

const job = useCompareJob((finished) => {
  if (finished.result) compare.batch = finished.result as CompareBatchResult
})

const {
  status: jobStatus,
  progress: jobRatio,
  connected: jobConnected,
  start: startJob,
  cancel: cancelActiveJob,
} = job

const jobPercent = computed(() => Math.round((jobRatio.value ?? 0) * 100))

function changeTarget(target: DatasetKey): void {
  dataset.setTarget(target)
  compare.switchTarget(target)
}

function changeMode(mode: CompareMode): void {
  compare.mode = mode
  compare.clearResults()
  notice.value = null
}

function onThresholdChange(value: unknown): void {
  compare.threshold = typeof value === 'number' ? value : null
}

async function runPair(): Promise<void> {
  if (!compare.target) return
  if (!compare.leftKey.trim() || !compare.rightKey.trim()) {
    notice.value = '请先给出左右两条的完整唯一键'
    return
  }
  compare.loading = true
  compare.error = null
  notice.value = null
  try {
    compare.pair = await comparePair(compare.target, compare.leftKey.trim(), compare.rightKey.trim(), {
      setField: compare.setField,
      similarity: compare.similarity,
    })
  } catch (cause) {
    compare.error = describeError(cause)
    compare.pair = null
  } finally {
    compare.loading = false
  }
}

async function runDraft(): Promise<void> {
  if (!compare.target) return
  compare.loading = true
  compare.error = null
  notice.value = null
  try {
    compare.draft = await compareDraft(compare.target, compare.draftRecord, {
      top: compare.top,
      threshold: compare.threshold,
      setField: compare.setField,
      similarity: compare.similarity,
    })
  } catch (cause) {
    compare.error = describeError(cause)
    compare.draft = null
  } finally {
    compare.loading = false
  }
}

async function runBatch(forceAsync: boolean | null = null): Promise<void> {
  if (!compare.target) return
  compare.loading = true
  compare.error = null
  notice.value = null
  try {
    const result = await compareBatch(compare.target, {
      top: compare.top,
      threshold: compare.threshold,
      setField: compare.setField,
      similarity: compare.similarity,
      category: compare.category,
      async: forceAsync,
    })
    if ('async' in result) {
      compare.activeJobId = result.job_id
      compare.jobs = [result, ...compare.jobs.filter((item) => item.job_id !== result.job_id)]
      startJob(result.job_id)
      notice.value = '候选对过多，已转为后台任务；进度通过 SSE + 轮询双通道同步。'
    } else {
      compare.batch = result
    }
  } catch (cause) {
    compare.error = describeError(cause)
  } finally {
    compare.loading = false
  }
}

async function loadJobs(): Promise<void> {
  jobsLoading.value = true
  try {
    const response = await listJobs()
    compare.jobs = response.items
  } catch (cause) {
    compare.error = describeError(cause)
  } finally {
    jobsLoading.value = false
  }
}

function resumeJob(item: CompareJobSummary): void {
  compare.activeJobId = item.job_id
  startJob(item.job_id)
}

function usePairFromBatch(item: BatchPairItem): void {
  compare.leftKey = item.left
  compare.rightKey = item.right
  compare.mode = 'pair'
  void runPair()
}

async function doExport(format: 'json' | 'markdown'): Promise<void> {
  if (!compare.target) return
  exportLoading.value = true
  try {
    compare.exportFormat = format
    const pairs =
      compare.mode === 'pair' && compare.leftKey && compare.rightKey
        ? [{ left: compare.leftKey, right: compare.rightKey }]
        : (compare.batch?.pairs ?? []).slice(0, 200).map((item) => ({ left: item.left, right: item.right }))
    await exportCompare({
      target: compare.target,
      pairs,
      set_field: compare.setField,
      similarity: compare.similarity,
      format,
    })
  } catch (cause) {
    compare.error = describeError(cause)
  } finally {
    exportLoading.value = false
  }
}

watch(
  () => dataset.currentTarget,
  (next) => {
    if (next) compare.switchTarget(next)
  },
)

onMounted(async () => {
  if (dataset.currentTarget) compare.switchTarget(dataset.currentTarget)
  await loadJobs()
})
</script>

<template>
  <div class="tcm-page">
    <h1 class="tcm-page__title">对比</h1>
    <p class="tcm-page__hint">
      逐字段对比 / 草案查重 / 库内两两对比。集合字段给出共有、仅左、仅右与五个相似度指标；
      无法解析的集合会显式降级为文本相似度，不会被当作「空集合」。
    </p>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">对比设置</span>
        <div class="tcm-toolbar">
          <el-select
            :model-value="dataset.currentTarget"
            size="small"
            style="width: 170px"
            @update:model-value="(v: unknown) => changeTarget(v as DatasetKey)"
          >
            <el-option v-for="item in dataset.orderedModules" :key="item.target" :label="item.label" :value="item.target" />
          </el-select>
          <el-radio-group :model-value="compare.mode" size="small" @update:model-value="(v: unknown) => changeMode(v as CompareMode)">
            <el-radio-button value="pair">两条目</el-radio-button>
            <el-radio-button value="draft">草案查重</el-radio-button>
            <el-radio-button value="batch">库内两两</el-radio-button>
          </el-radio-group>
          <el-select v-model="compare.similarity" size="small" style="width: 250px">
            <el-option v-for="option in similarityOptions" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
          <el-select
            v-model="compare.setField"
            size="small"
            clearable
            placeholder="集合字段（留空=默认）"
            style="width: 190px"
          >
            <el-option v-for="field in setFields" :key="field" :label="labelOf(field)" :value="field" />
          </el-select>
        </div>
      </div>

      <el-alert
        v-if="compare.setField && compare.mode === 'pair' && compare.similarity !== 'auto' && compare.similarity !== 'edit_distance'"
        type="info"
        :closable="false"
        show-icon
        title="pair 的相似度是「文本 40% + 集合 60%」加权；指定 jaccard/dice/overlap 时集合分项取该指标，但总分仍按同一权重合成。"
        style="margin-bottom: 10px"
      />
      <el-alert
        v-if="compare.mode !== 'pair' && (compare.similarity === 'jaccard' || compare.similarity === 'dice' || compare.similarity === 'overlap')"
        type="warning"
        :closable="false"
        show-icon
        title="draft / batch 的分数排序口径与 pair 略有差异（审查文档 P1-7）：跨模式比较相似度数值时请以同一模式内为准。"
        style="margin-bottom: 10px"
      />

      <!-- 两条目 -->
      <div v-if="compare.mode === 'pair'" class="rows">
        <div class="row">
          <span class="row__label">左</span>
          <el-select
            v-model="compare.leftKey"
            size="small"
            filterable
            allow-create
            default-first-option
            clearable
            placeholder="完整唯一键，或从上次查询结果中选择"
            style="flex: 1"
          >
            <el-option v-for="item in candidates" :key="item.key" :label="item.label" :value="item.key" />
          </el-select>
        </div>
        <div class="row">
          <span class="row__label">右</span>
          <el-select
            v-model="compare.rightKey"
            size="small"
            filterable
            allow-create
            default-first-option
            clearable
            placeholder="完整唯一键，或从上次查询结果中选择"
            style="flex: 1"
          >
            <el-option v-for="item in candidates" :key="item.key" :label="item.label" :value="item.key" />
          </el-select>
        </div>
        <div class="tcm-toolbar">
          <el-button size="small" type="primary" :loading="compare.loading" @click="runPair">对比</el-button>
          <span class="tcm-muted">
            复合键模块的主键形如 <span class="tcm-mono">分类␟名称</span>，直接从查询结果里选可避免手抄出错。
          </span>
        </div>
      </div>

      <!-- 草案查重 -->
      <div v-else-if="compare.mode === 'draft'">
        <RecordForm
          v-model="compare.draftRecord"
          :fields="fields"
          :shapes="shapes"
          :category-axis="categoryAxis"
          :category="compare.category"
          :disabled="compare.loading"
          @update:category="(v) => (compare.category = v)"
        />
        <div class="tcm-toolbar" style="margin-top: 8px">
          <span class="tcm-muted">返回 Top</span>
          <el-input-number v-model="compare.top" :min="1" :max="200" size="small" controls-position="right" />
          <span class="tcm-muted">阈值</span>
          <el-input-number
            :model-value="compare.threshold ?? undefined"
            :min="0"
            :max="1"
            :step="0.05"
            :precision="2"
            size="small"
            controls-position="right"
            @update:model-value="(v: unknown) => onThresholdChange(v)"
          />
          <el-button size="small" type="primary" :loading="compare.loading" @click="runDraft">查重</el-button>
        </div>
      </div>

      <!-- 库内两两 -->
      <div v-else class="tcm-toolbar">
        <span class="tcm-muted">Top</span>
        <el-input-number v-model="compare.top" :min="1" :max="200" size="small" controls-position="right" />
        <span class="tcm-muted">阈值</span>
        <el-input-number
          :model-value="compare.threshold ?? undefined"
          :min="0"
          :max="1"
          :step="0.05"
          :precision="2"
          size="small"
          controls-position="right"
          @update:model-value="(v: unknown) => onThresholdChange(v)"
        />
        <el-select v-model="compare.category" size="small" clearable placeholder="限定分类" style="width: 160px">
          <el-option v-for="key in categoryAxis?.ordered ?? []" :key="key" :label="categoryAxis?.labels[key] ?? key" :value="key" />
        </el-select>
        <el-button size="small" type="primary" :loading="compare.loading" @click="runBatch()">开始（自动判同步/异步）</el-button>
        <el-button size="small" plain @click="runBatch(true)">强制后台</el-button>
        <el-button size="small" plain @click="runBatch(false)">强制同步</el-button>
      </div>
    </div>

    <el-alert v-if="compare.error" type="error" :closable="false" show-icon :title="compare.error" style="margin-bottom: 12px" />
    <el-alert v-if="notice" type="info" :closable="false" show-icon :title="notice" style="margin-bottom: 12px" />

    <!-- 后台任务 -->
    <div v-if="jobStatus && jobStatus !== 'done' && jobStatus !== 'cancelled'" class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">后台任务 {{ compare.activeJobId }}</span>
        <div class="tcm-toolbar">
          <el-tag size="small" :type="jobConnected ? 'success' : 'info'" effect="plain">
            {{ jobConnected ? 'SSE 已连接' : '轮询兜底中' }}
          </el-tag>
          <el-tag size="small" effect="plain">{{ jobStatus }}</el-tag>
          <el-button size="small" @click="cancelActiveJob()">取消</el-button>
        </div>
      </div>
      <el-progress :percentage="jobPercent" :status="jobStatus === 'error' ? 'exception' : undefined" />
      <div class="tcm-muted" style="margin-top: 6px">
        进度来自 SSE `progress` 事件；断线后由每 1.5 s 一次的轮询补齐终态。
      </div>
    </div>

    <!-- 两条目结果 -->
    <template v-if="compare.mode === 'pair' && pair">
      <div class="tcm-card">
        <div class="tcm-card__head">
          <span class="tcm-card__title">对比结论</span>
          <span class="tcm-muted">
            耗时 {{ formatMs(pair.elapsed_ms) }} · 算法 {{ pair.algorithm }} · 阈值
            {{ formatPercent(pair.threshold) }}
          </span>
        </div>
        <el-row :gutter="10">
          <el-col :span="12">
            <el-descriptions :column="2" size="small" border title="左">
              <el-descriptions-item label="唯一键"><span class="tcm-mono">{{ pair.left.key }}</span></el-descriptions-item>
              <el-descriptions-item label="分类">{{ pair.left.category_label ?? pair.left.category ?? '—' }}</el-descriptions-item>
              <el-descriptions-item label="名称">{{ pair.left.name }}</el-descriptions-item>
              <el-descriptions-item label="字段数">{{ Object.keys(pair.left.record).length }}</el-descriptions-item>
            </el-descriptions>
          </el-col>
          <el-col :span="12">
            <el-descriptions :column="2" size="small" border title="右">
              <el-descriptions-item label="唯一键"><span class="tcm-mono">{{ pair.right.key }}</span></el-descriptions-item>
              <el-descriptions-item label="分类">{{ pair.right.category_label ?? pair.right.category ?? '—' }}</el-descriptions-item>
              <el-descriptions-item label="名称">{{ pair.right.name }}</el-descriptions-item>
              <el-descriptions-item label="字段数">{{ Object.keys(pair.right.record).length }}</el-descriptions-item>
            </el-descriptions>
          </el-col>
        </el-row>

        <div class="metrics">
          <span v-for="row in summaryRows" :key="row.label" class="metric">
            <span class="tcm-muted">{{ row.label }}</span>
            <span class="tcm-mono">{{ row.value }}</span>
          </span>
          <span class="metric">
            <span class="tcm-muted">文本相似度</span>
            <span class="tcm-mono">{{ formatPercent(pair.similarity.text) }}</span>
          </span>
          <span v-if="pair.similarity.set !== undefined" class="metric">
            <span class="tcm-muted">集合相似度</span>
            <span class="tcm-mono">{{ formatPercent(pair.similarity.set) }}</span>
          </span>
        </div>

        <el-alert
          v-for="(reason, field) in degradedByField"
          :key="field"
          type="warning"
          :closable="false"
          show-icon
          :title="`${labelOf(String(field))} 的集合无法解析，已退化为文本相似度：${reason}`"
          style="margin-top: 8px"
        />
      </div>

      <div class="tcm-card">
        <div class="tcm-card__head">
          <span class="tcm-card__title">字段差异</span>
          <div class="tcm-toolbar">
            <el-input v-model="keyword" size="small" clearable placeholder="高亮关键词" style="width: 220px" />
            <span class="tcm-muted">只列非相同字段（{{ pair.diff_rows.length }}）</span>
          </div>
        </div>
        <FieldDiffList :diffs="pair.field_diffs" :rows="pair.diff_rows" :keyword="keyword" />
      </div>

      <div v-if="setDiffEntries.length > 0 || legacySetDiff" class="tcm-card">
        <div class="tcm-card__head">
          <span class="tcm-card__title">集合字段差异</span>
          <span class="tcm-muted">{{ setFields.length > 0 ? `声明字段：${setFields.join('、')}` : '无声明集合字段' }}</span>
        </div>
        <div v-for="[field, diff] in setDiffEntries" :key="field" class="setblock">
          <SetDiffTable
            :field="field"
            :label="labelOf(field)"
            :diff="diff"
            :keyword="keyword"
            :degraded-reason="degradedByField[field] ?? null"
          />
        </div>
        <div v-if="legacySetDiff" class="setblock">
          <SetDiffTable
            :field="legacySetDiff.field"
            :label="labelOf(legacySetDiff.field)"
            :diff="legacySetDiff.diff"
            :keyword="keyword"
            :degraded-reason="degradedByField[legacySetDiff.field] ?? null"
          />
        </div>
      </div>

      <el-collapse>
        <el-collapse-item title="完整记录（左 / 右）" name="records">
          <el-row :gutter="10">
            <el-col :span="12"><JsonPreview :value="pair.left.record" :layout="null" max-height="320px" title="左" /></el-col>
            <el-col :span="12"><JsonPreview :value="pair.right.record" :layout="null" max-height="320px" title="右" /></el-col>
          </el-row>
        </el-collapse-item>
        <el-collapse-item title="响应原始结构（核对契约）" name="raw">
          <JsonPreview :value="pair" :layout="null" max-height="360px" />
        </el-collapse-item>
      </el-collapse>
    </template>

    <!-- 草案查重结果 -->
    <div v-if="compare.mode === 'draft' && draft" class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">近邻（Top {{ draft.neighbors.length }} / 比较 {{ draft.compared }} 条）</span>
        <span class="tcm-muted">
          耗时 {{ formatMs(draft.elapsed_ms) }} · 重复阈值 {{ formatPercent(draft.duplicate_threshold) }} ·
          命中重复 {{ draft.duplicates.length }}
        </span>
      </div>

      <el-alert
        v-if="duplicateHits.length > 0"
        type="warning"
        :closable="false"
        show-icon
        :title="`有 ${duplicateHits.length} 条相似度 ≥ ${formatPercent(draft.duplicate_threshold)}，提交前建议先核对`"
        style="margin-bottom: 10px"
      />

      <el-table :data="draft.neighbors" size="small" border stripe>
        <el-table-column label="唯一键" min-width="220">
          <template #default="{ row }"><span class="tcm-mono">{{ row.key }}</span></template>
        </el-table-column>
        <el-table-column label="名称" min-width="140">
          <template #default="{ row }">{{ row.name }}</template>
        </el-table-column>
        <el-table-column label="分类" width="120">
          <template #default="{ row }">{{ row.category ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="相似度" width="110" align="right">
          <template #default="{ row }">
            <el-tag :type="draft.duplicates.includes(row.key) ? 'warning' : 'info'" effect="plain" size="small">
              {{ formatPercent(row.score) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="算法" width="110">
          <template #default="{ row }"><span class="tcm-mono">{{ row.algorithm }}</span></template>
        </el-table-column>
        <el-table-column label="文本 / 集合" width="130" align="right">
          <template #default="{ row }">
            <span class="tcm-mono">
              {{ formatPercent(row.text) }} / {{ row.set === undefined ? '—' : formatPercent(row.set) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button size="small" text @click="compare.leftKey = row.key">设为左</el-button>
            <el-button size="small" text @click="compare.rightKey = row.key">设为右</el-button>
          </template>
        </el-table-column>
        <el-table-column label="降级" width="120">
          <template #default="{ row }">
            <el-tag v-if="row.set_degraded" size="small" type="warning" effect="plain">集合降级</el-tag>
            <span v-else class="tcm-muted">—</span>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 批量结果 -->
    <div v-if="compare.mode === 'batch' && batchResult" class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">库内两两对比</span>
        <span class="tcm-muted">
          {{ batchResult.records }} 条 / {{ batchResult.candidate_pairs }} 个候选对 · 返回
          {{ batchResult.returned }} · 耗时 {{ formatMs(batchResult.elapsed_ms) }}
        </span>
      </div>

      <el-table :data="batchResult.pairs" size="small" border stripe max-height="520">
        <el-table-column label="左" min-width="220">
          <template #default="{ row }">
            <div class="tcm-mono">{{ row.left_name }}</div>
            <div class="tcm-muted tcm-mono">{{ row.left }}</div>
          </template>
        </el-table-column>
        <el-table-column label="右" min-width="220">
          <template #default="{ row }">
            <div class="tcm-mono">{{ row.right_name }}</div>
            <div class="tcm-muted tcm-mono">{{ row.right }}</div>
          </template>
        </el-table-column>
        <el-table-column label="相似度" width="100" align="right">
          <template #default="{ row }"><span class="tcm-mono">{{ formatPercent(row.score) }}</span></template>
        </el-table-column>
        <el-table-column label="文本 / 集合" width="130" align="right">
          <template #default="{ row }">
            <span class="tcm-mono">
              {{ formatPercent(row.text) }} / {{ row.set === undefined ? '—' : formatPercent(row.set) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="算法" width="110">
          <template #default="{ row }"><span class="tcm-mono">{{ row.algorithm }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="120">
          <template #default="{ row }">
            <el-button size="small" text @click="usePairFromBatch(row)">逐字段对比</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 任务清单 -->
    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">后台任务（{{ compare.jobs.length }}）</span>
        <div class="tcm-toolbar">
          <el-button size="small" :loading="jobsLoading" @click="loadJobs">刷新</el-button>
          <el-dropdown trigger="click">
            <el-button size="small" :loading="exportLoading">导出</el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item @click="doExport('json')">JSON</el-dropdown-item>
                <el-dropdown-item @click="doExport('markdown')">Markdown</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>

      <el-table :data="compare.jobs" size="small" border>
        <el-table-column label="任务" width="180">
          <template #default="{ row }"><span class="tcm-mono">{{ row.job_id }}</span></template>
        </el-table-column>
        <el-table-column prop="target" label="模块" width="100" />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag size="small" :type="row.status === 'done' ? 'success' : row.status === 'error' ? 'danger' : 'info'" effect="plain">
              {{ row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="进度" width="140">
          <template #default="{ row }">
            <el-progress :percentage="Math.round((row.progress ?? 0) * 100)" :stroke-width="8" />
          </template>
        </el-table-column>
        <el-table-column label="创建" width="160">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="message" label="说明" min-width="180">
          <template #default="{ row }"><span class="tcm-muted">{{ row.message ?? '—' }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="130">
          <template #default="{ row }">
            <el-button size="small" text @click="resumeJob(row)">订阅</el-button>
            <el-button size="small" text @click="cancelActiveJob()">取消</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <div class="tcm-empty">暂无后台任务</div>
        </template>
      </el-table>
    </div>
  </div>
</template>

<style scoped>
.rows {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.row__label {
  width: 24px;
  color: var(--tcm-muted);
  font-size: 13px;
}

.metrics {
  display: flex;
  gap: 18px;
  flex-wrap: wrap;
  margin-top: 10px;
}

.metric {
  display: flex;
  gap: 6px;
  align-items: baseline;
  font-size: 13px;
}

.setblock {
  padding: 10px 0;
  border-bottom: 1px dashed var(--tcm-border);
}

.setblock:last-child {
  border-bottom: none;
}
</style>

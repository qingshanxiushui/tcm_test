<script setup lang="ts">
/**
 * 多条件查询（架构设计文档 §4.2 / §4.5；需求文档 §4.4）。
 *
 * 落地「查询闭环」四要素（审查文档第五节阶段一）：
 * 1. `/api/modules` 驱动模块切换 → schema 驱动字段 / 操作符 / 枚举；
 * 2. 嵌套条件树（AND/OR/NOT），只发 `tree`；
 * 3. 服务端排序 / 分页 / 字段投影 —— 绝不下载全量本地过滤；
 * 4. 统一错误码 + warning + request_id 展示，常驻「命中 N 条 / 耗时 X ms」。
 */
import { computed, onActivated, onMounted, ref, watch } from 'vue'

import ConditionTreeEditor from '@/components/ConditionTreeEditor.vue'
import HighlightText from '@/components/HighlightText.vue'
import { countQuery } from '@/api'
import { describeError } from '@/api/http'
import { useDatasetSchema } from '@/composables/useDatasetSchema'
import { useQueryRunner } from '@/composables/useQueryRunner'
import { useDatasetStore } from '@/stores/dataset'
import { useQueryStore } from '@/stores/query'
import type { DatasetKey } from '@/types/dataset'
import type { GroupCondition } from '@/types/query'
import { countLeaves, describeTree } from '@/utils/condition'
import { formatMs, formatValue } from '@/utils/format'

const dataset = useDatasetStore()
const query = useQueryStore()
const { fields, queryFields, labelOf, valueLabelOf, operatorsOf } = useDatasetSchema()
const runner = useQueryRunner()

const keyword = ref('')
const countLoading = ref(false)
const countError = ref<string | null>(null)
const showProjection = ref(false)
const selectedFields = ref<string[]>([])

/** 可选排序字段：文本字段才有稳定序，`obj[]` 不参与。 */
const sortFields = computed(() => queryFields.value.map((field) => field.name))

const totalLeaves = computed(() => countLeaves(query.tree))
const effective = computed(() => describeTree(query.tree))

/** 单条命中里展示的字段（投影为空则展示全部）。 */
const showAllFields = ref(false)

/** 中药有 11 个字段、脉诊 4 个；全展会横向溢出，默认只给前 5 列。 */
const DEFAULT_COLUMN_LIMIT = 5

const allDisplayFields = computed(() => {
  const names = query.responseFields.length > 0 ? query.responseFields : fields.value.map((f) => f.name)
  const projected = query.fields.length > 0 ? query.fields : names
  // 投影优先并保持 schema 顺序；长文本由 .cell-clamp 折叠，行高不随内容膨胀。
  return names.filter((name) => projected.includes(name))
})

const displayFields = computed(() =>
  showAllFields.value ? allDisplayFields.value : allDisplayFields.value.slice(0, DEFAULT_COLUMN_LIMIT),
)

const hiddenFieldCount = computed(() => allDisplayFields.value.length - displayFields.value.length)

function ensureTarget(): void {
  if (!query.target && dataset.currentTarget) query.switchTarget(dataset.currentTarget)
}

onMounted(() => {
  ensureTarget()
  void runner.runNow()
})

onActivated(() => {
  ensureTarget()
  if (!query.hasResult && !query.running) void runner.runNow()
})

/** 模块切换：条件与结果一起清空，再执行一次无条件查询。 */
watch(
  () => dataset.currentTarget,
  (next) => {
    if (!next) return
    const changed = query.target !== next
    query.switchTarget(next)
    if (changed) {
      selectedFields.value = []
      void runner.runNow()
    }
  },
)

function onTreeUpdate(next: GroupCondition | null): void {
  query.tree = next
  runner.schedule({ resetPage: true })
}

function onSortChange(payload: { orderBy: string | null; order: 'asc' | 'desc' }): void {
  query.orderBy = payload.orderBy
  query.order = payload.order
  runner.schedule({ resetPage: true })
}

function onPageChange(page: number): void {
  query.setPage(page)
  void runner.runNow()
}

function onPageSizeChange(size: number): void {
  query.pageSize = size
  query.setPage(1)
  void runner.runNow()
}

function toggleProjection(): void {
  showProjection.value = !showProjection.value
  if (!showProjection.value) {
    query.fields = []
    runner.schedule({ resetPage: true })
  }
}

function applyProjection(): void {
  query.fields = [...selectedFields.value]
  runner.schedule({ resetPage: true })
}

async function runCount(): Promise<void> {
  if (!query.target) return
  countLoading.value = true
  countError.value = null
  try {
    const response = await countQuery({
      target: query.target,
      tree: query.tree,
      loose: query.loose,
    })
    query.hits = response.hits
    query.warnings = response.warnings
    query.elapsedMs = response.elapsed_ms
  } catch (cause) {
    countError.value = describeError(cause)
  } finally {
    countLoading.value = false
  }
}

function reset(): void {
  query.tree = null
  query.fields = []
  selectedFields.value = []
  query.orderBy = null
  query.order = 'asc'
  query.loose = false
  runner.clear()
  void runner.runNow()
}

function rowKeyOf(row: { key: string }): string {
  return row.key
}

/** 超过这个长度就视为长文本单元格，折叠显示。 */
const LONG_CELL_THRESHOLD = 80
const LONG_TEXT_COLUMN_WIDTH = 220
const DEFAULT_COLUMN_WIDTH = 160

function isLongCell(value: unknown): boolean {
  return formatValue(value).length > LONG_CELL_THRESHOLD
}

/**
 * 列宽：按当前页样本长度决定。`el-table` 在 auto 布局下会按内容撑开列宽，
 * 中药「应用」单条数千字会把总宽顶出视口，因此这里显式给定 width。
 * 必须用 computed 预算好——每次渲染重算会让 `fixed` 列在 tooltip 等
 * 交互触发的重绘中错位（表现为整列内容消失）。
 */
const columnWidths = computed<Record<string, number>>(() => {
  const widths: Record<string, number> = {}
  for (const name of allDisplayFields.value) {
    const longest = query.items.reduce((max, item) => {
      const length = formatValue(item.record[name]).length
      return length > max ? length : max
    }, 0)
    widths[name] = longest > LONG_CELL_THRESHOLD ? LONG_TEXT_COLUMN_WIDTH : DEFAULT_COLUMN_WIDTH
  }
  return widths
})

function columnWidthOf(name: string): number {
  return columnWidths.value[name] ?? DEFAULT_COLUMN_WIDTH
}

function changeTarget(target: DatasetKey): void {
  dataset.setTarget(target)
}
</script>

<template>
  <div class="tcm-page">
    <h1 class="tcm-page__title">多条件查询</h1>
    <p class="tcm-page__hint">
      条件树支持任意嵌套 <b>AND / OR / NOT</b>；字段、操作符与枚举值来自当前模块的 schema。
      排序、分页、字段投影全部由后端计算。
    </p>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">查询条件</span>
        <div class="tcm-toolbar">
          <el-select
            :model-value="dataset.currentTarget"
            size="small"
            style="width: 170px"
            @update:model-value="(v: unknown) => changeTarget(v as DatasetKey)"
          >
            <el-option v-for="item in dataset.orderedModules" :key="item.target" :label="item.label" :value="item.target" />
          </el-select>
          <el-checkbox v-model="query.loose" size="small" @change="runner.schedule({ resetPage: true })">
            宽松匹配（忽略大小写 / 全半角）
          </el-checkbox>
          <el-button size="small" :loading="query.running" @click="runner.runNow()">查询</el-button>
          <el-button size="small" :loading="countLoading" @click="runCount">只看条数</el-button>
          <el-button size="small" text @click="reset">重置</el-button>
        </div>
      </div>

      <ConditionTreeEditor
        :model-value="query.tree"
        :fields="queryFields"
        :logic-catalog="dataset.operators.logic"
        :operators-of="operatorsOf"
        :value-label-of="valueLabelOf"
        @update:model-value="onTreeUpdate"
      />

      <div class="hint-row">
        <span class="tcm-muted">实际生效：<span class="tcm-mono">{{ effective }}</span></span>
        <el-tag v-if="query.tooComplex" size="small" type="danger" effect="plain">
          节点过多（{{ query.nodeCount }} &gt; 512）
        </el-tag>
      </div>
    </div>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">
          查询结果
          <span class="result__stat tcm-muted">
            命中 {{ query.hits.toLocaleString() }} 条 · 耗时 {{ formatMs(query.elapsedMs) }} ·
            {{ totalLeaves }} 个条件
            <el-tag v-if="query.indexUsed" size="small" type="success" effect="plain">索引预筛</el-tag>
            <el-tag v-else size="small" type="info" effect="plain">全量精筛</el-tag>
          </span>
        </span>
        <div class="tcm-toolbar">
          <el-select
            :model-value="query.orderBy ?? ''"
            size="small"
            clearable
            placeholder="排序字段"
            style="width: 160px"
            @update:model-value="(v: unknown) => onSortChange({ orderBy: v ? String(v) : null, order: query.order })"
          >
            <el-option v-for="name in sortFields" :key="name" :label="labelOf(name)" :value="name" />
          </el-select>
          <el-select
            :model-value="query.order"
            size="small"
            style="width: 90px"
            @update:model-value="(v: unknown) => onSortChange({ orderBy: query.orderBy, order: v as 'asc' | 'desc' })"
          >
            <el-option label="升序" value="asc" />
            <el-option label="降序" value="desc" />
          </el-select>
          <el-select
            :model-value="query.pageSize"
            size="small"
            style="width: 110px"
            @update:model-value="(v: unknown) => onPageSizeChange(Number(v))"
          >
            <el-option v-for="size in [10, 20, 50, 100]" :key="size" :label="`${size} 条/页`" :value="size" />
          </el-select>
          <el-button size="small" plain @click="toggleProjection">字段投影</el-button>
        </div>
      </div>

      <div v-if="showProjection" class="projection">
        <el-select
          v-model="selectedFields"
          multiple
          filterable
          collapse-tags
          collapse-tags-tooltip
          placeholder="选择要返回的字段（留空 = 全部）"
          style="width: 100%"
        >
          <el-option v-for="field in queryFields" :key="field.name" :label="`${field.label}（${field.name}）`" :value="field.name" />
        </el-select>
        <div class="tcm-toolbar" style="margin-top: 8px">
          <el-button size="small" type="primary" plain @click="applyProjection">应用</el-button>
          <span class="tcm-muted">当下拉为空时不发送 `fields`，由后端返回全部字段。</span>
        </div>
      </div>

      <el-alert v-if="query.error" type="error" :closable="false" show-icon :title="query.error" style="margin-bottom: 10px" />
      <el-alert v-if="countError" type="error" :closable="false" show-icon :title="countError" style="margin-bottom: 10px" />
      <el-alert
        v-for="warning in query.warnings"
        :key="warning"
        type="warning"
        :closable="false"
        show-icon
        :title="warning"
        style="margin-bottom: 8px"
      />

      <div class="tcm-toolbar" style="margin-bottom: 8px">
        <el-input v-model="keyword" size="small" clearable placeholder="在结果中高亮关键词（不改变查询）" style="width: 280px" />
        <el-button v-if="hiddenFieldCount > 0" size="small" text type="primary" @click="showAllFields = !showAllFields">
          展开其余 {{ hiddenFieldCount }} 个字段
        </el-button>
        <el-button v-else-if="allDisplayFields.length > DEFAULT_COLUMN_LIMIT" size="small" text type="primary" @click="showAllFields = false">
          收起字段
        </el-button>
        <span class="tcm-muted">结果由服务端分页，前端不做本地过滤。</span>
      </div>

      <div class="result-table">
        <el-table
          v-loading="query.running"
          :data="query.items"
          size="small"
          border
          stripe
          :row-key="rowKeyOf"
          max-height="560"
          style="width: 100%"
        >
          <el-table-column label="唯一键" width="160" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="tcm-mono">{{ row.key }}</span>
            </template>
          </el-table-column>
          <el-table-column v-if="dataset.currentSchema?.category_axis" label="分类" width="120">
            <template #default="{ row }">
              {{ row.category_label ?? row.category ?? '—' }}
            </template>
          </el-table-column>
          <el-table-column
            v-for="name in displayFields.filter((item) => item !== '_category')"
            :key="name"
            :label="labelOf(name)"
            :width="columnWidthOf(name)"
          >
            <template #default="{ row }">
              <!-- 中药「应用」等字段可达数千字，直接铺开会把行撑到上千像素，
                   因此 clamp 到 4 行，全文走原生 title（不包裹 el-tooltip，
                   避免 tooltip 触发 el-table 重绘时固定列错位）。 -->
              <div
                v-if="isLongCell(row.record[name])"
                class="cell-clamp"
                :title="formatValue(row.record[name])"
              >
                <HighlightText :text="formatValue(row.record[name])" :keyword="keyword" />
              </div>
              <div v-else class="cell-plain">
                <HighlightText :text="formatValue(row.record[name])" :keyword="keyword" />
              </div>
            </template>
          </el-table-column>
          <template #empty>
            <div class="tcm-empty">
              {{ query.running ? '查询中…' : '没有命中条目，试放宽条件' }}
            </div>
          </template>
        </el-table>
      </div>

      <div class="pager">
        <el-pagination
          :current-page="query.page"
          :page-size="query.pageSize"
          :total="query.hits"
          :page-sizes="[10, 20, 50, 100]"
          layout="total, sizes, prev, pager, next, jumper"
          background
          @current-change="onPageChange"
          @size-change="onPageSizeChange"
        />
        <el-tag v-if="query.truncated" size="small" type="warning" effect="plain">结果已截断（W_TRUNCATED）</el-tag>
      </div>
    </div>
  </div>
</template>

<style scoped>
.hint-row {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12.5px;
}

.result__stat {
  font-size: 12.5px;
  font-weight: 400;
  margin-left: 8px;
}

.projection {
  padding: 10px 0 4px;
}

.pager {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
  flex-wrap: wrap;
}

/* 表格已按显式列宽渲染，这里只兜底防止极端窄屏把卡片顶宽。 */
.result-table {
  width: 100%;
  overflow-x: auto;
}

/* 长文本单元格：折叠到 4 行，全文走 tooltip（中药「应用」可达数千字）。 */
.cell-clamp {
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
  cursor: help;
}

.cell-plain {
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.55;
}
</style>

<script setup lang="ts">
/**
 * 新增 / 修改（架构设计文档 §4.2 / §4.5；需求文档 FR-1 / FR-2）。
 *
 * 落地「编辑闭环」（审查文档第五节阶段二）：
 * schema 动态表单 → dry-run 校验 → 校验问题 → before/after diff → 确认提交。
 *
 * 两条从后端实现中读出的硬约束：
 * - **绝不回传合成字段** `_key` / `_category` / `category_label`（审查文档 P1-9）：
 *   编辑态由 `editor` store 剥除，提交体只含真实字段；
 * - 「预演校验」等价于把 `dry_run=true` 的写入请求跑完整校验与序列化预检，
 *   因此先 dry-run 成功再提交，可以避免写入失败把文件置于半改状态。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import JsonPreview from '@/components/JsonPreview.vue'
import RecordForm from '@/components/RecordForm.vue'
import { describeError, runQuery } from '@/api'
import { useDatasetSchema } from '@/composables/useDatasetSchema'
import { useDatasetStore } from '@/stores/dataset'
import { useEditorStore, type EditorMeta } from '@/stores/editor'
import type { DatasetKey } from '@/types/dataset'
import { formatValue } from '@/utils/format'

const dataset = useDatasetStore()
const editor = useEditorStore()
const { fields, shapes, categoryAxis, schema } = useDatasetSchema()
const router = useRouter()

const searchKeyword = ref('')
const searchResults = ref<{ key: string; category: string | null; record: Record<string, unknown> }[]>([])
const searching = ref(false)
const searchError = ref<string | null>(null)
const selectedKey = ref<string | null>(null)
const submode = ref<'create' | 'edit'>('create')
/**
 * 成功回执。提交成功后表单会被重置（新增态清空、修改态按响应键重进），
 * 若不单独留存，`createResult` 会被 `startCreate()` 一起清掉，
 * 用户只能从页脚条目数变化猜出「已落盘」。
 */
const appliedNotice = ref<string | null>(null)

const errorFields = computed(() => editor.errors.map((issue) => issue.field ?? '').filter(Boolean))

const layout = computed(() => schema.value?.layout ?? null)

/** 从 schema 派生的编辑元信息（字段类型 + 结构 + 唯一键）。 */
const editorMeta = computed<EditorMeta | null>(() => {
  const current = schema.value
  if (!current) return null
  return { fields: current.fields, shapes: current.shapes, uniqueKey: current.unique_key }
})

const canSubmit = computed(() => {
  if (editor.loading) return false
  if (submode.value === 'edit' && !editor.originalKey) return false
  if (editor.submitBlockedReason) return false
  if (editor.isDirty || editor.willMove) return true
  return submode.value === 'create'
})

/** 双模式（新增 / 修改）共用一套表单；改模式时重置 store。 */
function startCreate(): void {
  const target = dataset.currentTarget
  const meta = editorMeta.value
  if (!target || !meta) return
  submode.value = 'create'
  selectedKey.value = null
  editor.startCreate(target, meta, categoryAxis.value?.ordered[0] ?? null)
}

function startEdit(): void {
  submode.value = 'edit'
  editor.reset()
}

function onSubmodeChange(next: 'create' | 'edit'): void {
  if (next === 'create') startCreate()
  else startEdit()
}

function loadItem(item: { key: string; category: string | null; record: Record<string, unknown> }): void {
  const target = dataset.currentTarget
  const meta = editorMeta.value
  if (!target || !meta) return
  submode.value = 'edit'
  selectedKey.value = item.key
  editor.startEdit(target, meta, item.key, item.record, item.category)
}

/** 改键输入框的当前值：取目标结构定位字段在 draft 里的值。 */
const keyValue = computed(() => {
  const field = editor.destinationKeyField
  const value = field ? editor.draft[field] : undefined
  return typeof value === 'string' ? value : ''
})

/** 改键 / 跨分类移动：把新定位值写回 draft，由 store 派生成 new_key。 */
function setKeyValue(value: string): void {
  const field = editor.destinationKeyField
  if (!field) return
  editor.draft = { ...editor.draft, [field]: value }
}

async function search(): Promise<void> {
  const current = dataset.currentTarget
  if (!current) return
  searching.value = true
  searchError.value = null
  try {
    const response = await runQuery({
      target: current,
      tree: null,
      page: 1,
      page_size: 20,
    })
    searchResults.value = response.items.map((item) => ({
      key: item.key,
      category: item.category,
      record: item.record,
    }))
  } catch (cause) {
    searchError.value = describeError(cause)
  } finally {
    searching.value = false
  }
}

function onRowSelect(row: { key: string; category: string | null; record: Record<string, unknown> } | null): void {
  if (row) loadItem(row)
}

/** 搜索结果的一行摘要。长文本字段（中药「应用」等）先折叠，避免撑爆行高。 */
const PREVIEW_VALUE_LIMIT = 48

function previewOf(record: Record<string, unknown>): string {
  return Object.entries(record)
    .slice(0, 3)
    .map(([key, value]) => {
      const text = formatValue(value)
      const brief = text.length > PREVIEW_VALUE_LIMIT ? `${text.slice(0, PREVIEW_VALUE_LIMIT)}…` : text
      return `${key}=${brief}`
    })
    .join(' · ')
}

async function onValidate(): Promise<void> {
  await editor.runValidate()
}

async function onSubmit(): Promise<void> {
  appliedNotice.value = null
  if (submode.value === 'create') {
    const result = await editor.submitCreate()
    if (result?.applied) {
      appliedNotice.value = `已新增并落盘：唯一键 ${result.key}（${result.target ?? dataset.currentTarget}），耗时 ${result.elapsed_ms ?? '—'} ms。表单已重置，可继续新增。`
      startCreate()
      await dataset.loadDatasets(true)
    }
    return
  }
  const result = await editor.submitUpdate(false)
  if (!result?.applied) return
  appliedNotice.value = `已更新并落盘：唯一键 ${result.key}，耗时 ${result.elapsed_ms ?? '—'} ms。`
  await dataset.loadDatasets(true)
  const target = result.target ?? (dataset.currentTarget as DatasetKey)
  const fresh = await dataset.ensureSchema(target, true)
  // 提交后按**响应里的键**重新进入编辑态：改键 / 跨分类移动会让原键失效。
  const meta: EditorMeta = { fields: fresh.fields, shapes: fresh.shapes, uniqueKey: fresh.unique_key }
  selectedKey.value = result.key
  editor.startEdit(target, meta, result.key, result.record, result.category)
  await search()
}

/** 切换数据集的 watch 会重新进入新增态，此时旧的成功回执已失去意义。 */
watch(
  () => dataset.currentTarget,
  () => {
    appliedNotice.value = null
    startCreate()
    searchResults.value = []
    selectedKey.value = null
  },
)

/**
 * schema 首次到达时补做初始化。
 *
 * `onMounted` 早于 `bootstrap()` 完成时 `editorMeta` 仍为 null，`startCreate` 会直接返回，
 * 表单虽然随后渲染出字段，`draft` 却停在空对象 —— 提交体变成 `record: {}`。
 */
watch(editorMeta, (meta) => {
  if (!meta) return
  if (submode.value !== 'create') return
  if (Object.keys(editor.draft).length > 0) return
  startCreate()
})

onMounted(async () => {
  if (!dataset.currentTarget) return
  editor.target = dataset.currentTarget
  await dataset.ensureSchema(dataset.currentTarget)
  startCreate()
  void search()
})

const previewPayload = computed(() => {
  if (submode.value === 'create') {
    return {
      record: editor.draft,
      category: editor.category,
      on_duplicate: editor.onDuplicate,
      dry_run: editor.dryRun,
    }
  }
  return {
    patch: editor.patchDraft,
    category: editor.sourceCategory,
    new_key: editor.newKey,
    new_category: editor.newCategory,
    dry_run: editor.dryRun,
  }
})

const diffRows = computed(() =>
  editor.dirty.map((entry) => ({
    field: entry.field,
    label: fields.value.find((item) => item.name === entry.field)?.label ?? entry.field,
    before: formatValue(entry.before),
    after: formatValue(entry.after),
  })),
)
</script>

<template>
  <div class="tcm-page">
    <h1 class="tcm-page__title">新增 / 修改</h1>
    <p class="tcm-page__hint">
      表单由 schema 动态生成；先「预演校验」再提交。写入前会展示将要落盘的 JSON 与字段级差异。
    </p>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">操作对象</span>
        <div class="tcm-toolbar">
          <el-select
            :model-value="dataset.currentTarget"
            size="small"
            style="width: 170px"
            @update:model-value="(v: unknown) => dataset.setTarget(v as DatasetKey)"
          >
            <el-option v-for="item in dataset.orderedModules" :key="item.target" :label="item.label" :value="item.target" />
          </el-select>
          <el-radio-group :model-value="submode" size="small" @update:model-value="(v: unknown) => onSubmodeChange(v as 'create' | 'edit')">
            <el-radio-button value="create">新增</el-radio-button>
            <el-radio-button value="edit">修改</el-radio-button>
          </el-radio-group>
          <el-select
            :model-value="editor.onDuplicate"
            size="small"
            style="width: 150px"
            @update:model-value="(v: unknown) => (editor.onDuplicate = v as 'error' | 'skip' | 'replace')"
          >
            <el-option label="重复即报错" value="error" />
            <el-option label="重复则跳过" value="skip" />
            <el-option label="重复则覆盖" value="replace" />
          </el-select>
          <el-checkbox v-model="editor.dryRun" size="small">仅预演（不落盘）</el-checkbox>
        </div>
      </div>

      <div v-if="submode === 'edit'" class="picker">
        <div class="tcm-toolbar">
          <el-input
            v-model="searchKeyword"
            size="small"
            clearable
            placeholder="按关键词过滤下方候选（仅按唯一键匹配）"
            style="width: 300px"
          />
          <el-button size="small" :loading="searching" @click="search">加载前 20 条</el-button>
          <span class="tcm-muted">
            选中条目后即可编辑；唯一键
            <span class="tcm-mono">{{ selectedKey ?? '未选择' }}</span>
          </span>
        </div>
        <el-alert v-if="searchError" type="error" :closable="false" show-icon :title="searchError" style="margin-top: 8px" />
        <el-table
          :data="searchResults.filter((item) => !searchKeyword || item.key.includes(searchKeyword))"
          size="small"
          border
          max-height="220"
          highlight-current-row
          style="margin-top: 8px"
          @current-change="onRowSelect"
        >
          <el-table-column prop="key" label="唯一键" min-width="200" show-overflow-tooltip>
            <template #default="{ row }"><span class="tcm-mono">{{ row.key }}</span></template>
          </el-table-column>
          <el-table-column label="分类" width="120">
            <template #default="{ row }">{{ row.category ?? '—' }}</template>
          </el-table-column>
          <el-table-column label="预览" min-width="260" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="tcm-muted">{{ previewOf(row.record) }}</span>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <div v-else class="tcm-muted" style="margin-bottom: 8px">
        新增模式：唯一键由「分类 + 名称」等字段自动合成，无需手填。
      </div>
    </div>

    <div v-if="submode === 'edit' && editor.originalKey" class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">改键 / 移动分类</span>
        <el-tag v-if="editor.willMove" size="small" type="warning" effect="plain">跨分类移动</el-tag>
        <el-tag v-else-if="editor.newKey" size="small" type="success" effect="plain">改键</el-tag>
        <el-tag v-else size="small" effect="plain">未改动</el-tag>
      </div>
      <div class="tcm-toolbar">
        <span class="tcm-muted">定位字段</span>
        <span class="tcm-mono">{{ editor.destinationKeyField || '—' }}</span>
        <el-input
          :model-value="keyValue"
          size="small"
          style="width: 320px"
          placeholder="修改此处即为改键（原键走 new_key 提交）"
          @update:model-value="(v: unknown) => setKeyValue(String(v ?? ''))"
        />
      </div>
      <div class="tcm-muted" style="margin-top: 6px">
        定位字段不能通过 patch 修改，前端会把它折叠成
        <span class="tcm-mono">new_key</span>；改分类则折叠成
        <span class="tcm-mono">new_category</span>。跨结构移动（定位字段随分类变化，如舌诊）必须填写新键。
      </div>
      <el-alert
        v-if="editor.submitBlockedReason"
        type="warning"
        :closable="false"
        show-icon
        :title="editor.submitBlockedReason"
        style="margin-top: 8px"
      />
    </div>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">字段</span>
        <div class="tcm-toolbar">
          <el-tag size="small" effect="plain">脏字段 {{ editor.dirty.length }}</el-tag>
          <el-button size="small" :loading="editor.loading" @click="onValidate">预演校验</el-button>
          <el-button size="small" type="primary" :disabled="!canSubmit" :loading="editor.loading" @click="onSubmit">
            {{ editor.dryRun ? '预演提交' : '确认提交' }}
          </el-button>
          <el-button size="small" text @click="submode === 'create' ? startCreate() : editor.reset()">放弃改动</el-button>
        </div>
      </div>

      <RecordForm
        v-model="editor.draft"
        :fields="fields"
        :shapes="shapes"
        :category-axis="categoryAxis"
        :category="editor.category"
        :error-fields="errorFields"
        :disabled="editor.loading || (submode === 'edit' && !editor.originalKey)"
        @update:category="(v) => (editor.category = v)"
      />
    </div>

    <el-alert v-if="editor.error" type="error" :closable="false" show-icon :title="editor.error" style="margin-bottom: 12px" />
    <el-alert
      v-if="appliedNotice"
      type="success"
      :closable="false"
      show-icon
      :title="appliedNotice"
      style="margin-bottom: 12px"
    />

    <el-row :gutter="12">
      <el-col :span="12">
        <div class="tcm-card">
          <div class="tcm-card__head">
            <span class="tcm-card__title">将提交的请求体</span>
            <span class="tcm-muted tcm-mono">{{ submode === 'create' ? 'POST records' : 'PATCH records' }}</span>
          </div>
          <JsonPreview :value="previewPayload" :layout="null" max-height="320px" />
          <div class="tcm-muted" style="margin-top: 6px">
            不含 <span class="tcm-mono">_key</span> / <span class="tcm-mono">_category</span> /
            <span class="tcm-mono">category_label</span> 等后端注入的合成字段。
          </div>
        </div>
      </el-col>
      <el-col :span="12">
        <div class="tcm-card">
          <div class="tcm-card__head">
            <span class="tcm-card__title">字段级差异（{{ diffRows.length }}）</span>
            <span class="tcm-muted">变更前 → 变更后</span>
          </div>
          <el-table v-if="diffRows.length > 0" :data="diffRows" size="small" border max-height="300">
            <el-table-column prop="label" label="字段" width="130" />
            <el-table-column prop="before" label="变更前" min-width="150" show-overflow-tooltip />
            <el-table-column prop="after" label="变更后" min-width="150" show-overflow-tooltip />
          </el-table>
          <div v-else class="tcm-empty">尚未修改任何字段</div>
        </div>
      </el-col>
    </el-row>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">校验结论</span>
        <span class="tcm-muted">
          错误 {{ editor.errors.length }} · 警告 {{ editor.warnings.length }}
        </span>
      </div>

      <el-table v-if="editor.errors.length + editor.warnings.length > 0" :data="[...editor.errors, ...editor.warnings]" size="small" border>
        <el-table-column label="级别" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="row.category === 'error' ? 'danger' : 'warning'" effect="plain">
              {{ row.category === 'error' ? '错误' : '警告' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="code" label="错误码" width="170">
          <template #default="{ row }"><span class="tcm-mono">{{ row.code }}</span></template>
        </el-table-column>
        <el-table-column prop="field" label="字段" width="140">
          <template #default="{ row }"><span class="tcm-mono">{{ row.field ?? '—' }}</span></template>
        </el-table-column>
        <el-table-column prop="message" label="说明" min-width="260" />
        <el-table-column prop="hint" label="建议" min-width="240">
          <template #default="{ row }"><span class="tcm-muted">{{ row.hint ?? '—' }}</span></template>
        </el-table-column>
      </el-table>
      <div v-else-if="editor.validation || editor.updateResult || editor.createResult" class="tcm-empty tcm-empty--ok">
        校验通过 —— 无错误、无警告
      </div>
      <div v-else class="tcm-empty">尚无校验结果 —— 点击「预演校验」</div>

      <div v-if="editor.validation || editor.updateResult || editor.createResult" class="result-block">
        <el-descriptions :column="4" size="small" border>
          <el-descriptions-item label="动作">
            {{ editor.updateResult?.action ?? editor.createResult?.action ?? editor.validation?.action ?? '—' }}
          </el-descriptions-item>
          <el-descriptions-item label="唯一键">
            <span class="tcm-mono">
              {{ editor.updateResult?.key ?? editor.createResult?.key ?? editor.validation?.key ?? '—' }}
            </span>
          </el-descriptions-item>
          <el-descriptions-item label="已落盘">
            {{ (editor.updateResult?.applied ?? editor.createResult?.applied ?? editor.validation?.applied) ? '是' : '否（预演）' }}
          </el-descriptions-item>
          <el-descriptions-item label="耗时">
            {{ editor.updateResult?.elapsed_ms ?? editor.createResult?.elapsed_ms ?? editor.validation?.elapsed_ms ?? '—' }} ms
          </el-descriptions-item>
        </el-descriptions>

        <el-collapse v-if="editor.updateResult?.before" style="margin-top: 10px">
          <el-collapse-item title="变更前的完整记录" name="before">
            <JsonPreview :value="editor.updateResult.before" :layout="layout" max-height="260px" />
          </el-collapse-item>
          <el-collapse-item title="变更后的完整记录" name="after">
            <JsonPreview :value="editor.updateResult.record" :layout="layout" max-height="260px" />
          </el-collapse-item>
        </el-collapse>
      </div>

      <div class="tcm-toolbar" style="margin-top: 10px">
        <el-button size="small" @click="router.push({ name: 'query' })">去查询</el-button>
        <el-button size="small" @click="router.push({ name: 'compare' })">去对比</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.picker {
  border-top: 1px dashed var(--tcm-border);
  padding-top: 10px;
}

.result-block {
  margin-top: 12px;
}
</style>

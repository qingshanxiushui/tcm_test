/**
 * 编辑态（架构设计文档 §4.4「编辑态与脏字段」）。
 *
 * 关键约束（审查文档 P1-9）：查询结果把 `_key` / `_category` / `category_label`
 * 注入到 `record` 里，它们不是数据字段。这里在进入编辑态时**剥掉**，
 * 提交时绝不回传，否则 `_category` 会被当成真实字段写进 JSON 文件。
 */

import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'

import { createRecord, patchRecord, replaceRecord, validateRecord } from '@/api/records'
import { describeError } from '@/api/http'
import type { DatasetKey, FieldSchema, ShapeSchema } from '@/types/dataset'
import type {
  OnDuplicate,
  PatchRecordRequest,
  RecordMutationResponse,
  RecordUpdateResponse,
} from '@/types/records'
import { buildPatch, keyFieldOf, locatingFieldsOf, missingRequiredOf } from '@/utils/shape'

/** 查询结果里由后端注入的合成字段（读时忽略、写时不回传）。 */
export const SYNTHETIC_FIELDS = ['_key', '_category', 'category_label'] as const

/**
 * 字段的「空值」。
 *
 * 后端 `validator.validate_value` 按类型严格校验：`str[]` / `str[]|null` / `obj[]`
 * 必须是 `list`，`str` / `str|null` 必须是 `str`。而 `validator.is_empty` 把
 * `[]` 与 `''` 都视为「未填写」，所以数组字段的正确空值是 `[]` —— 用 `''` 初始化
 * 会直接触发 `E_INVALID_TYPE`（422）。
 */
export function blankValueOf(type: FieldSchema['type']): unknown {
  return type.includes('[]') ? [] : ''
}

/**
 * 进入编辑态所需的模块元信息（由视图从 schema 派生后传入）。
 *
 * 定位字段随结构变化（舌诊 4 个结构分别是 `type` / `region` / `type` / `name`），
 * 无法在 store 内硬编码，因此把 schema 的形状信息带进来。
 */
export interface EditorMeta {
  fields: FieldSchema[]
  shapes: ShapeSchema[]
  /** 模块的 `unique_key`，作为结构缺失时的定位字段兜底。 */
  uniqueKey: string
}

/** 剥掉合成字段，得到可直接写回的记录。 */
export function stripSynthetic(record: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(record)) {
    if ((SYNTHETIC_FIELDS as readonly string[]).includes(key)) continue
    out[key] = value
  }
  return out
}

export type EditorMode = 'create' | 'edit'

export interface DirtyEntry {
  field: string
  before: unknown
  after: unknown
}

export const useEditorStore = defineStore('editor', () => {
  const target = ref<DatasetKey | null>(null)
  const mode = ref<EditorMode>('create')
  /** 表单里选中的分类；编辑态下即「目标分类」。 */
  const category = ref<string | null>(null)
  /** 编辑态下条目的**源**分类：PATCH 用它定位记录，改分类走 `new_category`。 */
  const sourceCategory = ref<string | null>(null)
  const originalKey = ref<string | null>(null)
  const onDuplicate = ref<OnDuplicate>('error')

  /** 模块元信息（字段类型 + 结构），用于推导定位字段与空值。 */
  const meta = ref<EditorMeta | null>(null)

  /** 原始记录（编辑态的 `before`）；新增态为空对象。 */
  const original = ref<Record<string, unknown>>({})
  /** 当前表单值。 */
  const draft = ref<Record<string, unknown>>({})

  /** 源结构下的定位字段（编辑态的键所在字段）。 */
  const sourceKeyField = computed(() =>
    keyFieldOf(meta.value?.shapes ?? [], sourceCategory.value, meta.value?.uniqueKey ?? ''),
  )
  /** 目标结构下的定位字段（改分类后可能与源不同）。 */
  const destinationKeyField = computed(() =>
    keyFieldOf(meta.value?.shapes ?? [], category.value, meta.value?.uniqueKey ?? ''),
  )

  const dryRun = ref(true)
  const loading = ref(false)
  const error = ref<string | null>(null)
  const validation = ref<RecordMutationResponse | null>(null)
  const updateResult = ref<RecordUpdateResponse | null>(null)
  const createResult = ref<RecordMutationResponse | null>(null)

  const dirty = computed<DirtyEntry[]>(() => {
    // 新增态没有「变更前」，逐字段比较只会把空表单的每个字段都标成脏（`— → —`）。
    if (mode.value === 'create') return []
    const fields = new Set([...Object.keys(original.value), ...Object.keys(draft.value)])
    const out: DirtyEntry[] = []
    for (const field of fields) {
      const before = original.value[field]
      const after = draft.value[field]
      if (JSON.stringify(before ?? null) === JSON.stringify(after ?? null)) continue
      out.push({ field, before, after })
    }
    return out
  })

  const isDirty = computed(() => dirty.value.length > 0)

  /**
   * 实际提交的补丁：只含**已改动**的非定位字段。
   *
   * 后端 `update_record._locating_field_issues` 规定定位字段（`name` /
   * `formula_name` / `pattern` / `type` …）**不能**出现在 `patch` 里，改键只能走
   * `new_key`；而 `startEdit` 的 draft 是整份记录，直接回传必然 400 `E_USAGE`。
   */
  const patchDraft = computed<Record<string, unknown>>(() =>
    buildPatch(
      dirty.value,
      locatingFieldsOf(
        meta.value?.shapes ?? [],
        sourceCategory.value,
        category.value,
        meta.value?.uniqueKey ?? '',
      ),
    ),
  )

  /** 改键：draft 与 `originalKey` 的定位值不同时，它就是要提交的新键。 */
  const newKey = computed<string | null>(() => {
    if (mode.value !== 'edit' || !originalKey.value) return null
    const field = destinationKeyField.value
    if (!field) return null
    const candidate = draft.value[field]
    if (typeof candidate !== 'string' || !candidate.trim()) return null
    return candidate === originalKey.value.split('\x1f').pop() ? null : candidate.trim()
  })

  /** 改分类：目标分类与源分类不同即视为移动。 */
  const newCategory = computed<string | null>(() => {
    if (mode.value !== 'edit') return null
    if (category.value === sourceCategory.value) return null
    return category.value
  })

  const willMove = computed(() => newCategory.value !== null)

  const submitBlockedReason = computed<string | null>(() => {
    if (mode.value !== 'edit') return null
    const changed = sourceKeyField.value !== destinationKeyField.value
    if (changed && !newKey.value) {
      return `移动到「${category.value ?? '—'}」后定位字段由 ${sourceKeyField.value} 变为 ${destinationKeyField.value}，请先填写新键`
    }
    if (willMove.value) {
      const missing = missingRequiredOf(meta.value?.shapes ?? [], category.value, draft.value)
      if (missing.length > 0) {
        return `「${category.value ?? '—'}」结构还缺必填字段：${missing.join('、')}`
      }
    }
    return null
  })

  // 表单内容一旦变化，上一次提交/校验的失败提示就已失效，必须清掉，
  // 否则用户改完键或分类后仍会看到旧的 E_DUP_KEY / E_USAGE 残留。
  watch(
    () => JSON.stringify([draft.value, category.value, newKey.value, newCategory.value]),
    () => {
      error.value = null
    },
  )

  const errors = computed(() =>
    [
      ...(validation.value?.issues ?? []),
      ...(updateResult.value?.issues ?? []),
      ...(createResult.value?.issues ?? []),
    ].filter((issue) => issue.category === 'error'),
  )

  const warnings = computed(() =>
    [
      ...(validation.value?.warnings ?? []),
      ...(updateResult.value?.warnings ?? []),
      ...(createResult.value?.warnings ?? []),
    ].filter((issue) => issue.category === 'warning'),
  )

  function reset(): void {
    original.value = {}
    draft.value = {}
    originalKey.value = null
    category.value = null
    sourceCategory.value = null
    mode.value = 'create'
    onDuplicate.value = 'error'
    validation.value = null
    updateResult.value = null
    createResult.value = null
    error.value = null
  }

  /**
   * 进入新增态：按 schema 的**字段类型**初始化空值。
   *
   * 数组字段必须初始化为 `[]`：后端 `validate_value` 对 `str[]` / `obj[]` 要求
   * `list`，用 `''` 会直接 422 `E_INVALID_TYPE`。
   */
  function startCreate(next: DatasetKey, nextMeta: EditorMeta, defaultCategory: string | null): void {
    reset()
    target.value = next
    meta.value = nextMeta
    mode.value = 'create'
    category.value = defaultCategory
    const blank: Record<string, unknown> = {}
    for (const field of nextMeta.fields) {
      if (field.name === '_category') continue
      blank[field.name] = blankValueOf(field.type)
    }
    draft.value = blank
  }

  /** 进入编辑态：剥掉合成字段，并记住源分类用于定位。 */
  function startEdit(
    next: DatasetKey,
    nextMeta: EditorMeta,
    key: string,
    record: Record<string, unknown>,
    recordCategory: string | null,
  ): void {
    reset()
    target.value = next
    meta.value = nextMeta
    mode.value = 'edit'
    originalKey.value = key
    category.value = recordCategory
    sourceCategory.value = recordCategory
    const clean = stripSynthetic(record)
    original.value = clean
    draft.value = JSON.parse(JSON.stringify(clean)) as Record<string, unknown>
  }

  /** 把查询结果里选中的条目载入编辑态。 */
  function loadItem(
    next: DatasetKey,
    nextMeta: EditorMeta,
    item: { key: string; category: string | null; record: Record<string, unknown> },
  ): void {
    startEdit(next, nextMeta, item.key, item.record, item.category)
  }

  /**
   * 「预演校验」。
   *
   * - 新增态：走 `records:validate`（等价于 dry-run 的新增，含重复键检查）；
   * - 编辑态：必须走 **dry-run 的 PATCH**，不能用新增校验 —— 否则条目自身会被
   *   判成 `E_DUP_KEY`。无改动时后端拒绝空补丁，这里提前给出提示。
   */
  async function runValidate(): Promise<RecordMutationResponse | null> {
    if (!target.value) return null
    // 清掉上一次的结论，避免本轮失败时仍显示陈旧的「校验通过」
    validation.value = null
    updateResult.value = null
    createResult.value = null
    error.value = null
    if (mode.value === 'edit') {
      if (Object.keys(patchDraft.value).length === 0 && !willMove.value) {
        error.value = '尚未修改任何字段，无需校验'
        return null
      }
      loading.value = true
      error.value = null
      try {
        const body: PatchRecordRequest = {
          patch: patchDraft.value,
          category: sourceCategory.value,
          dry_run: true,
        }
        if (newKey.value) body.new_key = newKey.value
        if (newCategory.value) body.new_category = newCategory.value
        updateResult.value = await patchRecord(target.value, originalKey.value as string, body)
        return null
      } catch (cause) {
        error.value = describeError(cause)
        return null
      } finally {
        loading.value = false
      }
    }
    loading.value = true
    error.value = null
    try {
      validation.value = await validateRecord(target.value, {
        record: draft.value,
        category: category.value,
        on_duplicate: onDuplicate.value,
      })
      return validation.value
    } catch (cause) {
      error.value = describeError(cause)
      validation.value = null
      return null
    } finally {
      loading.value = false
    }
  }

  async function submitCreate(): Promise<RecordMutationResponse | null> {
    if (!target.value) return null
    loading.value = true
    error.value = null
    createResult.value = null
    try {
      createResult.value = await createRecord(target.value, {
        record: draft.value,
        category: category.value,
        on_duplicate: onDuplicate.value,
        dry_run: dryRun.value,
      })
      return createResult.value
    } catch (cause) {
      error.value = describeError(cause)
      return null
    } finally {
      loading.value = false
    }
  }

  async function submitUpdate(replace = false): Promise<RecordUpdateResponse | null> {
    if (!target.value || !originalKey.value) return null
    loading.value = true
    error.value = null
    updateResult.value = null
    try {
      // PUT 整体替换：patch 必须含全部必填字段，此时回传整份 draft。
      // PATCH 局部更新：只回传改动的非定位字段（定位字段由 new_key 表达）。
      const body: PatchRecordRequest = {
        patch: replace ? stripSynthetic(draft.value) : patchDraft.value,
        category: sourceCategory.value,
        replace,
        dry_run: dryRun.value,
      }
      if (newKey.value) body.new_key = newKey.value
      if (newCategory.value) body.new_category = newCategory.value
      updateResult.value = replace
        ? await replaceRecord(target.value, originalKey.value, body)
        : await patchRecord(target.value, originalKey.value, body)
      return updateResult.value
    } catch (cause) {
      error.value = describeError(cause)
      return null
    } finally {
      loading.value = false
    }
  }

  return {
    target,
    mode,
    category,
    sourceCategory,
    meta,
    originalKey,
    onDuplicate,
    original,
    draft,
    dryRun,
    loading,
    error,
    validation,
    updateResult,
    createResult,
    dirty,
    isDirty,
    patchDraft,
    newKey,
    newCategory,
    willMove,
    submitBlockedReason,
    sourceKeyField,
    destinationKeyField,
    errors,
    warnings,
    reset,
    startCreate,
    startEdit,
    loadItem,
    runValidate,
    submitCreate,
    submitUpdate,
  }
})

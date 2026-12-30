/**
 * 数据集状态：模块清单 + schema 缓存 + 数据集概览（架构设计文档 §4.4）。
 *
 * 缓存策略：
 * - `modules` / `datasets` 每次进入应用拉一次，`refresh()` 强制重取；
 * - `schema` 按模块缓存，同一会话内不重复请求（schema 只随后端代码变化）；
 * - 当前选中的模块持久化到 `localStorage`，刷新页面后停在原模块。
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { fetchDatasets, fetchModules, fetchSchema } from '@/api/datasets'
import type {
  DatasetKey,
  DatasetListResponse,
  DatasetSummary,
  ModuleListResponse,
  ModuleSummary,
  OperatorCatalog,
  SchemaCatalog,
} from '@/types/dataset'
import { describeError } from '@/api/http'

const STORAGE_KEY = 'tcm.current-target'

const FALLBACK_OPERATORS: OperatorCatalog = {
  operators: ['eq', 'ne', 'contains', 'startsWith', 'endsWith', 'in', 'exists', 'gt', 'lt'],
  numeric: ['gt', 'lt'],
  nullary: ['exists'],
  logic: ['AND', 'OR', 'NOT'],
}

function readStoredTarget(): DatasetKey | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY)
    return value ? (value as DatasetKey) : null
  } catch {
    return null
  }
}

export const useDatasetStore = defineStore('dataset', () => {
  const modules = ref<ModuleSummary[]>([])
  const operators = ref<OperatorCatalog>(FALLBACK_OPERATORS)
  const datasets = ref<DatasetSummary[]>([])
  const indexStatus = ref<DatasetListResponse['index'] | null>(null)

  const schemas = ref<Partial<Record<DatasetKey, SchemaCatalog>>>({})
  const schemaLoading = ref<Partial<Record<DatasetKey, boolean>>>({})

  const currentTarget = ref<DatasetKey | null>(readStoredTarget())
  const loading = ref(false)
  const error = ref<string | null>(null)
  const loadedAt = ref<number | null>(null)

  const currentModule = computed<ModuleSummary | null>(
    () => modules.value.find((item) => item.target === currentTarget.value) ?? null,
  )
  const currentSchema = computed<SchemaCatalog | null>(() =>
    currentTarget.value ? (schemas.value[currentTarget.value] ?? null) : null,
  )
  const currentDataset = computed<DatasetSummary | null>(
    () => datasets.value.find((item) => item.target === currentTarget.value) ?? null,
  )

  /** 模块按后端给出的 `priority` 排序（medicine → pulse → tongue → pattern → formula）。 */
  const orderedModules = computed(() =>
    [...modules.value].sort((a, b) => a.priority - b.priority),
  )

  function setTarget(target: DatasetKey): void {
    currentTarget.value = target
    try {
      localStorage.setItem(STORAGE_KEY, target)
    } catch {
      // 隐私模式下 localStorage 不可写；退化为仅内存状态。
    }
  }

  async function loadModules(force = false): Promise<void> {
    if (modules.value.length > 0 && !force) return
    const response: ModuleListResponse = await fetchModules()
    modules.value = response.items
    operators.value = response.operators ?? FALLBACK_OPERATORS
    if (!currentTarget.value && response.items.length > 0) {
      setTarget([...response.items].sort((a, b) => a.priority - b.priority)[0].target)
    }
    loadedAt.value = Date.now()
  }

  async function loadDatasets(force = false): Promise<void> {
    if (datasets.value.length > 0 && !force) return
    const response = await fetchDatasets()
    datasets.value = response.items
    indexStatus.value = response.index
  }

  /** 首屏统一入口：并发拉模块与概览，任一失败都写进 `error`。 */
  async function bootstrap(force = false): Promise<void> {
    loading.value = true
    error.value = null
    try {
      await Promise.all([loadModules(force), loadDatasets(force)])
      if (currentTarget.value) await ensureSchema(currentTarget.value)
    } catch (cause) {
      error.value = describeError(cause)
    } finally {
      loading.value = false
    }
  }

  async function ensureSchema(target: DatasetKey, force = false): Promise<SchemaCatalog> {
    const cached = schemas.value[target]
    if (cached && !force) return cached
    if (schemaLoading.value[target]) {
      // 并发调用等待同一次请求结束。
      while (schemaLoading.value[target]) await new Promise((r) => setTimeout(r, 50))
      if (schemas.value[target]) return schemas.value[target]
    }
    schemaLoading.value = { ...schemaLoading.value, [target]: true }
    try {
      const schema = await fetchSchema(target)
      schemas.value = { ...schemas.value, [target]: schema }
      return schema
    } finally {
      schemaLoading.value = { ...schemaLoading.value, [target]: false }
    }
  }

  return {
    modules,
    orderedModules,
    operators,
    datasets,
    indexStatus,
    schemas,
    schemaLoading,
    currentTarget,
    currentModule,
    currentSchema,
    currentDataset,
    loading,
    error,
    loadedAt,
    setTarget,
    loadModules,
    loadDatasets,
    bootstrap,
    ensureSchema,
  }
})

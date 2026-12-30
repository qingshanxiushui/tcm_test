/**
 * 查询状态（架构设计文档 §4.4「查询页」）。
 *
 * 只保存「用户意图」（条件树 / 排序 / 分页 / 投影），副作用（防抖、取消、并发）
 * 交给 `composables/useQueryRunner`，视图只读这里的状态。
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import type { GroupCondition, Order, QueryItem } from '@/types/query'
import type { DatasetKey } from '@/types/dataset'
import { countNodes } from '@/utils/condition'

/** 后端上限（`api/schemas/query.py: MAX_CONDITION_NODES`）。 */
export const MAX_CONDITION_NODES = 512

export const useQueryStore = defineStore('query', () => {
  const target = ref<DatasetKey | null>(null)
  /** 顶层 `AND` 分组；`null` 表示无条件（全量）。 */
  const tree = ref<GroupCondition | null>(null)
  const fields = ref<string[]>([])
  const orderBy = ref<string | null>(null)
  const order = ref<Order>('asc')
  const page = ref(1)
  const pageSize = ref(20)
  /** 大小写 / 全半角宽松匹配。 */
  const loose = ref(false)

  const items = ref<QueryItem[]>([])
  const hits = ref(0)
  const pages = ref(0)
  const truncated = ref(false)
  const elapsedMs = ref(0)
  const warnings = ref<string[]>([])
  const indexUsed = ref(false)
  const responseFields = ref<string[]>([])

  const running = ref(false)
  const error = ref<string | null>(null)
  /** 最近一次成功响应的服务端回显（便于核对「实际生效的条件」）。 */
  const echoedTree = ref<unknown>(null)

  const nodeCount = computed(() => countNodes(tree.value))
  const tooComplex = computed(() => nodeCount.value > MAX_CONDITION_NODES)
  const hasResult = computed(() => elapsedMs.value > 0 || items.value.length > 0 || hits.value > 0)

  function resetResult(): void {
    items.value = []
    hits.value = 0
    pages.value = 0
    truncated.value = false
    elapsedMs.value = 0
    warnings.value = []
    indexUsed.value = false
    responseFields.value = []
    echoedTree.value = null
  }

  /** 切换模块时清空条件与结果（字段集合完全不同，保留条件没有意义）。 */
  function switchTarget(next: DatasetKey): void {
    if (target.value === next) return
    target.value = next
    tree.value = null
    fields.value = []
    orderBy.value = null
    order.value = 'asc'
    page.value = 1
    error.value = null
    resetResult()
  }

  function setPage(next: number): void {
    page.value = Math.max(1, next)
  }

  return {
    target,
    tree,
    fields,
    orderBy,
    order,
    page,
    pageSize,
    loose,
    items,
    hits,
    pages,
    truncated,
    elapsedMs,
    warnings,
    indexUsed,
    responseFields,
    running,
    error,
    echoedTree,
    nodeCount,
    tooComplex,
    hasResult,
    resetResult,
    switchTarget,
    setPage,
  }
})

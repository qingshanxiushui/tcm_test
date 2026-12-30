/**
 * 查询执行器（架构设计文档 §4.5「查询反馈」）。
 *
 * 三条硬约束：
 * 1. **300 ms 防抖**：连续改动条件只发最后一次；
 * 2. **取消上一次请求**：`AbortController`，避免旧响应覆盖新结果；
 * 3. **服务端分页**：前端只持有当前页，绝不下全量再本地过滤（§4.4 的重要提示）。
 */

import { onScopeDispose, ref } from 'vue'

import { describeError, runQuery } from '@/api'
import { useQueryStore } from '@/stores/query'
import type { QueryRequest } from '@/types/query'

export const QUERY_DEBOUNCE_MS = 300

export interface UseQueryRunner {
  /** 防抖执行（默认 300 ms）；`resetPage` 时回到第 1 页。 */
  schedule: (options?: { immediate?: boolean; resetPage?: boolean }) => void
  /** 跳过防抖立即执行（翻页、手动刷新用）。 */
  runNow: () => Promise<void>
  cancel: () => void
  clear: () => void
}

export function useQueryRunner(): UseQueryRunner {
  const store = useQueryStore()
  const pending = ref(0)
  let timer: ReturnType<typeof setTimeout> | null = null
  let controller: AbortController | null = null

  function cancel(): void {
    if (controller) {
      controller.abort()
      controller = null
    }
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function buildRequest(): QueryRequest | null {
    if (!store.target) return null
    return {
      target: store.target,
      tree: store.tree,
      fields: store.fields.length > 0 ? store.fields : null,
      order_by: store.orderBy,
      order: store.order,
      page: store.page,
      page_size: store.pageSize,
      loose: store.loose,
    }
  }

  async function execute(): Promise<void> {
    const request = buildRequest()
    if (!request) return
    if (store.tooComplex) {
      store.error = `条件节点过多（${store.nodeCount}），后端上限 512`
      return
    }

    cancel()
    const local = new AbortController()
    controller = local
    const token = ++pending.value

    store.running = true
    store.error = null
    try {
      const response = await runQuery(request, local.signal)
      // 已被更新的请求取代：丢弃这次结果。
      if (token !== pending.value) return
      store.items = response.items
      store.hits = response.hits
      store.pages = response.pages
      store.truncated = response.truncated
      store.elapsedMs = response.elapsed_ms
      store.warnings = response.warnings
      store.indexUsed = response.index_used
      store.responseFields = response.fields
      store.echoedTree = response.tree
      // 后端把页码钳制在 [1, pages]；同步回本地，避免页码显示与实际不符。
      if (response.pages > 0 && response.page !== store.page) store.page = response.page
    } catch (cause) {
      if (token !== pending.value) return
      if (isCancellation(cause)) return
      store.error = describeError(cause)
      store.resetResult()
    } finally {
      if (token === pending.value) store.running = false
    }
  }

  /** 防抖入口：`resetPage` 时回到第 1 页（条件变化必须回第一页）。 */
  function schedule(options: { immediate?: boolean; resetPage?: boolean } = {}): void {
    if (options.resetPage) store.page = 1
    if (timer !== null) clearTimeout(timer)
    if (options.immediate) {
      timer = null
      void execute()
      return
    }
    timer = setTimeout(() => {
      timer = null
      void execute()
    }, QUERY_DEBOUNCE_MS)
  }

  function clear(): void {
    cancel()
    store.resetResult()
    store.error = null
  }

  onScopeDispose(cancel)

  return { schedule, runNow: execute, cancel, clear }
}

function isCancellation(cause: unknown): boolean {
  if (!cause || typeof cause !== 'object') return false
  const code = (cause as { code?: unknown }).code
  return code === 'E_CANCELLED'
}

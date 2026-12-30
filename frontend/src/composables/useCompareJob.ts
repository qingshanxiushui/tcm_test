/**
 * 批量对比任务订阅（架构设计文档 §4.5；审查文档 P1-8）。
 *
 * 后端 SSE 的每个任务只有**一个**全局 Queue，多个订阅者会竞争消费（P1-8）。
 * 因此这里把 SSE 当「加速器」而不是「唯一通道」：
 * - 有 `EventSource` 时订阅进度；
 * - 同时启动轮询兜底（`POLL_MS`），任何一条通道拿到终态就收束；
 * - 断线 / 代理缓冲导致事件丢失时，轮询仍能拿到 `result`。
 */

import { onScopeDispose, ref, watch, type Ref } from 'vue'

import { cancelJob, getJob, jobEventsUrl } from '@/api'
import type { CompareJobDetail, CompareJobSummary } from '@/types/compare'

export const POLL_MS = 1500
const MAX_POLLS = 1200

export interface UseCompareJob {
  job: Ref<CompareJobDetail | null>
  progress: Ref<number>
  status: Ref<CompareJobSummary['status'] | null>
  connected: Ref<boolean>
  start: (jobId: string) => void
  stop: () => void
  cancel: () => Promise<void>
}

function merge(base: CompareJobDetail | null, patch: Record<string, unknown>): CompareJobDetail {
  return { ...(base ?? ({} as CompareJobDetail)), ...patch } as CompareJobDetail
}

export function useCompareJob(onFinished?: (job: CompareJobDetail) => void): UseCompareJob {
  const job = ref<CompareJobDetail | null>(null)
  const progress = ref(0)
  const status = ref<CompareJobSummary['status'] | null>(null)
  const connected = ref(false)

  let source: EventSource | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let polls = 0
  let activeId: string | null = null

  function isTerminal(next: CompareJobSummary['status'] | null | undefined): boolean {
    return next === 'done' || next === 'error' || next === 'cancelled'
  }

  function settle(detail: CompareJobDetail): void {
    job.value = detail
    status.value = detail.status
    progress.value = detail.progress
    if (isTerminal(detail.status)) {
      stop()
      onFinished?.(detail)
    }
  }

  function applyPatch(patch: Record<string, unknown>): void {
    const merged = merge(job.value, patch)
    job.value = merged
    if (typeof merged.progress === 'number') progress.value = merged.progress
    if (merged.status) status.value = merged.status
    if (isTerminal(merged.status)) {
      stop()
      onFinished?.(merged)
    }
  }

  function closeSource(): void {
    if (source) {
      source.close()
      source = null
    }
    connected.value = false
  }

  function stop(): void {
    closeSource()
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function schedulePoll(): void {
    if (timer !== null) clearTimeout(timer)
    timer = setTimeout(poll, POLL_MS)
  }

  async function poll(): Promise<void> {
    if (!activeId) return
    if (status.value && isTerminal(status.value)) return
    if (polls++ > MAX_POLLS) {
      stop()
      return
    }
    try {
      const detail = await getJob(activeId)
      settle(detail)
      if (!isTerminal(detail.status)) schedulePoll()
    } catch {
      // 单次轮询失败（网络抖动 / 任务被 TTL 回收）不应终止整体流程。
      schedulePoll()
    }
  }

  function attach(jobId: string): void {
    closeSource()
    if (typeof EventSource === 'undefined') return
    try {
      const es = new EventSource(jobEventsUrl(jobId))
      source = es
      es.onopen = () => {
        connected.value = true
      }
      const handle = (name: string) => (event: MessageEvent<string>) => {
        if (jobId !== activeId) return
        let data: Record<string, unknown> = {}
        try {
          data = JSON.parse(event.data) as Record<string, unknown>
        } catch {
          return
        }
        if (name === 'ping') return
        applyPatch(data)
      }
      es.addEventListener('snapshot', handle('snapshot') as EventListener)
      es.addEventListener('progress', handle('progress') as EventListener)
      es.addEventListener('done', handle('done') as EventListener)
      es.addEventListener('error', handle('error') as EventListener)
      es.onerror = () => {
        // SSE 断开会自动重连；但若已被服务端收束，轮询会补上终态。
        connected.value = false
      }
    } catch {
      connected.value = false
    }
  }

  function start(jobId: string): void {
    stop()
    activeId = jobId
    polls = 0
    progress.value = 0
    status.value = 'running'
    job.value = null
    attach(jobId)
    schedulePoll()
  }

  async function cancel(): Promise<void> {
    if (!activeId) return
    try {
      const detail = await cancelJob(activeId)
      settle(detail)
    } finally {
      stop()
    }
  }

  watch(
    () => activeId,
    (value) => {
      if (!value) stop()
    },
  )

  onScopeDispose(stop)

  return { job, progress, status, connected, start, stop, cancel }
}

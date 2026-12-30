/**
 * Axios 实例与错误归一化（架构设计文档 §4.1「接口层」）。
 *
 * 三条约定：
 * 1. `baseURL` 固定 `/api`，开发期由 Vite 代理到后端（`vite.config.ts`）；
 * 2. 任何失败（网络 / HTTP 状态 / 业务错误码）都收敛成 `ApiError`，调用方只处理一种形状；
 * 3. `X-Request-ID` 由后端 `RequestIdMiddleware` 生成并回写，响应拦截器把它带进
 *    `ApiError.requestId`，便于用户报障时定位。
 */

import axios, {
  type AxiosError,
  type AxiosInstance,
  type AxiosRequestConfig,
  type InternalAxiosRequestConfig,
} from 'axios'

import { ApiError } from '@/types/error'
import type { ApiErrorBody } from '@/types/error'

/** 后端返回的请求追踪头（`api/deps.py: REQUEST_ID_HEADER`）。 */
export const REQUEST_ID_HEADER = 'X-Request-ID'

/**
 * 超时策略：读接口默认 30 s；写接口与体检 / 索引重建可能跑到分钟级，
 * 调用处按需覆盖（方剂 24 968 条写一次要重写 35 MB 文件）。
 */
export const DEFAULT_TIMEOUT_MS = 30_000
export const LONG_TIMEOUT_MS = 10 * 60_000

let lastRequestId: string | null = null

/** 最近一次响应（含失败）的 `X-Request-ID`，供页脚展示。 */
export function getLastRequestId(): string | null {
  return lastRequestId
}

function pickRequestId(headers: unknown): string | undefined {
  if (!headers || typeof headers !== 'object') return undefined
  const bag = headers as Record<string, unknown>
  const value = bag[REQUEST_ID_HEADER] ?? bag[REQUEST_ID_HEADER.toLowerCase()]
  return typeof value === 'string' && value ? value : undefined
}

function normalize(error: AxiosError): ApiError {
  if (error.code === 'ERR_CANCELED') {
    return new ApiError(0, { code: 'E_CANCELLED', message: '请求已取消' })
  }

  const response = error.response
  if (!response) {
    return new ApiError(0, {
      code: 'E_IO',
      message: '无法连接后端服务',
      hint: `请确认 uvicorn 已在 ${import.meta.env.VITE_BACKEND_HINT ?? 'http://127.0.0.1:8000'} 启动`,
    })
  }

  const requestId = pickRequestId(response.headers) ?? lastRequestId ?? undefined
  const data = response.data

  if (data && typeof data === 'object' && 'code' in data) {
    const body = data as ApiErrorBody
    return new ApiError(response.status, { ...body, request_id: body.request_id ?? requestId })
  }

  return new ApiError(response.status, {
    code: response.status === 404 ? 'E_NOT_FOUND' : 'E_INTERNAL',
    message: typeof data === 'string' && data ? data : `请求失败（HTTP ${response.status}）`,
    request_id: requestId,
  })
}

export const http: AxiosInstance = axios.create({
  baseURL: '/api',
  timeout: DEFAULT_TIMEOUT_MS,
  headers: { 'Content-Type': 'application/json; charset=utf-8' },
})

http.interceptors.request.use((config: InternalAxiosRequestConfig) => {
  // 显式串行化：后端有文件锁，并发写会互相阻塞，这里只做标记，便于排查。
  config.headers.set('Accept', 'application/json')
  return config
})

http.interceptors.response.use(
  (response) => {
    const id = pickRequestId(response.headers)
    if (id) lastRequestId = id
    return response
  },
  (error: AxiosError) => Promise.reject(normalize(error)),
)

/** 取 JSON 响应体。 */
export async function getJson<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
  const response = await http.get<T>(url, config)
  return response.data
}

/** POST 并取 JSON 响应体。 */
export async function postJson<T>(
  url: string,
  body?: unknown,
  config?: AxiosRequestConfig,
): Promise<T> {
  const response = await http.post<T>(url, body ?? {}, config)
  return response.data
}

/** PATCH 并取 JSON 响应体。 */
export async function patchJson<T>(
  url: string,
  body?: unknown,
  config?: AxiosRequestConfig,
): Promise<T> {
  const response = await http.patch<T>(url, body ?? {}, config)
  return response.data
}

/** PUT 并取 JSON 响应体。 */
export async function putJson<T>(
  url: string,
  body?: unknown,
  config?: AxiosRequestConfig,
): Promise<T> {
  const response = await http.put<T>(url, body ?? {}, config)
  return response.data
}

/**
 * 下载二进制响应（导出 / 备份）。
 *
 * 用 `blob` 直接落盘而不是先在内存里拼字符串：方剂导出可能上百 MB。
 */
export async function downloadFile(
  url: string,
  body: unknown,
  fallbackName: string,
): Promise<void> {
  const response = await http.post(url, body ?? {}, {
    responseType: 'blob',
    timeout: LONG_TIMEOUT_MS,
  })
  const disposition = String(response.headers['content-disposition'] ?? '')
  const matched = /filename="?([^";]+)"?/.exec(disposition)
  const name = matched ? decodeURIComponent(matched[1]) : fallbackName
  const blobUrl = URL.createObjectURL(response.data as Blob)
  const anchor = document.createElement('a')
  anchor.href = blobUrl
  anchor.download = name
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(blobUrl)
}

/** 把任意异常转成可展示的一行文本。 */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) return error.display
  if (error instanceof Error) return error.message
  return String(error)
}

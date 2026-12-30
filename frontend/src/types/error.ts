/**
 * 统一错误体与错误码（需求文档 §5.2、`backend/app/api/errors.py`）。
 *
 * 后端把 Pydantic 的形状错误也统一成 `E_USAGE`（400），因此前端只需按 `code`
 * 分支，不用同时处理 422 与 400 两套形状。
 */

/** 领域层已定义的错误码（`domain/errors.py` 的 `HTTP_STATUS` 键）。 */
export type ErrorCode =
  | 'E_DUP_KEY'
  | 'E_MISSING_FIELD'
  | 'E_INVALID_ENUM'
  | 'E_INVALID_TYPE'
  | 'E_NOT_FOUND'
  | 'E_WRITE_FAILED'
  | 'E_PARSE_FAILED'
  | 'E_USAGE'
  | 'E_QUERY_SYNTAX'
  | 'E_IO'
  | 'W_ENUM_UNKNOWN'
  | 'W_INDEX_STALE'
  | 'W_TRUNCATED'
  | 'W_USAGE'
  /** 接口层补充（`api/errors.py` 自定，不在 §5.2 错误码表内）。 */
  | 'E_INTERNAL'
  | 'E_CANCELLED'

/** 统一的错误响应体（7 个槽位，字段可缺省）。 */
export interface ApiErrorBody {
  status: 'error'
  code: ErrorCode | string
  message: string
  target?: string
  field?: string
  value?: unknown
  hint?: string
  request_id?: string
  /** `RequestValidationError` 归一化后的明细（最多 10 条）。 */
  errors?: { loc: string[]; msg: string; type: string }[]
}

/** 前端抛出的归一化错误：任何失败路径都收敛到这一形状。 */
export class ApiError extends Error {
  readonly code: ErrorCode | string
  readonly status: number
  readonly target?: string
  readonly field?: string
  readonly value?: unknown
  readonly hint?: string
  readonly requestId?: string
  readonly details?: { loc: string[]; msg: string; type: string }[]

  constructor(status: number, body: Partial<ApiErrorBody>) {
    super(body.message ?? `请求失败（HTTP ${status}）`)
    this.name = 'ApiError'
    this.status = status
    this.code = body.code ?? 'E_INTERNAL'
    this.target = body.target
    this.field = body.field
    this.value = body.value
    this.hint = body.hint
    this.requestId = body.request_id
    this.details = body.errors
  }

  /** 面向用户的一行摘要：`[错误码] 消息（hint）`。 */
  get display(): string {
    const head = `[${this.code}] ${this.message}`
    return this.hint ? `${head} —— ${this.hint}` : head
  }
}

/** 是否为「可重试」的失败（网络层或 5xx）。 */
export function isRetryable(error: unknown): boolean {
  if (error instanceof ApiError) return error.status >= 500 || error.status === 0
  return true
}

/**
 * 类型层的统一出口。
 *
 * 只做转出，不含运行时代码（`ApiError` 是唯一的例外：它需要构造函数才能
 * 让接口层把任意失败收敛成同一形状）。
 */

export type * from './dataset'
export type * from './query'
export type * from './compare'
export type * from './records'
export type { ApiErrorBody, ErrorCode } from './error'
export { ApiError, isRetryable } from './error'

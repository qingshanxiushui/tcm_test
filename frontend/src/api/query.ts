/**
 * 查询接口（`POST /api/query`、`POST /api/query/count`）。
 *
 * 只发送 `tree`：后端在 `tree` 存在时会静默忽略 `filters`（审查文档 P0-3），
 * 混用两种写法会得到「条件看起来生效了但实际没生效」的结果。
 */

import type { QueryCountResponse, QueryRequest, QueryResponse } from '@/types/query'
import { postJson } from './http'

/** 去掉 `undefined` 与空树，避免把无意义字段发给后端。 */
function normalize(request: QueryRequest): QueryRequest {
  const tree = request.tree && request.tree.children.length > 0 ? request.tree : null
  return { ...request, tree }
}

/** 多条件查询（含排序 / 分页 / 字段投影）。 */
export function runQuery(request: QueryRequest, signal?: AbortSignal): Promise<QueryResponse> {
  return postJson<QueryResponse>('/query', normalize(request), { signal })
}

/** 只取命中条数（请求体同形，响应不含 `items`）。 */
export function countQuery(
  request: QueryRequest,
  signal?: AbortSignal,
): Promise<QueryCountResponse> {
  return postJson<QueryCountResponse>('/query/count', normalize(request), { signal })
}

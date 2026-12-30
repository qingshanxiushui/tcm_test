import { describe, expect, it } from 'vitest'

import { ApiError, isRetryable } from '@/types/error'

describe('ApiError', () => {
  it('缺省消息时给出 HTTP 状态摘要', () => {
    const error = new ApiError(500, {})
    expect(error.message).toBe('请求失败（HTTP 500）')
    expect(error.code).toBe('E_INTERNAL')
    expect(error.name).toBe('ApiError')
  })

  it('保留后端的全部字段槽位', () => {
    const error = new ApiError(404, {
      code: 'E_NOT_FOUND',
      message: '未找到条目',
      target: 'pulse',
      field: '名称',
      value: '浮脉',
      hint: '先确认唯一键',
      request_id: 'req-1',
    })
    expect(error.code).toBe('E_NOT_FOUND')
    expect(error.status).toBe(404)
    expect(error.target).toBe('pulse')
    expect(error.field).toBe('名称')
    expect(error.value).toBe('浮脉')
    expect(error.hint).toBe('先确认唯一键')
    expect(error.requestId).toBe('req-1')
  })

  it('display 为「[码] 消息」，有 hint 时追加', () => {
    expect(new ApiError(400, { code: 'E_USAGE', message: '参数错误' }).display).toBe('[E_USAGE] 参数错误')
    expect(
      new ApiError(400, { code: 'E_USAGE', message: '参数错误', hint: '检查 tree' }).display,
    ).toBe('[E_USAGE] 参数错误 —— 检查 tree')
  })

  it('details 承接 Pydantic 明细', () => {
    const error = new ApiError(400, {
      code: 'E_USAGE',
      message: '参数错误',
      errors: [{ loc: ['body', 'target'], msg: '必填', type: 'missing' }],
    })
    expect(error.details).toHaveLength(1)
    expect(error.details?.[0]?.loc).toEqual(['body', 'target'])
  })
})

describe('isRetryable', () => {
  it('5xx 与网络中断（status 0）可重试', () => {
    expect(isRetryable(new ApiError(500, {}))).toBe(true)
    expect(isRetryable(new ApiError(503, {}))).toBe(true)
    expect(isRetryable(new ApiError(0, {}))).toBe(true)
  })

  it('4xx 与业务冲突不重试', () => {
    expect(isRetryable(new ApiError(400, { code: 'E_USAGE' }))).toBe(false)
    expect(isRetryable(new ApiError(404, { code: 'E_NOT_FOUND' }))).toBe(false)
    expect(isRetryable(new ApiError(409, { code: 'E_DUP_KEY' }))).toBe(false)
  })

  it('非 ApiError 的未知异常按可重试处理', () => {
    expect(isRetryable(new Error('socket hang up'))).toBe(true)
    expect(isRetryable('boom')).toBe(true)
  })
})

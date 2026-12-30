import { describe, expect, it } from 'vitest'

import { formatBytes, formatMs, formatPercent, formatTime, formatValue, isEmptyValue } from '@/utils/format'

describe('formatBytes', () => {
  it('空值显示为破折号', () => {
    expect(formatBytes(null)).toBe('—')
    expect(formatBytes(undefined)).toBe('—')
    expect(formatBytes(Number.NaN)).toBe('—')
  })

  it('按量级切换单位', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(2048)).toBe('2.0 KB')
    expect(formatBytes(5 * 1024 * 1024)).toBe('5.0 MB')
    expect(formatBytes(3 * 1024 * 1024 * 1024)).toBe('3.00 GB')
  })
})

describe('formatMs', () => {
  it('空值显示为破折号', () => {
    expect(formatMs(null)).toBe('—')
  })

  it('1 秒以下用毫秒，以上用秒', () => {
    expect(formatMs(0)).toBe('0 ms')
    expect(formatMs(12.4)).toBe('12 ms')
    expect(formatMs(999)).toBe('999 ms')
    expect(formatMs(1500)).toBe('1.50 s')
  })
})

describe('formatTime', () => {
  it('空值显示为破折号', () => {
    expect(formatTime(null)).toBe('—')
    expect(formatTime('')).toBe('—')
  })

  it('无法解析时原样返回', () => {
    expect(formatTime('not-a-date')).toBe('not-a-date')
  })

  it('本地时间格式为 YYYY-MM-DD HH:mm:ss', () => {
    const text = formatTime(new Date(2024, 0, 2, 3, 4, 5).toISOString())
    expect(text).toBe('2024-01-02 03:04:05')
  })
})

describe('formatPercent', () => {
  it('空值显示为破折号', () => {
    expect(formatPercent(null)).toBe('—')
  })

  it('0~1 转百分比，可指定小数位', () => {
    expect(formatPercent(0)).toBe('0.0%')
    expect(formatPercent(0.5)).toBe('50.0%')
    expect(formatPercent(0.1234, 2)).toBe('12.34%')
    expect(formatPercent(1)).toBe('100.0%')
  })
})

describe('formatValue', () => {
  it('空值统一显示为破折号', () => {
    expect(formatValue(null)).toBe('—')
    expect(formatValue(undefined)).toBe('—')
    expect(formatValue('')).toBe('—')
  })

  it('空数组单独标记', () => {
    expect(formatValue([])).toBe('（空）')
  })

  it('数组用顿号连接', () => {
    expect(formatValue(['浮', '数'])).toBe('浮、数')
  })

  it('对象用紧凑 JSON', () => {
    expect(formatValue({ a: 1 })).toBe('{"a":1}')
  })

  it('标量转字符串', () => {
    expect(formatValue(0)).toBe('0')
    expect(formatValue(false)).toBe('false')
  })
})

describe('isEmptyValue', () => {
  it('与后端 _is_empty 口径一致', () => {
    expect(isEmptyValue(null)).toBe(true)
    expect(isEmptyValue(undefined)).toBe(true)
    expect(isEmptyValue('')).toBe(true)
    expect(isEmptyValue('   ')).toBe(true)
    expect(isEmptyValue([])).toBe(true)
    expect(isEmptyValue('0')).toBe(false)
    expect(isEmptyValue(0)).toBe(false)
    expect(isEmptyValue(false)).toBe(false)
  })
})

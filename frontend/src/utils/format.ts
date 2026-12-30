/** 通用格式化工具（体积 / 时长 / 时间 / 值转文本）。 */

/** 字节数 → 人类可读（1 位小数，>1 MB 时换成 MB）。 */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return '—'
  if (bytes < 1024) return `${bytes} B`
  const kb = bytes / 1024
  if (kb < 1024) return `${kb.toFixed(1)} KB`
  const mb = kb / 1024
  if (mb < 1024) return `${mb.toFixed(1)} MB`
  return `${(mb / 1024).toFixed(2)} GB`
}

/** 毫秒 → `123 ms` / `1.23 s`。 */
export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return '—'
  if (ms < 1000) return `${Math.round(ms)} ms`
  return `${(ms / 1000).toFixed(2)} s`
}

/** ISO 时间 → 本地 `YYYY-MM-DD HH:mm:ss`；无法解析时原样返回。 */
export function formatTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  )
}

/** 相似度 0~1 → 百分比文本。 */
export function formatPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${(value * 100).toFixed(digits)}%`
}

/**
 * 任意字段值 → 一行可读文本。
 *
 * 五个模块的字段只有 `str` / `str[]` / `obj[]` 三种实际形态：
 * 数组用「、」连接，对象用紧凑 JSON。`null` / `undefined` / `''` 一律显示为「—」。
 */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (Array.isArray(value)) {
    if (value.length === 0) return '（空）'
    return value.map((item) => formatValue(item)).join('、')
  }
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

/** 值是否为空（用于表单必填提示，与后端 `_is_empty` 口径一致）。 */
export function isEmptyValue(value: unknown): boolean {
  if (value === null || value === undefined) return true
  if (typeof value === 'string') return value.trim() === ''
  if (Array.isArray(value)) return value.length === 0
  return false
}

/** 复制到剪贴板（失败时返回 false，由调用方提示）。 */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

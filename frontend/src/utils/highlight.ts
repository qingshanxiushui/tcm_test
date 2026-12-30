/**
 * 关键词高亮：把文本切成「命中 / 未命中」片段，由视图决定如何渲染。
 *
 * 不用 `v-html` 拼 `<mark>`，避免条目内容里的 `<` `>` 被当作标签解析
 * （中药「用法」字段里存在这类字符）。
 */

export interface HighlightSegment {
  text: string
  hit: boolean
}

/**
 * 按关键词切分文本。关键词为空或未命中时返回单个未命中片段。
 * 大小写不敏感，保留原文大小写。
 */
export function highlightSegments(text: unknown, keyword: string): HighlightSegment[] {
  const source = text === null || text === undefined ? '' : String(text)
  const needle = keyword.trim()
  if (!source || !needle) return [{ text: source, hit: false }]

  const segments: HighlightSegment[] = []
  const lowerSource = source.toLowerCase()
  const lowerNeedle = needle.toLowerCase()
  let cursor = 0
  while (cursor < source.length) {
    const index = lowerSource.indexOf(lowerNeedle, cursor)
    if (index < 0) {
      segments.push({ text: source.slice(cursor), hit: false })
      break
    }
    if (index > cursor) segments.push({ text: source.slice(cursor, index), hit: false })
    segments.push({ text: source.slice(index, index + needle.length), hit: true })
    cursor = index + needle.length
  }
  return segments.length > 0 ? segments : [{ text: source, hit: false }]
}

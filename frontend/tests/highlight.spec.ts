import { describe, expect, it } from 'vitest'

import { highlightSegments } from '@/utils/highlight'

describe('highlightSegments', () => {
  it('关键词为空时返回单个未命中片段', () => {
    expect(highlightSegments('浮脉', '')).toEqual([{ text: '浮脉', hit: false }])
    expect(highlightSegments('浮脉', '   ')).toEqual([{ text: '浮脉', hit: false }])
  })

  it('源文本为空时返回空片段', () => {
    expect(highlightSegments(null, '浮')).toEqual([{ text: '', hit: false }])
    expect(highlightSegments('', '浮')).toEqual([{ text: '', hit: false }])
  })

  it('未命中时整体不切分', () => {
    expect(highlightSegments('浮脉', '沉')).toEqual([{ text: '浮脉', hit: false }])
  })

  it('多次命中逐段切分，命中片段按关键词长度切片', () => {
    expect(highlightSegments('浮脉浮紧', '浮')).toEqual([
      { text: '浮', hit: true },
      { text: '脉', hit: false },
      { text: '浮', hit: true },
      { text: '紧', hit: false },
    ])
  })

  it('命中在末尾时不产生空尾片段', () => {
    expect(highlightSegments('脉浮', '浮')).toEqual([
      { text: '脉', hit: false },
      { text: '浮', hit: true },
    ])
  })

  it('大小写不敏感且保留原文大小写', () => {
    expect(highlightSegments('GanMao', 'ganmao')).toEqual([{ text: 'GanMao', hit: true }])
    expect(highlightSegments('abcABC', 'abc')).toEqual([
      { text: 'abc', hit: true },
      { text: 'ABC', hit: true },
    ])
  })

  it('拼接后的片段恒等于原文（不丢字符）', () => {
    const source = '脉浮而数，浮则为风'
    const joined = highlightSegments(source, '浮')
      .map((segment) => segment.text)
      .join('')
    expect(joined).toBe(source)
  })
})

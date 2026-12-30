<script setup lang="ts">
/**
 * JSON 预览（架构设计文档 §4.2）。
 *
 * 用途：写回前让用户看到**将要落盘的真实内容**。排版风格由 schema 的
 * `layout` 决定（方剂是紧凑单行，其余缩进 2 空格），这样预览与文件一致。
 */
import { computed } from 'vue'

import type { LayoutInfo } from '@/types/dataset'

const props = withDefaults(
  defineProps<{
    value: unknown
    layout?: LayoutInfo | null
    /** 预览高度上限。 */
    maxHeight?: string
    title?: string
  }>(),
  { layout: null, maxHeight: '420px', title: '' },
)

/** 按文件真实排版序列化：紧凑 → 单行；否则按 `indent`。 */
const text = computed(() => {
  const value = props.value
  if (value === null || value === undefined) return '—'
  const layout = props.layout
  const indent = layout?.compact ? 0 : (layout?.indent ?? '  ')
  try {
    return JSON.stringify(value, null, indent)
  } catch {
    return String(value)
  }
})

const lineCount = computed(() => (text.value.match(/\n/g)?.length ?? 0) + 1)
</script>

<template>
  <div>
    <div v-if="title" class="tcm-card__head" style="margin-bottom: 6px">
      <span class="tcm-card__title">{{ title }}</span>
      <span class="tcm-muted tcm-mono">
        {{ lineCount }} 行 · {{ layout?.compact ? '紧凑单行' : `缩进「${layout?.indent_label ?? '2 空格'}」` }}
      </span>
    </div>
    <pre class="tcm-json" :style="{ maxHeight }">{{ text }}</pre>
  </div>
</template>

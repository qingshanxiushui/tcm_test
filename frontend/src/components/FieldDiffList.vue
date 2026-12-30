<script setup lang="ts">
/**
 * 字段级差异列表（架构设计文档 §4.2、§4.5；需求文档 §4.5.1）。
 *
 * 注意后端 `field_diffs` / `diff_rows` **只含非相同字段**（`differ.py` L342），
 * 因此这里不需要再过滤 same；相同项的数量单独由 `summary.same` 给出。
 */
import { computed } from 'vue'

import HighlightText from './HighlightText.vue'
import type { DiffRow, FieldDiff } from '@/types/compare'
import { formatPercent, formatValue } from '@/utils/format'

const props = defineProps<{
  diffs: FieldDiff[]
  /** 并排视图行（含 `left_label` / `right_label`），优先使用。 */
  rows?: DiffRow[]
  keyword?: string
}>()

const statusMeta: Record<string, { text: string; type: 'info' | 'warning' | 'danger' | 'success' }> = {
  same: { text: '相同', type: 'success' },
  changed: { text: '不同', type: 'warning' },
  only_in_left: { text: '仅左', type: 'danger' },
  only_in_right: { text: '仅右', type: 'danger' },
}

const display = computed(() => {
  if (props.rows && props.rows.length > 0) {
    return props.rows.map((row) => ({
      field: row.field,
      label: row.label || row.field,
      left: formatValue(row.left),
      right: formatValue(row.right),
      status: row.similarity !== null && row.similarity < 1 ? 'changed' : 'changed',
      leftLabel: row.left_label ?? '',
      rightLabel: row.right_label ?? '',
      distance: row.edit_distance,
      similarity: row.similarity,
    }))
  }
  return props.diffs.map((diff) => ({
    field: diff.field,
    label: diff.label || diff.field,
    left: formatValue(diff.left),
    right: formatValue(diff.right),
    status: diff.status,
    leftLabel: diff.label_left ?? '',
    rightLabel: '',
    distance: diff.edit_distance ?? null,
    similarity: diff.similarity ?? null,
  }))
})
</script>

<template>
  <div>
    <div v-if="display.length === 0" class="tcm-empty">所有参与对比的字段取值一致</div>
    <el-table v-else :data="display" size="small" border stripe>
      <el-table-column label="字段" width="170">
        <template #default="{ row }">
          <div>{{ row.label }}</div>
          <div class="tcm-muted tcm-mono">{{ row.field }}</div>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="80">
        <template #default="{ row }">
          <el-tag size="small" :type="statusMeta[row.status]?.type ?? 'info'" effect="plain">
            {{ statusMeta[row.status]?.text ?? row.status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="左" min-width="220">
        <template #default="{ row }">
          <HighlightText :text="row.left" :keyword="keyword" />
          <div v-if="row.leftLabel" class="tcm-muted tcm-mono">{{ row.leftLabel }}</div>
        </template>
      </el-table-column>
      <el-table-column label="右" min-width="220">
        <template #default="{ row }">
          <HighlightText :text="row.right" :keyword="keyword" />
          <div v-if="row.rightLabel" class="tcm-muted tcm-mono">{{ row.rightLabel }}</div>
        </template>
      </el-table-column>
      <el-table-column label="编辑距离" width="90" align="right">
        <template #default="{ row }">
          <span class="tcm-mono">{{ row.distance ?? '—' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="相似度" width="90" align="right">
        <template #default="{ row }">
          <span class="tcm-mono">{{ row.similarity === null ? '—' : formatPercent(row.similarity) }}</span>
        </template>
      </el-table-column>
    </el-table>
  </div>
</template>

<script setup lang="ts">
/**
 * 集合字段差异表（架构设计文档 §4.2「药味集合对比」；需求文档 §4.5.2）。
 *
 * 用于方剂组成、证候症状、中药功效等集合字段的「共有 / 仅左 / 仅右」三栏。
 * 三件事必须显式展示：
 * 1. 五个相似度指标（jaccard / dice / overlap / 左右包含度）——单一指标会误判；
 * 2. `unmapped`：未归一化到受控词表的成员（解析质量，见 §8.3）；
 * 3. `set_degraded`：集合**无法解析**（不是空集合），此时不能把相似度读成 0
 *    （审查文档 P0-6）。
 */
import { computed } from 'vue'

import HighlightText from './HighlightText.vue'
import type { SetFieldDiff } from '@/types/compare'
import { formatPercent, formatValue } from '@/utils/format'

const props = defineProps<{
  field: string
  label?: string
  diff: SetFieldDiff | null | undefined
  keyword?: string
  /** 后端在 `similarity` 块上给出的降级原因。 */
  degradedReason?: string | null
}>()

const scores = computed(() => [
  { key: 'jaccard', name: 'Jaccard', value: props.diff?.similarity.jaccard },
  { key: 'dice', name: 'Dice', value: props.diff?.similarity.dice },
  { key: 'overlap', name: 'Overlap', value: props.diff?.similarity.overlap },
  { key: 'containment_left', name: '左⊆右', value: props.diff?.similarity.containment_left },
  { key: 'containment_right', name: '右⊆左', value: props.diff?.similarity.containment_right },
])

const unmapped = computed(() => {
  const left = props.diff?.unmapped?.left ?? []
  const right = props.diff?.unmapped?.right ?? []
  return { left, right, total: left.length + right.length }
})
</script>

<template>
  <div>
    <div class="tcm-card__head">
      <span class="tcm-card__title">{{ label ?? field }}（{{ field }}）</span>
      <span class="tcm-muted tcm-mono">
        左 {{ diff?.left_count ?? 0 }} · 右 {{ diff?.right_count ?? 0 }} · 共有 {{ diff?.shared_count ?? 0 }}
      </span>
    </div>

    <el-alert
      v-if="degradedReason"
      type="warning"
      :closable="false"
      show-icon
      :title="`集合无法解析，已退化为文本相似度：${degradedReason}`"
      style="margin-bottom: 10px"
    />

    <el-row :gutter="10">
      <el-col :span="8">
        <div class="setbox setbox--shared">
          <div class="setbox__title">共有（{{ diff?.shared.length ?? 0 }}）</div>
          <div class="tcm-tag-row">
            <el-tag v-for="item in diff?.shared ?? []" :key="item" size="small" effect="plain">
              <HighlightText :text="item" :keyword="keyword" />
            </el-tag>
            <span v-if="(diff?.shared.length ?? 0) === 0" class="tcm-muted">无</span>
          </div>
        </div>
      </el-col>
      <el-col :span="8">
        <div class="setbox setbox--left">
          <div class="setbox__title">仅左（{{ diff?.only_in_left.length ?? 0 }}）</div>
          <div class="tcm-tag-row">
            <el-tag v-for="item in diff?.only_in_left ?? []" :key="item" size="small" type="danger" effect="plain">
              <HighlightText :text="item" :keyword="keyword" />
            </el-tag>
            <span v-if="(diff?.only_in_left.length ?? 0) === 0" class="tcm-muted">无</span>
          </div>
        </div>
      </el-col>
      <el-col :span="8">
        <div class="setbox setbox--right">
          <div class="setbox__title">仅右（{{ diff?.only_in_right.length ?? 0 }}）</div>
          <div class="tcm-tag-row">
            <el-tag v-for="item in diff?.only_in_right ?? []" :key="item" size="small" type="success" effect="plain">
              <HighlightText :text="item" :keyword="keyword" />
            </el-tag>
            <span v-if="(diff?.only_in_right.length ?? 0) === 0" class="tcm-muted">无</span>
          </div>
        </div>
      </el-col>
    </el-row>

    <div class="scores">
      <span v-for="score in scores" :key="score.key" class="score">
        <span class="tcm-muted">{{ score.name }}</span>
        <span class="tcm-mono">{{ score.value === undefined ? '—' : formatPercent(score.value) }}</span>
      </span>
    </div>

    <div v-if="unmapped.total > 0" class="unmapped">
      <el-alert type="warning" :closable="false" show-icon>
        <template #title>
          有 {{ unmapped.total }} 个成员未能归一化到受控词表（不影响集合相似度，但会降低解析质量）
        </template>
        <div class="tcm-tag-row" style="margin-top: 6px">
          <el-tag v-for="item in unmapped.left" :key="`l-${item}`" size="small" type="danger" effect="plain">左 · {{ item }}</el-tag>
          <el-tag v-for="item in unmapped.right" :key="`r-${item}`" size="small" type="warning" effect="plain">右 · {{ item }}</el-tag>
        </div>
      </el-alert>
    </div>

    <details v-if="diff" class="raw">
      <summary class="tcm-muted">原始成员集合</summary>
      <div class="tcm-mono" style="margin-top: 6px">左：{{ formatValue(diff.left_members) }}</div>
      <div class="tcm-mono">右：{{ formatValue(diff.right_members) }}</div>
    </details>
  </div>
</template>

<style scoped>
.setbox {
  border: 1px solid var(--tcm-border);
  border-radius: 8px;
  padding: 8px 10px;
  min-height: 84px;
  background: #fbfaf7;
}

.setbox__title {
  font-weight: 600;
  font-size: 13px;
  margin-bottom: 6px;
}

.setbox--shared {
  border-left: 3px solid var(--tcm-ok);
}

.setbox--left {
  border-left: 3px solid var(--tcm-err);
}

.setbox--right {
  border-left: 3px solid var(--tcm-warn);
}

.scores {
  display: flex;
  gap: 18px;
  flex-wrap: wrap;
  margin-top: 10px;
}

.score {
  display: flex;
  gap: 6px;
  align-items: baseline;
}

.unmapped {
  margin-top: 10px;
}

.raw {
  margin-top: 10px;
}
</style>

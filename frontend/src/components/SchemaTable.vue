<script setup lang="ts">
/**
 * 字段清单表（架构设计文档 §4.2）。
 *
 * 完全由 schema 驱动：字段名 / 标签 / 类型 / 必填（按结构）/ 枚举 / 是否集合字段。
 * 这里不做任何模块判断 —— 「脉诊与舌诊的分类是合成字段」这类差异由后端
 * `category_axis` 与 `fields[0].name === '_category'` 自然体现。
 */
import { computed } from 'vue'

import type { FieldSchema, SchemaCatalog, ShapeSchema } from '@/types/dataset'

const props = defineProps<{ schema: SchemaCatalog }>()

interface Row {
  field: FieldSchema
  /** 要求该字段必填的结构 id（多结构模块用）。 */
  requiredIn: string[]
}

const rows = computed<Row[]>(() => {
  const requiredIn = new Map<string, string[]>()
  for (const shape of props.schema.shapes ?? []) {
    for (const name of shape.required) {
      const list = requiredIn.get(name) ?? []
      list.push(shape.shape_id)
      requiredIn.set(name, list)
    }
  }
  return (props.schema.fields ?? []).map((field) => ({
    field,
    requiredIn: requiredIn.get(field.name) ?? (field.required ? ['*'] : []),
  }))
})

const shapes = computed<ShapeSchema[]>(() => props.schema.shapes ?? [])

function typeLabel(field: FieldSchema): string {
  const map: Record<string, string> = {
    str: '文本',
    'str|null': '文本（可空）',
    'str[]': '文本数组',
    'str[]|null': '文本数组（可空）',
    'obj[]': '对象数组',
  }
  return map[field.type] ?? field.type
}

function scopeLabel(field: FieldSchema): string {
  if (field.name === '_category') return '合成字段（分类轴）'
  if (field.type === 'obj[]') return '元素结构'
  if (field.set_field) return '集合（参与相似度）'
  if (field.searchable) return '可检索'
  return '只读'
}
</script>

<template>
  <div>
    <el-table :data="rows" size="small" border stripe max-height="520">
      <el-table-column label="字段" width="150">
        <template #default="{ row }">
          <span class="tcm-mono">{{ row.field.name }}</span>
        </template>
      </el-table-column>
      <el-table-column label="标签" width="130">
        <template #default="{ row }">{{ row.field.label }}</template>
      </el-table-column>
      <el-table-column label="类型" width="130">
        <template #default="{ row }">{{ typeLabel(row.field) }}</template>
      </el-table-column>
      <el-table-column label="必填" width="150">
        <template #default="{ row }">
          <span v-if="row.requiredIn.length === 0" class="tcm-muted">—</span>
          <el-tag v-for="shape in row.requiredIn" :key="shape" size="small" type="danger" effect="plain" style="margin-right: 4px">
            {{ shape === '*' ? '是' : shape }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="作用" width="150">
        <template #default="{ row }">{{ scopeLabel(row.field) }}</template>
      </el-table-column>
      <el-table-column label="枚举 / 取值" min-width="240">
        <template #default="{ row }">
          <div v-if="row.field.values?.length" class="tcm-tag-row">
            <el-tag v-for="value in row.field.values" :key="value" size="small" effect="plain">
              {{ row.field.value_labels?.[value] ?? value }}
            </el-tag>
          </div>
          <span v-else-if="row.field.enum" class="tcm-mono">{{ row.field.enum }}</span>
          <span v-else class="tcm-muted">—</span>
        </template>
      </el-table-column>
      <el-table-column label="说明" min-width="220">
        <template #default="{ row }">
          <span class="tcm-muted">{{ row.field.description || '—' }}</span>
        </template>
      </el-table-column>
    </el-table>

    <el-alert
      v-if="shapes.length > 1"
      type="info"
      :closable="false"
      show-icon
      style="margin-top: 10px"
      title="本模块存在多种元素结构：必填列里的标签即为要求该字段的结构 id，表单会按所选分类自动切换字段集。"
    />
  </div>
</template>

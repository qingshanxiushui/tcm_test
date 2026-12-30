<script setup lang="ts">
/**
 * 单个条件节点（叶子或分组），自引用以支持任意嵌套。
 *
 * 与后端归一化规则对齐的三处细节（`api/schemas/query.py`）：
 * 1. `NOT` 必须恰有一个子节点，否则后端**静默退化为 AND** —— 切到 NOT 时自动裁剪；
 * 2. `exists` 的 `value` 是判定方向，`false` 必须原样保留（`_NULLARY_OPERATORS` 注释）；
 * 3. 只产出 `tree`，不产出 `filters`（审查文档 P0-3）。
 */
import { computed } from 'vue'

import type { FieldSchema, Logic, Operator } from '@/types/dataset'
import type { ConditionNode, GroupCondition, LeafCondition } from '@/types/query'
import { newLeaf } from '@/utils/condition'

const props = defineProps<{
  node: ConditionNode
  fields: FieldSchema[]
  logicCatalog: Logic[]
  operatorsOf: (field: string) => Operator[]
  valueLabelOf: (field: string, value: string) => string
  depth?: number
}>()

const emit = defineEmits<{
  update: [value: ConditionNode]
  remove: []
}>()

const OPERATOR_LABELS: Record<Operator, string> = {
  eq: '等于',
  ne: '不等于',
  contains: '包含',
  startsWith: '前缀',
  endsWith: '后缀',
  in: '属于其一',
  exists: '存在性',
  gt: '大于',
  lt: '小于',
}

const leaf = computed<LeafCondition | null>(() =>
  props.node.kind === 'leaf' ? props.node : null,
)
const group = computed<GroupCondition | null>(() =>
  props.node.kind === 'group' ? props.node : null,
)

const spec = computed<FieldSchema | undefined>(() =>
  leaf.value ? props.fields.find((field) => field.name === leaf.value?.field) : undefined,
)
const enumValues = computed(() => spec.value?.values ?? [])
const operators = computed<Operator[]>(() =>
  leaf.value ? props.operatorsOf(leaf.value.field) : [],
)

function emitLeaf(patch: Partial<LeafCondition>): void {
  if (!leaf.value) return
  emit('update', { ...leaf.value, ...patch })
}

function changeField(name: string): void {
  const allowed = props.operatorsOf(name)
  const current = leaf.value
  const op = current && allowed.includes(current.op) ? current.op : (allowed[0] ?? 'eq')
  const nextSpec = props.fields.find((field) => field.name === name)
  const value = op === 'exists' ? true : (nextSpec?.values?.[0] ?? '')
  emitLeaf({ field: name, op, value })
}

function changeOp(op: Operator): void {
  const current = leaf.value
  if (!current) return
  const patch: Partial<LeafCondition> = { op }
  if (op === 'exists') patch.value = typeof current.value === 'boolean' ? current.value : true
  else if (op === 'in') patch.value = Array.isArray(current.value) ? current.value : []
  else if (Array.isArray(current.value)) patch.value = ''
  emitLeaf(patch)
}

function setLogic(logic: Logic): void {
  const current = group.value
  if (!current) return
  const children = logic === 'NOT' && current.children.length > 1
    ? current.children.slice(0, 1)
    : current.children
  emit('update', { ...current, logic, children })
}

function commitChildren(children: ConditionNode[]): void {
  const current = group.value
  if (!current) return
  emit('update', { ...current, children })
}

function addLeaf(): void {
  commitChildren([...(group.value?.children ?? []), newLeaf(props.fields[0]?.name ?? '', 'eq')])
}

function addGroup(): void {
  commitChildren([...(group.value?.children ?? []), { kind: 'group', logic: 'OR', children: [] }])
}

function updateChild(index: number, next: ConditionNode): void {
  const children = [...(group.value?.children ?? [])]
  children[index] = next
  commitChildren(children)
}

function removeChild(index: number): void {
  commitChildren((group.value?.children ?? []).filter((_, i) => i !== index))
}

const displayValue = computed(() => {
  const value = leaf.value?.value
  if (typeof value === 'string' || typeof value === 'number') return String(value)
  return ''
})
</script>

<template>
  <!-- 叶子 -->
  <div v-if="leaf" class="node__leaf">
    <el-select
      :model-value="leaf.field"
      size="small"
      filterable
      placeholder="字段"
      style="width: 190px"
      @update:model-value="(v: unknown) => changeField(String(v))"
    >
      <el-option
        v-for="field in fields"
        :key="field.name"
        :label="`${field.label}（${field.name}）`"
        :value="field.name"
      />
    </el-select>

    <el-select
      :model-value="leaf.op"
      size="small"
      style="width: 108px"
      @update:model-value="(v: unknown) => changeOp(v as Operator)"
    >
      <el-option
        v-for="op in operators"
        :key="op"
        :label="OPERATOR_LABELS[op] ?? op"
        :value="op"
      />
    </el-select>

    <el-select
      v-if="leaf.op === 'exists'"
      :model-value="leaf.value === false ? 'false' : 'true'"
      size="small"
      style="width: 110px"
      @update:model-value="(v: unknown) => emitLeaf({ value: v === 'true' })"
    >
      <el-option label="存在" value="true" />
      <el-option label="不存在" value="false" />
    </el-select>

    <el-select
      v-else-if="leaf.op === 'in'"
      :model-value="Array.isArray(leaf.value) ? leaf.value : []"
      size="small"
      multiple
      filterable
      allow-create
      default-first-option
      placeholder="多个取值"
      class="node__value"
      @update:model-value="(v: unknown) => emitLeaf({ value: v as string[] })"
    >
      <el-option
        v-for="value in enumValues"
        :key="value"
        :label="valueLabelOf(leaf.field, value)"
        :value="value"
      />
    </el-select>

    <el-select
      v-else-if="enumValues.length > 0"
      :model-value="displayValue"
      size="small"
      filterable
      allow-create
      clearable
      placeholder="取值"
      class="node__value"
      @update:model-value="(v: unknown) => emitLeaf({ value: String(v ?? '') })"
    >
      <el-option
        v-for="value in enumValues"
        :key="value"
        :label="valueLabelOf(leaf.field, value)"
        :value="value"
      />
    </el-select>

    <el-input
      v-else
      :model-value="displayValue"
      size="small"
      clearable
      placeholder="取值"
      class="node__value"
      @update:model-value="(v: unknown) => emitLeaf({ value: String(v ?? '') })"
    />

    <el-button size="small" text type="danger" @click="emit('remove')">删除</el-button>
  </div>

  <!-- 分组 -->
  <div v-else-if="group" class="node__group">
    <div class="node__head">
      <el-select
        :model-value="group.logic"
        size="small"
        style="width: 92px"
        @update:model-value="(v: unknown) => setLogic(v as Logic)"
      >
        <el-option v-for="logic in logicCatalog" :key="logic" :label="logic" :value="logic" />
      </el-select>
      <el-button size="small" type="primary" plain @click="addLeaf">+ 条件</el-button>
      <el-button size="small" plain @click="addGroup">+ 子分组</el-button>
      <el-button size="small" text type="danger" @click="emit('remove')">移除此分组</el-button>
      <span class="tcm-muted">{{ group.children.length }} 项</span>
      <span v-if="group.logic === 'NOT'" class="tcm-muted">（NOT 仅取第一个子节点）</span>
    </div>

    <div v-if="group.children.length === 0" class="tcm-muted node__empty">空分组</div>

    <div v-for="(child, index) in group.children" :key="index" class="node__child">
      <ConditionNodeRow
        :node="child"
        :fields="fields"
        :logic-catalog="logicCatalog"
        :operators-of="operatorsOf"
        :value-label-of="valueLabelOf"
        :depth="(depth ?? 0) + 1"
        @update="(next) => updateChild(index, next)"
        @remove="removeChild(index)"
      />
    </div>
  </div>
</template>

<style scoped>
.node__leaf {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  flex-wrap: wrap;
  flex: 1;
}

.node__value {
  flex: 1;
  min-width: 180px;
}

.node__group {
  flex: 1;
  border: 1px solid var(--tcm-border);
  border-radius: 8px;
  padding: 8px 10px;
  background: #fbfaf7;
}

.node__head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}

.node__child {
  border-left: 2px solid var(--tcm-accent-soft);
  padding-left: 8px;
  margin: 4px 0;
}

.node__empty {
  padding: 6px 0;
}
</style>

<script setup lang="ts">
/**
 * 条件树编辑器容器（架构设计文档 §4.2、§4.5；需求文档 §4.4.1）。
 *
 * - 字段下拉、操作符、枚举值全部来自 schema（§4.6 不硬编码）；
 * - 顶层固定是 `AND` 分组，内部可任意嵌套 AND / OR / NOT；
 * - 只产出 `tree`（审查文档 P0-3：`tree` 与 `filters` 不可混用）。
 */
import { computed } from 'vue'

import ConditionNodeRow from './ConditionNodeRow.vue'
import type { FieldSchema, Logic, Operator } from '@/types/dataset'
import type { ConditionNode, GroupCondition } from '@/types/query'
import { newGroup, newLeaf, countLeaves } from '@/utils/condition'

const props = defineProps<{
  modelValue: GroupCondition | null
  fields: FieldSchema[]
  logicCatalog: Logic[]
  operatorsOf: (field: string) => Operator[]
  valueLabelOf: (field: string, value: string) => string
}>()

const emit = defineEmits<{ 'update:modelValue': [value: GroupCondition | null] }>()

const root = computed<GroupCondition>(() => props.modelValue ?? newGroup('AND'))
const leafCount = computed(() => countLeaves(root.value))

function commit(children: ConditionNode[]): void {
  emit('update:modelValue', { ...root.value, children })
}

function addLeaf(): void {
  commit([...root.value.children, newLeaf(props.fields[0]?.name ?? '', 'eq')])
}

function addGroup(): void {
  commit([...root.value.children, newGroup('OR')])
}

function updateChild(index: number, next: ConditionNode): void {
  const children = [...root.value.children]
  children[index] = next
  commit(children)
}

function removeChild(index: number): void {
  commit(root.value.children.filter((_, i) => i !== index))
}

function setRootLogic(logic: Logic): void {
  let children = root.value.children
  if (logic === 'NOT' && children.length > 1) children = children.slice(0, 1)
  emit('update:modelValue', { ...root.value, logic, children })
}

function clearAll(): void {
  emit('update:modelValue', newGroup('AND'))
}
</script>

<template>
  <div class="editor">
    <div class="editor__head">
      <span class="tcm-muted">顶层逻辑</span>
      <el-radio-group :model-value="root.logic" size="small" @update:model-value="(v: unknown) => setRootLogic(v as Logic)">
        <el-radio-button v-for="logic in logicCatalog" :key="logic" :value="logic">{{ logic }}</el-radio-button>
      </el-radio-group>
      <el-button size="small" type="primary" plain @click="addLeaf">+ 条件</el-button>
      <el-button size="small" plain @click="addGroup">+ 分组</el-button>
      <el-button size="small" text @click="clearAll">清空</el-button>
      <span class="tcm-muted">{{ leafCount }} 个条件 / {{ root.children.length }} 个节点</span>
    </div>

    <div v-if="root.children.length === 0" class="tcm-empty">
      无条件 —— 返回该模块全部条目（服务端分页）
    </div>

    <div v-for="(node, index) in root.children" :key="index" class="editor__row">
      <ConditionNodeRow
        :node="node"
        :fields="fields"
        :logic-catalog="logicCatalog"
        :operators-of="operatorsOf"
        :value-label-of="valueLabelOf"
        @update="(next) => updateChild(index, next)"
        @remove="removeChild(index)"
      />
    </div>
  </div>
</template>

<style scoped>
.editor__head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.editor__row {
  display: flex;
  align-items: flex-start;
  padding: 4px 0;
  border-bottom: 1px dashed var(--tcm-border);
}
</style>

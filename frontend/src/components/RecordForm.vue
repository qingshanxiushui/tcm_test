<script setup lang="ts">
/**
 * 按 schema 动态生成的录入表单（架构设计文档 §4.2、§4.5「新增 / 修改」）。
 *
 * 三条约束：
 * 1. 字段、标签、枚举、必填**全部来自 schema**，前端不出现模块判断（§4.6）；
 * 2. 多结构模块（舌诊 4 个元素结构）按所选分类切换字段集与必填项 —— 依据
 *    `shape.applies_to` 与 `shape.required`，而非硬编码分类名；
 * 3. 只编辑真实数据字段：`_key` / `_category` / `category_label` 已在
 *    `editor` store 进入编辑态时剥除（审查文档 P1-9），本组件也不会渲染它们。
 */
import { computed, ref, watch } from 'vue'

import type { CategoryAxis, FieldSchema, ShapeSchema } from '@/types/dataset'
import { activeShapeOf } from '@/utils/shape'

const props = defineProps<{
  fields: FieldSchema[]
  shapes: ShapeSchema[]
  categoryAxis: CategoryAxis | null
  category: string | null
  modelValue: Record<string, unknown>
  /** 有校验错误时高亮对应字段。 */
  errorFields?: string[]
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: Record<string, unknown>]
  'update:category': [value: string | null]
}>()

/**
 * 合成字段（分类）不进入表单主体，由独立选择器负责。
 *
 * 注意这里**不能**顺手过滤 `obj[]`：它也是普通数据字段，只是改用 JSON 编辑器渲染，
 * 后续 `plainFields` / `jsonFields` 再从本集合里分流。
 */
const editable = computed<FieldSchema[]>(() =>
  props.fields.filter((field) => field.name !== '_category'),
)

/**
 * 当前生效的元素结构。
 *
 * `applies_to` 为空数组表示「统一结构」（适用于全部分类）；否则取包含当前分类的结构。
 * 都匹配不到时退化为第一个结构，保证表单始终有必填依据。
 */
const activeShape = computed<ShapeSchema | null>(() =>
  activeShapeOf(props.shapes, props.category),
)

/** 必填字段集合：优先用当前结构的 `required`，否则用字段级 `required`。 */
const requiredNames = computed<Set<string>>(() => {
  const shape = activeShape.value
  if (shape && shape.required.length > 0) return new Set(shape.required)
  return new Set(props.fields.filter((field) => field.required).map((field) => field.name))
})

/** 当前结构真正参与的字段（结构里声明的，否则全部可编辑字段）。 */
const visibleFields = computed<FieldSchema[]>(() => {
  const shape = activeShape.value
  if (!shape || shape.fields.length === 0) return editable.value
  const names = new Set(shape.fields.map((field) => field.name))
  const scoped = editable.value.filter((field) => names.has(field.name))
  // 结构未声明但记录里已有值的字段不应被隐藏（避免编辑时「看不见但仍在」）。
  for (const field of editable.value) {
    if (names.has(field.name)) continue
    if (props.modelValue[field.name] !== undefined) scoped.push(field)
  }
  return scoped
})

/** 可编辑字段（排除合成字段 `_category`）；`obj[]` 由下方的 JSON 编辑器负责。 */
const plainFields = computed(() => visibleFields.value.filter((field) => field.type !== 'obj[]'))

/** 结构内出现的 `obj[]` 字段（证候的 `prescription`）。 */
const jsonFields = computed(() => visibleFields.value.filter((field) => field.type === 'obj[]'))

/** 各 `obj[]` 字段的 JSON 文本缓冲：只有解析成功才回写，避免半截输入污染 draft。 */
const jsonText = ref<Record<string, string>>({})
const jsonError = ref<Record<string, string>>({})

function formatJson(value: unknown): string {
  return JSON.stringify(value ?? [], null, 2)
}

/** 用 model 值刷新缓冲区；只补齐缺失或已与 model 同步的键，避免覆盖正在编辑的文本。 */
watch(
  () => jsonFields.value.map((field) => field.name).join(',') + '|' + JSON.stringify(jsonFields.value.map((f) => props.modelValue[f.name] ?? [])),
  () => {
    for (const field of jsonFields.value) {
      const current = jsonText.value[field.name]
      const expected = formatJson(props.modelValue[field.name])
      if (current === undefined) {
        jsonText.value[field.name] = expected
        continue
      }
      try {
        if (JSON.stringify(JSON.parse(current)) === JSON.stringify(props.modelValue[field.name] ?? [])) continue
      } catch {
        continue
      }
      jsonText.value[field.name] = expected
    }
  },
  { immediate: true },
)

/**
 * 解析并回写 `obj[]` 字段。
 *
 * 后端 `validate_value` 要求 `obj[]` 是「元素全为 dict 的 list」，`ELEMENT_REQUIRED_KEYS`
 * 还要求每个元素含 `pre_name` / `pre_reason`，所以这里严格检查而不是容错。
 */
function setJsonField(name: string, text: string): void {
  jsonText.value[name] = text
  if (!text.trim()) {
    jsonError.value[name] = ''
    setField(name, [])
    return
  }
  try {
    const parsed: unknown = JSON.parse(text)
    if (!Array.isArray(parsed) || parsed.some((item) => typeof item !== 'object' || item === null || Array.isArray(item))) {
      jsonError.value[name] = '必须是「对象数组」，例如 [{"pre_name": "桂枝汤", "pre_reason": "…"}]'
      return
    }
    jsonError.value[name] = ''
    setField(name, parsed)
  } catch (cause) {
    jsonError.value[name] = cause instanceof Error ? cause.message : 'JSON 解析失败'
  }
}

/** 补一项元素，骨架键取自已有元素（后端未在 schema 里暴露元素级必填键）。 */
function addJsonRow(field: FieldSchema): void {
  const value = props.modelValue[field.name]
  const rows = Array.isArray(value) ? [...value] : []
  const template = rows.find((item): item is Record<string, unknown> =>
    typeof item === 'object' && item !== null && !Array.isArray(item),
  )
  const skeleton = template ? Object.fromEntries(Object.keys(template).map((key) => [key, ''])) : {}
  rows.push(skeleton)
  setJsonField(field.name, JSON.stringify(rows, null, 2))
}

function valueOf(name: string): string {
  const value = props.modelValue[name]
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function arrayValueOf(name: string): string[] {
  const value = props.modelValue[name]
  if (Array.isArray(value)) return value.map((item) => String(item))
  if (typeof value === 'string' && value.trim()) return value.split(/[、,，;；]/).map((s) => s.trim())
  return []
}

function setField(name: string, value: unknown): void {
  emit('update:modelValue', { ...props.modelValue, [name]: value })
}

function setCategory(value: string | null): void {
  emit('update:category', value)
}

function isArrayField(field: FieldSchema): boolean {
  return field.type === 'str[]' || field.type === 'str[]|null'
}

function rowsOf(name: string): string[] {
  const value = props.modelValue[name]
  return Array.isArray(value) ? value.map((item) => (typeof item === 'object' ? JSON.stringify(item) : String(item))) : []
}

const categoryLabelOf = computed<Record<string, string>>(() => props.categoryAxis?.labels ?? {})

/** 对象数组的录入骨架提示（模板属性用双引号，内容放进常量避免转义噪声）。 */
const JSON_PLACEHOLDER = '[{"pre_name": "桂枝汤", "pre_reason": "解肌发表"}]'
</script>

<template>
  <div>
    <el-form label-width="120px" label-position="right" :disabled="disabled">
      <el-form-item v-if="categoryAxis" label="分类" required>
        <el-select
          :model-value="category"
          filterable
          placeholder="选择分类"
          style="width: 280px"
          @update:model-value="setCategory"
        >
          <el-option
            v-for="key in categoryAxis.ordered"
            :key="key"
            :label="`${categoryLabelOf[key] ?? key}（${key}）`"
            :value="key"
          />
        </el-select>
        <span class="tcm-muted" style="margin-left: 8px">
          分类是复合唯一键的前半段，切换分类会改变可用字段
        </span>
      </el-form-item>

      <el-form-item
        v-for="field in plainFields"
        :key="field.name"
        :label="field.label"
        :required="requiredNames.has(field.name)"
        :error="errorFields?.includes(field.name) ? '该字段校验未通过' : undefined"
      >
        <!-- 枚举字段：下拉 -->
        <el-select
          v-if="field.values?.length && !isArrayField(field)"
          :model-value="valueOf(field.name)"
          filterable
          allow-create
          clearable
          :placeholder="`选择或输入${field.label}`"
          style="width: 360px"
          @update:model-value="(v: unknown) => setField(field.name, v ?? '')"
        >
          <el-option
            v-for="value in field.values"
            :key="value"
            :label="field.value_labels?.[value] ?? value"
            :value="value"
          />
        </el-select>

        <!-- 集合字段：多选 + 可自由输入 -->
        <el-select
          v-else-if="isArrayField(field)"
          :model-value="arrayValueOf(field.name)"
          multiple
          filterable
          allow-create
          default-first-option
          :placeholder="`添加${field.label}，回车确认`"
          style="width: 100%"
          @update:model-value="(v: unknown) => setField(field.name, v as string[])"
        >
          <el-option v-for="value in field.values ?? []" :key="value" :label="value" :value="value" />
        </el-select>

        <!-- 长文本：一律多行，中药「应用」单条可达数千字 -->
        <el-input
          v-else-if="field.type === 'str' || field.type === 'str|null'"
          :model-value="valueOf(field.name)"
          type="textarea"
          :autosize="{ minRows: 2, maxRows: 8 }"
          :placeholder="`请输入${field.label}`"
          @update:model-value="(v: unknown) => setField(field.name, v)"
        />

        <el-input
          v-else
          :model-value="valueOf(field.name)"
          :placeholder="`${field.type}（以 JSON 编辑）`"
          @update:model-value="(v: unknown) => setField(field.name, v)"
        />

        <div v-if="field.description" class="tcm-muted field__hint">{{ field.description }}</div>
      </el-form-item>
    </el-form>

    <div v-if="jsonFields.length > 0">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="以下字段是嵌套结构数组（对象数组），以 JSON 文本编辑；解析成功才会写回表单。"
      />
      <div v-for="field in jsonFields" :key="field.name" class="json-field">
        <div class="tcm-card__head">
          <span class="tcm-card__title">{{ field.label }}（{{ field.name }}）</span>
          <span class="tcm-muted">
            共 {{ rowsOf(field.name).length }} 项 · 元素须为对象（证候要求
            <span class="tcm-mono">pre_name</span> + <span class="tcm-mono">pre_reason</span>）
          </span>
          <el-button size="small" @click="addJsonRow(field)">追加一项</el-button>
        </div>
        <el-input
          :model-value="jsonText[field.name] ?? '[]'"
          type="textarea"
          :autosize="{ minRows: 4, maxRows: 16 }"
          :placeholder="JSON_PLACEHOLDER"
          @update:model-value="(v: unknown) => setJsonField(field.name, String(v ?? ''))"
        />
        <el-alert
          v-if="jsonError[field.name]"
          type="error"
          :closable="false"
          show-icon
          :title="jsonError[field.name]"
          style="margin-top: 6px"
        />
      </div>
    </div>

    <div v-if="activeShape" class="tcm-muted" style="margin-top: 8px">
      当前生效结构：<span class="tcm-mono">{{ activeShape.shape_id }}</span>
      （唯一键字段 <span class="tcm-mono">{{ activeShape.key_field }}</span>，必填
      {{ activeShape.required.join('、') || '无' }}）
    </div>
  </div>
</template>

<style scoped>
.field__hint {
  font-size: 12px;
  line-height: 1.4;
  margin-top: 2px;
}

.json-field {
  margin-top: 12px;
}
</style>

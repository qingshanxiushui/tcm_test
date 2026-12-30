/**
 * schema 派生数据（架构设计文档 §4.5「模块切换」）。
 *
 * 目标：视图与组件都不出现 `if (target === 'tongue')` 这类分支，字段、操作符、
 * 枚举、必填、分类标签一律从 `GET /api/datasets/{target}/schema` 派生。
 */

import { computed, type ComputedRef } from 'vue'

import type {
  CategoryAxis,
  DatasetKey,
  FieldSchema,
  Operator,
  ShapeSchema,
} from '@/types/dataset'
import { useDatasetStore } from '@/stores/dataset'
import { operatorsFor } from '@/utils/condition'

export interface UseDatasetSchema {
  schema: ComputedRef<import('@/types/dataset').SchemaCatalog | null>
  fields: ComputedRef<FieldSchema[]>
  /** 可参与查询的字段（排除 `obj[]` 这类只读结构字段）。 */
  queryFields: ComputedRef<FieldSchema[]>
  labelOf: (field: string) => string
  valuesOf: (field: string) => string[]
  valueLabelOf: (field: string, value: string) => string
  categoryAxis: ComputedRef<CategoryAxis | null>
  shapes: ComputedRef<ShapeSchema[]>
  setFields: ComputedRef<string[]>
  /** 按字段类型过滤后的操作符；未知字段退化为完整目录。 */
  operatorsOf: (field: string) => Operator[]
  load: (force?: boolean) => Promise<void>
}

/**
 * @param target 取当前选中模块；显式传入时可预取其它模块的 schema。
 */
export function useDatasetSchema(target?: () => DatasetKey | null): UseDatasetSchema {
  const store = useDatasetStore()

  const schema = computed(() => {
    const key = target ? target() : store.currentTarget
    return key ? (store.schemas[key] ?? null) : null
  })

  const fields = computed<FieldSchema[]>(() => schema.value?.fields ?? [])

  const queryFields = computed<FieldSchema[]>(() =>
    fields.value.filter((field) => field.type !== 'obj[]'),
  )

  const categoryAxis = computed<CategoryAxis | null>(() => schema.value?.category_axis ?? null)
  const shapes = computed<ShapeSchema[]>(() => schema.value?.shapes ?? [])
  const setFields = computed<string[]>(() => schema.value?.set_fields ?? [])

  function labelOf(field: string): string {
    const matched = fields.value.find((item) => item.name === field)
    return matched?.label ?? field
  }

  function valuesOf(field: string): string[] {
    return fields.value.find((item) => item.name === field)?.values ?? []
  }

  function valueLabelOf(field: string, value: string): string {
    const matched = fields.value.find((item) => item.name === field)
    return matched?.value_labels?.[value] ?? value
  }

  function operatorsOf(field: string): Operator[] {
    const catalog = store.operators.operators
    const spec = fields.value.find((item) => item.name === field)
    if (!spec) return catalog
    return operatorsFor(spec, catalog)
  }

  async function load(force = false): Promise<void> {
    const key = target ? target() : store.currentTarget
    if (key) await store.ensureSchema(key, force)
  }

  return {
    schema,
    fields,
    queryFields,
    labelOf,
    valuesOf,
    valueLabelOf,
    categoryAxis,
    shapes,
    setFields,
    operatorsOf,
    load,
  }
}

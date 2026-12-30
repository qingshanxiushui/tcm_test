/**
 * 元素结构的派生工具（架构设计文档 §4.5「模块切换」）。
 *
 * 后端 `shape.applies_to` 为空数组表示「统一结构」；舌诊是唯一有 4 个结构的模块，
 * 其定位字段随结构变化（`type` / `region` / `type`+`tongue_body`+`coating` / `name`），
 * 因此改分类时「定位字段是哪个」必须从 schema 推导，不能硬编码。
 */

import type { ShapeSchema } from '@/types/dataset'

/**
 * 当前生效的结构。
 *
 * 优先级：统一结构 → 含当前分类的结构 → 第一个结构（保证始终有必填依据）。
 */
export function activeShapeOf(
  shapes: ShapeSchema[],
  category: string | null,
): ShapeSchema | null {
  if (shapes.length === 0) return null
  const unified = shapes.find((shape) => shape.applies_to.length === 0)
  if (unified) return unified
  const matched = shapes.find(
    (shape) => category !== null && shape.applies_to.includes(category),
  )
  return matched ?? shapes[0]
}

/** 某分类下的定位（唯一键）字段名；结构未知时退化为模块的 `unique_key`。 */
export function keyFieldOf(
  shapes: ShapeSchema[],
  category: string | null,
  fallback: string,
): string {
  return activeShapeOf(shapes, category)?.key_field ?? fallback
}

/** 某分类下合法的字段名集合；结构未知时返回 `null`（表示「不做结构过滤」）。 */
export function shapeFieldNames(
  shapes: ShapeSchema[],
  category: string | null,
): Set<string> | null {
  const shape = activeShapeOf(shapes, category)
  if (!shape || shape.fields.length === 0) return null
  return new Set(shape.fields.map((field) => field.name))
}

/**
 * 提交补丁时**必须排除**的字段。
 *
 * 后端 `update_record._locating_field_issues` 规定：源与目标的定位字段都不能出现在
 * `patch` 里，改键只能走 `new_key`、跨分类只能走 `new_category`。跨结构移动时两个
 * 定位字段可能不同（舌诊），所以两者都要排除。
 */
export function locatingFieldsOf(
  shapes: ShapeSchema[],
  sourceCategory: string | null,
  destinationCategory: string | null,
  fallback: string,
): Set<string> {
  const fields = [
    keyFieldOf(shapes, sourceCategory, fallback),
    keyFieldOf(shapes, destinationCategory, fallback),
  ].filter((field) => field.length > 0)
  return new Set(fields)
}

/** 从变更项里生成补丁：剔除定位字段，只保留真正改过的值。 */
export function buildPatch(
  entries: { field: string; after: unknown }[],
  locating: Set<string>,
): Record<string, unknown> {
  const patch: Record<string, unknown> = {}
  for (const entry of entries) {
    if (locating.has(entry.field)) continue
    patch[entry.field] = entry.after
  }
  return patch
}

/**
 * 与后端 `validator.is_empty` 同口径：`None` / 空白串 / 空数组 / 空对象都算「未填写」。
 *
 * 注意 `[]` 是**合法值**（类型正确），只是内容为空 —— 所以「未填写」不等于「类型错误」。
 */
export function isBlankValue(value: unknown): boolean {
  if (value === null || value === undefined) return true
  if (typeof value === 'string') return value.trim().length === 0
  if (Array.isArray(value)) return value.length === 0
  if (typeof value === 'object') return Object.keys(value as object).length === 0
  return false
}

/**
 * 目标结构下仍为空白的必填字段。
 *
 * 跨分类 / 跨结构移动时后端按**目标结构**重新校验必填，因此移动前就要把目标结构的
 * 必填项补齐（舌诊 `结构二` 需要 `region` + `correspondence` + `significance` + `pathogenesis`）。
 */
export function missingRequiredOf(
  shapes: ShapeSchema[],
  category: string | null,
  record: Record<string, unknown>,
): string[] {
  const shape = activeShapeOf(shapes, category)
  if (!shape || shape.required.length === 0) return []
  return shape.required.filter((name) => isBlankValue(record[name]))
}

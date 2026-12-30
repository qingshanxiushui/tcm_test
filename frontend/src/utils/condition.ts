/**
 * 条件树的构造与归一化工具。
 *
 * 与后端 `api/schemas/query.py` 的归一化规则保持一致（树的形状是唯一权威）：
 * 空组在发送前剔除，否则后端会把它当成「空 children 的 group」→ 全命中。
 */

import type { ConditionNode, GroupCondition, LeafCondition } from '@/types/query'
import type { FieldSchema, Operator } from '@/types/dataset'

/** 建立空叶子（字段与操作符由调用方随后填入）。 */
export function newLeaf(field = '', op: Operator = 'eq'): LeafCondition {
  return { kind: 'leaf', field, op, value: '' }
}

/** 建立空分组。 */
export function newGroup(logic: GroupCondition['logic'] = 'AND'): GroupCondition {
  return { kind: 'group', logic, children: [] }
}

/** 深拷贝（条件树是纯数据，`structuredClone` 足够）。 */
export function cloneNode<T extends ConditionNode>(node: T): T {
  return JSON.parse(JSON.stringify(node)) as T
}

/**
 * 按字段类型过滤操作符（架构设计文档 §4.5）。
 *
 * 五个模块的字段类型只有 `str` / `str|null` / `str[]` / `str[]|null` / `obj[]`，
 * 没有数值类型，因此 `gt` / `lt` 不会出现在任何字段的候选里 —— 这与后端
 * `operators.NUMERIC_OPERATORS` 的语义一致：它们只在数值比较时有意义。
 */
export function operatorsFor(field: FieldSchema, catalog: Operator[]): Operator[] {
  const numericOnly: Operator[] = ['gt', 'lt']
  const arrayType = field.type === 'str[]' || field.type === 'str[]|null'
  const isNumeric = /^(num|int|float|decimal)/.test(field.type)
  return catalog.filter((op) => {
    if (numericOnly.includes(op)) return isNumeric
    // `contains` / `in` 对数组与集合字段才有意义；对纯文本 `contains` 也成立（子串）。
    if (op === 'in') return arrayType || Boolean(field.set_field)
    return true
  })
}

/**
 * 递归剔除空叶子与空分组。
 *
 * 「空」的判据：叶子缺字段或（非 `exists` 时）取值为空字符串 / 空数组。
 * `exists` 的 `value` 是判定方向，`false` 是**有效值**，不能当作空值剔除。
 */
export function prune(node: ConditionNode | null | undefined): ConditionNode | null {
  if (!node) return null
  if (node.kind === 'leaf') {
    if (!node.field || !node.op) return null
    if (node.op === 'exists') return { ...node, value: node.value ?? true }
    const value = node.value
    if (value === '' || value === null || value === undefined) return null
    if (Array.isArray(value) && value.length === 0) return null
    return node
  }
  const children = node.children
    .map((child) => prune(child))
    .filter((child): child is ConditionNode => child !== null)
  if (children.length === 0) return null
  // `NOT` 必须恰有一个子节点，否则后端退化为 `AND`。
  const logic = node.logic === 'NOT' && children.length !== 1 ? 'AND' : node.logic
  return { kind: 'group', logic, children }
}

/** 顶层容器：总是 `AND` 分组（与后端 `_make_group(children, 'AND')` 一致）。 */
export function toRootTree(children: ConditionNode[]): GroupCondition | null {
  const pruned = children
    .map((child) => prune(child))
    .filter((child): child is ConditionNode => child !== null)
  if (pruned.length === 0) return null
  return { kind: 'group', logic: 'AND', children: pruned }
}

/** 统计叶子数，用于「N 个条件」提示与 `MAX_CONDITION_NODES` 预警。 */
export function countLeaves(node: ConditionNode | null | undefined): number {
  if (!node) return 0
  if (node.kind === 'leaf') return 1
  return node.children.reduce((sum, child) => sum + countLeaves(child), 0)
}

/** 统计全部节点数（后端上限 512）。 */
export function countNodes(node: ConditionNode | null | undefined): number {
  if (!node) return 0
  if (node.kind === 'leaf') return 1
  return 1 + node.children.reduce((sum, child) => sum + countNodes(child), 0)
}

/** 条件树的自然语言描述，用于回显「实际生效的查询」。 */
export function describeTree(node: ConditionNode | null | undefined): string {
  if (!node) return '无条件（全量）'
  if (node.kind === 'leaf') {
    const value = node.op === 'exists' ? (node.value === false ? '不存在' : '存在') : JSON.stringify(node.value)
    return `${node.field} ${node.op} ${value}`
  }
  if (node.logic === 'NOT') {
    // NOT 只允许一个子节点（后端会静默退化），用前缀表达而不是连接词。
    const child = node.children[0]
    return `非 (${child ? describeTree(child) : ''})`
  }
  const joiner = node.logic === 'AND' ? ' 且 ' : ' 或 '
  const parts = node.children.map((child) => describeTree(child))
  return `(${parts.join(joiner)})`
}

/** 判断条件树是否引用了某字段（用于分类约束提示）。 */
export function mentionsField(node: ConditionNode | null | undefined, field: string): boolean {
  if (!node) return false
  if (node.kind === 'leaf') return node.field === field
  return node.children.some((child) => mentionsField(child, field))
}

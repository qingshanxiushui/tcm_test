import { describe, expect, it } from 'vitest'

import type { FieldSchema, Operator } from '@/types/dataset'
import type { ConditionNode, GroupCondition, LeafCondition } from '@/types/query'
import {
  cloneNode,
  countLeaves,
  countNodes,
  describeTree,
  mentionsField,
  newGroup,
  newLeaf,
  operatorsFor,
  prune,
  toRootTree,
} from '@/utils/condition'

const CATALOG: Operator[] = ['eq', 'ne', 'contains', 'startsWith', 'endsWith', 'in', 'exists', 'gt', 'lt']

function field(name: string, type: string, setField = false): FieldSchema {
  return { name, type, label: name, description: '', set_field: setField } as FieldSchema
}

function leaf(fieldName: string, op: Operator, value: LeafCondition['value']): LeafCondition {
  return { kind: 'leaf', field: fieldName, op, value }
}

describe('newLeaf / newGroup', () => {
  it('建立空叶子时给出可用的默认操作符', () => {
    expect(newLeaf('名称')).toEqual({ kind: 'leaf', field: '名称', op: 'eq', value: '' })
    expect(newLeaf('名称', 'exists').op).toBe('exists')
  })

  it('建立空分组默认 AND', () => {
    expect(newGroup()).toEqual({ kind: 'group', logic: 'AND', children: [] })
    expect(newGroup('NOT').logic).toBe('NOT')
  })
})

describe('cloneNode', () => {
  it('返回深拷贝，与原节点不共享引用', () => {
    const original: GroupCondition = { kind: 'group', logic: 'AND', children: [leaf('a', 'eq', 'x')] }
    const copy = cloneNode(original)
    copy.children.push(leaf('b', 'eq', 'y'))
    expect(original.children).toHaveLength(1)
    expect(copy.children).toHaveLength(2)
  })
})

describe('operatorsFor', () => {
  it('文本字段不给 gt/lt（无数值类型），in 需要集合语义', () => {
    const ops = operatorsFor(field('名称', 'str'), CATALOG)
    expect(ops).not.toContain('gt')
    expect(ops).not.toContain('lt')
    expect(ops).not.toContain('in')
    expect(ops).toContain('contains')
    expect(ops).toContain('exists')
  })

  it('数组类型的字段开放 in', () => {
    const ops = operatorsFor(field('症状', 'str[]'), CATALOG)
    expect(ops).toContain('in')
  })

  it('set_field 标记的受控词表字段开放 in', () => {
    const ops = operatorsFor(field('证型', 'str', true), CATALOG)
    expect(ops).toContain('in')
  })

  it('数值类型才开放 gt / lt', () => {
    const ops = operatorsFor(field('次数', 'int'), CATALOG)
    expect(ops).toContain('gt')
    expect(ops).toContain('lt')
  })

  it('保持目录原有顺序', () => {
    expect(operatorsFor(field('名称', 'str'), CATALOG)).toEqual([
      'eq',
      'ne',
      'contains',
      'startsWith',
      'endsWith',
      'exists',
    ])
  })
})

describe('prune', () => {
  it('null / undefined 返回 null', () => {
    expect(prune(null)).toBeNull()
    expect(prune(undefined)).toBeNull()
  })

  it('剔除缺字段的叶子与空取值的叶子', () => {
    expect(prune(leaf('', 'eq', 'x'))).toBeNull()
    expect(prune(leaf('a', 'eq', ''))).toBeNull()
    expect(prune(leaf('a', 'eq', null))).toBeNull()
    expect(prune(leaf('a', 'in', []))).toBeNull()
  })

  it('保留有效叶子', () => {
    const node = leaf('a', 'eq', 'x')
    expect(prune(node)).toEqual(node)
  })

  it('exists 的 false 是有效判定方向，必须保留', () => {
    expect(prune(leaf('a', 'exists', false))).toEqual({ kind: 'leaf', field: 'a', op: 'exists', value: false })
  })

  it('exists 缺值时补 true', () => {
    expect(prune(leaf('a', 'exists', undefined))).toEqual({ kind: 'leaf', field: 'a', op: 'exists', value: true })
  })

  it('剔除空分组并递归剔除空子节点', () => {
    expect(prune(newGroup('AND'))).toBeNull()
    const group: GroupCondition = {
      kind: 'group',
      logic: 'AND',
      children: [leaf('a', 'eq', ''), leaf('b', 'eq', 'ok')],
    }
    const pruned = prune(group) as GroupCondition
    expect(pruned.children).toHaveLength(1)
  })

  it('NOT 有多个子节点时退化为 AND（与后端静默退化口径一致）', () => {
    const group: GroupCondition = {
      kind: 'group',
      logic: 'NOT',
      children: [leaf('a', 'eq', '1'), leaf('b', 'eq', '2')],
    }
    const pruned = prune(group) as GroupCondition
    expect(pruned.logic).toBe('AND')
    expect(pruned.children).toHaveLength(2)
  })

  it('NOT 恰好一个子节点时保留 NOT', () => {
    const pruned = prune({ kind: 'group', logic: 'NOT', children: [leaf('a', 'eq', '1')] }) as GroupCondition
    expect(pruned.logic).toBe('NOT')
  })
})

describe('toRootTree', () => {
  it('全部被剔除时返回 null（不发送空树）', () => {
    expect(toRootTree([leaf('a', 'eq', '')])).toBeNull()
    expect(toRootTree([])).toBeNull()
  })

  it('顶层固定为 AND 分组', () => {
    const tree = toRootTree([leaf('a', 'eq', '1'), leaf('b', 'eq', '2')])
    expect(tree).toEqual({
      kind: 'group',
      logic: 'AND',
      children: [leaf('a', 'eq', '1'), leaf('b', 'eq', '2')],
    })
  })

  it('即使输入是 NOT 分组，顶层仍是 AND（NOT 只能出现在内层）', () => {
    const tree = toRootTree([{ kind: 'group', logic: 'NOT', children: [leaf('a', 'eq', '1')] }])
    expect(tree?.logic).toBe('AND')
  })
})

describe('countLeaves / countNodes', () => {
  const tree: GroupCondition = {
    kind: 'group',
    logic: 'AND',
    children: [
      leaf('a', 'eq', '1'),
      { kind: 'group', logic: 'OR', children: [leaf('b', 'eq', '2'), leaf('c', 'eq', '3')] },
    ],
  }

  it('空输入计 0', () => {
    expect(countLeaves(null)).toBe(0)
    expect(countNodes(undefined)).toBe(0)
  })

  it('叶子数只计叶子', () => {
    expect(countLeaves(tree)).toBe(3)
    expect(countLeaves(leaf('a', 'eq', '1'))).toBe(1)
  })

  it('节点数包含分组自身', () => {
    expect(countNodes(tree)).toBe(5)
  })
})

describe('describeTree', () => {
  it('空树描述为全量', () => {
    expect(describeTree(null)).toBe('无条件（全量）')
  })

  it('exists 用自然语言表达判定方向', () => {
    expect(describeTree(leaf('a', 'exists', true))).toContain('存在')
    expect(describeTree(leaf('a', 'exists', false))).toContain('不存在')
  })

  it('分组按逻辑词连接', () => {
    const andTree = toRootTree([leaf('a', 'eq', '1'), leaf('b', 'eq', '2')])
    expect(describeTree(andTree)).toBe('(a eq "1" 且 b eq "2")')
    expect(describeTree({ kind: 'group', logic: 'OR', children: [leaf('a', 'eq', '1')] })).toBe('(a eq "1")')
  })

  it('NOT 用前缀表达，不与子节点连接', () => {
    expect(describeTree({ kind: 'group', logic: 'NOT', children: [leaf('a', 'eq', '1')] })).toBe('非 (a eq "1")')
    expect(describeTree({ kind: 'group', logic: 'NOT', children: [] })).toBe('非 ()')
  })
})

describe('mentionsField', () => {
  const tree: ConditionNode = {
    kind: 'group',
    logic: 'AND',
    children: [leaf('a', 'eq', '1'), { kind: 'group', logic: 'OR', children: [leaf('b', 'eq', '2')] }],
  }

  it('递归覆盖嵌套分组', () => {
    expect(mentionsField(tree, 'b')).toBe(true)
    expect(mentionsField(tree, 'c')).toBe(false)
    expect(mentionsField(null, 'a')).toBe(false)
  })
})

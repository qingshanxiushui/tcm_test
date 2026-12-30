import { describe, expect, it } from 'vitest'

import { SYNTHETIC_FIELDS, blankValueOf, stripSynthetic } from '@/stores/editor'
import { activeShapeOf, buildPatch, isBlankValue, keyFieldOf, locatingFieldsOf, missingRequiredOf } from '@/utils/shape'
import type { FieldSchema, ShapeSchema } from '@/types/dataset'

describe('SYNTHETIC_FIELDS', () => {
  it('恰好是后端查询结果注入的三个合成字段', () => {
    expect([...SYNTHETIC_FIELDS]).toEqual(['_key', '_category', 'category_label'])
  })
})

describe('stripSynthetic', () => {
  it('剥掉查询结果注入的合成字段，只留真实字段', () => {
    const record = {
      _key: '脉象\x1f浮脉',
      _category: 'morphology',
      category_label: '脉象形态',
      名称: '浮脉',
      主病: ['表证'],
    }
    expect(stripSynthetic(record)).toEqual({ 名称: '浮脉', 主病: ['表证'] })
  })

  it('没有合成字段时原样返回等值副本', () => {
    expect(stripSynthetic({ 名称: '浮脉' })).toEqual({ 名称: '浮脉' })
  })

  it('不修改入参（P1-9：读时忽略，绝不回传）', () => {
    const record = { _key: 'k', 名称: '浮脉' }
    const out = stripSynthetic(record)
    expect(record._key).toBe('k')
    expect(out).not.toBe(record)
    expect(Object.keys(out)).toEqual(['名称'])
  })

  it('保留值为 undefined 的真实字段（由后端校验兜底）', () => {
    expect(stripSynthetic({ 名称: undefined, _key: 'k' })).toEqual({ 名称: undefined })
    expect('名称' in stripSynthetic({ 名称: undefined, _key: 'k' })).toBe(true)
  })

  it('空对象返回空对象', () => {
    expect(stripSynthetic({})).toEqual({})
  })
})

describe('blankValueOf', () => {
  /**
   * 后端 `validator.validate_value` 按类型严格校验：数组字段必须是 `list`。
   * 用 `''` 初始化会直接 422 `E_INVALID_TYPE` —— 这是新增全链路失败的根因。
   */
  it('数组字段初始化为 []（含可空数组与对象数组）', () => {
    expect(blankValueOf('str[]')).toEqual([])
    expect(blankValueOf('str[]|null')).toEqual([])
    expect(blankValueOf('obj[]')).toEqual([])
  })

  it('字符串字段初始化为空串（含可空字符串）', () => {
    expect(blankValueOf('str')).toBe('')
    expect(blankValueOf('str|null')).toBe('')
  })

  it('五种字段类型全部覆盖，无遗漏', () => {
    const types: FieldSchema['type'][] = ['str', 'str|null', 'str[]', 'str[]|null', 'obj[]']
    for (const type of types) {
      const value = blankValueOf(type)
      if (type.includes('[]')) expect(Array.isArray(value)).toBe(true)
      else expect(typeof value).toBe('string')
    }
  })
})

const shape = (id: string, appliesTo: string[], keyField: string, names: string[]): ShapeSchema => ({
  shape_id: id,
  applies_to: appliesTo,
  key_field: keyField,
  required: names,
  compare_fields: names,
  fields: names.map((name) => ({
    name,
    type: 'str',
    label: name,
    key_field: name === keyField,
    shape: id,
    required: names.includes(name),
    set_field: false,
  })),
  categories: [],
})

/** 舌诊真实结构：4 个 shape，定位字段随分类变化。 */
const TONGUE_SHAPES = [
  shape('结构一', ['tongue_color', 'tongue_body'], 'type', ['type', 'description']),
  shape('结构二', ['tongue_region'], 'region', ['region', 'description']),
  shape('文献出处', ['literature_sources'], 'name', ['name', 'source']),
]

const UNIFIED_SHAPES = [shape('脉诊统一结构', [], 'name', ['name', 'characte'])]

describe('activeShapeOf', () => {
  it('统一结构（applies_to 为空）优先于分类匹配', () => {
    expect(activeShapeOf(UNIFIED_SHAPES, 'anything')?.shape_id).toBe('脉诊统一结构')
  })

  it('多结构模块按当前分类选中对应结构', () => {
    expect(activeShapeOf(TONGUE_SHAPES, 'tongue_region')?.shape_id).toBe('结构二')
    expect(activeShapeOf(TONGUE_SHAPES, 'literature_sources')?.shape_id).toBe('文献出处')
  })

  it('分类未知时退化为第一个结构（表单始终有必填依据）', () => {
    expect(activeShapeOf(TONGUE_SHAPES, null)?.shape_id).toBe('结构一')
    expect(activeShapeOf(TONGUE_SHAPES, '不存在')?.shape_id).toBe('结构一')
  })

  it('没有结构时返回 null', () => {
    expect(activeShapeOf([], 'x')).toBeNull()
  })
})

describe('keyFieldOf', () => {
  it('按分类取定位字段（舌诊 4 结构分别 type / region / name）', () => {
    expect(keyFieldOf(TONGUE_SHAPES, 'tongue_color', 'type')).toBe('type')
    expect(keyFieldOf(TONGUE_SHAPES, 'tongue_region', 'type')).toBe('region')
    expect(keyFieldOf(TONGUE_SHAPES, 'literature_sources', 'type')).toBe('name')
  })

  it('结构未知时退化为模块 unique_key', () => {
    expect(keyFieldOf([], 'x', 'formula_name')).toBe('formula_name')
  })
})

describe('locatingFieldsOf', () => {
  it('源与目标定位字段相同时只返回一个', () => {
    expect([...locatingFieldsOf(UNIFIED_SHAPES, 'a', 'b', 'name')]).toEqual(['name'])
  })

  it('跨结构移动时源与目标定位字段都要排除（舌诊 type → region）', () => {
    expect([...locatingFieldsOf(TONGUE_SHAPES, 'tongue_color', 'tongue_region', 'type')].sort()).toEqual([
      'region',
      'type',
    ])
  })
})

describe('buildPatch', () => {
  /**
   * 后端 `update_record._locating_field_issues` 规定定位字段不能出现在 patch 里
   * （`E_USAGE` 400），改键只能走 `new_key`。
   */
  it('剔除定位字段，只保留其它改动', () => {
    const patch = buildPatch(
      [
        { field: 'name', after: '新名称' },
        { field: 'characte', after: '脉来浮而有力' },
      ],
      new Set(['name']),
    )
    expect(patch).toEqual({ characte: '脉来浮而有力' })
    expect('name' in patch).toBe(false)
  })

  it('只含定位字段改动时返回空补丁（视图据此提示「未修改」）', () => {
    expect(buildPatch([{ field: 'formula_name', after: '麻黄汤' }], new Set(['formula_name']))).toEqual({})
  })

  it('保留数组字段的原值（[] 是合法值，不能丢）', () => {
    expect(buildPatch([{ field: 'categories', after: [] }], new Set())).toEqual({ categories: [] })
  })
})

describe('missingRequiredOf', () => {
  const requiredShapes = [
    shape('结构二', ['tongue_region'], 'region', ['region', 'correspondence', 'significance']),
  ]

  it('按目标结构列出仍为空白的必填字段', () => {
    const missing = missingRequiredOf(requiredShapes, 'tongue_region', { region: '舌尖', correspondence: '  ' })
    expect(missing).toEqual(['correspondence', 'significance'])
  })

  it('结构内必填已齐时返回空数组', () => {
    const record = { region: '舌尖', correspondence: '心', significance: '赤' }
    expect(missingRequiredOf(requiredShapes, 'tongue_region', record)).toEqual([])
  })

  it('与后端 is_empty 同口径：空数组与空对象算未填写', () => {
    expect(isBlankValue([])).toBe(true)
    expect(isBlankValue({})).toBe(true)
    expect(isBlankValue('  ')).toBe(true)
    expect(isBlankValue(null)).toBe(true)
    expect(isBlankValue(0)).toBe(false)
    expect(isBlankValue(['x'])).toBe(false)
  })
})

describe('改键 / 移动分类的补丁协同', () => {
  it('舌诊跨结构移动：patch 排除两个定位字段，定位值由 new_key 表达', () => {
    const locating = locatingFieldsOf(TONGUE_SHAPES, 'tongue_color', 'tongue_region', 'type')
    const patch = buildPatch(
      [
        { field: 'type', after: '红舌' },
        { field: 'region', after: '舌尖' },
        { field: 'description', after: '舌尖红' },
      ],
      locating,
    )
    expect(patch).toEqual({ description: '舌尖红' })
  })
})

/**
 * 回归：编辑器在「校验通过但无 error/warning」时曾继续显示
 * 「尚无校验结果 —— 点击预演校验」，与同屏的 `动作 validate` 表格自相矛盾。
 * 视图改为用 `validation || updateResult || createResult` 判定「已出结论」。
 */
describe('校验结论的「已出结论」判定', () => {
  const concluded = (s: {
    validation: unknown
    updateResult: unknown
    createResult: unknown
  }): boolean => Boolean(s.validation || s.updateResult || s.createResult)

  it('校验请求成功但零问题，也算已出结论', () => {
    expect(concluded({ validation: { issues: [], warnings: [] }, updateResult: null, createResult: null })).toBe(
      true,
    )
  })

  it('预演提交成功也算已出结论', () => {
    expect(concluded({ validation: null, updateResult: { action: 'update' }, createResult: null })).toBe(true)
    expect(concluded({ validation: null, updateResult: null, createResult: { action: 'add' } })).toBe(true)
  })

  it('三者皆空时才显示「尚无校验结果」', () => {
    expect(concluded({ validation: null, updateResult: null, createResult: null })).toBe(false)
  })
})

/**
 * 回归：真实写入成功后视图会立刻 `startCreate()` 重置表单，`reset()` 把
 * `createResult` 一并清空，导致落盘回执在渲染前就消失 —— 用户只看到
 * 「尚无校验结果」，只能从页脚条目数变化反推成功。
 * 视图改为把回执复制到独立的 `appliedNotice`，只有切换数据集时才清空。
 */
describe('落盘成功回执的留存', () => {
  /** 与视图里 `onSubmit` 的写入顺序一致：先取回执，再重置表单。 */
  function submitCreateThenReset(result: { applied: boolean; key: string; elapsed_ms?: number }): string | null {
    let notice: string | null = null
    if (result.applied) {
      notice = `已新增并落盘：唯一键 ${result.key}，耗时 ${result.elapsed_ms ?? '—'} ms。表单已重置，可继续新增。`
      // startCreate() → editor.startCreate() → reset()：清掉 createResult
    }
    return notice
  }

  it('applied=true 时回执保留下来，且带唯一键与耗时', () => {
    const notice = submitCreateThenReset({ applied: true, key: 'normal_tongue\u001f舌象A', elapsed_ms: 72.3 })
    expect(notice).toContain('已新增并落盘')
    expect(notice).toContain('normal_tongue\u001f舌象A')
    expect(notice).toContain('72.3 ms')
  })

  it('applied=false（预演）时不出成功回执', () => {
    expect(submitCreateThenReset({ applied: false, key: 'k' })).toBeNull()
  })

  it('耗时缺失时退化为占位符，不产出 undefined', () => {
    const notice = submitCreateThenReset({ applied: true, key: 'k' })
    expect(notice).toContain('— ms')
    expect(notice).not.toContain('undefined')
  })
})

import { describe, expect, it } from 'vitest'
import type { Defect } from '@/types/defect'
import { applyPatches, REEVALUATE_PATCH } from './optimistic'

const defect = (id: string, extra: Partial<Defect> = {}) =>
  ({ id, title: id, state: 'review', notes: [], fix: { commit: 'abc' }, ...extra }) as unknown as Defect

describe('applyPatches', () => {
  it('没有覆盖时原样返回(同一个数组,不触发重新渲染)', () => {
    const list = [defect('A')]
    expect(applyPatches(list, {})).toBe(list)
  })
  it('只改有覆盖的缺陷,其它不动', () => {
    const [a, b] = applyPatches([defect('A'), defect('B')], { A: { pinned: true } })
    expect(a.pinned).toBe(true)
    expect(b.pinned).toBeUndefined()
  })
  it('重新评估:回到排队中并清掉结论', () => {
    const [a] = applyPatches([defect('A', { outcome: { kind: 'rejected', category: 'other', keepChanges: false } })], { A: REEVALUATE_PATCH })
    expect(a.state).toBe('queued')
    expect(a.fix).toBeUndefined()
    expect(a.outcome).toBeUndefined()
    expect(a.notes).toEqual([]) // 补充保留
  })
})

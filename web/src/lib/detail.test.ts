import { describe, expect, it } from 'vitest'
import type { Defect } from '@/types/defect'
import type { DefectList } from '@/types/list'
import { nextReviewFor, partialResult } from './detail'

const defect = (id: string, state: Defect['state']): Defect => ({
  id, title: id, type: 'Bug', priority: 'Major', requirement: 'r', version: 'v', reporter: 'x',
  createdAt: new Date().toISOString(), description: '', state,
})
const list = (id: string, defectIds: string[]): DefectList => ({
  id, name: `清单${id}`, createdAt: new Date().toISOString(), defectIds, pinned: false,
})

describe('partialResult', () => {
  it('第 0 步还没有结论', () => {
    expect(partialResult({ id: 'BUG-1', step: 0 })).toEqual([['正在分析缺陷描述,还没有得出结论']])
  })
  it('第 1 步有判断和置信度', () => {
    expect(partialResult({ id: 'BUG-1', step: 1, pause: { cause: 'user', at: '', confidence: 92 } })).toEqual([
      ['判断完成:可通过修改代码解决,置信度 92%'],
    ])
  })
  it('第 2 步有分支、已有结果和工作目录说明', () => {
    const r = partialResult({ id: 'BUG-1', step: 2, pause: { cause: 'user', at: '', note: '完成了 3 个用例' } })
    expect(r).toHaveLength(4)
    expect(r[1]).toEqual(['已基于 main 创建临时分支 ', { code: 'fixmate/BUG-1' }])
    expect(r[2]).toEqual(['完成了 3 个用例'])
  })
})

describe('nextReviewFor', () => {
  const a = defect('A', 'accepted'), b = defect('B', 'review'), c = defect('C', 'review')
  const all = [a, b, c]
  const lists = [list('L1', ['A', 'B', 'C']), list('L2', ['A']), list('L3', ['B'])]
  it('没有查看清单时,在全部缺陷里按顺序取下一个待审核', () => {
    const r = nextReviewFor(a, all, lists, null)
    expect(r?.next.id).toBe('B')
    expect(r?.count).toBe(2)
    expect(r?.list).toBeUndefined()
  })
  it('正在查看的清单里有它时,只在这个清单里找', () => {
    const r = nextReviewFor(a, all, lists, 'L1')
    expect(r?.list?.id).toBe('L1')
    expect(r?.count).toBe(2)
    expect(nextReviewFor(a, all, [list('L1', ['A', 'C'])], 'L1')?.next.id).toBe('C')
  })
  it('正在查看的清单不含该缺陷时,当作看全部', () => {
    const r = nextReviewFor(a, all, lists, 'L3')
    expect(r?.list).toBeUndefined()
    expect(r?.next.id).toBe('B')
  })
  it('没有待审核的缺陷时返回空', () => {
    expect(nextReviewFor(a, [a], lists, null)).toBeUndefined()
  })
  it('不把自己算作下一个', () => {
    expect(nextReviewFor(b, all, lists, null)?.next.id).toBe('C')
  })
})

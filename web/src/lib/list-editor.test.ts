import { describe, expect, it } from 'vitest'
import type { Defect } from '@/types/defect'
import {
  distinctValues,
  matchesText,
  emptyFilter,
  filterCount,
  filterDefects,
  hiddenSelectedCount,
  listedIds,
  selectAllVisible,
  toggleItem,
} from './list-editor'

const mk = (id: string, o: Partial<Defect> = {}): Defect => ({
  id,
  title: id,
  type: 'Bug',
  priority: 'Major',
  requirement: '账号体系改版',
  version: 'v3.8.0',
  reporter: '',
  createdAt: '',
  description: '',
  state: 'queued',
  notes: [],
  ...o,
})

const defects = [
  mk('A', { type: 'Bug', priority: 'Blocker' }),
  mk('B', { type: '建议', priority: 'Minor', version: 'v3.7.2' }),
  mk('C', { type: 'Bug', priority: 'Minor', requirement: '报表中心' }),
]
const lists = [{ defectIds: ['A'] }]

describe('清单编辑器的筛选', () => {
  it('没有条件时不过滤', () => {
    expect(filterDefects(defects, emptyFilter(), lists)).toHaveLength(3)
    expect(filterCount(emptyFilter())).toBe(0)
  })
  it('类型和优先级内部是「或」,之间是「且」', () => {
    const f = { ...emptyFilter(), types: new Set(['Bug' as const, '建议' as const]), priorities: new Set(['Minor' as const]) }
    expect(filterDefects(defects, f, lists).map((d) => d.id)).toEqual(['B', 'C'])
    expect(filterCount(f)).toBe(3)
  })
  it('按版本和需求精确匹配', () => {
    expect(filterDefects(defects, { ...emptyFilter(), version: 'v3.7.2' }, lists).map((d) => d.id)).toEqual(['B'])
    expect(filterDefects(defects, { ...emptyFilter(), requirement: '报表中心' }, lists).map((d) => d.id)).toEqual(['C'])
  })
  it('只看未入清单的缺陷', () => {
    expect(filterDefects(defects, { ...emptyFilter(), unlistedOnly: true }, lists).map((d) => d.id)).toEqual(['B', 'C'])
  })
  it('候选值去重并保持顺序', () => {
    expect(distinctValues(defects, 'version')).toEqual(['v3.8.0', 'v3.7.2'])
  })
  it('列出所有已入清单的缺陷', () => {
    expect([...listedIds([{ defectIds: ['A', 'B'] }, { defectIds: ['B', 'C'] }])].sort()).toEqual(['A', 'B', 'C'])
  })
})

describe('已选集合运算', () => {
  it('切换不修改原集合', () => {
    const s = new Set(['A'])
    expect([...toggleItem(s, 'B')]).toEqual(['A', 'B'])
    expect([...toggleItem(s, 'A')]).toEqual([])
    expect([...s]).toEqual(['A'])
  })
  it('全选只加入当前可见的,保留已选的隐藏项', () => {
    const next = selectAllVisible(new Set(['Z']), [{ id: 'A' }, { id: 'B' }])
    expect([...next].sort()).toEqual(['A', 'B', 'Z'])
  })
  it('统计被筛选隐藏的已选数量', () => {
    expect(hiddenSelectedCount(new Set(['A', 'Z', 'Y']), [{ id: 'A' }])).toBe(2)
  })
})


describe('matchesText(版本、需求的模糊匹配)', () => {
  const target = '【Journey】赛季31-圣诞欢乐(Christmas Cheer)mini3棋盘'
  it('关键词是目标的一部分就匹配,不用输完整', () => {
    for (const q of ['圣诞', 'cheer', 'Christmas', 'mini3', '31', '赛季31']) expect(matchesText(q, target)).toBe(true)
  })
  it('不分大小写,_ - 空格括号都不影响:christmas_cheer 能找到 Christmas Cheer', () => {
    for (const q of ['christmas_cheer', 'CHRISTMAS-CHEER', 'christmas cheer', 'christmascheer', '（Christmas Cheer）']) {
      expect(matchesText(q, target)).toBe(true)
    }
  })
  it('多个词要同时出现,顺序随意', () => {
    expect(matchesText('圣诞 mini3', target)).toBe(true)
    expect(matchesText('mini3 圣诞', target)).toBe(true)
    expect(matchesText('圣诞 万圣节', target)).toBe(false)
  })
  it('不相关的不匹配;空关键词和只有符号的关键词不限制', () => {
    expect(matchesText('万圣节', target)).toBe(false)
    expect(matchesText('', target)).toBe(true)
    expect(matchesText(' _ - ', target)).toBe(true)
  })
})

describe('规划版本的写法', () => {
  it('输入 12.14 或 12.14-12.18 能找到 (Journey)12.14-12.18发版计划', () => {
    const v = '(Journey)12.14-12.18发版计划'
    for (const q of ['12.14', '12.14-12.18', '12.18', 'journey 12.14', '发版计划']) expect(matchesText(q, v)).toBe(true)
    expect(matchesText('12.7', v)).toBe(false)
  })
})

describe('版本、需求筛选是模糊匹配,不再要求完全一致', () => {
  it('只输入一部分关键词也能筛出来', () => {
    expect(filterDefects(defects, { ...emptyFilter(), requirement: '账号' }, lists).map((d) => d.id)).toEqual(['A', 'B'])
    expect(filterDefects(defects, { ...emptyFilter(), requirement: '报表' }, lists).map((d) => d.id)).toEqual(['C'])
    expect(filterDefects(defects, { ...emptyFilter(), version: '3.7' }, lists).map((d) => d.id)).toEqual(['B'])
  })
  it('筛选个数仍然按「填了关键词」算一个', () => {
    expect(filterCount({ ...emptyFilter(), version: '3.8', requirement: '账号' })).toBe(2)
  })
})

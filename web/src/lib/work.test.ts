import { describe, expect, it } from 'vitest'
import type { Defect } from '@/types/defect'
import type { DefectList } from '@/types/list'
import {
  firstReview,
  groupDefects,
  needsYouCount,
  orderWithGhosts,
  pausedHighlight,
  pickViewList,
  rowExtra,
  urgentSummary,
  waitingBanner,
  waitSummary,
} from './work'

const d = (id: string, state: Defect['state'], extra: Partial<Defect> = {}): Defect => ({
  id, title: id, type: 'Bug', priority: 'Major', requirement: 'r', version: 'v', reporter: 'x',
  createdAt: '2026-11-01T00:00:00Z', description: '', state, ...extra,
})
const l = (id: string, state: DefectList['state']): DefectList => ({ id, name: id, createdAt: '', defectIds: [], state })

describe('缺陷页辅助', () => {
  it('firstReview 取第一个待审核并可排除', () => {
    const ds = [d('a', 'accepted'), d('b', 'review'), d('c', 'review')]
    expect(firstReview(ds)?.id).toBe('b')
    expect(firstReview(ds, 'b')?.id).toBe('c')
  })
  it('被移出的缺陷插回原来的位置', () => {
    expect(orderWithGhosts(['a', 'c'], { b: 1 })).toEqual(['a', 'b', 'c'])
    expect(orderWithGhosts(['a'], { z: 9 })).toEqual(['a', 'z'])
    expect(orderWithGhosts(['a', 'b'], { b: 0 })).toEqual(['a', 'b'])
  })
  it('清单选择:选中的 > 处理中的 > 第一个', () => {
    const ls = [l('x', 'pending'), l('y', 'running'), l('z', 'done')]
    expect(pickViewList(ls, 'z')?.id).toBe('z')
    expect(pickViewList(ls, 'nope')?.id).toBe('y')
    expect(pickViewList([l('x', 'pending')], null)?.id).toBe('x')
    expect(pickViewList([], null)).toBeUndefined()
  })
  it('进度说明', () => {
    expect(rowExtra(d('a', 'analyzing', { step: 1 }))).toBe(' · 基于 main 建临时分支…')
    expect(rowExtra(d('a', 'paused', { step: 2, pause: { cause: 'user', at: '' } }))).toBe(' · 暂停于「修改代码并提交」')
    expect(rowExtra(d('a', 'paused', { pause: { cause: 'preempted', at: '' } }))).toBe(' · 紧急插队,已暂停')
    expect(rowExtra(d('a', 'queued'))).toBe('')
  })
  it('暂停高亮优先用户手动暂停的', () => {
    const ds = [d('a', 'paused', { pause: { cause: 'preempted', at: '' } }), d('b', 'paused', { pause: { cause: 'user', at: '' } })]
    expect(pausedHighlight(ds)?.id).toBe('b')
    expect(pausedHighlight([d('c', 'queued')])).toBeUndefined()
  })
  it('紧急提示条信息', () => {
    const s = urgentSummary([d('a', 'queued'), d('b', 'analyzing'), d('c', 'review')])
    expect(s.left.map((x) => x.id)).toEqual(['a', 'b'])
    expect(s.current.id).toBe('b')
    expect(s.ready?.id).toBe('c')
  })
})

const HOUR = 3_600_000
const wait = (round: number, askedAgoH: number, name = '张德宁'): Defect['wait'] => ({
  askedName: name, round, maxRounds: 3, askedAt: new Date(Date.now() - askedAgoH * HOUR).toISOString(),
  deadlineAt: new Date(Date.now() + 70 * HOUR).toISOString(), lastCheckedAt: new Date().toISOString(),
  questions: ['是哪个活动?'], thread: [],
})
const paused = (cause: 'user' | 'preempted') => ({ cause, at: '2026-11-01T00:00:00Z' })

describe('缺陷页按「需要我做什么」分组', () => {
  const ids = (ds: Defect[]) => ds.map((x) => x.id)

  it('球在你手里的:待审核、你手动暂停的、出错暂停的', () => {
    const g = groupDefects([d('r', 'review'), d('p', 'paused', { pause: paused('user') })], [])
    expect(ids(g.needsYou)).toEqual(['r', 'p'])
  })
  it('AI 在做的:处理中、排队中、被插队打断(会自动恢复)的', () => {
    const g = groupDefects([d('a', 'analyzing'), d('q', 'queued'), d('x', 'paused', { pause: paused('preempted') })], [])
    expect(ids(g.ai)).toEqual(['a', 'q', 'x'])
    expect(g.needsYou).toEqual([])
  })
  it('球在别人手里的:等待补充,单独一组', () => {
    const g = groupDefects([d('w', 'waiting_reply', { wait: wait(1, 3) })], [])
    expect(ids(g.waiting)).toEqual(['w'])
    expect(g.needsYou).toEqual([])
    expect(g.ai).toEqual([])
  })
  it('已处理的:已接受、已拒绝、已跳过', () => {
    const g = groupDefects([d('a', 'accepted'), d('r', 'rejected'), d('s', 'passed')], [])
    expect(ids(g.done)).toEqual(['a', 'r', 's'])
  })
  it('每个缺陷只在一个分组里,不多不少', () => {
    const all = [d('1', 'review'), d('2', 'analyzing'), d('3', 'queued'), d('4', 'waiting_reply', { wait: wait(1, 1) }),
      d('5', 'paused', { pause: paused('user') }), d('6', 'paused', { pause: paused('preempted') }),
      d('7', 'accepted'), d('8', 'rejected'), d('9', 'passed')]
    const g = groupDefects(all, [])
    expect([...g.needsYou, ...g.ai, ...g.waiting, ...g.done].map((x) => x.id).sort()).toEqual(ids(all).sort())
  })
  it('紧急缺陷排在各组的最前面', () => {
    const urgent: DefectList = { ...l('U', 'running'), urgent: true, defectIds: ['b'] }
    const g = groupDefects([d('a', 'queued'), d('b', 'queued'), d('c', 'queued')], [urgent])
    expect(ids(g.ai)).toEqual(['b', 'a', 'c'])
  })
  it('只看某个清单时,只显示里面的缺陷,其余按原来的分组', () => {
    const list: DefectList = { ...l('L', 'running'), defectIds: ['a'] }
    const g = groupDefects([d('a', 'queued'), d('b', 'queued')], [list], 'L')
    expect(ids(g.ai)).toEqual(['a'])
  })
  it('过滤用的清单不存在时当作「全部」,不会显示成空白页', () => {
    expect(ids(groupDefects([d('a', 'queued')], [], 'gone').ai)).toEqual(['a'])
  })
  it('每组内部保持传入的顺序(自动处理按到达顺序)', () => {
    expect(ids(groupDefects([d('z', 'queued'), d('a', 'queued')], []).ai)).toEqual(['z', 'a'])
  })
})

describe('等待补充的说明', () => {
  it('写明在等谁、第几轮、已等多久', () => {
    const text = waitSummary(d('w', 'waiting_reply', { wait: wait(2, 3, '李辰') }))
    expect(text).toContain('李辰')
    expect(text).toContain('第 2 轮')
    expect(text).toContain('3 小时')
  })
  it('不到一小时按分钟说', () => {
    expect(waitSummary(d('w', 'waiting_reply', { wait: wait(1, 0.33) }))).toMatch(/\d+ 分钟/)
  })
  it('超过一天按天说', () => {
    expect(waitSummary(d('w', 'waiting_reply', { wait: wait(1, 30) }))).toContain('1 天')
  })
  it('不是等待补充的缺陷没有说明', () => {
    expect(waitSummary(d('q', 'queued'))).toBe('')
  })
  it('等待补充的行在第二行末尾带上这段说明', () => {
    expect(rowExtra(d('w', 'waiting_reply', { wait: wait(1, 2) }))).toContain('张德宁')
  })
})

describe('需要你处理的数量(导航上的角标)', () => {
  it('只算球在你手里的,不算 AI 在做的和等别人回复的', () => {
    const ds = [d('1', 'review'), d('2', 'review'), d('3', 'analyzing'), d('4', 'waiting_reply', { wait: wait(1, 1) }),
      d('5', 'paused', { pause: paused('user') }), d('6', 'paused', { pause: paused('preempted') }), d('7', 'accepted')]
    expect(needsYouCount(ds)).toBe(3)
  })
  it('没有时是 0,角标就不显示', () => {
    expect(needsYouCount([d('1', 'analyzing')])).toBe(0)
  })
})

describe('waitingBanner 顶部提示条', () => {
  const NOW = new Date('2026-12-04T12:00:00Z').getTime()
  const w = (name: string, askedAt: string) =>
    ({ state: 'waiting_reply', wait: { askedName: name, askedAt } }) as unknown as Defect
  it('没有在等的缺陷时不显示', () => expect(waitingBanner([], NOW)).toBeNull())
  it('统计个数、在等哪些人、最久等了多久', () => {
    const b = waitingBanner([w('张德宁', '2026-12-04T09:00:00Z'), w('李辰', '2026-12-04T11:40:00Z'), w('张德宁', '2026-12-04T10:00:00Z')], NOW)
    expect(b).toEqual({ count: 3, names: ['张德宁', '李辰'], longest: '3 小时' })
  })
})

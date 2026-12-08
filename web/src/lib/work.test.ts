import { describe, expect, it } from 'vitest'
import type { Defect } from '@/types/defect'
import type { DefectList } from '@/types/list'
import { groupDefects, listPinInfo, needsYouCount, queuePosition, rowExtra, waitingBanner, waitSummary } from './work'

const d = (id: string, state: Defect['state'], extra: Partial<Defect> = {}): Defect => ({
  id, title: id, type: 'Bug', priority: 'Major', requirement: 'r', version: 'v', reporter: 'x',
  createdAt: '2026-11-01T00:00:00Z', description: '', state, ...extra,
})

describe('缺陷页辅助', () => {
  it('进度说明', () => {
    expect(rowExtra(d('a', 'analyzing', { step: 1 }))).toBe(' · 基于 main 建临时分支…')
    expect(rowExtra(d('a', 'paused', { step: 2, pause: { cause: 'user', reason: 'error', at: '' } }))).toBe(' · 停在「修改代码并提交」,处理出错,需要你处理')
    expect(rowExtra(d('a', 'paused', { step: 0, pause: { cause: 'user', reason: 'needs_info', at: '' } }))).toBe(' · 停在「判断是否可修复」,信息不足,需要你补充')
    expect(rowExtra(d('a', 'paused', { step: 2, pause: { cause: 'user', at: '' } }))).toBe(' · 停在「修改代码并提交」,处理出错,需要你处理') // 没有原因的旧数据按出错
    expect(rowExtra(d('a', 'paused', { pause: { cause: 'preempted', at: '' } }))).toBe(' · 让位给置顶缺陷,稍后自动恢复')
    expect(rowExtra(d('a', 'queued'))).toBe('')
  })
  it('queuePosition 只数会被轮到的缺陷:已处理、等待补充、用户暂停的不占位置', () => {
    const ds = [d('a', 'analyzing'), d('x', 'accepted'), d('c', 'waiting_reply'), d('u', 'paused', { pause: paused('user') }), d('b', 'queued')]
    expect(queuePosition(ds, 'a')).toBe(1)
    expect(queuePosition(ds, 'b')).toBe(2)
    expect(queuePosition(ds, 'c')).toBe(0)
    expect(queuePosition(ds, 'u')).toBe(0)
    expect(queuePosition(ds, 'x')).toBe(0)
    expect(queuePosition(ds, 'nope')).toBe(0)
  })
})

const HOUR = 3_600_000
const wait = (round: number, askedAgoH: number, name = '张德宁'): Defect['wait'] => ({
  askedName: name, round, maxRounds: 3, askedAt: new Date(Date.now() - askedAgoH * HOUR).toISOString(),
  deadlineAt: new Date(Date.now() + 70 * HOUR).toISOString(), lastCheckedAt: new Date().toISOString(),
  questions: ['是哪个活动?'], thread: [],
})
const paused = (cause: 'user' | 'preempted') => ({ cause, at: '2026-11-01T00:00:00Z' })

describe('缺陷页分组:需要你处理、处理中、等对方回复、已处理', () => {
  const ids = (ds: Defect[]) => ds.map((x) => x.id)

  it('需要你处理:待审核,以及系统处理不了、转给你的已暂停(出错、信息不足但创建人是你)', () => {
    const g = groupDefects([d('r', 'review'), d('q', 'queued'), d('u', 'paused', { pause: paused('user') })], [])
    expect(ids(g.needsYou)).toEqual(['r', 'u'])
    expect(ids(g.working)).toEqual(['q'])
  })
  it('处理中:真正按顺序轮到的:处理中、排队中、给置顶缺陷让位的已暂停', () => {
    const g = groupDefects([d('a', 'analyzing'), d('q', 'queued'), d('x', 'paused', { pause: paused('preempted') })], [])
    expect(ids(g.working)).toEqual(['a', 'q', 'x'])
    expect(g.needsYou).toEqual([])
    expect(g.waiting).toEqual([])
  })
  it('等对方回复:只有等待补充的,不在处理顺序里', () => {
    const g = groupDefects([d('u', 'paused', { pause: paused('user') }), d('w', 'waiting_reply', { wait: wait(1, 3) }), d('q', 'queued')], [])
    expect(ids(g.waiting)).toEqual(['w'])
    expect(ids(g.working)).toEqual(['q'])
  })
  it('已处理:已接受、已拒绝、已跳过', () => {
    const g = groupDefects([d('a', 'accepted'), d('r', 'rejected'), d('s', 'passed')], [])
    expect(ids(g.done)).toEqual(['a', 'r', 's'])
  })
  it('每个缺陷只在一个分组里,不多不少', () => {
    const all = [d('1', 'review'), d('2', 'analyzing'), d('3', 'queued'), d('4', 'waiting_reply', { wait: wait(1, 1) }),
      d('5', 'paused', { pause: paused('user') }), d('6', 'paused', { pause: paused('preempted') }),
      d('7', 'accepted'), d('8', 'rejected'), d('9', 'passed')]
    const g = groupDefects(all, [])
    expect([...g.needsYou, ...g.working, ...g.waiting, ...g.done].map((x) => x.id).sort()).toEqual(ids(all).sort())
  })
  it('每组内部保持传入的顺序:处理中从上到下就是处理顺序(后端已经排好,前端不重排)', () => {
    expect(ids(groupDefects([d('z', 'queued', { pinned: true }), d('a', 'queued'), d('m', 'queued')], []).working)).toEqual(['z', 'a', 'm'])
  })
  it('只看某个清单时,只显示里面的缺陷,相对顺序不变,所有分组都按同样的规则', () => {
    const list: DefectList = { id: 'L', name: 'L', createdAt: '', defectIds: ['c', 'a', 'r'] }
    const g = groupDefects([d('a', 'queued'), d('b', 'queued'), d('c', 'queued'), d('r', 'review')], [list], 'L')
    expect(ids(g.working)).toEqual(['a', 'c']) // 清单里的顺序不影响处理顺序,仍按全局顺序
    expect(ids(g.needsYou)).toEqual(['r'])
  })
  it('过滤用的清单不存在时当作「全部」,不会显示成空白页', () => {
    expect(ids(groupDefects([d('a', 'queued')], [], 'gone').working)).toEqual(['a'])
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

describe('listPinInfo 清单的置顶情况(现算的,清单没有置顶状态)', () => {
  const list = { defectIds: ['a', 'b', 'r', 'x'] }
  it('只数没处理完的缺陷;待审核和已处理的不算', () => {
    const ds = [d('a', 'queued'), d('b', 'analyzing', { pinned: true }), d('r', 'review'), d('x', 'accepted')]
    expect(listPinInfo(list, ds)).toEqual({ pinnable: 2, pinned: 1, allPinned: false })
  })
  it('全部置顶时按钮是「取消置顶」', () => {
    const ds = [d('a', 'queued', { pinned: true }), d('b', 'waiting_reply', { pinned: true })]
    expect(listPinInfo(list, ds).allPinned).toBe(true)
  })
  it('里面没有能置顶的缺陷时不算全部置顶(按钮禁用)', () => {
    expect(listPinInfo(list, [d('r', 'review'), d('x', 'accepted')])).toEqual({ pinnable: 0, pinned: 0, allPinned: false })
  })
  it('不在清单里的缺陷不算', () => {
    expect(listPinInfo({ defectIds: ['a'] }, [d('a', 'queued'), d('z', 'queued', { pinned: true })])).toEqual({ pinnable: 1, pinned: 0, allPinned: false })
  })
})

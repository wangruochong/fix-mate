import { setupServer } from 'msw/node'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Defect } from '@/types/defect'
import type { ServerEvent } from '@/types/events'
import type { DefectList } from '@/types/list'
import { mentionCount } from '@/lib/work'
import { Engine, engine } from './engine'
import { handlers } from './handlers'

const make = () => new Engine({ random: () => 0.5 })
/** 空的引擎(没有种子数据),时间每次前进一分钟,保证先到的缺陷排在前面。 */
const blank = () => {
  let t = Date.parse('2026-12-01T09:00:00Z')
  return new Engine({ random: () => 0.5, blank: true, now: () => (t += 60_000) })
}
const d = (e: Engine, id: string) => e.getDefects().find((x) => x.id === id)!
const steps = (e: Engine, n: number) => Array.from({ length: n }, () => e.step())
const order = (e: Engine) => e.queue().map((x) => x.id)

describe('种子数据', () => {
  const e = make()
  it('处理顺序:正在处理的最前,其次是置顶的,其余按到达顺序(早到的在前)', () => {
    const ids = order(e)
    expect(ids.slice(0, 3)).toEqual(['BUG-2476', 'BUG-2469', 'SUG-1098'])
    expect(ids).not.toContain('BUG-2455') // 已处理的不在处理顺序里
  })
  it('缺陷列表里没处理完的按处理顺序排在前面,已处理的在后面', () => {
    const ds = e.getDefects()
    const firstDone = ds.findIndex((x) => !e.queue().includes(x))
    expect(ds.slice(0, firstDone).map((x) => x.id)).toEqual(order(e))
  })
  it('置顶的缺陷带上置顶情况', () => {
    expect(d(e, 'BUG-2476').pinned).toBe(true)
    expect(d(e, 'BUG-2469').pinned).toBe(true)
    expect(d(e, 'SUG-1098').pinned).toBeUndefined()
  })
  it('清单没有「状态」,只有名称和缺陷', () => {
    const ls = e.getLists()
    expect(ls.map((l) => l.id)).toEqual(['L-0001', 'L-0002', 'L-0003', 'L-0004'])
    expect(ls.some((l) => 'state' in l || 'urgent' in l || 'pinned' in l)).toBe(false) // 清单没有状态,也没有置顶状态
  })
})

describe('AI 处理推进', () => {
  it('处理中的缺陷走完步骤后进入待审核,并自动开始下一个', () => {
    const e = make()
    expect(d(e, 'BUG-2476').state).toBe('analyzing')
    steps(e, 2)
    expect(d(e, 'BUG-2476').state).toBe('review')
    expect(d(e, 'BUG-2469').state).toBe('analyzing')
    expect(d(e, 'BUG-2469').step).toBe(0)
  })
  it('方案可能过期:只有和另一个待审核方案改了同一个文件,才标记需要复核', () => {
    const e = make()
    steps(e, 2)
    // BUG-2476 改的是「支付链路」模块的文件,别的待审核方案没碰它,不需要复核
    expect(d(e, 'BUG-2476').state).toBe('review')
    expect(d(e, 'BUG-2476').needsRecheck).toBe(false)
    expect(d(e, 'BUG-2476').fix?.conflicts).toEqual([])
  })
  it('两个方案改了同一个文件:后生成的标记需要复核,并写明和谁冲突', () => {
    const e = blank()
    const [a, b, , dd] = [e.simulateNewDefect(), e.simulateNewDefect(), e.simulateNewDefect(), e.simulateNewDefect()]
    steps(e, 3) // a(账号体系改版)进入待审核
    steps(e, 3) // b(支付链路优化)进入待审核:和 a 不是同一个模块,不冲突
    expect(d(e, b.id).needsRecheck).toBe(false)
    steps(e, 1) // 第三个是建议类,被自动跳过
    steps(e, 3) // dd(账号体系改版)进入待审核:和 a 改了同一个文件
    expect(d(e, a.id).needsRecheck).toBe(false) // 先生成的不受影响
    expect(d(e, dd.id).needsRecheck).toBe(true)
    expect(d(e, dd.id).fix?.conflicts).toEqual([expect.objectContaining({ with: a.id })])
  })
  it('建议类缺陷被 AI 自动跳过', () => {
    const e = blank()
    e.simulateNewDefect()
    e.simulateNewDefect()
    const sug = e.simulateNewDefect() // 第三个是建议类
    steps(e, 3)
    steps(e, 3)
    expect(d(e, sug.id).state).toBe('analyzing')
    e.step()
    expect(d(e, sug.id).state).toBe('passed')
    expect(d(e, sug.id).outcome).toMatchObject({ kind: 'passed', auto: true })
  })
})

describe('置顶缺陷', () => {
  const three = () => {
    const e = blank()
    const [a, b, c] = [e.simulateNewDefect(), e.simulateNewDefect(), e.simulateNewDefect()]
    return { e, a: a.id, b: b.id, c: c.id }
  }
  it('不置顶时按到达顺序处理', () => {
    const { e, a, b, c } = three()
    expect(order(e)).toEqual([a, b, c])
    expect(d(e, a).state).toBe('analyzing')
  })
  it('置顶一个排队中的缺陷:正在处理的非置顶缺陷让位(保存进度,稍后自动恢复),被置顶的马上开始', () => {
    const { e, a, b, c } = three()
    e.pinDefect(c)
    expect(d(e, c)).toMatchObject({ state: 'analyzing', pinned: true })
    expect(d(e, a)).toMatchObject({ state: 'paused', pause: { cause: 'preempted' } })
    expect(order(e)).toEqual([c, a, b])
  })
  it('让位的缺陷在置顶的处理完后自动恢复,从暂停的步骤继续', () => {
    const { e, a, b } = three()
    e.step() // a 走到第 1 步
    e.pinDefect(b)
    steps(e, 3)
    expect(d(e, b).state).toBe('review')
    expect(d(e, a)).toMatchObject({ state: 'analyzing', step: 1 })
  })
  it('新置顶的缺陷追加到置顶列表末尾:先置顶的先处理', () => {
    const { e, b, c } = three()
    e.pinDefect(c)
    e.pinDefect(b)
    expect(order(e).slice(0, 2)).toEqual([c, b]) // c 正在处理,b 排在置顶列表第二
    steps(e, 3)
    expect(d(e, b).state).toBe('analyzing') // c 处理完后轮到 b,而不是更早到达的 a
  })
  it('后置顶的不会打断已经置顶、正在处理的缺陷', () => {
    const { e, b, c } = three()
    e.pinDefect(c)
    e.pinDefect(b)
    expect(d(e, c).state).toBe('analyzing')
    expect(d(e, b).state).toBe('queued')
  })
  it('取消置顶:回到按到达顺序', () => {
    const { e, a, b, c } = three()
    e.pinDefect(a)
    e.pinDefect(c)
    expect(order(e)).toEqual([a, c, b])
    e.unpinDefect(c)
    expect(d(e, c).pinned).toBeUndefined()
    expect(order(e)).toEqual([a, b, c])
  })
  it('出错转给你的缺陷不会因为轮到它就自动恢复,也不会自动重试,要你处理后点继续', () => {
    const { e, a, b } = three()
    e.simulateError(a)
    expect(d(e, a)).toMatchObject({ state: 'paused', pause: { cause: 'user' } })
    expect(d(e, a).pause?.note).toContain('出错')
    expect(d(e, b).state).toBe('analyzing') // 暂停后 AI 去做下一个
    steps(e, 3)
    expect(d(e, a).state).toBe('paused')
    e.resumeDefect(a)
    expect(['queued', 'analyzing']).toContain(d(e, a).state)
  })
  it('暂停的三种来源各记各的原因:出错 → error,信息不足转给你 → needs_info,让位 → 没有原因', () => {
    const e = blank()
    const [a, b, c] = [e.simulateNewDefect(), e.simulateNewDefect(), e.simulateNewDefect()].map((x) => x.id)
    e.simulateError(a)
    expect(d(e, a).pause).toMatchObject({ cause: 'user', reason: 'error' })
    e.simulateNeedsInfo(b, { byMe: true })
    expect(d(e, b).pause).toMatchObject({ cause: 'user', reason: 'needs_info' })
    e.processNow(c) // c 开始处理
    const x = e.simulateNewDefect().id
    e.processNow(x) // 打断 c,让位
    expect(d(e, c).pause).toMatchObject({ cause: 'preempted' })
    expect(d(e, c).pause?.reason).toBeUndefined()
  })
  it('只有处理中或排队中的缺陷会出错;没有「手动暂停」', () => {
    const e = make()
    expect(() => e.simulateError('BUG-2455')).toThrow('只有处理中或排队中')
    expect('pauseDefect' in e).toBe(false)
  })
  it('已处理完的缺陷不能置顶', () => {
    const e = make()
    expect(() => e.pinDefect('BUG-2455')).toThrow('不需要置顶')
  })
  it('重复置顶不会重复追加', () => {
    const { e, b, c } = three()
    e.pinDefect(b)
    e.pinDefect(c)
    e.pinDefect(b)
    expect(order(e).slice(0, 3)).toEqual([b, c, order(e)[2]])
    expect(order(e).filter((x) => x === b)).toHaveLength(1)
  })
  it('置顶的缺陷不受每日额度限制', () => {
    const { e, c } = three()
    e.setAutoDailyLimit(1) // a 已经用掉了额度
    e.pinDefect(c)
    expect(d(e, c).state).toBe('analyzing')
  })
})

describe('立即处理', () => {
  const three = () => {
    const e = blank()
    const [a, b, c] = [e.simulateNewDefect(), e.simulateNewDefect(), e.simulateNewDefect()]
    return { e, a: a.id, b: b.id, c: c.id }
  }
  it('暂停正在处理的缺陷(保存进度),把这个缺陷放到置顶列表最前面并马上开始', () => {
    const { e, a, b } = three()
    e.step() // a 走到第 1 步
    e.processNow(b)
    expect(d(e, b)).toMatchObject({ state: 'analyzing', pinned: true })
    expect(d(e, a)).toMatchObject({ state: 'paused', step: 1, pause: { cause: 'preempted' } })
    expect(order(e)[0]).toBe(b)
  })
  it('比「置顶」更靠前:已经置顶、正在处理的缺陷也会被打断,处理完立即处理的之后自动恢复', () => {
    const { e, a, b, c } = three()
    e.pinDefect(a) // a 置顶且正在处理
    e.pinDefect(b)
    e.processNow(c)
    expect(d(e, c).state).toBe('analyzing')
    expect(d(e, a)).toMatchObject({ state: 'paused', pause: { cause: 'preempted' } })
    expect(order(e)).toEqual([c, a, b]) // 置顶列表:c、a、b
    steps(e, 1) // c 是建议类,一步就被自动跳过
    expect(d(e, a).state).toBe('analyzing') // 轮到置顶列表里的下一个:a 自动恢复
  })
  it('已经置顶的缺陷再立即处理:移到最前,不会重复', () => {
    const { e, b, c } = three()
    e.pinDefect(b)
    e.pinDefect(c)
    e.processNow(c)
    expect(order(e).filter((x) => x === c)).toHaveLength(1)
    expect(order(e)[0]).toBe(c)
  })
  it('出错转给你的缺陷也可以立即处理', () => {
    const { e, a } = three()
    e.simulateError(a)
    e.processNow(a)
    expect(d(e, a).state).toBe('analyzing')
  })
  it('等待补充的缺陷不能立即处理,已处理的也不行', () => {
    const e = make()
    expect(() => e.processNow('BUG-2486')).toThrow('等对方补充')
    expect(() => e.processNow('BUG-2455')).toThrow('不需要处理')
  })
})

describe('置顶清单(对里面的缺陷各置顶一次,清单没有置顶状态)', () => {
  const four = () => {
    const e = blank()
    const [a, b, c, dd] = [e.simulateNewDefect(), e.simulateNewDefect(), e.simulateNewDefect(), e.simulateNewDefect()].map((x) => x.id)
    const list = e.createList({ name: '一组', defectIds: [c, dd] })
    return { e, a, b, c, d: dd, list }
  }
  it('把里面没处理完的缺陷按清单里的顺序追加到置顶列表末尾', () => {
    const { e, a, b, c, d: dd, list } = four()
    expect(e.pinList(list)).toEqual({ count: 2 })
    expect(d(e, c).pinned).toBe(true)
    expect(d(e, dd).pinned).toBe(true)
    expect(d(e, a).pinned).toBeUndefined()
    expect(order(e)).toEqual([c, dd, a, b]) // 置顶的在前,清单里的顺序不变;c 马上开始,a 让位
    expect(d(e, c).state).toBe('analyzing')
  })
  it('清单本身没有置顶状态:之后加进清单的缺陷不会自动置顶', () => {
    const { e, b, list } = four()
    e.pinList(list)
    e.addToList(list, b)
    expect(d(e, b).pinned).toBeUndefined()
    expect('pinned' in e.getLists()[0]).toBe(false)
  })
  it('已经置顶的缺陷位置不变,只追加没置顶的', () => {
    const { e, a, c, d: dd, list } = four()
    e.pinDefect(dd)
    e.pinList(list) // c、dd 都在清单里,dd 已置顶
    expect(e.queue().map((x) => x.id).slice(0, 2)).toEqual([dd, c]) // dd 原来在前,c 追加在后
    expect(e.pinList(list)).toEqual({ count: 0 }) // 再点一次没有新的可置顶
    expect(d(e, a).pinned).toBeUndefined()
  })
  it('已处理完、待审核的缺陷不置顶', () => {
    const e = make()
    e.pinList('L-0001')
    expect(d(e, 'BUG-2455').pinned).toBeUndefined() // 已接受
    expect(d(e, 'BUG-2481').pinned).toBeUndefined() // 待审核,不用置顶
    expect(d(e, 'SUG-1120').pinned).toBe(true) // 排队中
  })
  it('取消置顶清单:对里面的缺陷各取消一次,不管当初是不是通过这个清单置顶的', () => {
    const { e, a, c, d: dd, list } = four()
    e.pinDefect(c) // 单独置顶过
    e.pinDefect(a) // 清单外的,不受影响
    expect(e.unpinList(list)).toEqual({ count: 1 }) // 只有 c 在置顶列表里;dd 本来就没置顶
    expect(d(e, c).pinned).toBeUndefined()
    expect(d(e, dd).pinned).toBeUndefined()
    expect(d(e, a).pinned).toBe(true)
  })
  it('取消后再置顶:追加到置顶列表末尾,不回到原来的位置', () => {
    const { e, a, c, d: dd, list } = four()
    e.pinList(list)
    e.pinDefect(a)
    e.unpinList(list)
    e.pinList(list)
    expect(e.queue().map((x) => x.id)).toEqual(expect.arrayContaining([a, c, dd]))
    expect(e.queue().map((x) => x.id).indexOf(a)).toBeLessThan(e.queue().map((x) => x.id).indexOf(c))
  })
  it('删除清单不影响缺陷的置顶', () => {
    const { e, c, list } = four()
    e.pinList(list)
    e.deleteList(list)
    expect(d(e, c).pinned).toBe(true)
  })
})

describe('清单(可选的分组)', () => {
  it('创建、编辑和删除清单', () => {
    const e = make()
    const id = e.createList({ name: ' 新清单 ', defectIds: ['BUG-2431'] })
    expect(e.getLists().find((l) => l.id === id)).toMatchObject({ name: '新清单' })
    e.updateList(id, { name: '改名', defectIds: ['BUG-2431', 'BUG-2420'] })
    expect(e.getLists().find((l) => l.id === id)?.defectIds).toHaveLength(2)
    e.deleteList(id)
    expect(e.getLists().some((l) => l.id === id)).toBe(false)
    expect(() => e.deleteList('nope')).toThrow('清单不存在')
  })
  it('清单不影响处理顺序:没有清单的缺陷照常处理', () => {
    const e = blank()
    const a = e.simulateNewDefect()
    expect(d(e, a.id).state).toBe('analyzing')
    expect(e.getLists()).toEqual([])
  })
  it('加进清单、从清单删除', () => {
    const e = make()
    e.addToList('L-0004', 'BUG-2420')
    expect(e.getLists().find((l) => l.id === 'L-0004')?.defectIds).toContain('BUG-2420')
    e.removeFromList('L-0004', 'BUG-2420')
    expect(e.getLists().find((l) => l.id === 'L-0004')?.defectIds).not.toContain('BUG-2420')
  })
})

describe('每天最多花费', () => {
  it('今天花的钱到了上限,新缺陷留在队列里,不再自动开始;第二天继续', () => {
    const e = blank()
    e.setAutoDailyBudget(0.2) // 每一步 0.125,两步就超了
    const [a, b] = [e.simulateNewDefect(), e.simulateNewDefect()]
    steps(e, 3)
    expect(d(e, a.id).state).toBe('review')
    expect(d(e, b.id).state).toBe('queued') // 花费到上限了,b 不自动开始
    e.nextDay()
    expect(d(e, b.id).state).toBe('analyzing')
  })
  it('0 表示不限制', () => {
    const e = blank()
    e.setAutoDailyBudget(0)
    const [a, b] = [e.simulateNewDefect(), e.simulateNewDefect()]
    steps(e, 3)
    expect(d(e, a.id).state).toBe('review')
    expect(d(e, b.id).state).toBe('analyzing')
  })
  it('置顶和手动继续的缺陷不受花费上限限制', () => {
    const e = blank()
    e.setAutoDailyBudget(0.2)
    const [a, b] = [e.simulateNewDefect(), e.simulateNewDefect()]
    steps(e, 3)
    expect(d(e, b.id).state).toBe('queued')
    e.pinDefect(b.id)
    expect(d(e, b.id).state).toBe('analyzing')
    expect(d(e, a.id).state).toBe('review')
  })
  it('今天的上限随状态返回', () => {
    const e = blank()
    e.setAutoDailyBudget(5)
    expect(e.getAutoStatus().budget).toBe(5)
  })
})

describe('统计', () => {
  it('演示数据有约 90 天的历史,含发版周的突发,版本列表新的在前', () => {
    const e = make()
    const st = e.getStats('90d')
    expect(st.totals.received).toBeGreaterThan(60)
    expect(st.versions).toEqual(expect.arrayContaining(['v3.8.0', 'v3.7.2', 'v3.7.1']))
    const busiest = Math.max(...st.weekly.map((w) => w.received))
    expect(busiest).toBeGreaterThanOrEqual(25) // 发版那一周几十个
    expect(st.weekly.some((w) => w.received <= 2)).toBe(true) // 平时很少
  })
  it('空引擎没有数据,不报错', () => {
    const st = blank().getStats('all')
    expect(st.totals.received).toBe(0)
    expect(st.acceptRate).toEqual({ accepted: 0, reviewed: 0 })
  })
  it('按版本筛选只统计这个版本的缺陷,可选的版本列表不变', () => {
    const e = make()
    const all = e.getStats('all')
    const v = e.getStats('all', 'v3.7.2')
    expect(v.totals.received).toBeLessThan(all.totals.received)
    expect(v.totals.received).toBeGreaterThan(0)
    expect(v.versions).toEqual(all.versions)
  })
  it('现在的缺陷也会统计进去:拒绝一个,拒绝数加一,原因类别算进分布', () => {
    const e = make()
    const before = e.getStats('30d')
    e.reject('BUG-2481', { keepChanges: false, category: 'misread' })
    const after = e.getStats('30d')
    expect(after.totals.rejected).toBe(before.totals.rejected + 1)
    expect(after.rejectReasons.find((r) => r.category === 'misread')!.count).toBe((before.rejectReasons.find((r) => r.category === 'misread')?.count ?? 0) + 1)
  })
  it('新缺陷走完流程:到达、判断、出方案、被你跳过,各个时间点都记下了', () => {
    const e = blank()
    const a = e.simulateNewDefect()
    steps(e, 3) // 进入待审核
    e.pass(a.id, { category: 'later' })
    const st = e.getStats('7d')
    expect(st.totals).toMatchObject({ received: 1, assessed: 1, fixable: 1, withFix: 1, passedByYou: 1 })
    expect(st.acceptRate).toEqual({ accepted: 0, reviewed: 1 }) // 你跳过的方案算已审核
    expect(st.durations.toReadyMedianMin).not.toBeNull()
    expect(st.durations.reviewWaitMedianMin).not.toBeNull()
    expect(st.cost.total).toBeGreaterThan(0)
  })
  it('等待补充的统计:@ 的次数、补充后继续、超时', () => {
    const e = blank()
    const [a, b] = [e.simulateNewDefect(), e.simulateNewDefect()]
    e.simulateNeedsInfo(a.id)
    e.simulateReply(a.id, true)
    e.simulateNeedsInfo(b.id)
    e.simulateTimeout(b.id)
    expect(e.getStats('7d').waiting).toMatchObject({ asked: 2, resumed: 1, timedOut: 1 })
  })
})

describe('费用', () => {
  it('每推进一步,缺陷的费用和今天的费用都增加', () => {
    const e = blank()
    const a = e.simulateNewDefect()
    expect(d(e, a.id).cost).toBeUndefined()
    expect(e.getAutoStatus().costToday).toBe(0)
    e.step()
    const c1 = d(e, a.id).cost!
    expect(c1).toBeGreaterThan(0)
    e.step()
    expect(d(e, a.id).cost!).toBeGreaterThan(c1)
    expect(e.getAutoStatus().costToday).toBeCloseTo(d(e, a.id).cost!, 2) // 只处理了这一个缺陷,今天的费用就是它的
  })
  it('过了一天,今天的费用清零,缺陷自己的累计费用保留', () => {
    const e = blank()
    const a = e.simulateNewDefect()
    e.step()
    const cost = d(e, a.id).cost
    e.nextDay()
    expect(e.getAutoStatus().costToday).toBe(0)
    expect(d(e, a.id).cost).toBe(cost)
  })
  it('演示数据里已经有一些费用', () => {
    const e = make()
    expect(e.getAutoStatus().costToday).toBeGreaterThan(0)
    expect(d(e, 'BUG-2481').cost).toBe(0.42)
  })
})

describe('复现路径(推断)和系统通知的类别', () => {
  const toasts = (e: Engine) => {
    const list: Extract<ServerEvent, { type: 'toast' }>[] = []
    e.subscribe((ev) => ev.type === 'toast' && list.push(ev))
    return list
  }
  it('种子里的待审核缺陷带推断出来的复现步骤', () => {
    const e = make()
    expect(d(e, 'BUG-2481').fix?.repro).toMatchObject({ status: 'inferred' })
    expect(d(e, 'BUG-2481').fix!.repro!.steps.length).toBeGreaterThan(1)
  })
  it('AI 新生成的方案也带复现路径;偶现问题推断不出来,会写明原因', () => {
    const e = blank()
    const a = e.simulateNewDefect() // 「启动页偶现白屏」
    steps(e, 3)
    expect(d(e, a.id).fix?.repro).toMatchObject({ status: 'unclear' })
    expect(d(e, a.id).fix!.repro!.note).toContain('偶现')
    const b = e.simulateNewDefect()
    steps(e, 3)
    expect(d(e, b.id).fix?.repro).toMatchObject({ status: 'inferred' })
  })
  it('方案就绪、转给你、对方已回复、收到新缺陷,会带上系统通知的类别', () => {
    const e = blank()
    const list = toasts(e)
    const a = e.simulateNewDefect()
    expect(list.at(-1)).toMatchObject({ system: 'new_defect', defectId: a.id })
    steps(e, 3)
    expect(list.find((t) => t.system === 'ready')).toMatchObject({ defectId: a.id })
    const b = e.simulateNewDefect()
    e.simulateError(b.id)
    expect(list.at(-1)).toMatchObject({ system: 'needs_you' })
    const c = e.simulateNewDefect()
    e.simulateNeedsInfo(c.id)
    e.simulateReply(c.id, true)
    expect(list.at(-1)).toMatchObject({ system: 'replied' })
  })
  it('操作反馈(置顶、清单等)没有类别,不会发系统通知', () => {
    const e = make()
    const list = toasts(e)
    e.pinDefect('BUG-2438')
    e.createList({ name: 'x', defectIds: [] })
    expect(list.every((t) => t.system === undefined)).toBe(true)
  })
})

describe('审核流程', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('接受流程分 7 步汇报进度,完成后缺陷变为已接受', () => {
    const e = make()
    const events: ServerEvent[] = []
    e.subscribe((ev) => ev.type === 'accept-progress' && events.push(ev))
    e.accept('BUG-2481')
    vi.advanceTimersByTime(10_000)
    expect(d(e, 'BUG-2481').state).toBe('accepted')
    expect(d(e, 'BUG-2481').outcome).toMatchObject({ kind: 'accepted' })
    expect(events.map((ev) => ev.type === 'accept-progress' && ev.step)).toEqual([0, 1, 2, 3, 4, 5, 6, 7])
  })
  it('重复接受不会重复执行', () => {
    const e = make()
    e.accept('BUG-2481')
    e.accept('BUG-2481')
    vi.advanceTimersByTime(10_000)
    expect(e.mainRev).toBe(1)
  })
  it('复核会清除待复核标记并写入复核结果', () => {
    const e = make()
    e.recheck('BUG-2462')
    expect(d(e, 'BUG-2462').rechecking).toBe(true)
    vi.advanceTimersByTime(2000)
    expect(d(e, 'BUG-2462')).toMatchObject({ rechecking: false, needsRecheck: false })
    expect(d(e, 'BUG-2462').fix?.recheck).toBeTruthy()
  })
  it('拒绝必须选原因类别', () => {
    const e = make()
    expect(() => e.reject('BUG-2481', { keepChanges: true, category: undefined as never })).toThrow('请选择')
    expect(d(e, 'BUG-2481').state).toBe('review')
  })
  it('跳过的补充说明可选:没写就用类别名当原因', () => {
    const e = make()
    e.pass('BUG-2481', { category: 'duplicate_or_fixed' })
    expect(d(e, 'BUG-2481').outcome).toMatchObject({ kind: 'passed', category: 'duplicate_or_fixed', reason: '重复缺陷或已修复' })
  })
  it('系统自动跳过也带类别:AI 判断不是代码问题、已 @ 满 3 次、等了 3 天', () => {
    const e = blank()
    e.simulateNewDefect()
    e.simulateNewDefect()
    const sug = e.simulateNewDefect() // 建议类
    steps(e, 3)
    steps(e, 3)
    e.step()
    expect(d(e, sug.id).outcome).toMatchObject({ kind: 'passed', auto: true, category: 'ai_unfixable' })
    const e2 = blank()
    const a = e2.simulateNewDefect()
    e2.simulateNeedsInfo(a.id)
    e2.simulateTimeout(a.id)
    expect(d(e2, a.id).outcome).toMatchObject({ category: 'timeout' })
  })
  it('拒绝可以选择是否保留修改', () => {
    const e = make()
    e.reject('BUG-2481', { keepChanges: true, category: 'too_broad', reason: '  范围偏大 ' })
    expect(d(e, 'BUG-2481').outcome).toEqual({ kind: 'rejected', category: 'too_broad', keepChanges: true, reason: '范围偏大' })
  })
  it('跳过会记录原因', () => {
    const e = make()
    e.pass('BUG-2481', { category: 'cannot_reproduce', reason: '无法复现' })
    expect(d(e, 'BUG-2481').outcome).toEqual({ kind: 'passed', auto: false, category: 'cannot_reproduce', reason: '无法复现' })
  })
})

describe('打 OTA 包的排队(同一时间最多 1 个在打 + 1 个在等)', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())
  const progress = (e: Engine) => {
    const list: Extract<ServerEvent, { type: 'accept-progress' }>[] = []
    e.subscribe((ev) => ev.type === 'accept-progress' && list.push(ev))
    return list
  }
  const three = () => {
    const e = make()
    steps(e, 2) // BUG-2476 出方案,现在有三个待审核
    return e
  }

  it('没有在打的:马上开始打', () => {
    const e = make()
    const ev = progress(e)
    e.accept('BUG-2481')
    vi.advanceTimersByTime(20_000)
    expect(e.otaBuilds).toBe(1)
    expect(ev.find((x) => x.step === 4)).toMatchObject({ otaState: 'building' })
    expect(d(e, 'BUG-2481').outcome).toMatchObject({ kind: 'accepted', ota: '3.8.0.2401' })
  })
  it('正在打、没有在等的:创建一个等待的;已经有在等的:并入它,不会多打一次', () => {
    const e = three()
    const ev = progress(e)
    e.accept('BUG-2481') // 马上打 → 版本 v1
    e.accept('BUG-2462') // 在打 → 创建等待的 → 版本 v2
    e.accept('BUG-2476') // 在打且已有等待的 → 并入 v2,没有新动作
    vi.advanceTimersByTime(30_000)
    expect(e.otaBuilds).toBe(2) // 三个缺陷,只打了两次包
    const ota = (id: string) => (d(e, id).outcome as { ota: string }).ota
    expect(ota('BUG-2481')).toBe('3.8.0.2401')
    expect(ota('BUG-2462')).toBe('3.8.0.2402')
    expect(ota('BUG-2476')).toBe('3.8.0.2402') // 并入的和等待的是同一个包
    const state = (id: string) => ev.filter((x) => x.defectId === id && x.step === 4).map((x) => x.otaState)
    expect(state('BUG-2481')).toEqual(['building'])
    expect(state('BUG-2462')).toEqual(['waiting', 'building']) // 先等,前一个打完后轮到它
    expect(state('BUG-2476')).toEqual(['merged', 'building'])
    expect(['BUG-2481', 'BUG-2462', 'BUG-2476'].every((id) => d(e, id).state === 'accepted')).toBe(true)
  })
  it('前一个打完之后再接受:是新的一次,不会并入已经结束的包', () => {
    const e = three()
    e.accept('BUG-2481')
    vi.advanceTimersByTime(20_000)
    e.accept('BUG-2462')
    vi.advanceTimersByTime(20_000)
    expect(e.otaBuilds).toBe(2)
    expect((d(e, 'BUG-2462').outcome as { ota: string }).ota).toBe('3.8.0.2402')
  })
})

describe('重新处理', () => {
  it('已跳过的缺陷清掉结论后重新排队', () => {
    const e = make()
    e.pass('BUG-2481', { category: 'unclear_requirement' })
    e.reprocess('BUG-2481')
    expect(d(e, 'BUG-2481').outcome).toBeUndefined()
    expect(['queued', 'analyzing']).toContain(d(e, 'BUG-2481').state)
  })
  it('已拒绝的缺陷也可以重新处理', () => {
    const e = make()
    e.reject('BUG-2481', { keepChanges: false, category: 'wrong_fix' })
    e.reprocess('BUG-2481')
    expect(d(e, 'BUG-2481').outcome).toBeUndefined()
  })
  it('待审核、处理中和已接受的缺陷不能重新处理', () => {
    const e = make()
    expect(() => e.reprocess('BUG-2481')).toThrow('只有已跳过或已拒绝')
    expect(() => e.reprocess('BUG-2455')).toThrow('只有已跳过或已拒绝')
  })
})

describe('通知与新缺陷', () => {
  it('收到新缺陷时自动排队处理,并产生一条通知(不再要用户先加进清单)', () => {
    const e = make()
    const before = e.getNotifications().length
    const nd = e.simulateNewDefect()
    expect(e.getNotifications()).toHaveLength(before + 1)
    expect(e.getNotifications()[0].title).toContain('已排队自动处理')
    expect(['queued', 'analyzing']).toContain(d(e, nd.id).state) // 排进了自动处理队列,不是悬在清单外面
  })
  it('安静的提示只弹出,不进入通知列表', () => {
    const e = make()
    const before = e.getNotifications().length
    e.pinList('L-0001')
    expect(e.getNotifications()).toHaveLength(before)
  })
  it('标记已读', () => {
    const e = make()
    e.simulateNewDefect()
    e.markAllRead()
    expect(e.getNotifications().every((n) => !n.unread)).toBe(true)
  })
})

describe('自动处理新缺陷', () => {
  it('新缺陷自动开始处理,走完步骤进入待审核,用户不用做任何事', () => {
    const e = blank()
    const nd = e.simulateNewDefect()
    expect(d(e, nd.id).state).toBe('analyzing')
    steps(e, 3)
    expect(d(e, nd.id).state).toBe('review')
  })
  it('自动处理的缺陷按到达顺序一个一个处理', () => {
    const e = blank()
    const first = e.simulateNewDefect()
    const second = e.simulateNewDefect()
    expect(d(e, first.id).state).toBe('analyzing')
    expect(d(e, second.id).state).toBe('queued')
    steps(e, 3)
    expect(d(e, first.id).state).toBe('review')
    expect(d(e, second.id).state).toBe('analyzing')
  })
  it('新缺陷不会打断正在处理的缺陷:排在后面', () => {
    const e = make()
    const nd = e.simulateNewDefect()
    expect(d(e, 'BUG-2476').state).toBe('analyzing')
    expect(d(e, nd.id).state).toBe('queued')
    expect(order(e).at(-1)).toBe(nd.id) // 最晚到,排在最后
  })
  it('总开关关掉后,新缺陷不自动处理,通知说明;置顶的照常处理', () => {
    const e = blank()
    e.setAutoProcess(false)
    const nd = e.simulateNewDefect()
    expect(d(e, nd.id).state).toBe('queued')
    expect(e.getNotifications()[0].title).toContain('自动处理已关闭')
    e.pinDefect(nd.id) // 用户明确要处理的不受开关限制
    expect(d(e, nd.id).state).toBe('analyzing')
  })
  it('每天最多自动处理 N 个:用完后新缺陷留在队列里,不开始处理', () => {
    const e = blank()
    e.setAutoDailyLimit(2)
    const [a, b, c] = [e.simulateNewDefect(), e.simulateNewDefect(), e.simulateNewDefect()]
    steps(e, 3)
    steps(e, 3)
    expect(d(e, a.id).state).toBe('review')
    expect(d(e, b.id).state).toBe('review')
    expect(d(e, c.id).state).toBe('queued') // 额度用完,明天继续
    expect(e.getAutoStatus()).toMatchObject({ today: 2, limit: 2 })
  })
  it('第二天额度重置,留在队列里的继续处理', () => {
    const e = blank()
    e.setAutoDailyLimit(1)
    const [a, b] = [e.simulateNewDefect(), e.simulateNewDefect()]
    steps(e, 3)
    expect(d(e, b.id).state).toBe('queued')
    e.nextDay()
    expect(d(e, b.id).state).toBe('analyzing')
    expect(e.getAutoStatus().today).toBe(1)
    expect(d(e, a.id).state).toBe('review')
  })
})

describe('信息不足时等待补充', () => {
  const idle = () => blank()
  const asked = () => {
    const e = idle()
    const nd = e.simulateNewDefect()
    e.simulateNeedsInfo(nd.id)
    return { e, id: nd.id }
  }

  it('AI 判断信息不足,不跳过,而是 @ 创建人并进入等待补充', () => {
    const { e, id } = asked()
    expect(d(e, id).state).toBe('waiting_reply')
    expect(d(e, id).wait).toMatchObject({ round: 1, maxRounds: 3 })
    expect(d(e, id).wait!.questions.length).toBeGreaterThan(0)
    expect(d(e, id).wait!.thread[0]).toMatchObject({ who: 'ai' })
    expect(e.getNotifications()[0]).toMatchObject({ kind: 'ask', defectId: id })
  })
  it('等待期间不占用 AI:后面的缺陷照常被处理', () => {
    const e = idle()
    const [a, b] = [e.simulateNewDefect(), e.simulateNewDefect()]
    e.simulateNeedsInfo(a.id)
    expect(d(e, a.id).state).toBe('waiting_reply')
    expect(d(e, b.id).state).toBe('analyzing')
  })
  it('对方回复后继续处理,对话里留着这一轮的问答', () => {
    const { e, id } = asked()
    e.simulateReply(id, true)
    expect(['queued', 'analyzing']).toContain(d(e, id).state)
    expect(d(e, id).wait!.thread.map((m) => m.who)).toEqual(['ai', 'human'])
    expect(e.getNotifications()[0].title).toContain('已回复')
  })
  it('回复了但信息还是不够:进入第 2 轮,再问一次', () => {
    const { e, id } = asked()
    e.simulateReply(id, false)
    expect(d(e, id).state).toBe('waiting_reply')
    expect(d(e, id).wait!.round).toBe(2)
    expect(d(e, id).wait!.thread.map((m) => m.who)).toEqual(['ai', 'human', 'ai'])
  })
  it('已经 @ 满 3 次仍然不够,转为已跳过并写明原因', () => {
    const { e, id } = asked()
    e.simulateReply(id, false)
    e.simulateReply(id, false)
    e.simulateReply(id, false)
    expect(d(e, id).state).toBe('passed')
    expect(d(e, id).outcome).toMatchObject({ kind: 'passed', auto: true })
    expect((d(e, id).outcome as { reason: string }).reason).toContain('3 次')
  })
  it('等了 3 天没人回复,转为已跳过并写明原因', () => {
    const { e, id } = asked()
    e.simulateTimeout(id)
    expect(d(e, id).state).toBe('passed')
    expect((d(e, id).outcome as { reason: string }).reason).toContain('3 天')
  })
  it('不是等待补充的缺陷,不能模拟回复或超时', () => {
    const e = idle()
    const nd = e.simulateNewDefect()
    expect(() => e.simulateReply(nd.id, true)).toThrow('不在等待补充')
    expect(() => e.simulateTimeout(nd.id)).toThrow('不在等待补充')
  })
  it('用户可以不等了:继续处理(用现有信息重新判断)', () => {
    const { e, id } = asked()
    e.continueWaiting(id)
    expect(['queued', 'analyzing']).toContain(d(e, id).state)
  })
  it('用户可以催一下:再 @ 一次,但 24 小时内只能催一次,也不增加轮次', () => {
    const { e, id } = asked()
    e.nudge(id)
    expect(d(e, id).wait!.round).toBe(1)
    expect(d(e, id).wait!.thread.filter((m) => m.who === 'ai')).toHaveLength(2)
    expect(() => e.nudge(id)).toThrow('24 小时')
  })
  it('催一下也算一次 @:一个缺陷最多 @ 3 次(提问和催一下合计)', () => {
    let t = Date.parse('2026-12-01T09:00:00Z')
    const e = new Engine({ random: () => 0.5, blank: true, now: () => t })
    const nd = e.simulateNewDefect()
    e.simulateNeedsInfo(nd.id) // 第 1 次
    e.simulateReply(nd.id, false) // 又问一轮:第 2 次
    t += 25 * 3600_000
    e.nudge(nd.id) // 催一下:第 3 次
    expect(mentionCount(d(e, nd.id).wait!)).toBe(3)
    t += 25 * 3600_000
    expect(() => e.nudge(nd.id)).toThrow('不能再催了')
    e.simulateReply(nd.id, false) // 回复了仍不够,已经 @ 满 3 次,不再问
    expect(d(e, nd.id).state).toBe('passed')
    expect((d(e, nd.id).outcome as { reason: string }).reason).toContain('3 次')
  })
  it('自动处理的个数上限默认不限制,花费上限默认 $20', () => {
    const e = blank()
    expect(e.getAutoStatus()).toMatchObject({ limit: 0, budget: 20 })
    for (let i = 0; i < 15; i++) e.simulateNewDefect()
    expect(e.getDefects().filter((x) => x.state === 'analyzing')).toHaveLength(1) // 没有个数限制,但一次只处理一个
  })
  it('用户可以跳过等待中的缺陷(要写原因)', () => {
    const { e, id } = asked()
    expect(() => e.pass(id, { category: undefined as never })).toThrow('请选择')
    e.pass(id, { category: 'later', reason: '不处理了' })
    expect(d(e, id).state).toBe('passed')
  })
  it('创建人就是你自己时不 @,直接转给你手动处理(自己 @ 自己没有意义)', () => {
    const e = idle()
    const nd = e.simulateNewDefect()
    e.simulateNeedsInfo(nd.id, { byMe: true })
    expect(d(e, nd.id).state).toBe('paused')
    expect(d(e, nd.id).pause).toMatchObject({ cause: 'user' })
    expect(d(e, nd.id).pause!.note).toContain('信息不足')
  })
  it('关掉「信息不足时 @ 创建人」后,信息不足的缺陷转给你手动处理', () => {
    const e = idle()
    e.setAskCreator(false)
    const nd = e.simulateNewDefect()
    e.simulateNeedsInfo(nd.id)
    expect(d(e, nd.id).state).toBe('paused')
  })
  it('种子里有两个等待补充的缺陷:一个第 1 轮,一个第 2 轮带完整的多轮对话', () => {
    const e = make()
    const waiting = e.getDefects().filter((x) => x.state === 'waiting_reply')
    expect(waiting.map((x) => x.wait!.round).sort()).toEqual([1, 2])
    expect(waiting.find((x) => x.wait!.round === 2)!.wait!.thread.length).toBeGreaterThanOrEqual(3)
  })
})

describe('假接口', () => {
  const server = setupServer(...handlers)
  beforeAll(() => server.listen({ onUnhandledRequest: 'error' }))
  beforeEach(() => engine.reset())
  afterAll(() => server.close())
  const post = (path: string, body?: unknown) =>
    fetch(`http://localhost/api${path}`, { method: 'POST', body: body ? JSON.stringify(body) : undefined })

  it('GET /api/defects 返回全部 15 条缺陷', async () => {
    const res = await fetch('http://localhost/api/defects')
    expect(((await res.json()) as Defect[]).length).toBe(15)
  })
  it('GET /api/defects/:id 找不到时返回 404', async () => {
    expect((await fetch('http://localhost/api/defects/NOPE')).status).toBe(404)
  })
  it('GET /api/lists 返回 4 个清单', async () => {
    const lists = (await (await fetch('http://localhost/api/lists')).json()) as DefectList[]
    expect(lists).toHaveLength(4)
  })
  it('POST 置顶清单:里面没处理完的缺陷都置顶,DELETE 取消', async () => {
    const res = await post('/lists/L-0002/pin') // 账号体系改版:待审核 2 个 + 已暂停的 TST-0933
    expect(res.status).toBe(200)
    expect(((await res.json()) as { count: number }).count).toBe(1)
    expect(engine.getDefects().find((x) => x.id === 'TST-0933')?.pinned).toBe(true)
    const del = await fetch('http://localhost/api/lists/L-0002/pin', { method: 'DELETE' })
    expect(((await del.json()) as { count: number }).count).toBe(1)
    expect(engine.getDefects().find((x) => x.id === 'TST-0933')?.pinned).toBeUndefined()
  })
  it('POST 置顶缺陷后缺陷带 pinned,DELETE 取消置顶', async () => {
    expect((await post('/defects/BUG-2438/pin')).status).toBe(200)
    expect(engine.getDefects().find((x) => x.id === 'BUG-2438')?.pinned).toBe(true)
    expect((await fetch('http://localhost/api/defects/BUG-2438/pin', { method: 'DELETE' })).status).toBe(200)
    expect(engine.getDefects().find((x) => x.id === 'BUG-2438')?.pinned).toBeUndefined()
  })
  it('引擎报错时返回 400 和中文提示', async () => {
    const res = await fetch('http://localhost/api/lists/L-9999', { method: 'DELETE' })
    expect(res.status).toBe(400)
    expect(((await res.json()) as { message: string }).message).toBe('清单不存在:L-9999')
  })
  it('接口:GET /api/stats 按范围和版本返回', async () => {
    const res = await fetch('http://localhost/api/stats?range=all&version=v3.7.1')
    const st = (await res.json()) as { version: string; totals: { received: number } }
    expect(st.version).toBe('v3.7.1')
    expect(st.totals.received).toBeGreaterThan(0)
  })
  it('批量生成缺陷', async () => {
    await post('/dev/bulk', { count: 300 })
    expect(engine.getDefects()).toHaveLength(315)
    expect(new Set(engine.getDefects().map((x) => x.id)).size).toBe(315)
  })
})

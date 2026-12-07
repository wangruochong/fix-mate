import { setupServer } from 'msw/node'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Defect } from '@/types/defect'
import type { ServerEvent } from '@/types/events'
import type { DefectList } from '@/types/list'
import { Engine, engine } from './engine'
import { handlers } from './handlers'

const make = () => new Engine({ random: () => 0.5 })
const state = (e: Engine, id: string) => e.getLists().find((l) => l.id === id)?.state
const d = (e: Engine, id: string) => e.getDefects().find((x) => x.id === id)!
const steps = (e: Engine, n: number) => Array.from({ length: n }, () => e.step())

describe('种子数据推导出的清单状态', () => {
  const e = make()
  it('紧急清单为空时是待处理(界面显示「空闲」)', () => expect(state(e, 'L-URGENT')).toBe('pending'))
  it('已开始且排在最前的清单处理中', () => expect(state(e, 'L-0001')).toBe('running'))
  it('被用户暂停、还有未处理完缺陷的清单是待处理', () => expect(state(e, 'L-0002')).toBe('pending'))
  it('没有未处理完缺陷的清单处理完成', () => expect(state(e, 'L-0003')).toBe('done'))
  it('从未开始的清单是待处理', () => expect(state(e, 'L-0004')).toBe('pending'))
  it('紧急清单置顶', () => expect(e.getLists()[0].id).toBe('L-URGENT'))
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
  it('生成方案时,同清单里还有别的待审核缺陷,就标记待复核', () => {
    const e = make()
    steps(e, 2)
    expect(d(e, 'BUG-2476').needsRecheck).toBe(true)
  })
  it('建议类缺陷被 AI 自动跳过', () => {
    const e = make()
    e.addUrgent('SUG-1120', 'front')
    e.step()
    expect(d(e, 'SUG-1120').state).toBe('passed')
    expect(d(e, 'SUG-1120').outcome).toMatchObject({ kind: 'passed', auto: true })
  })
})

describe('紧急插队与恢复', () => {
  it('马上处理会打断当前缺陷,并保存为被插队暂停', () => {
    const e = make()
    e.addUrgent('BUG-2438', 'front')
    expect(d(e, 'BUG-2438').state).toBe('analyzing')
    expect(d(e, 'BUG-2476')).toMatchObject({ state: 'paused', pause: { cause: 'preempted' } })
    expect(state(e, 'L-URGENT')).toBe('running')
    expect(state(e, 'L-0001')).toBe('queued')
  })
  it('紧急缺陷处理完后自动恢复被打断的缺陷,从暂停的步骤继续', () => {
    const e = make()
    e.addUrgent('BUG-2438', 'front')
    steps(e, 3)
    expect(d(e, 'BUG-2438').state).toBe('review')
    expect(d(e, 'BUG-2476')).toMatchObject({ state: 'analyzing', step: 1 })
    expect(d(e, 'BUG-2476').rebased).toBeUndefined()
    expect(state(e, 'L-0001')).toBe('running')
  })
  it('紧急缺陷被接受、main 已更新后,恢复的缺陷要先同步最新 main', () => {
    vi.useFakeTimers()
    const e = make()
    e.addUrgent('BUG-2438', 'front')
    steps(e, 3)
    e.addUrgent('BUG-2420', 'front')
    e.accept('BUG-2438')
    vi.advanceTimersByTime(10_000)
    expect(e.mainRev).toBe(1)
    steps(e, 3)
    expect(d(e, 'BUG-2476').state).toBe('analyzing')
    expect(d(e, 'BUG-2476').rebased).toBe(true)
    vi.useRealTimers()
  })
  it('排在紧急队列后面不会打断当前的紧急缺陷', () => {
    const e = make()
    e.addUrgent('BUG-2438', 'front')
    e.addUrgent('BUG-2420', 'back')
    expect(d(e, 'BUG-2438').state).toBe('analyzing')
    expect(d(e, 'BUG-2420').state).toBe('queued')
  })
})

describe('清单队列', () => {
  it('暂停清单会保存进度,继续后排到队尾重新开始', () => {
    const e = make()
    e.pauseList('L-0001')
    expect(d(e, 'BUG-2476')).toMatchObject({ state: 'paused', pause: { cause: 'user' } })
    expect(state(e, 'L-0001')).toBe('pending')
    e.startList('L-0001')
    expect(state(e, 'L-0001')).toBe('running')
    expect(d(e, 'BUG-2476').state).toBe('analyzing')
  })
  it('继续处理一个清单时,前面有清单在处理就排队,不打断它', () => {
    const e = make()
    e.startList('L-0002')
    expect(state(e, 'L-0002')).toBe('queued')
    expect(state(e, 'L-0001')).toBe('running')
    expect(d(e, 'BUG-2476').state).toBe('analyzing')
  })
  it('优先处理会让清单插到队首,原来处理中的清单让位', () => {
    const e = make()
    e.startList('L-0002')
    e.jumpList('L-0002')
    expect(state(e, 'L-0002')).toBe('running')
    expect(state(e, 'L-0001')).toBe('queued')
    expect(d(e, 'BUG-2476')).toMatchObject({ state: 'paused', pause: { cause: 'preempted' } })
    expect(d(e, 'TST-0933').state).toBe('analyzing')
  })
  it('对待处理的清单点优先处理,等于开始并插队', () => {
    const e = make()
    e.jumpList('L-0004')
    expect(state(e, 'L-0004')).toBe('running')
    expect(state(e, 'L-0001')).toBe('queued')
  })
  it('处理完成的清单加入新的未处理缺陷后,自动重新处理', () => {
    const e = make()
    e.addToList('L-0003', 'BUG-2431')
    expect(state(e, 'L-0003')).toBe('queued')
  })
  it('创建、编辑和删除清单', () => {
    const e = make()
    const id = e.createList({ name: ' 新清单 ', defectIds: ['BUG-2431'] })
    expect(e.getLists().find((l) => l.id === id)).toMatchObject({ name: '新清单', state: 'pending' })
    e.updateList(id, { name: '改名', defectIds: ['BUG-2431', 'BUG-2420'] })
    expect(e.getLists().find((l) => l.id === id)?.defectIds).toHaveLength(2)
    e.deleteList(id)
    expect(e.getLists().some((l) => l.id === id)).toBe(false)
    expect(() => e.deleteList('L-URGENT')).toThrow()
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
  it('拒绝可以选择是否保留修改', () => {
    const e = make()
    e.reject('BUG-2481', { keepChanges: true, reason: '  范围偏大 ' })
    expect(d(e, 'BUG-2481').outcome).toEqual({ kind: 'rejected', keepChanges: true, reason: '范围偏大' })
  })
  it('跳过会记录原因', () => {
    const e = make()
    e.pass('BUG-2481', '无法复现')
    expect(d(e, 'BUG-2481').outcome).toEqual({ kind: 'passed', auto: false, reason: '无法复现' })
  })
})

describe('重新处理', () => {
  it('已跳过的缺陷清掉结论后重新排队', () => {
    const e = make()
    e.pass('BUG-2481', '描述太少')
    e.reprocess('BUG-2481')
    expect(d(e, 'BUG-2481').outcome).toBeUndefined()
    expect(['queued', 'analyzing']).toContain(d(e, 'BUG-2481').state)
  })
  it('已拒绝的缺陷也可以重新处理', () => {
    const e = make()
    e.reject('BUG-2481', { keepChanges: false })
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
    e.pauseList('L-0001')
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
  /** 一个只有自动处理在跑的引擎:把所有清单都暂停,这样 AI 空闲,新缺陷会立刻被自动处理。 */
  const idle = () => {
    const e = new Engine({ random: () => 0.5, autoBacklog: false })
    for (const l of e.getLists()) if (!l.urgent) e.pauseList(l.id)
    return e
  }

  it('新缺陷自动开始处理,走完步骤进入待审核,用户不用做任何事', () => {
    const e = idle()
    const nd = e.simulateNewDefect()
    expect(d(e, nd.id).state).toBe('analyzing')
    steps(e, 3)
    expect(d(e, nd.id).state).toBe('review')
  })
  it('自动处理的缺陷按到达顺序一个一个处理', () => {
    const e = idle()
    const first = e.simulateNewDefect()
    const second = e.simulateNewDefect()
    expect(d(e, first.id).state).toBe('analyzing')
    expect(d(e, second.id).state).toBe('queued')
    steps(e, 3)
    expect(d(e, first.id).state).toBe('review')
    expect(d(e, second.id).state).toBe('analyzing')
  })
  it('不会打断用户自己清单里正在处理的缺陷:自动处理的排在用户清单后面', () => {
    const e = make()
    expect(d(e, 'BUG-2476').state).toBe('analyzing') // 种子里「本周迭代」正在处理
    const nd = e.simulateNewDefect()
    expect(d(e, 'BUG-2476').state).toBe('analyzing')
    expect(d(e, nd.id).state).toBe('queued')
  })
  it('自动处理的清单不出现在清单页,也不算「处理完成」', () => {
    const e = idle()
    e.simulateNewDefect()
    expect(e.getLists().some((l) => l.id === 'L-AUTO')).toBe(false)
  })
  it('用户把它加进自己的清单后,由那个清单处理,不再重复排队', () => {
    const e = idle()
    const nd = e.simulateNewDefect()
    e.addToList('L-0004', nd.id)
    expect(e.getAutoQueue()).not.toContain(nd.id)
  })
  it('总开关关掉后,新缺陷回到手动:不自动处理,通知提示还没加入清单', () => {
    const e = idle()
    e.setAutoProcess(false)
    const nd = e.simulateNewDefect()
    expect(d(e, nd.id).state).toBe('queued')
    expect(e.getAutoQueue()).not.toContain(nd.id)
    expect(e.getNotifications()[0].title).toContain('尚未加入清单')
  })
  it('每天最多自动处理 N 个:用完后新缺陷留在队列里,不开始处理', () => {
    const e = idle()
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
    const e = idle()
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
  const idle = () => {
    const e = new Engine({ random: () => 0.5, autoBacklog: false })
    for (const l of e.getLists()) if (!l.urgent) e.pauseList(l.id)
    return e
  }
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
  it('问满 3 轮仍然不够,转为已跳过并写明原因', () => {
    const { e, id } = asked()
    e.simulateReply(id, false)
    e.simulateReply(id, false)
    e.simulateReply(id, false)
    expect(d(e, id).state).toBe('passed')
    expect(d(e, id).outcome).toMatchObject({ kind: 'passed', auto: true })
    expect((d(e, id).outcome as { reason: string }).reason).toContain('3 轮')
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
  it('用户可以跳过等待中的缺陷(要写原因)', () => {
    const { e, id } = asked()
    expect(() => e.pass(id, '  ')).toThrow()
    e.pass(id, '不处理了')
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
  it('GET /api/lists 返回 5 个清单并带状态', async () => {
    const lists = (await (await fetch('http://localhost/api/lists')).json()) as DefectList[]
    expect(lists).toHaveLength(5)
    expect(lists.every((l) => l.state)).toBe(true)
  })
  it('POST 暂停清单后,清单变为待处理', async () => {
    expect((await post('/lists/L-0001/pause')).status).toBe(200)
    expect(engine.getLists().find((l) => l.id === 'L-0001')?.state).toBe('pending')
  })
  it('引擎报错时返回 400 和中文提示', async () => {
    const res = await fetch('http://localhost/api/lists/L-URGENT', { method: 'DELETE' })
    expect(res.status).toBe(400)
    expect(((await res.json()) as { message: string }).message).toBe('紧急清单不能删除')
  })
  it('批量生成缺陷', async () => {
    await post('/dev/bulk', { count: 300 })
    expect(engine.getDefects()).toHaveLength(315)
    expect(new Set(engine.getDefects().map((x) => x.id)).size).toBe(315)
  })
})

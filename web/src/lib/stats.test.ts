import { describe, expect, it } from 'vitest'
import type { StatRecord } from '@/types/stats'
import type { Stats, StatsRange } from '@/types/stats'
import cases from './stats-cases.json'
import { computeStats, median, weekStart } from './stats'

const MIN = 60_000
const HOUR = 60 * MIN
const DAY = 24 * HOUR
const NOW = new Date(2026, 11, 9, 12, 0).getTime() // 2026-12-09 周三 12:00(本地时间)

const rec = (id: string, daysAgo: number, extra: Partial<StatRecord> = {}): StatRecord => ({
  id, type: 'Bug', version: 'v3.8.0', arrivedAt: NOW - daysAgo * DAY, outcome: 'inProgress', cost: 0, errors: 0, asked: false, mentions: 0, resumed: false, ...extra,
})
/** 一个走完全程的缺陷:到达后 readyMin 分钟出方案,再等 waitMin 分钟被审核 */
const done = (id: string, daysAgo: number, outcome: StatRecord['outcome'], extra: Partial<StatRecord> = {}, readyMin = 20, waitMin = 120): StatRecord => {
  const arrivedAt = NOW - daysAgo * DAY
  return rec(id, daysAgo, { assessedAt: arrivedAt + 5 * MIN, fixable: true, readyAt: arrivedAt + readyMin * MIN, resolvedAt: arrivedAt + (readyMin + waitMin) * MIN, outcome, ...extra })
}
const stats = (records: StatRecord[], opts: { range?: '7d' | '30d' | '90d' | 'all'; version?: string } = {}) => computeStats(records, { range: opts.range ?? '90d', version: opts.version, now: NOW })

describe('median / weekStart', () => {
  it('中位数', () => {
    expect(median([])).toBeNull()
    expect(median([5])).toBe(5)
    expect(median([1, 100, 3])).toBe(3) // 一个极端值不会带偏
    expect(median([1, 2, 3, 4])).toBe(2.5)
  })
  it('一周从周一开始', () => {
    const mon = new Date(2026, 11, 7).getTime() // 2026-12-07 是周一
    expect(weekStart(NOW)).toBe(mon)
    expect(weekStart(new Date(2026, 11, 13, 23, 59).getTime())).toBe(mon) // 周日还在这一周
    expect(weekStart(new Date(2026, 11, 14).getTime())).toBe(new Date(2026, 11, 14).getTime())
  })
})

describe('范围和版本', () => {
  const records = [rec('a', 2, { version: 'v3.8.0' }), rec('b', 20, { version: 'v3.7.2' }), rec('c', 60, { version: 'v3.7.1' }), rec('d', 200, { version: 'v3.7.1' })]
  it('按缺陷到达的时间筛选范围', () => {
    expect(stats(records, { range: '7d' }).totals.received).toBe(1)
    expect(stats(records, { range: '30d' }).totals.received).toBe(2)
    expect(stats(records, { range: '90d' }).totals.received).toBe(3)
    expect(stats(records, { range: 'all' }).totals.received).toBe(4)
  })
  it('按版本筛选;可选的版本列表不受筛选影响,新的在前', () => {
    const s = stats(records, { range: 'all', version: 'v3.7.1' })
    expect(s.totals.received).toBe(2)
    expect(s.versions).toEqual(['v3.8.0', 'v3.7.2', 'v3.7.1'])
  })
  it('没有数据时全是 0 或 null,不报错', () => {
    const s = stats([])
    expect(s.totals.received).toBe(0)
    expect(s.acceptRate).toEqual({ accepted: 0, reviewed: 0 })
    expect(s.cost).toEqual({ total: 0, perAccepted: null, perDefect: null })
    expect(s.durations).toEqual({ toReadyMedianMin: null, reviewWaitMedianMin: null, toAcceptedMedianMin: null })
  })
})

describe('接受率', () => {
  it('分母是已审核的方案:接受 + 拒绝 + 你跳过的方案;AI 自动跳过的和还在处理的不算', () => {
    const s = stats([
      done('1', 1, 'accepted'), done('2', 1, 'accepted'), done('3', 1, 'rejected'), done('4', 1, 'passedByYou'),
      rec('5', 1, { outcome: 'passedByAi', assessedAt: NOW, fixable: false }), rec('6', 1, { outcome: 'inProgress' }),
    ])
    expect(s.acceptRate).toEqual({ accepted: 2, reviewed: 4 })
  })
  it('AI 可修复率 = 判断为可修复 ÷ 判断过的', () => {
    const s = stats([done('1', 1, 'accepted'), rec('2', 1, { outcome: 'passedByAi', assessedAt: NOW, fixable: false }), rec('3', 1)])
    expect(s.fixableRate).toEqual({ fixable: 1, assessed: 2 }) // 第三个还没判断,不算
  })
})

describe('费用', () => {
  it('每个被接受缺陷的花费:总花费 ÷ 被接受的个数,被拒绝的钱也算进去', () => {
    const s = stats([done('1', 1, 'accepted', { cost: 0.4 }), done('2', 1, 'rejected', { cost: 0.8 }), rec('3', 1, { cost: 0.2 })])
    expect(s.cost.total).toBeCloseTo(1.4)
    expect(s.cost.perAccepted).toBeCloseTo(1.4) // 只有一个被接受,所有钱都算在它头上
    expect(s.cost.perDefect).toBeCloseTo(1.4 / 3)
  })
  it('没有被接受的缺陷时,每个被接受的花费是 null,不除以 0', () => {
    expect(stats([rec('1', 1, { cost: 1 })]).cost.perAccepted).toBeNull()
  })
})

describe('时长(中位数)', () => {
  it('方案就绪、审核等待、到被接受', () => {
    const s = stats([
      done('1', 1, 'accepted', {}, 10, 60), done('2', 1, 'accepted', {}, 30, 180), done('3', 1, 'rejected', {}, 20, 120),
      rec('4', 1), // 还没出方案,不参与
    ])
    expect(s.durations.toReadyMedianMin).toBe(20)
    expect(s.durations.reviewWaitMedianMin).toBe(120) // 60、180、120 的中位数
    expect(s.durations.toAcceptedMedianMin).toBe(140) // 只看被接受的:70 和 210 分钟的中位数
  })
})

describe('漏斗和结果分布', () => {
  const records = [
    done('1', 1, 'accepted'), done('2', 1, 'rejected'), done('3', 1, 'passedByYou'),
    rec('4', 1, { outcome: 'passedByAi', assessedAt: NOW, fixable: false }),
    rec('5', 1, { outcome: 'passedTimeout', asked: true, mentions: 3 }),
    rec('6', 1),
  ]
  it('漏斗:收到 → 判断可修复 → 出方案 → 被接受', () => {
    expect(stats(records).funnel.map((f) => f.count)).toEqual([6, 3, 3, 1])
  })
  it('结果分布加起来等于收到的个数', () => {
    const b = stats(records).breakdown
    expect(b.reduce((n, x) => n + x.count, 0)).toBe(6)
    expect(Object.fromEntries(b.map((x) => [x.key, x.count]))).toMatchObject({ accepted: 1, rejected: 1, passedByYou: 1, passedByAi: 1, passedTimeout: 1, inProgress: 1 })
  })
})

describe('按周分桶', () => {
  it('按到达的那一周分,没有缺陷的周也有一根空柱子', () => {
    const s = stats([done('1', 0, 'accepted'), done('2', 0, 'rejected'), done('3', 15, 'accepted')], { range: '30d' })
    const w = s.weekly
    expect(w.length).toBeGreaterThanOrEqual(5)
    expect(w.at(-1)).toMatchObject({ received: 2, accepted: 1, rejected: 1 }) // 这一周
    expect(w.reduce((n, x) => n + x.received, 0)).toBe(3)
    expect(w.some((x) => x.received === 0)).toBe(true) // 中间闲的周是空的
    expect(new Date(w[0].weekStart).getDay()).toBe(1) // 每根柱子都从周一开始
  })
})

describe('原因分布和等待补充', () => {
  it('拒绝原因、跳过原因按个数从多到少', () => {
    const s = stats([
      done('1', 1, 'rejected', { rejectCategory: 'too_broad' }), done('2', 1, 'rejected', { rejectCategory: 'too_broad' }), done('3', 1, 'rejected', { rejectCategory: 'wrong_fix' }),
      done('4', 1, 'passedByYou', { passCategory: 'later' }), rec('5', 1, { outcome: 'passedByAi', passCategory: 'ai_unfixable' }),
    ])
    expect(s.rejectReasons).toEqual([{ category: 'too_broad', count: 2 }, { category: 'wrong_fix', count: 1 }])
    expect(s.skipReasons.map((x) => x.category).sort()).toEqual(['ai_unfixable', 'later'])
  })
  it('等待补充:@ 了几次、补充后继续了几个、超时跳过几个', () => {
    const s = stats([
      rec('1', 1, { asked: true, mentions: 1, resumed: true, outcome: 'accepted' }),
      rec('2', 1, { asked: true, mentions: 3, outcome: 'passedTimeout' }),
      rec('3', 1, { asked: true, mentions: 2, resumed: true }),
      rec('4', 1),
    ])
    expect(s.waiting).toEqual({ asked: 3, avgMentions: 2, resumed: 2, timedOut: 1 })
  })
})

describe('和后端共用的用例', () => {
  // 后端(backend/tests/test_stats.py)读同一份文件,两边口径不一致就会有一边失败。
  // 改了口径后:用这里的 computeStats 重新生成 expected(每个 case 的 expected 就是它对 records 的输出),两边一起提交。
  type Case = { name: string; records: StatRecord[]; opts: { range: StatsRange; version?: string; now: number; tzOffsetMinutes: number }; expected: Stats }
  it.each((cases as unknown as Case[]).map((c) => [c.name, c] as const))('%s', (_name, c) => {
    expect(JSON.parse(JSON.stringify(computeStats(c.records, c.opts)))).toEqual(c.expected)
  })
  it('指定时区时,周一零点按这个时区算,不看机器的时区', () => {
    const sundayNightUtc = Date.UTC(2026, 11, 6, 23, 30) // 周日 23:30 UTC
    expect(weekStart(sundayNightUtc, 0)).toBe(Date.UTC(2026, 10, 30)) // UTC 里还是 11-30 开始的那一周
    expect(weekStart(sundayNightUtc, 480)).toBe(Date.UTC(2026, 11, 6, 16)) // 东八区已经是周一 07:30,这一周的周一零点是 12-07 00:00 +08:00
  })
})

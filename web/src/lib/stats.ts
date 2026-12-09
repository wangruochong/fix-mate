import type { DefectType } from '@/types/defect'
import type { StatOutcome, StatRecord, Stats, StatsRange } from '@/types/stats'

const MIN = 60_000
const DAY = 24 * 60 * MIN

const RANGE_DAYS: Record<Exclude<StatsRange, 'all'>, number> = { '7d': 7, '30d': 30, '90d': 90 }

/** 中位数。空数组返回 null。 */
export function median(values: number[]): number | null {
  if (values.length === 0) return null
  const s = [...values].sort((a, b) => a - b)
  const mid = Math.floor(s.length / 2)
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2
}

/**
 * 这一天所在那一周的周一零点。
 * 默认按机器的本地时间;给了 tzOffsetMinutes(东八区是 480)就按这个固定的时区,结果不依赖运行的机器(共享用例要用)。
 */
export function weekStart(ms: number, tzOffsetMinutes?: number): number {
  if (tzOffsetMinutes !== undefined) {
    const shifted = new Date(ms + tzOffsetMinutes * MIN) // 挪到「本地时间」,再用 UTC 的方法读它
    const dow = (shifted.getUTCDay() + 6) % 7
    return Date.UTC(shifted.getUTCFullYear(), shifted.getUTCMonth(), shifted.getUTCDate() - dow) - tzOffsetMinutes * MIN
  }
  const d = new Date(ms)
  const dow = (d.getDay() + 6) % 7 // 周一是 0
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() - dow).getTime()
}

const OUTCOME_LABEL: Record<StatOutcome, string> = {
  accepted: '已接受',
  rejected: '已拒绝',
  passedByYou: '你跳过的',
  passedByAi: '系统自动跳过(AI 判断不是代码问题,或飞书里已不在你手上)',
  passedTimeout: '问了没等到回复,自动跳过',
  inProgress: '还在处理中',
}

const ratio = (n: number, d: number) => (d === 0 ? null : n / d)

/**
 * 从原始记录汇总出统计页的数据。后端按同样的口径汇总,与这里保持一致(`backend/src/fix_mate/services/stats.py`,两边共用 `stats-cases.json` 保证一致):
 * 范围按缺陷到达的时间;版本筛选只影响数字,不影响可选的版本列表。
 */
export function computeStats(records: StatRecord[], opts: { range: StatsRange; version?: string; now: number; tzOffsetMinutes?: number }): Stats {
  const { range, version, now, tzOffsetMinutes } = opts
  const weekOf = (ms: number) => weekStart(ms, tzOffsetMinutes)
  const earliest = records.reduce((m, r) => Math.min(m, r.arrivedAt), now)
  const from = range === 'all' ? earliest : now - RANGE_DAYS[range] * DAY
  const versions = [...new Set(records.map((r) => r.version))].sort((a, b) => b.localeCompare(a, undefined, { numeric: true }))
  const rs = records.filter((r) => r.arrivedAt >= from && r.arrivedAt <= now && (!version || r.version === version))

  const count = (test: (r: StatRecord) => boolean) => rs.filter(test).length
  const by = (o: StatOutcome) => count((r) => r.outcome === o)
  const totals = {
    received: rs.length,
    assessed: count((r) => r.assessedAt !== undefined),
    fixable: count((r) => r.fixable === true),
    withFix: count((r) => r.readyAt !== undefined),
    accepted: by('accepted'),
    rejected: by('rejected'),
    passedByYou: by('passedByYou'),
    passedByAi: by('passedByAi'),
    passedTimeout: by('passedTimeout'),
    inProgress: by('inProgress'),
    errors: rs.reduce((n, r) => n + r.errors, 0),
  }

  // 已审核的方案:接受 + 拒绝 + 你跳过的方案(跳过时已经有方案了)。AI 自动跳过的没有方案,不算
  const reviewedOf = (r: StatRecord) => r.outcome === 'accepted' || r.outcome === 'rejected' || (r.outcome === 'passedByYou' && r.readyAt !== undefined)
  const total = rs.reduce((s, r) => s + r.cost, 0)

  const byTypeMap = new Map<DefectType, StatRecord[]>()
  for (const r of rs) byTypeMap.set(r.type, [...(byTypeMap.get(r.type) ?? []), r])

  const countBy = <K extends string>(items: (K | undefined)[]) => {
    const m = new Map<K, number>()
    for (const k of items) if (k) m.set(k, (m.get(k) ?? 0) + 1)
    return [...m.entries()].map(([category, n]) => ({ category, count: n })).sort((a, b) => b.count - a.count)
  }

  // 按周分桶:从范围起点所在周到现在所在周,没有缺陷的周也要有一根空柱子,忙闲才看得出来
  const weeks: Stats['weekly'] = []
  for (let w = weekOf(from); w <= weekOf(now); w = weekOf(w + 8 * DAY)) {
    const inWeek = rs.filter((r) => weekOf(r.arrivedAt) === w)
    const n = (o: StatOutcome[]) => inWeek.filter((r) => o.includes(r.outcome)).length
    weeks.push({
      weekStart: new Date(w).toISOString(),
      received: inWeek.length,
      accepted: n(['accepted']),
      rejected: n(['rejected']),
      skipped: n(['passedByYou', 'passedByAi', 'passedTimeout']),
      other: n(['inProgress']),
    })
  }

  const asked = rs.filter((r) => r.asked)
  const mentions = asked.map((r) => r.mentions)

  return {
    range,
    from: new Date(from).toISOString(),
    to: new Date(now).toISOString(),
    versions,
    version,
    totals,
    acceptRate: { accepted: totals.accepted, reviewed: count(reviewedOf) },
    fixableRate: { fixable: totals.fixable, assessed: totals.assessed },
    cost: { total, perAccepted: ratio(total, totals.accepted), perDefect: ratio(total, rs.length) },
    durations: {
      toReadyMedianMin: toMin(median(rs.filter((r) => r.readyAt !== undefined).map((r) => r.readyAt! - r.arrivedAt))),
      reviewWaitMedianMin: toMin(median(rs.filter((r) => reviewedOf(r) && r.readyAt !== undefined && r.resolvedAt !== undefined).map((r) => r.resolvedAt! - r.readyAt!))),
      toAcceptedMedianMin: toMin(median(rs.filter((r) => r.outcome === 'accepted' && r.resolvedAt !== undefined).map((r) => r.resolvedAt! - r.arrivedAt))),
    },
    funnel: [
      { key: 'received', label: '收到', count: totals.received },
      { key: 'fixable', label: 'AI 判断可修复', count: totals.fixable },
      { key: 'withFix', label: '出了方案', count: totals.withFix },
      { key: 'accepted', label: '被接受', count: totals.accepted },
    ],
    breakdown: (['accepted', 'rejected', 'passedByYou', 'passedByAi', 'passedTimeout', 'inProgress'] as const).map((key) => ({ key, label: OUTCOME_LABEL[key], count: totals[key] })),
    weekly: weeks,
    byType: [...byTypeMap.entries()].map(([type, list]) => ({
      type,
      received: list.length,
      accepted: list.filter((r) => r.outcome === 'accepted').length,
      reviewed: list.filter(reviewedOf).length,
      avgCost: list.reduce((s, r) => s + r.cost, 0) / list.length,
    })),
    rejectReasons: countBy(rs.map((r) => r.rejectCategory)),
    skipReasons: countBy(rs.map((r) => r.passCategory)),
    waiting: {
      asked: asked.length,
      avgMentions: mentions.length ? mentions.reduce((a, b) => a + b, 0) / mentions.length : null,
      resumed: asked.filter((r) => r.resumed).length,
      timedOut: asked.filter((r) => r.outcome === 'passedTimeout').length,
    },
  }
}

const toMin = (ms: number | null) => (ms === null ? null : ms / MIN)

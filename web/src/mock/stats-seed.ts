import type { DefectType } from '@/types/defect'
import type { StatRecord } from '@/types/stats'

const MIN = 60_000
const DAY = 24 * 60 * MIN

/** 固定种子的伪随机数,每次打开页面看到的历史数据都一样。 */
function rng(seed: number) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

/** 一批「发版周」:到达的时间集中在几天里,模拟突发的负载(平时很少,发版那一周几十个)。 */
const BURSTS: { version: string; fromDaysAgo: number; toDaysAgo: number; count: number }[] = [
  { version: 'v3.7.1', fromDaysAgo: 68, toDaysAgo: 62, count: 22 },
  { version: 'v3.7.1', fromDaysAgo: 56, toDaysAgo: 40, count: 4 },
  { version: 'v3.7.2', fromDaysAgo: 30, toDaysAgo: 24, count: 30 },
  { version: 'v3.8.0', fromDaysAgo: 12, toDaysAgo: 3, count: 6 },
]

const TYPES: [DefectType, number][] = [['Bug', 70], ['历史遗留问题', 12], ['测试需求', 8], ['建议', 10]]
const pick = <T,>(r: () => number, table: [T, number][]): T => {
  let x = r() * table.reduce((a, [, w]) => a + w, 0)
  for (const [v, w] of table) if ((x -= w) <= 0) return v
  return table[0][0]
}

/**
 * 假后端的历史统计数据(约 90 天,含两个发版周的突发)。这些缺陷已经处理完了,不在缺陷页里出现,只用来让统计页有东西看。
 * 真实后端的统计来自事件日志,见设计文档 7.4。
 */
export function seedStatRecords(now: number): StatRecord[] {
  const r = rng(20261209)
  const out: StatRecord[] = []
  let n = 0
  for (const b of BURSTS) {
    for (let i = 0; i < b.count; i++, n++) {
      const type = pick(r, TYPES)
      const arrivedAt = now - (b.toDaysAgo + r() * (b.fromDaysAgo - b.toDaysAgo)) * DAY
      const id = `${type === '建议' ? 'SUG' : 'BUG'}-${1000 + n}`
      const base: StatRecord = { id, type, version: b.version, arrivedAt, outcome: 'accepted', cost: 0, errors: r() < 0.06 ? 1 : 0, asked: false, mentions: 0, resumed: false }
      const assessedAt = arrivedAt + (3 + r() * 6) * MIN
      // 建议类基本都是 AI 判断不是代码问题而自动跳过
      if (type === '建议' && r() < 0.85) {
        out.push({ ...base, assessedAt, fixable: false, resolvedAt: assessedAt, outcome: 'passedByAi', passCategory: 'ai_unfixable', cost: 0.05 + r() * 0.08 })
        continue
      }
      // 信息不足的:AI 去评论区 @ 创建人,有的等到了回复,有的超时
      if (r() < 0.1) {
        const mentions = 1 + Math.floor(r() * 3)
        if (r() < 0.45) {
          out.push({ ...base, assessedAt, asked: true, mentions: 3, outcome: 'passedTimeout', passCategory: r() < 0.5 ? 'timeout' : 'ask_exhausted', resolvedAt: arrivedAt + 3 * DAY, cost: 0.08 + r() * 0.1 })
          continue
        }
        base.asked = true
        base.mentions = mentions
        base.resumed = true
      }
      const readyAt = assessedAt + (8 + r() * 40) * MIN
      // 发版周审核积压严重(几小时到一天),平时很快
      const wait = (b.count > 10 ? 120 + r() * 900 : 15 + r() * 120) * MIN
      const resolvedAt = readyAt + wait
      const cost = 0.2 + r() * 0.9
      const roll = r()
      const common = { ...base, assessedAt, fixable: true, readyAt, resolvedAt, cost }
      if (roll < 0.66) out.push({ ...common, outcome: 'accepted' })
      else if (roll < 0.86) {
        out.push({ ...common, outcome: 'rejected', rejectCategory: pick(r, [['wrong_fix', 30], ['misread', 18], ['too_broad', 24], ['side_effect', 12], ['style', 10], ['other', 6]] as ['wrong_fix' | 'misread' | 'too_broad' | 'side_effect' | 'style' | 'other', number][]) })
      } else {
        out.push({ ...common, outcome: 'passedByYou', passCategory: pick(r, [['unclear_requirement', 30], ['cannot_reproduce', 25], ['not_code', 15], ['duplicate_or_fixed', 20], ['later', 10]] as ['unclear_requirement' | 'cannot_reproduce' | 'not_code' | 'duplicate_or_fixed' | 'later', number][]) })
      }
    }
  }
  return out
}

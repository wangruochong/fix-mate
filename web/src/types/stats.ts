import type { DefectType, PassCategory, RejectCategory } from './defect'

/** 统计的时间范围。按缺陷到达的时间算,不是按处理完的时间。 */
export type StatsRange = '7d' | '30d' | '90d' | 'all'

/** 一个缺陷最终怎么样了(统计用,比缺陷状态粗一些)。 */
export type StatOutcome = 'accepted' | 'rejected' | 'passedByYou' | 'passedByAi' | 'passedTimeout' | 'inProgress'

/**
 * 统计的原始记录,一个缺陷一条。后端从事件日志(每个缺陷每次状态变化的时间、原因、花费)里汇总出来,
 * 前端的假后端用同样的结构造数据。时间都是毫秒时间戳。
 */
export interface StatRecord {
  id: string
  type: DefectType
  /** 规划版本,统计可以按它筛选 */
  version: string
  arrivedAt: number
  /** AI 判断完了(判断可不可修复) */
  assessedAt?: number
  fixable?: boolean
  /** 方案出来了(进入待审核) */
  readyAt?: number
  /** 被接受、拒绝或跳过的时间 */
  resolvedAt?: number
  outcome: StatOutcome
  rejectCategory?: RejectCategory
  passCategory?: PassCategory
  /** 花在 Claude 上的费用(美元) */
  cost: number
  /** 处理中出过几次错(转给你的处理出错) */
  errors: number
  /** 是否进入过「等对方回复」,AI 在评论区 @ 了几次,后来是不是等到了回复继续处理 */
  asked: boolean
  mentions: number
  resumed: boolean
}

/** 统计页要显示的全部数据,由后端汇总好返回,前端只展示。除特别说明外都是「范围内到达的缺陷」的数字。 */
export interface Stats {
  range: StatsRange
  /** 范围起止(ISO 时间) */
  from: string
  to: string
  /** 可以按它筛选的规划版本(不受当前筛选影响),新的在前 */
  versions: string[]
  /** 当前筛选的版本,没有表示全部 */
  version?: string
  totals: {
    received: number
    assessed: number
    fixable: number
    withFix: number
    accepted: number
    rejected: number
    passedByYou: number
    passedByAi: number
    passedTimeout: number
    inProgress: number
    errors: number
  }
  /** 接受率 = 接受 ÷ 已审核的方案(接受 + 拒绝 + 你跳过的方案)。分母不含还在待审核的。 */
  acceptRate: { accepted: number; reviewed: number }
  /** AI 可修复率 = 判断为可修复 ÷ 判断过的 */
  fixableRate: { fixable: number; assessed: number }
  cost: {
    total: number
    /** 总花费 ÷ 被接受的缺陷数(被拒绝和跳过的钱也算进去);没有被接受的时候是 null */
    perAccepted: number | null
    perDefect: number | null
  }
  /** 中位数(分钟);范围内没有可算的数据时是 null */
  durations: {
    /** 缺陷到达 → 方案出来 */
    toReadyMedianMin: number | null
    /** 方案出来 → 你审核完(接受、拒绝或跳过):你的审核积压 */
    reviewWaitMedianMin: number | null
    /** 缺陷到达 → 被接受 */
    toAcceptedMedianMin: number | null
  }
  /** 漏斗:收到 → 判断可修复 → 出方案 → 接受 */
  funnel: { key: 'received' | 'fixable' | 'withFix' | 'accepted'; label: string; count: number }[]
  /** 最终结果的分布,加起来等于收到的个数 */
  breakdown: { key: StatOutcome; label: string; count: number }[]
  /** 按「到达的那一周」分桶(周一开始),这一周收到的缺陷最终怎么样了 */
  weekly: { weekStart: string; received: number; accepted: number; rejected: number; skipped: number; other: number }[]
  byType: { type: DefectType; received: number; accepted: number; reviewed: number; avgCost: number }[]
  rejectReasons: { category: RejectCategory; count: number }[]
  skipReasons: { category: PassCategory; count: number }[]
  waiting: { asked: number; avgMentions: number | null; resumed: number; timedOut: number }
}

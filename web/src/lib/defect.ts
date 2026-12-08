import type { Defect, DefectState, DefectType, Priority } from '@/types/defect'
import type { DefectList } from '@/types/list'

export const STATE_LABEL: Record<DefectState, string> = {
  review: '待审核',
  paused: '已暂停',
  analyzing: 'AI 处理中',
  waiting_reply: '等对方回复',
  queued: '排队中',
  passed: '已跳过',
  accepted: '已接受',
  rejected: '已拒绝',
}

/**
 * 缺陷状态在界面上显示的文字。已暂停按原因拆开,因为三种情况性质完全不同:
 * 让位中(给置顶/立即处理的缺陷让位,系统自动恢复)、处理出错、信息不足(后两种转给你,要你处理后点继续)。
 */
export function stateLabel(d: Pick<Defect, 'state' | 'pause'>) {
  if (d.state !== 'paused') return STATE_LABEL[d.state]
  if (d.pause?.cause === 'preempted') return '让位中'
  return d.pause?.reason === 'needs_info' ? '信息不足' : '处理出错'
}

/** 转给你的缺陷,「继续」按钮的文字:信息不足是去补充信息,出错是去处理问题。 */
export const continueLabel = (d: Pick<Defect, 'pause'>) => (d.pause?.reason === 'needs_info' ? '已补充好,继续' : '已处理好,继续')

/** AI 处理的四个步骤,最后一步是等待用户审核。 */
export const STEPS = ['判断是否可修复', '基于 main 建临时分支', '修改代码并提交', '等待你审核'] as const

export const FINAL_STATES: readonly DefectState[] = ['accepted', 'rejected', 'passed']

export const isFinal = (d: Pick<Defect, 'state'>) => FINAL_STATES.includes(d.state)

export const PRIORITY_COLOR: Record<Priority, string> = {
  Blocker: '#D4443C',
  Critical: '#E0701F',
  Major: '#C99A0B',
  Minor: '#7B879C',
}

export const PRIORITIES = Object.keys(PRIORITY_COLOR) as Priority[]

export const DEFECT_TYPES: DefectType[] = ['Bug', '建议', '测试需求', '历史遗留问题']

export const listsOf = (lists: DefectList[], defectId: string) => lists.filter((l) => l.defectIds.includes(defectId))

/** 能置顶的缺陷:还没处理完的(排队中、处理中、已暂停、等待补充)。待审核的不需要置顶——AI 已经处理完了。 */
export const canPin = (d: Pick<Defect, 'state'>) => ['queued', 'analyzing', 'paused', 'waiting_reply'].includes(d.state)

/** 模糊匹配:查询字符按顺序出现在目标里即可。 */
export function fuzzy(query: string, target: string) {
  const q = query.toLowerCase().replace(/\s/g, '')
  const s = target.toLowerCase().replace(/\s/g, '')
  let i = 0
  for (const c of s) if (c === q[i]) i++
  return i === q.length
}

/** 先匹配标题或编号里包含关键词的,再追加标题模糊匹配的。 */
export function searchDefects(defects: Defect[], query: string) {
  const q = query.trim()
  if (!q) return []
  const lower = q.toLowerCase()
  const exact = defects.filter((d) => d.title.toLowerCase().includes(lower) || d.id.toLowerCase().includes(lower))
  const loose = defects.filter((d) => !exact.includes(d) && fuzzy(q, d.title))
  return [...exact, ...loose]
}

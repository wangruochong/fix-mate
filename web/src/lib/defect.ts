import type { Defect, DefectState, DefectType, PassCategory, Priority, RejectCategory } from '@/types/defect'
import type { DefectList } from '@/types/list'

/** 项目标签和筛选用已绑定的项目;未绑定时仍能按飞书上的名称找到缺陷。 */
export const defectProject = (d: Pick<Defect, 'targetProject' | 'project'>) => d.targetProject?.trim() || d.project?.trim() || ''

/** null 表示全部项目,空字符串只匹配没有项目名称的缺陷。 */
export const matchesProject = (d: Pick<Defect, 'targetProject' | 'project'>, project: string | null) =>
  project === null || defectProject(d) === project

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
 * 缺陷状态在界面上显示的文字。已暂停按原因拆开,因为几种情况性质完全不同:
 * 让位中(给置顶/立即处理的缺陷让位,系统自动恢复);转给你的(要你处理):处理出错、信息不足、需要你判断(AI 觉得不是代码问题)、无法处理(缺少所属项目等)。
 */
export function stateLabel(d: Pick<Defect, 'state' | 'pause'>) {
  if (d.state !== 'paused') return STATE_LABEL[d.state]
  if (d.pause?.cause === 'preempted') return '让位中'
  switch (d.pause?.reason) {
    case 'needs_info':
      return '信息不足'
    case 'not_code':
      return '需要你判断'
    case 'blocked':
      return '无法处理'
    default:
      return '处理出错'
  }
}

/** 转给你的原因里,重新处理(重读飞书、重新判断)才是正确的下一步,而不是「继续」:AI 觉得不是代码问题(你觉得它判错了)、导入时就处理不了(飞书里改了就能处理)。 */
export const needsReprocess = (d: Pick<Defect, 'pause'>) => d.pause?.reason === 'not_code' || d.pause?.reason === 'blocked'

/** 转给你的缺陷,继续按钮的文字:信息不足是补充好之后继续,出错就是重试(从停下的那一步接着做)。 */
export const continueLabel = (d: Pick<Defect, 'pause'>) => (needsReprocess(d) ? '重新处理' : d.pause?.reason === 'needs_info' ? '已补充好,继续' : '重试')

/** 转给你的卡片标题。每一种都要把原因说清楚,正文是 `pause.note`(AI 的意见或系统的说明)。 */
export function handOffTitle(d: Pick<Defect, 'pause'>) {
  switch (d.pause?.reason) {
    case 'needs_info':
      return '信息不足,需要你补充'
    case 'not_code':
      return 'AI 判断这不是改代码能解决的问题,请你确认'
    case 'blocked':
      return '这个缺陷现在没法处理'
    default:
      return '处理出错,需要你处理'
  }
}

/** 转给你的缺陷,下一步该怎么做的说明(接在原因后面)。 */
export function handOffAdvice(d: Pick<Defect, 'pause'>) {
  switch (d.pause?.reason) {
    case 'needs_info':
      return `你处理好之后点「${continueLabel(d)}」。`
    case 'not_code':
      return '同意 AI 的判断就点「跳过」;觉得它判断错了,先在上面的「补充信息」里写清楚,再点「重新处理」。'
    case 'blocked':
      return '在飞书里补全信息后点「重新处理」(会重新读取飞书上的最新内容);不需要处理就点「跳过」。'
    default:
      return `点「${continueLabel(d)}」再试一次;反复出错的话,可以先在上面的「补充信息」里告诉 AI 该看哪些文件或怎么做。`
  }
}

/** 转给你的原因文字。旧数据可能没有写,不能留空。 */
export const handOffNote = (d: Pick<Defect, 'pause'>) => d.pause?.note?.trim() || '系统没有留下具体原因,请查看日志,或在「补充信息」里写明情况后重试。'

/** 拒绝方案时可选的原因类别(顺序即界面顺序)。前两个故意分开:没解决问题是 AI 能力的问题,误解了描述是输入的问题,改进办法不同。 */
export const REJECT_CATEGORIES: { key: RejectCategory; label: string; hint: string }[] = [
  { key: 'wrong_fix', label: '没解决问题', hint: '根因判断错了,或修了但问题还在' },
  { key: 'misread', label: '误解了缺陷描述', hint: '描述有歧义,AI 理解偏了' },
  { key: 'too_broad', label: '改动范围偏大', hint: '改了不相关的代码,或改得太多' },
  { key: 'side_effect', label: '有副作用或引入新问题', hint: '会影响别的功能或有风险' },
  { key: 'style', label: '不符合项目规范', hint: '命名、结构、风格不对' },
  { key: 'other', label: '其它', hint: '以上都不是,请补充说明' },
]

/** 用户跳过时可选的原因类别。 */
export const PASS_CATEGORIES: { key: PassCategory; label: string }[] = [
  { key: 'unclear_requirement', label: '需求不明确' },
  { key: 'cannot_reproduce', label: '无法复现' },
  { key: 'not_code', label: '不是代码问题' },
  { key: 'duplicate_or_fixed', label: '重复缺陷或已修复' },
  { key: 'later', label: '稍后处理' },
  { key: 'other', label: '其它' },
]

/** 所有跳过类别的显示名(含系统自动跳过的几种),统计页用。 */
export const PASS_CATEGORY_LABEL: Record<PassCategory, string> = {
  ...Object.fromEntries(PASS_CATEGORIES.map((c) => [c.key, c.label])),
  ai_unfixable: 'AI 判断不是改代码能解决的',
  ask_exhausted: '问满 3 次仍不足,且一直没回复',
  timeout: '等了 3 天没人回复',
  gone: '飞书里已不在你的待处理里',
} as Record<PassCategory, string>

export const REJECT_CATEGORY_LABEL = Object.fromEntries(REJECT_CATEGORIES.map((c) => [c.key, c.label])) as Record<RejectCategory, string>

/** AI 处理的四个步骤,最后一步是等待用户审核。 */
export const fixSteps = (mainBranch = 'main') => ['判断是否可修复', `基于 ${mainBranch} 建临时分支`, '修改代码并提交', '等待你审核'] as const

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

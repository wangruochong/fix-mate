import { fixSteps } from '@/lib/defect'
import type { Defect, WaitInfo } from '@/types/defect'
import type { DefectList } from '@/types/list'

/** 缺陷页分组:需要你处理、处理中、等对方回复、已处理。 */
export interface DefectGroups {
  /** 需要你处理:球在你手里。待审核,以及系统处理不了、转给你的已暂停缺陷(AI 修复出错,或信息不足但创建人是你自己)。后者你不点「继续」系统永远不会碰它 */
  needsYou: Defect[]
  /** 处理中:系统真的会轮到的缺陷(处理中、排队中、给置顶缺陷让位的)。从上到下就是处理顺序 */
  working: Defect[]
  /** 等对方回复:等待补充,AI 已在评论区 @ 创建人提问。不占用 AI,没有处理顺序 */
  waiting: Defect[]
  /** 已处理:已接受、已拒绝、已跳过 */
  done: Defect[]
}

/** 这个缺陷现在是不是在等你:待审核,或转给你的已暂停(给置顶缺陷让位的会自动恢复,不算)。 */
const waitsForYou = (d: Defect) => d.state === 'review' || (d.state === 'paused' && d.pause?.cause !== 'preempted')

/** 一个缺陷最多向创建人提问几次。催一下不占次数。问满后仍不足:对方回复过就转给你,一次都没回复才自动跳过。 */
export const MAX_QUESTIONS = 3

/** AI 已经向创建人提问过几次(不含催一下),从对话记录里数出来。 */
export const questionCount = (w: Pick<WaitInfo, 'thread'>) => w.thread.filter((m) => m.who === 'ai' && !m.nudge).length

/** 是不是在处理顺序里:处理中、排队中、给置顶缺陷让位的已暂停。等待补充和转给你的不在,它们不会被轮到。 */
const inQueue = (d: Defect) => d.state === 'analyzing' || d.state === 'queued' || (d.state === 'paused' && d.pause?.cause === 'preempted')

/**
 * 缺陷页的分组,每组内保持传入的顺序。
 * 后端返回的缺陷里,没处理完的已经按处理顺序排好(正在处理的在最前,其次是置顶的,最后按到达顺序),
 * 所以「处理中」组从上到下就是处理顺序;筛选某个清单时,只是从这个顺序里挑出清单里的缺陷,相对顺序不变。
 * 传了存在的清单 id 就只看它里面的缺陷,否则看全部。
 */
export function groupDefects(defects: Defect[], lists: DefectList[], filterListId?: string | null): DefectGroups {
  const filter = filterListId ? lists.find((l) => l.id === filterListId) : undefined
  const shown = filter ? defects.filter((d) => filter.defectIds.includes(d.id)) : defects
  return {
    needsYou: shown.filter(waitsForYou),
    working: shown.filter(inQueue),
    waiting: shown.filter((d) => d.state === 'waiting_reply'),
    done: shown.filter((d) => ['accepted', 'rejected', 'passed'].includes(d.state)),
  }
}

/** 缺陷在处理顺序里排第几(从 1 开始,只数会被轮到的缺陷,和缺陷页「处理中」组的序号一致);不在处理顺序里(已处理、等对方回复、需要你处理)返回 0。 */
export function queuePosition(defects: Defect[], id: string) {
  return defects.filter(inQueue).findIndex((d) => d.id === id) + 1
}

/**
 * 清单的置顶情况,现算出来的,清单本身没有置顶状态:
 * 没处理完且能置顶的缺陷有几个、其中几个已经置顶;全部已置顶时,清单上的按钮是「取消置顶」,否则是「置顶」(把没置顶的补上)。
 */
export function listPinInfo(list: Pick<DefectList, 'defectIds'>, defects: Defect[]) {
  const mine = defects.filter((d) => list.defectIds.includes(d.id) && ['queued', 'analyzing', 'paused', 'waiting_reply'].includes(d.state))
  const pinned = mine.filter((d) => d.pinned).length
  return { pinnable: mine.length, pinned, allPinned: mine.length > 0 && pinned === mine.length }
}

/** 导航上缺陷页签的角标:真正需要你做点什么的数量(不算 AI 在做的、也不算在等别人回复的)。 */
export const needsYouCount = (defects: Defect[]) => defects.filter(waitsForYou).length

/** 等了多久,用人话说:几分钟、几小时、几天。 */
function waited(sinceIso: string, now = Date.now()) {
  const minutes = Math.max(0, Math.round((now - new Date(sinceIso).getTime()) / 60_000))
  if (minutes < 60) return `${Math.max(minutes, 1)} 分钟`
  const hours = Math.floor(minutes / 60)
  return hours < 24 ? `${hours} 小时` : `${Math.floor(hours / 24)} 天`
}

/** 等待补充的说明:在等谁、第几轮、已等多久。不是等待补充的缺陷返回空。 */
export function waitSummary(d: Pick<Defect, 'state' | 'wait'>, now = Date.now()) {
  if (d.state !== 'waiting_reply' || !d.wait) return ''
  return `等 @${d.wait.askedName} 补充 · 第 ${d.wait.round} 轮 · 已等 ${waited(d.wait.askedAt, now)}`
}

/** 缺陷行第二行末尾的进度说明。 */
export function rowExtra(d: Defect, autoOn = true, mainBranch = d.targetBranch) {
  if (d.state === 'waiting_reply') return ` · ${waitSummary(d)}`
  if (d.state === 'analyzing') return ` · ${fixSteps(mainBranch)[Math.min(d.step ?? 0, 2)]}…`
  if (d.state === 'paused') {
    if (d.pause?.cause === 'preempted') {
      return d.pause.yielded && !autoOn ? ' · 让位给排在前面的缺陷,自动处理已关闭,需要你点「继续处理」' : ' · 让位给排在前面的缺陷,稍后自动恢复'
    }
    const step = fixSteps(mainBranch)[d.step ?? 0]
    switch (d.pause?.reason) {
      case 'needs_info':
        return ` · 停在「${step}」,信息不足,需要你补充`
      case 'not_code':
        return ` · AI 判断不是代码问题:${d.pause.note?.trim() || '请你确认'}`
      case 'blocked':
        return ` · 现在没法处理:${d.pause.note?.trim() || '请你看一下'}`
      default:
        return ` · 停在「${step}」,处理出错,需要你处理`
    }
  }
  return ''
}

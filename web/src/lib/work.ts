import { STEPS } from '@/lib/defect'
import { isUndone, type Defect } from '@/types/defect'
import type { DefectList } from '@/types/list'

/** 清单里第一个待审核的缺陷,可排除某个缺陷。 */
export function firstReview(defects: Defect[], excludeId?: string) {
  return defects.find((d) => d.state === 'review' && d.id !== excludeId)
}

/**
 * 缺陷页要显示的缺陷顺序:清单自己的顺序,再把刚被移出但侧栏还没关的缺陷(ghost)插回原位。
 */
export function orderWithGhosts(defectIds: string[], ghosts: Record<string, number>) {
  const order = [...defectIds]
  Object.entries(ghosts)
    .sort((a, b) => a[1] - b[1])
    .forEach(([id, index]) => {
      if (!order.includes(id)) order.splice(Math.min(index, order.length), 0, id)
    })
  return order
}

/** 缺陷页当前要显示的清单:用户选的,否则正在处理的,否则第一个。 */
export function pickViewList(lists: DefectList[], viewListId: string | null) {
  return lists.find((l) => l.id === viewListId) ?? lists.find((l) => l.state === 'running') ?? lists[0]
}

export interface DefectGroups {
  /** 球在你手里:待审核、你手动暂停的 */
  needsYou: Defect[]
  /** AI 在做,你不用管:处理中、排队中、被插队打断(会自动恢复)的 */
  ai: Defect[]
  /** 球在别人手里:AI 在评论区 @ 创建人请他补充,正等回复 */
  waiting: Defect[]
  /** 已经处理完 */
  done: Defect[]
}

/** 这个缺陷现在是不是在等你。已暂停里,只有你手动暂停的要你继续;被插队打断的会自动恢复。 */
const waitsForYou = (d: Defect) => d.state === 'review' || (d.state === 'paused' && d.pause?.cause !== 'preempted')

/**
 * 缺陷页的分组:回答「我现在有哪些缺陷、哪些要我做什么」。
 * 清单不再是页面的主轴,只是一个可选的过滤器:传了存在的清单 id 就只看它里面的缺陷,否则看全部。
 * 每个缺陷只在一个分组里;组内保持传入的顺序(自动处理按到达顺序),紧急清单里的排在最前。
 */
export function groupDefects(defects: Defect[], lists: DefectList[], filterListId?: string | null): DefectGroups {
  const filter = filterListId ? lists.find((l) => l.id === filterListId) : undefined
  const shown = filter ? defects.filter((d) => filter.defectIds.includes(d.id)) : defects
  const urgentIds = new Set(lists.filter((l) => l.urgent).flatMap((l) => l.defectIds))
  const urgentFirst = (ds: Defect[]) => [...ds.filter((d) => urgentIds.has(d.id)), ...ds.filter((d) => !urgentIds.has(d.id))]
  const pick = (test: (d: Defect) => boolean) => urgentFirst(shown.filter(test))
  return {
    needsYou: pick(waitsForYou),
    ai: pick((d) => ['analyzing', 'queued'].includes(d.state) || (d.state === 'paused' && d.pause?.cause === 'preempted')),
    waiting: pick((d) => d.state === 'waiting_reply'),
    done: pick((d) => ['accepted', 'rejected', 'passed'].includes(d.state)),
  }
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

/** 缺陷页顶部轻提示条的内容:有几个缺陷在等谁补充、最久等了多久。没有在等的缺陷返回 null。 */
export function waitingBanner(defects: Defect[], now = Date.now()) {
  const ws = defects.filter((d) => d.state === 'waiting_reply' && d.wait)
  if (!ws.length) return null
  const names = [...new Set(ws.map((d) => d.wait!.askedName))]
  const oldest = ws.reduce((a, d) => (d.wait!.askedAt < a ? d.wait!.askedAt : a), ws[0].wait!.askedAt)
  return { count: ws.length, names, longest: waited(oldest, now) }
}

/** 缺陷行第二行末尾的进度说明。 */
export function rowExtra(d: Defect) {
  if (d.state === 'waiting_reply') return ` · ${waitSummary(d)}`
  if (d.state === 'analyzing') return ` · ${STEPS[Math.min(d.step ?? 0, 2)]}…`
  if (d.state === 'paused') return d.pause?.cause === 'preempted' ? ' · 紧急插队,已暂停' : ` · 暂停于「${STEPS[d.step ?? 0]}」`
  return ''
}

/** 清单已暂停时,横幅里要提到的缺陷:优先用户手动暂停的。 */
export function pausedHighlight(defects: Defect[]) {
  return defects.find((d) => d.state === 'paused' && d.pause?.cause === 'user') ?? defects.find((d) => d.state === 'paused')
}

/** 紧急提示条需要的信息:还没处理完的紧急缺陷、正在处理的那个、已就绪等审核的那个。 */
export function urgentSummary(urgentDefects: Defect[]) {
  const left = urgentDefects.filter(isUndone)
  return {
    left,
    current: left.find((d) => d.state === 'analyzing') ?? left[0],
    ready: urgentDefects.find((d) => d.state === 'review'),
  }
}

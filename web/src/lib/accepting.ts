import type { AcceptProgress } from '@/store/ui'
import type { AcceptingInfo, Defect } from '@/types/defect'

/**
 * 这个缺陷是不是正在接受中,以及做到第几步。
 * 实时进度(接受事件流写进界面状态的)优先;没有实时进度时(刷新了页面、在另一个窗口打开)用后端算出来的 `accepting`。
 * 失败或已完成的不算「接受中」。
 */
export function acceptingOf(defect: Pick<Defect, 'accepting'>, live?: AcceptProgress): AcceptingInfo | null {
  if (live) return live.error !== undefined || live.step >= 7 ? null : { step: live.step, ota: live.ota, note: live.note }
  return defect.accepting ?? null
}

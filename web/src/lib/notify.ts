import { queryClient } from '@/api/queryClient'
import { useUi } from '@/store/ui'
import type { ServerEvent } from '@/types/events'
import type { AppSettings, SetupState } from '@/types/settings'

type ToastEvent = Extract<ServerEvent, { type: 'toast' }>

/** 窗口现在的状态:不在前台(切到别的应用、最小化、标签页在后台)时才发系统通知。 */
export interface WindowState {
  visible: boolean
  focused: boolean
}

/**
 * 这个事件要不要发系统通知(macOS 通知中心)。
 * - 事件没标类别(system 为空)、是安静的提示、设置里关了系统通知:不发;
 * - 收到新缺陷还要看「收到新缺陷时通知」开关;
 * - 窗口正在前台:不发,应用里已经有提示了,重复弹很烦人。
 */
export function shouldSystemNotify(e: ToastEvent, settings: Pick<AppSettings, 'systemNotify' | 'notifyNewDefect'>, win: WindowState) {
  if (!e.system || e.quiet || !settings.systemNotify) return false
  if (e.system === 'new_defect' && !settings.notifyNewDefect) return false
  return !(win.visible && win.focused)
}

/** 浏览器是否支持、用户是否已允许系统通知。 */
export const notificationPermission = (): 'unsupported' | NotificationPermission => (typeof Notification === 'undefined' ? 'unsupported' : Notification.permission)

/** 开关打开时请求授权。返回最终的授权状态。 */
export async function requestNotificationPermission() {
  if (typeof Notification === 'undefined') return 'unsupported' as const
  if (Notification.permission !== 'default') return Notification.permission
  return Notification.requestPermission()
}

/** 发一条系统通知;点击后把窗口带到前台并打开这个缺陷的详情。 */
export function showSystemNotification(e: ToastEvent) {
  if (notificationPermission() !== 'granted') return
  // icon:和页面图标、侧边栏的 logo 是同一个。装成 Chrome 应用(地址栏右侧的「安装」)后,通知的发送者也会显示成 FixMate 和这个图标
  const n = new Notification(e.title, { body: e.body, tag: e.defectId ?? e.title, icon: '/icon-192.png' })
  n.onclick = () => {
    window.focus()
    if (e.defectId) useUi.getState().openAndLocate(e.defectId)
    n.close()
  }
}

/** 事件流收到提示时调用:按设置和窗口状态决定要不要再发一条系统通知。 */
export function maybeSystemNotify(e: ToastEvent) {
  const settings = queryClient.getQueryData<SetupState>(['setup'])?.settings
  if (!settings) return
  const win = { visible: document.visibilityState === 'visible', focused: document.hasFocus() }
  if (shouldSystemNotify(e, settings, win)) showSystemNotification(e)
}

/** 从地址里的 ?defect=BUG-xxxx 取出要打开的缺陷编号(通知、外部链接用它直接定位)。 */
export const defectFromUrl = (search: string) => {
  const id = new URLSearchParams(search).get('defect')
  return id && /^[A-Za-z]+-\d+$/.test(id) ? id : null
}

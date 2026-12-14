import { api } from '@/api/client'
import { queryClient } from '@/api/queryClient'
import { notificationPermission } from '@/lib/notify'
import type { SetupState } from '@/types/settings'

/** 页面向后端报告的现状:窗口在不在前台、浏览器能不能发系统通知。后端据此决定要不要自己发系统通知。 */
export interface PresenceReport {
  foreground: boolean
  browserNotify: boolean
}

/**
 * 窗口在前台 = 标签页可见且有焦点;只开着标签页但人在别的窗口里,不算在看。
 * 浏览器能发 = 用户在浏览器里点过「允许」,并且设置里开着系统通知(前端会在窗口不在前台时自己发;没授权就由后端补发)。
 */
export function presenceReport(
  win: { visible: boolean; focused: boolean },
  permission: ReturnType<typeof notificationPermission>,
  systemNotify: boolean,
): PresenceReport {
  return { foreground: win.visible && win.focused, browserNotify: permission === 'granted' && systemNotify }
}

/** 现在就报告一次(授权状态变了、窗口前后台切换时调用)。失败不打扰用户,下一次再报。 */
export function reportPresence() {
  const settings = queryClient.getQueryData<SetupState>(['setup'])?.settings
  const body = presenceReport(
    { visible: document.visibilityState === 'visible', focused: document.hasFocus() },
    notificationPermission(),
    settings?.systemNotify ?? false,
  )
  void api('/presence', { method: 'POST', body: JSON.stringify(body) }).catch(() => {})
}

/** 开始定期报告:窗口前后台切换时马上报,平时每 15 秒一次(后端 45 秒没收到就当没人在看)。返回停止函数。 */
export function startPresence() {
  reportPresence()
  const timer = window.setInterval(reportPresence, 15_000)
  document.addEventListener('visibilitychange', reportPresence)
  window.addEventListener('focus', reportPresence)
  window.addEventListener('blur', reportPresence)
  return () => {
    window.clearInterval(timer)
    document.removeEventListener('visibilitychange', reportPresence)
    window.removeEventListener('focus', reportPresence)
    window.removeEventListener('blur', reportPresence)
  }
}

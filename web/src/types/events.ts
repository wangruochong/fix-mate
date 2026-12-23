export type NotificationKind = 'new' | 'ok' | 'skip' | 'done' | 'warn' | 'ask'

export interface AppNotification {
  id: string
  title: string
  body: string
  kind: NotificationKind
  defectId?: string
  unread: boolean
  createdAt: string
}

/**
 * 需要用户注意、值得发系统通知(macOS 通知中心)的事件类别。没有这个字段的提示只在应用里显示。
 * ready 方案就绪,等你审核;needs_you 处理不了、转给你;replied 对方回复了、已继续处理;new_defect 收到新缺陷。
 */
export type SystemNotifyKind = 'ready' | 'needs_you' | 'replied' | 'new_defect'

/** 后端通过 SSE 推送的事件。数据变化统一用 changed 通知前端重新获取。 */
export type ServerEvent =
  | { type: 'changed' }
  | { type: 'toast'; title: string; body: string; kind: NotificationKind; defectId?: string; quiet: boolean; system?: SystemNotifyKind }
  | { type: 'accept-progress'; defectId: string; step: number; ota?: string; error?: string; kind?: 'conflict' | 'adjusted'; note?: string }

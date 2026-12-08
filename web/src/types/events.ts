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

/**
 * 打 OTA 包这一步的状态。Jenkins 一次只打一个包,同一时间最多 1 个在打 + 1 个在等:
 * building 正在打;waiting 前面有一个在打,已创建一个等待的、轮到后自动开始;
 * merged 已经有一个在等了,这个缺陷并入它(它打的时候取最新 main,所以包含这个缺陷),没有新动作。
 */
export type OtaState = 'building' | 'waiting' | 'merged'

/** 后端通过 SSE 推送的事件。数据变化统一用 changed 通知前端重新获取。 */
export type ServerEvent =
  | { type: 'changed' }
  | { type: 'toast'; title: string; body: string; kind: NotificationKind; defectId?: string; quiet: boolean; system?: SystemNotifyKind }
  | { type: 'accept-progress'; defectId: string; step: number; ota?: string; otaState?: OtaState; error?: string }

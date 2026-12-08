import type { Defect } from '@/types/defect'

/** 待审核详情里的快捷键能触发的动作。 */
export type ReviewAction = 'next' | 'prev' | 'accept' | 'reject' | 'pass' | 'openReview' | 'openEditor' | 'recheck' | 'help'

/** 快捷键表,界面上的帮助说明也用它。接受、拒绝、跳过只是打开对应的确认框,不会直接生效。 */
export const REVIEW_KEYS: { key: string; action: ReviewAction; label: string }[] = [
  { key: 'J', action: 'next', label: '下一个待审核' },
  { key: 'K', action: 'prev', label: '上一个待审核' },
  { key: 'A', action: 'accept', label: '接受并发布(打开确认框,在框里点确认或按 ⌘↵ 才会发布)' },
  { key: 'R', action: 'reject', label: '拒绝(打开拒绝框)' },
  { key: 'S', action: 'pass', label: '跳过(打开跳过框)' },
  { key: 'O', action: 'openReview', label: '去审核(用外部 git 客户端看改动)' },
  { key: 'E', action: 'openEditor', label: '在编辑器中打开' },
  { key: 'C', action: 'recheck', label: '立即复核(方案可能过期时)' },
  { key: '?', action: 'help', label: '显示 / 隐藏这份快捷键说明' },
]

/**
 * 按下的键对应哪个动作。在输入框里打字、已经有对话框打开、或者按着 ⌘ / Ctrl / Alt 时都不触发,
 * 免得在补充说明里打字时误触发,也不和浏览器自己的快捷键冲突。
 */
export function reviewActionFor(
  e: { key: string; metaKey?: boolean; ctrlKey?: boolean; altKey?: boolean },
  ctx: { typing: boolean; dialogOpen: boolean },
): ReviewAction | null {
  if (ctx.typing || ctx.dialogOpen || e.metaKey || e.ctrlKey || e.altKey) return null
  const k = e.key === '?' ? '?' : e.key.toUpperCase()
  return REVIEW_KEYS.find((x) => x.key === k)?.action ?? null
}

/**
 * 这个缺陷在待审核里排第几:第几个、一共几个、上一个和下一个是谁。顺序就是缺陷列表里待审核缺陷的顺序,和缺陷页一致。
 * 不是待审核状态(或不存在)返回 null。
 */
export function reviewPosition(defects: Pick<Defect, 'id' | 'state'>[], id: string) {
  const reviews = defects.filter((d) => d.state === 'review')
  const i = reviews.findIndex((d) => d.id === id)
  if (i < 0) return null
  return { index: i + 1, total: reviews.length, prev: reviews[i - 1]?.id, next: reviews[i + 1]?.id }
}

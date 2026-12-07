import { Pin } from 'lucide-react'
import { cn } from 'cn'
import { actions } from '@/api/actions'
import { Button } from '@/components/ui/button'
import { canPin } from '@/lib/defect'
import type { Defect } from '@/types/defect'

/**
 * 缺陷的置顶按钮(开关):置顶后追加到置顶列表末尾,优先处理;再点一次取消。
 * 只有没处理完的缺陷(排队中、处理中、已暂停、等待补充)才显示。
 */
export function PinButton({ defect, size = 'icon-sm', label = false }: { defect: Defect; size?: 'icon-sm' | 'sm'; label?: boolean }) {
  if (!canPin(defect)) return null
  const pinned = !!defect.pinned
  const onClick = (e: React.MouseEvent) => {
    e.stopPropagation()
    void (pinned ? actions.unpinDefect(defect.id) : actions.pinDefect(defect.id)).catch(() => {})
  }
  return (
    <Button
      variant="outline"
      size={size}
      title={pinned ? '取消置顶' : '置顶:排在置顶列表末尾,优先处理'}
      aria-label={pinned ? '取消置顶' : '置顶'}
      aria-pressed={pinned}
      className={cn(pinned && 'border-urgent/40 text-urgent')}
      onClick={onClick}
    >
      <Pin className={cn(pinned && 'fill-current')} />
      {label && (pinned ? '取消置顶' : '置顶')}
    </Button>
  )
}

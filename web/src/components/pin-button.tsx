import { Pin } from 'lucide-react'
import { cn } from 'cn'
import { actions } from '@/api/actions'
import { Button } from '@/components/ui/button'
import { canPin } from '@/lib/defect'
import type { Defect } from '@/types/defect'

/**
 * 缺陷的置顶按钮:置顶后追加到置顶列表末尾,优先处理;再点一次取消。
 * 因为所在清单被置顶而置顶的缺陷,不能在这里取消(要取消清单的置顶),按钮是灰的并说明原因。
 * 只有没处理完的缺陷(排队中、处理中、已暂停、等待补充)才显示。
 */
export function PinButton({ defect, size = 'icon-sm', label = false }: { defect: Defect; size?: 'icon-sm' | 'sm'; label?: boolean }) {
  if (!canPin(defect)) return null
  const viaList = defect.pin === 'list'
  const pinned = !!defect.pin
  const title = viaList ? '所在的清单已置顶,要取消请在清单里取消置顶' : pinned ? '取消置顶' : '置顶:排在置顶列表末尾,优先处理'
  const onClick = (e: React.MouseEvent) => {
    e.stopPropagation()
    if (viaList) return
    void (pinned ? actions.unpinDefect(defect.id) : actions.pinDefect(defect.id)).catch(() => {})
  }
  const Icon = Pin
  return (
    <Button
      variant="outline"
      size={size}
      title={title}
      aria-label={pinned ? '取消置顶' : '置顶'}
      aria-pressed={pinned}
      aria-disabled={viaList}
      className={cn(pinned && 'border-urgent/40 text-urgent', viaList && 'opacity-60')}
      onClick={onClick}
    >
      <Icon className={cn(pinned && 'fill-current')} />
      {label && (pinned ? '取消置顶' : '置顶')}
    </Button>
  )
}

import { Flame } from 'lucide-react'
import { actions } from '@/api/actions'
import { Button } from '@/components/ui/button'
import type { Defect } from '@/types/defect'

/**
 * 「立即处理」按钮:暂停正在处理的缺陷,把这个缺陷放到置顶列表最前面并马上开始。
 * 只有排队中和已暂停的缺陷才显示(正在处理的不需要;等待补充的在等别人,立即处理没有意义)。
 */
export function ProcessNowButton({ defect, size = 'sm' }: { defect: Defect; size?: 'sm' | 'default' }) {
  if (defect.state !== 'queued' && defect.state !== 'paused') return null
  return (
    <Button
      variant="urgent"
      size={size}
      title="暂停正在处理的缺陷,把这个放到置顶列表最前面,马上开始"
      onClick={(e) => {
        e.stopPropagation()
        void actions.processNow(defect.id).catch(() => {})
      }}
    >
      <Flame />
      立即处理
    </Button>
  )
}

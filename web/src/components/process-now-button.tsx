import { Flame } from 'lucide-react'
import { actions } from '@/api/actions'
import { Button } from '@/components/ui/button'
import type { Defect } from '@/types/defect'

/**
 * 「立即处理」按钮(只在缺陷详情里,缺陷行上只有图钉置顶):暂停正在处理的缺陷,把这个缺陷放到置顶列表最前面并马上开始。
 * 它和置顶的区别写在悬停提示里:置顶是排到置顶队列末尾、不打断正在处理的;立即处理是打断并插到最前。
 * 只有排队中和已暂停的缺陷才显示(正在处理的不需要;等待补充的在等别人,立即处理没有意义)。
 */
export function ProcessNowButton({ defect, size = 'sm' }: { defect: Defect; size?: 'sm' | 'default' }) {
  if (defect.state !== 'queued' && defect.state !== 'paused') return null
  return (
    <Button
      variant="urgent"
      size={size}
      title="暂停正在处理的缺陷(保存进度,稍后自动恢复),马上处理这个。只是想让它早点做、不想打断正在处理的,请在列表里点它右边的图钉置顶"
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

import { ChevronLeft, ChevronRight, Keyboard } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { REVIEW_KEYS, reviewPosition } from '@/lib/review-keys'
import { useUi } from '@/store/ui'
import type { Defect } from '@/types/defect'

/**
 * 待审核详情头部的审核进度:「第 2 / 5 个待审核」、上一个 / 下一个箭头(不用关侧栏),
 * 以及快捷键说明(点键盘图标,或按 ? 打开)。不是待审核状态的缺陷不显示。
 */
export function ReviewNav({ defect, defects, helpOpen, onHelpOpenChange }: { defect: Defect; defects: Pick<Defect, 'id' | 'state'>[]; helpOpen: boolean; onHelpOpenChange: (open: boolean) => void }) {
  const openDetail = useUi((s) => s.openDetail)
  const pos = reviewPosition(defects, defect.id)
  if (!pos) return null
  return (
    <div className="flex items-center gap-1" aria-label="待审核导航">
      <Button variant="ghost" size="icon-sm" disabled={!pos.prev} onClick={() => pos.prev && openDetail(pos.prev)} title="上一个待审核(K)" aria-label="上一个待审核">
        <ChevronLeft />
      </Button>
      <span className="text-xs whitespace-nowrap text-muted-foreground">
        第 {pos.index} / {pos.total} 个待审核
      </span>
      <Button variant="ghost" size="icon-sm" disabled={!pos.next} onClick={() => pos.next && openDetail(pos.next)} title="下一个待审核(J)" aria-label="下一个待审核">
        <ChevronRight />
      </Button>
      <Popover open={helpOpen} onOpenChange={onHelpOpenChange}>
        <PopoverTrigger render={<Button variant="ghost" size="icon-sm" title="快捷键(?)" aria-label="快捷键说明" />}>
          <Keyboard />
        </PopoverTrigger>
        <PopoverContent align="end" sideOffset={8} className="w-[360px] gap-1 p-3 text-[13px]">
          <h5 className="mb-1 text-xs font-semibold text-faint">待审核时的快捷键</h5>
          {REVIEW_KEYS.map((k) => (
            <div key={k.key} className="flex items-start gap-2.5">
              <kbd className="mt-px inline-flex h-5 min-w-5 flex-none items-center justify-center rounded border bg-subtle px-1 font-mono text-[11px]">{k.key}</kbd>
              <span className="text-muted-foreground">{k.label}</span>
            </div>
          ))}
        </PopoverContent>
      </Popover>
    </div>
  )
}

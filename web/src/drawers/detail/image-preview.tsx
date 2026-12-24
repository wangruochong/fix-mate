import { X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'

/** 图片放大预览:关闭按钮、遮罩或 Esc 都只关闭这一层,保留详情侧栏。 */
export function ImagePreview({ src, name, onClose }: { src: string | null; name: string; onClose: () => void }) {
  return (
    <Dialog open={!!src} onOpenChange={(o) => !o && onClose()}>
      {/* Base UI 默认不渲染嵌套弹窗的遮罩,图片预览需要再压暗下面的详情。 */}
      <DialogContent
        showCloseButton={false}
        forceOverlay
        overlayClassName="bg-black/60 supports-backdrop-filter:backdrop-blur-none"
        className="min-h-12 w-max min-w-12 max-w-[min(90vw,calc(100vw-2rem))] place-items-center gap-0 bg-transparent p-0 ring-0 sm:max-w-[min(90vw,calc(100vw-2rem))]"
      >
        <DialogTitle className="sr-only">图片预览</DialogTitle>
        <DialogDescription className="sr-only">{name}</DialogDescription>
        {src && <img src={src} alt={name} className="max-h-[85dvh] max-w-[min(90vw,calc(100vw-2rem))] rounded-lg bg-card object-contain shadow-lg" />}
        <DialogClose
          aria-label="关闭预览"
          render={<Button variant="ghost" size="icon" className="absolute -top-3 -right-3 rounded-full bg-neutral-700 text-white shadow-sm hover:bg-neutral-800 hover:text-white" />}
        >
          <X />
        </DialogClose>
      </DialogContent>
    </Dialog>
  )
}

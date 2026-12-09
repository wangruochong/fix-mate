import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog'

/** 图片放大预览:点遮罩或按 Esc 关闭(只关这一层,不会连带关掉下面的详情侧栏)。 */
export function ImagePreview({ src, name, onClose }: { src: string | null; name: string; onClose: () => void }) {
  return (
    <Dialog open={!!src} onOpenChange={(o) => !o && onClose()}>
      <DialogContent showCloseButton={false} className="w-auto max-w-[90vw] gap-0 bg-transparent p-0 ring-0 sm:max-w-[90vw]">
        <DialogTitle className="sr-only">图片预览</DialogTitle>
        <DialogDescription className="sr-only">{name}</DialogDescription>
        {src && <img src={src} alt={name} className="max-h-[85vh] max-w-[90vw] rounded-lg bg-card object-contain" />}
      </DialogContent>
    </Dialog>
  )
}

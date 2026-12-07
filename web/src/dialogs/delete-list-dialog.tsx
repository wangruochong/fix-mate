import { useState } from 'react'
import { actions } from '@/api/actions'
import { useAppData } from '@/api/queries'
import { Note } from '@/components/common/feedback'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { shortDate } from '@/lib/format'
import { useUi } from '@/store/ui'
import type { DefectList } from '@/types/list'

/** 删除清单前的确认。缺陷本身不会被删除。 */
export function DeleteListDialog() {
  const dialog = useUi((s) => s.dialog)
  const closeDialog = useUi((s) => s.closeDialog)
  const { lists } = useAppData()
  // 关闭动画期间清单可能已经被删掉,保留最后一次看到的清单用来显示
  const [last, setLast] = useState<DefectList | undefined>()

  const open = dialog?.kind === 'deleteList'
  const target = open ? lists.find((l) => l.id === dialog.listId) : undefined
  if (target && target !== last) setLast(target)
  const list = target ?? last

  async function confirm() {
    if (!list) return
    const { viewListId, setViewListId } = useUi.getState()
    try {
      await actions.deleteList(list.id)
    } catch {
      return
    }
    if (viewListId === list.id) setViewListId(null)
    closeDialog()
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !o && closeDialog()}>
      <DialogContent className="sm:max-w-[520px]" showCloseButton={false}>
        {list && (
          <>
            <DialogHeader>
              <DialogTitle className="text-[17px]">删除清单「{list.name}」?</DialogTitle>
              <DialogDescription>
                {list.defectIds.length} 个缺陷 · 创建于 {shortDate(list.createdAt)}
                。缺陷本身不会被删除。
              </DialogDescription>
            </DialogHeader>
            {list.pinned && <Note className="mt-0">这个清单已置顶,删除后里面的缺陷不再置顶,回到按到达顺序处理(单独置顶过的除外)。</Note>}
            <DialogFooter className="-mx-4 -mb-4 border-t-0 bg-transparent">
              <Button variant="outline" onClick={closeDialog}>
                取消
              </Button>
              <Button variant="danger" onClick={() => void confirm()}>
                确认删除
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}

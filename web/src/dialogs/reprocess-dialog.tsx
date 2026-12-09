import { Spinner } from '@/components/common/feedback'
import { useState } from 'react'
import { actions } from '@/api/actions'
import { Button } from '@/components/ui/button'
import { notify } from '@/lib/toast'
import { useUi } from '@/store/ui'
import { DialogShell } from './dialog-shell'

/** 待审核时重新评估:原方案会被新方案替换,所以先确认。 */
export function ReprocessDialog() {
  const dialog = useUi((s) => s.dialog)
  const closeDialog = useUi((s) => s.closeDialog)
  return dialog?.kind === 'reprocess' ? <ReprocessBody defectId={dialog.defectId} onClose={closeDialog} /> : null
}

function ReprocessBody({ defectId, onClose }: { defectId: string; onClose: () => void }) {
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    setBusy(true)
    try {
      await actions.reprocess(defectId)
      notify.success('已加入待处理队列', '将结合补充信息重新评估')
      onClose()
    } catch {
      setBusy(false)
    }
  }

  return (
    <DialogShell
      open
      onClose={onClose}
      title={`重新评估 ${defectId}`}
      desc="结合补充信息重新判断并处理,当前方案会在重新评估完成后被新方案替换。"
      footer={
        <>
          <Button variant="outline" onClick={onClose}>取消</Button>
          <Button disabled={busy} onClick={() => void submit()}>
            {busy && <Spinner className="size-3.5" />}
            {busy ? '正在读取飞书…' : '确认重新评估'}
          </Button>
        </>
      }
    >
      <ul className="list-disc space-y-1 pl-5 text-[13px] text-muted-foreground">
        <li>AI 的会话、你的补充信息和已花的费用都会保留,AI 会在之前探索的基础上调整。</li>
        <li>不是立即开始:缺陷回到待处理队列,按正常的顺序和额度规则轮到它时才处理。</li>
      </ul>
    </DialogShell>
  )
}

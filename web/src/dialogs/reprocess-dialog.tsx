import { actions } from '@/api/actions'
import { Button } from '@/components/ui/button'
import { notify } from '@/lib/toast'
import { useUi } from '@/store/ui'
import { DialogShell } from './dialog-shell'

/** 待审核时重新处理:原方案会被新方案替换,所以先确认。 */
export function ReprocessDialog() {
  const dialog = useUi((s) => s.dialog)
  const closeDialog = useUi((s) => s.closeDialog)
  return dialog?.kind === 'reprocess' ? <ReprocessBody defectId={dialog.defectId} onClose={closeDialog} /> : null
}

function ReprocessBody({ defectId, onClose }: { defectId: string; onClose: () => void }) {

  // 点了就立刻关掉、界面按「已回到队列」显示(乐观更新);读完飞书最新内容后才算成功,失败时 call 会弹出原因并把界面恢复
  const submit = () => {
    actions.reprocess(defectId).then(
      () => notify.success('已加入待处理队列', '将结合补充信息重新处理'),
      () => {},
    )
    onClose()
  }

  return (
    <DialogShell
      open
      onClose={onClose}
      title={`重新处理 ${defectId}`}
      desc="结合补充信息和飞书上的最新内容,重新判断并处理一遍。当前方案会在处理完成后被新方案替换。"
      footer={
        <>
          <Button variant="outline" onClick={onClose}>取消</Button>
          <Button onClick={submit}>确认重新处理</Button>
        </>
      }
    >
      <ul className="list-disc space-y-1 pl-5 text-[13px] text-muted-foreground">
        <li>AI 的会话、你的补充信息和已花的费用都会保留,AI 会在之前探索的基础上调整。</li>
        <li>不是立即开始:缺陷回到待处理队列,按置顶、优先级、到达时间的顺序轮到它时处理;不受自动处理开关和每日额度的限制。</li>
      </ul>
    </DialogShell>
  )
}

import { useState } from 'react'
import { actions } from '@/api/actions'
import { CategoryChips } from '@/components/category-chips'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { PASS_CATEGORIES } from '@/lib/defect'
import { useUi } from '@/store/ui'
import type { PassCategory } from '@/types/defect'
import { DialogShell } from './dialog-shell'

/** 跳过:不改任何代码。必须选一个原因类别(统计要汇总),补充说明可选。 */
export function PassDialog() {
  const dialog = useUi((s) => s.dialog)
  const closeDialog = useUi((s) => s.closeDialog)
  return dialog?.kind === 'pass' ? <PassBody defectId={dialog.defectId} onClose={closeDialog} /> : null
}

function PassBody({ defectId, onClose }: { defectId: string; onClose: () => void }) {
  const [category, setCategory] = useState<PassCategory>()
  const [reason, setReason] = useState('')
  const [attempts, setAttempts] = useState(0)

  // 点了就立刻关掉、界面按「已跳过」显示(乐观更新);失败时 call 会弹出原因并把界面恢复。
  // 没选原因时不关,告诉用户缺什么(按钮不做成灰的:灰的点不动,用户不知道为什么)
  const submit = () => {
    if (!category) {
      setAttempts((n) => n + 1)
      return
    }
    void actions.pass(defectId, { category: category!, reason: reason.trim() || undefined }).catch(() => {})
    onClose()
  }

  return (
    <DialogShell
      open
      onClose={onClose}
      title={`跳过 ${defectId}`}
      desc="跳过后不会修改任何代码。选一个原因,方便之后统计和回头看。"
      footer={
        <>
          <Button variant="outline" onClick={onClose}>取消</Button>
          <Button onClick={submit}>确认跳过</Button>
        </>
      }
    >
      <CategoryChips label="跳过原因(必选)" required attempts={attempts} options={PASS_CATEGORIES} value={category} onChange={setCategory} />
      <Textarea
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        placeholder="补充说明(可选)"
        className="h-[84px] resize-none text-[14px]"
      />
    </DialogShell>
  )
}

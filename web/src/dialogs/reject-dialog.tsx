import { useState } from 'react'
import { actions } from '@/api/actions'
import { Mono } from '@/components/common/feedback'
import { CategoryChips } from '@/components/category-chips'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { REJECT_CATEGORIES } from '@/lib/defect'
import { useUi } from '@/store/ui'
import type { RejectCategory } from '@/types/defect'
import { DialogShell } from './dialog-shell'
import { RadioCard } from './radio-card'

/** 拒绝方案:可选保留 AI 的修改,可选填原因。 */
export function RejectDialog() {
  const dialog = useUi((s) => s.dialog)
  const closeDialog = useUi((s) => s.closeDialog)
  const open = dialog?.kind === 'reject'
  return open ? <RejectBody defectId={dialog.defectId} onClose={closeDialog} /> : null
}

function RejectBody({ defectId, onClose }: { defectId: string; onClose: () => void }) {
  const [category, setCategory] = useState<RejectCategory>()
  const [keep, setKeep] = useState(true)
  const [reason, setReason] = useState('')
  const [attempts, setAttempts] = useState(0)

  // 点了就立刻关掉、界面按「已拒绝」显示(乐观更新);失败时 call 会弹出原因并把界面恢复。
  // 没选原因时不关,告诉用户缺什么(按钮不做成灰的:灰的点不动,用户不知道为什么)
  const submit = () => {
    if (!category) {
      setAttempts((n) => n + 1)
      return
    }
    void actions.reject(defectId, { keepChanges: keep, category: category!, reason: reason.trim() || undefined }).catch(() => {})
    onClose()
  }

  return (
    <DialogShell
      open
      onClose={onClose}
      title={`拒绝 ${defectId} 的修复方案`}
      desc="被拒绝的方案仍可能有价值,你可以选择是否保留。"
      footer={
        <>
          <Button variant="outline" onClick={onClose}>取消</Button>
          <Button variant="danger" onClick={submit}>确认拒绝</Button>
        </>
      }
    >
      <CategoryChips label="拒绝原因(必选)" required attempts={attempts} options={REJECT_CATEGORIES} value={category} onChange={setCategory} />
      <RadioCard selected={keep} onSelect={() => setKeep(true)} title="保留 AI 的修改">
        用 <Mono>git cherry-pick -n</Mono> 放入 main 工作区(不提交),方便你在此基础上继续改
      </RadioCard>
      <RadioCard selected={!keep} onSelect={() => setKeep(false)} title="丢弃修改">
        仅删除临时分支,不改动 main
      </RadioCard>
      <label className="mt-1.5 mb-2 block text-[14px] font-medium text-foreground" htmlFor="reject-reason">
        补充说明<span className="ml-1 text-[12.5px] font-normal text-muted-foreground">(可选)</span>
      </label>
      <Textarea
        id="reject-reason"
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        placeholder="例如:思路对,但改动范围偏大"
        className="h-[84px] resize-none text-[14px]"
      />
    </DialogShell>
  )
}

import { Button } from '@/components/ui/button'
import { DialogShell } from '@/dialogs/dialog-shell'
import { appName } from '@/lib/format'

/**
 * 选了一个不认识的应用时问一句。没法可靠判断一个应用能不能当 diff 工具,所以不拦截:
 * 用户确认就用它,取消就当没选。
 */
export function ConfirmAppDialog({
  path,
  onConfirm,
  onCancel,
}: {
  path: string | null
  onConfirm: () => void
  onCancel: () => void
}) {
  return (
    <DialogShell
      open={path !== null}
      onClose={onCancel}
      title={`确定用「${path ? appName(path) : ''}」来审核吗?`}
      desc="它看起来不是 git 客户端或 diff 工具。点「去审核」时,会用它打开修复的改动,可能打不开或看不到改动。"
      footer={
        <>
          <Button variant="outline" onClick={onCancel}>重新选择</Button>
          <Button onClick={onConfirm}>仍然使用</Button>
        </>
      }
    >
      <p className="font-mono text-xs break-all text-muted-foreground">{path}</p>
    </DialogShell>
  )
}

import type { AppKind } from '@/api/client'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/dialogs/dialog-shell'
import { appName } from '@/lib/format'

const WORDING: Record<AppKind, { title: string; desc: string }> = {
  diff: {
    title: '来审核',
    desc: '它看起来不是 git 客户端或 diff 工具。点「去审核」时,会用它打开修复的改动,可能打不开或看不到改动。',
  },
  editor: {
    title: '来打开项目',
    desc: '它看起来不是代码编辑器。点「在编辑器中打开」时,会用它打开整个项目,可能打不开或看不到文件。',
  },
}

/**
 * 选了一个不认识的应用时问一句。没法可靠判断一个应用能不能当 diff 工具或编辑器,所以不拦截:
 * 用户确认就用它,取消就当没选。
 */
export function ConfirmAppDialog({
  kind,
  path,
  onConfirm,
  onCancel,
}: {
  kind: AppKind
  path: string | null
  onConfirm: () => void
  onCancel: () => void
}) {
  return (
    <DialogShell
      open={path !== null}
      onClose={onCancel}
      title={`确定用「${path ? appName(path) : ''}」${WORDING[kind].title}吗?`}
      desc={WORDING[kind].desc}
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

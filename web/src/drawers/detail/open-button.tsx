import type { LucideIcon } from 'lucide-react'
import { useState } from 'react'
import { Spinner } from '@/components/common/feedback'
import { Button } from '@/components/ui/button'
import { atLeast } from '@/lib/format'
import { notify } from '@/lib/toast'

/**
 * 「去审核」「在编辑器中打开」这类跳转到外部应用的按钮。
 *
 * 用主色描边,而不是绿色:绿色在界面里表示「确认接受」,这些是辅助入口,不是决策动作,不能让人误以为点了就是接受。
 * 点击后后端要切换审核目录再启动外部应用,所以按钮变成「正在打开…」并转圈,防止重复点击;
 * 完成后提示一句,因为外部应用打开后焦点会切走,回到这里时要有个确认。
 */
export function OpenButton({
  label,
  icon: Icon,
  title,
  run,
  doneTitle,
  doneBody,
  shortcut,
}: {
  label: string
  icon: LucideIcon
  /** 悬停说明 */
  title: string
  run: () => Promise<unknown>
  doneTitle: string
  doneBody: string
  /** 快捷键对应的名字(data-shortcut),按快捷键相当于点这个按钮 */
  shortcut?: string
}) {
  const [opening, setOpening] = useState(false)
  const open = async () => {
    setOpening(true)
    try {
      await atLeast(run(), 700) // 操作常常不到半秒,转圈一闪而过用户来不及看清
      notify.success(doneTitle, doneBody)
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setOpening(false)
    }
  }
  return (
    <Button
      variant="outline"
      className="border-primary/45 text-primary hover:border-primary hover:bg-primary-soft"
      disabled={opening}
      data-shortcut={shortcut}
      title={title}
      onClick={() => void open()}
    >
      {opening ? <Spinner className="size-4" /> : <Icon />}
      {opening ? '正在打开…' : label}
    </Button>
  )
}

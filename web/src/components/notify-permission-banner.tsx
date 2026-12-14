import { BellRing, X } from 'lucide-react'
import { useState } from 'react'
import { useSetup } from '@/api/queries'
import { Button } from '@/components/ui/button'
import { notificationPermission, requestNotificationPermission } from '@/lib/notify'
import { reportPresence } from '@/lib/presence'
import { notify } from '@/lib/toast'

const DISMISSED = 'fixmate.notifyBannerDismissed'

/**
 * 系统通知开着、但浏览器还没被请求过授权时的提示。浏览器要用户点「允许」才能发通知,而且授权框必须由用户的点击触发,
 * 所以不能悄悄请求:没有这条提示,用户永远收不到系统通知,还不知道为什么。
 */
export function NotifyPermissionBanner() {
  const systemNotify = useSetup().data?.settings.systemNotify
  const [permission, setPermission] = useState(notificationPermission)
  const [dismissed, setDismissed] = useState(() => localStorage.getItem(DISMISSED) === '1')
  if (!systemNotify || permission !== 'default' || dismissed) return null

  const enable = async () => {
    const result = await requestNotificationPermission()
    setPermission(result)
    reportPresence()
    if (result === 'denied') notify.error('浏览器拒绝了通知权限', '请点地址栏左侧的站点设置允许通知,并在 macOS「系统设置 → 通知」里允许 Chrome')
  }
  const dismiss = () => {
    localStorage.setItem(DISMISSED, '1')
    setDismissed(true)
  }

  return (
    <div
      role="region"
      aria-label="开启系统通知"
      className="fixed top-3 left-1/2 z-50 flex max-w-[560px] -translate-x-1/2 items-center gap-3 rounded-lg border bg-card px-4 py-2.5 text-[13px] shadow-lg"
    >
      <BellRing className="size-4 flex-none text-primary" />
      <span className="min-w-0 flex-1">你切到别的窗口时,要不要用系统通知提醒你(方案就绪、转给你、收到新缺陷)?</span>
      <Button size="sm" onClick={() => void enable()}>
        开启通知
      </Button>
      <button type="button" aria-label="暂不" title="暂不" onClick={dismiss} className="text-muted-foreground hover:text-foreground">
        <X className="size-4" />
      </button>
    </div>
  )
}

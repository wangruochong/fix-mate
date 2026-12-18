import { BarChart3, Bell, Bug, Settings, type LucideIcon } from 'lucide-react'
import { cn } from 'cn'
import { actions } from '@/api/actions'
import { useAppData, useNotifications, useSetup } from '@/api/queries'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { NOTIFICATION_STYLE } from '@/lib/toast'
import { timeAgo } from '@/lib/format'
import { needsYouCount } from '@/lib/work'
import { useUi, type View } from '@/store/ui'

function Tab({ label, icon: Icon, active, dot, count, ...props }: { label: string; icon: LucideIcon; active?: boolean; dot?: boolean; count?: number } & React.ComponentProps<'button'>) {
  return (
    <button
      type="button"
      className={cn(
        'relative flex size-[58px] flex-col items-center justify-center gap-1 rounded-xl text-xs font-medium text-muted-foreground transition-colors hover:bg-subtle hover:text-foreground',
        active && 'bg-primary-soft text-primary-text hover:bg-primary-soft hover:text-primary-text',
        active && 'before:absolute before:top-[17px] before:bottom-[17px] before:-left-[9px] before:w-[3px] before:rounded-r-[3px] before:bg-primary',
      )}
      {...props}
    >
      <Icon className="size-[22px]" />
      <span>{label}</span>
      {!!count && (
        <b className="absolute top-[5px] right-[7px] grid h-4 min-w-4 place-items-center rounded-full border-2 border-card bg-danger px-0.5 text-[10px] leading-none font-semibold text-white">{count}</b>
      )}
      {dot && <i className="absolute top-[9px] right-3 size-[9px] rounded-full border-2 border-card bg-danger" />}
    </button>
  )
}

function Notifications() {
  const { data: notifications = [] } = useNotifications()
  const unread = notifications.some((n) => n.unread)
  const openAndLocate = useUi((s) => s.openAndLocate) // 打开详情,并在缺陷列表里定位到它
  return (
    <Popover onOpenChange={(open) => open && unread && void actions.markNotificationsRead()}>
      <PopoverTrigger render={<Tab label="通知" icon={Bell} dot={unread} />} />
      <PopoverContent side="right" align="start" sideOffset={12} className="w-[360px] gap-0 overflow-hidden rounded-lg p-0 shadow-pop">
        <h4 className="flex justify-between border-b px-4 py-3 text-[13.5px]">
          <b>通知</b>
          <span className="text-faint">{notifications.length} 条</span>
        </h4>
        {notifications.length === 0 && <div className="p-6 text-center text-faint">暂无通知</div>}
        <div className="max-h-[420px] overflow-auto">
          {notifications.slice(0, 8).map((n) => {
            const { icon: Icon, box } = NOTIFICATION_STYLE[n.kind]
            return (
              <button
                type="button"
                key={n.id}
                onClick={() => n.defectId && openAndLocate(n.defectId)}
                className="flex w-full gap-2.5 border-b px-4 py-[11px] text-left text-[13px] last:border-0 hover:bg-panel-2"
              >
                <i className={cn('mt-[7px] size-[7px] shrink-0 rounded-full', n.unread ? 'bg-primary' : 'bg-transparent')} />
                <div className={cn('grid size-7 shrink-0 place-items-center rounded-md', box)}>
                  <Icon className="size-[15px]" />
                </div>
                <div className="min-w-0">
                  <b className="block">{n.title}</b>
                  <span className="block text-muted-foreground">{n.body}</span>
                  <small className="block text-faint">{timeAgo(n.createdAt)}</small>
                </div>
              </button>
            )
          })}
        </div>
      </PopoverContent>
    </Popover>
  )
}

/** 左侧竖栏:缺陷(上面的数字是要你处理的个数,搜索在缺陷页里)和统计两个主页签,下方一条横线,线下是通知和设置。清单是缺陷页里的可选筛选,没有单独的页签。 */
export function Rail() {
  const view = useUi((s) => s.view)
  const go = useUi((s) => s.go)
  const { defects } = useAppData()
  const demo = useSetup().data?.mode === 'dev'
  const version = useSetup().data?.version
  const tab = (v: View, label: string, icon: LucideIcon, count?: number) => (
    <Tab label={label} icon={icon} active={view === v} count={count} onClick={() => go(v)} />
  )
  return (
    <nav className="z-2 flex w-(--rail-w) flex-none flex-col items-center gap-1.5 border-r bg-card pt-4 pb-[18px]">
      <div title={version ? `FixMate ${version}` : 'FixMate'} className="mb-[18px] size-[38px] rounded-[10px] shadow-[0_6px_16px_rgb(19_35_58/0.35)]">
        <img src="/logo.png" alt="FixMate" className="size-full" draggable={false} />
      </div>
      {demo && (
        <span
          title="演示模式:假的飞书、Jenkins 和改代码,数据存在独立的目录里,不会碰真实的系统"
          className="-mt-3 mb-2 rounded-full bg-warning-soft px-2 py-0.5 text-[10.5px] font-semibold text-warning"
        >
          演示
        </span>
      )}
      {tab('work', '缺陷', Bug, needsYouCount(defects))}
      {tab('stats', '统计', BarChart3)}
      <div className="my-2 h-px w-[34px] bg-border" />
      <Notifications />
      {tab('settings', '设置', Settings)}
      <div className="flex-1" />
      <div className="grid size-8 place-items-center rounded-full bg-primary-soft text-[13px] font-semibold text-primary-text">我</div>
    </nav>
  )
}

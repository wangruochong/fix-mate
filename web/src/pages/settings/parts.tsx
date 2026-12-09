import { RefreshCw, type LucideIcon } from 'lucide-react'
import { useState } from 'react'
import { cn } from 'cn'
import { Spinner } from '@/components/common/feedback'
import { Tag } from '@/components/common/tag'
import { Button } from '@/components/ui/button'
import type { CheckResult, CheckStatus } from '@/types/settings'

/** 设置项左侧的图标方块。 */
function SettingIcon({ icon: Icon }: { icon: LucideIcon }) {
  return (
    <div className="grid size-[38px] shrink-0 place-items-center rounded-lg bg-primary-soft text-primary">
      <Icon className="size-[18px]" />
    </div>
  )
}

/** 一行设置:图标、标题和说明在左,操作在右,需要时下面可以再放一排控件。 */
export function SettingRow({
  icon,
  title,
  desc,
  children,
  below,
  tone,
}: {
  icon: LucideIcon
  title: React.ReactNode
  /** 说明。tone 为 bad 时显示成红色,用来提示没通过的原因 */
  desc: React.ReactNode
  children?: React.ReactNode
  below?: React.ReactNode
  tone?: 'bad'
}) {
  return (
    <div className="flex flex-wrap items-center gap-3.5 border-b py-4 last:border-b-0">
      <SettingIcon icon={icon} />
      <div className="min-w-0 flex-1">
        <b className="block font-semibold">{title}</b>
        <span className={cn('text-[12.5px] text-muted-foreground', tone === 'bad' && 'text-danger')}>{desc}</span>
      </div>
      {children}
      {below && <div className="mt-2.5 w-full">{below}</div>}
    </div>
  )
}

export const Section = ({ children }: { children: React.ReactNode }) => (
  <div className="mb-4 rounded-xl border bg-card px-5 py-1.5">{children}</div>
)

export const SectionTitle = ({ children }: { children: React.ReactNode }) => (
  <h2 className="mt-6 mb-2 px-1 text-[13px] font-semibold text-muted-foreground">{children}</h2>
)

/** 输入框的统一样式。 */
export const fieldClass = 'h-9 rounded-md bg-card px-3 text-sm md:text-sm dark:bg-card'

const STATUS: Record<CheckStatus, { label: string; tone: 'good' | 'bad' | 'gray' }> = {
  ok: { label: '通过', tone: 'good' },
  failed: { label: '未通过', tone: 'bad' },
  not_connected: { label: '未接入', tone: 'gray' },
}

export function StatusTag({ status }: { status: CheckStatus }) {
  const { label, tone } = STATUS[status]
  return <Tag tone={tone}>{label}</Tag>
}

/** 一项环境检查:说明里直接显示检查结果,没通过时是红色并说清楚怎么处理;可以重新检测。 */
export function CheckRow({
  icon,
  title,
  check,
  onRecheck,
  children,
  below,
}: {
  icon: LucideIcon
  title: string
  check: CheckResult
  onRecheck?: () => Promise<unknown>
  children?: React.ReactNode
  below?: React.ReactNode
}) {
  const [busy, setBusy] = useState(false)
  const recheck = async () => {
    setBusy(true)
    try {
      await onRecheck?.()
    } finally {
      setBusy(false)
    }
  }
  return (
    <SettingRow icon={icon} title={title} desc={check.detail} tone={check.status === 'failed' ? 'bad' : undefined} below={below}>
      <StatusTag status={check.status} />
      {children}
      {onRecheck && (
        <Button size="sm" variant="outline" disabled={busy} onClick={() => void recheck()}>
          {busy ? <Spinner className="size-3.5" /> : <RefreshCw />}
          重新检测
        </Button>
      )}
    </SettingRow>
  )
}

export function LabeledField({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
      {label}
      {children}
    </label>
  )
}

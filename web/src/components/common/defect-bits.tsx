import { Check, Clock, MessageCircleQuestion, Pause, SkipForward, X } from 'lucide-react'
import { cn } from 'cn'
import { PRIORITY_COLOR, STATE_LABEL } from '@/lib/defect'
import type { Defect, DefectState, Priority } from '@/types/defect'
import type { DefectList } from '@/types/list'
import { Spinner } from './feedback'
import { Tag } from './tag'

export function PriorityDot({ priority }: { priority: Priority }) {
  return (
    <span className="inline-flex items-center gap-[5px] text-xs text-muted-foreground">
      <i className="size-[7px] rounded-full" style={{ background: PRIORITY_COLOR[priority] }} />
      {priority}
    </span>
  )
}

/** 缺陷行最左边的状态图标。 */
export function StateIcon({ state }: { state: DefectState }) {
  const base = 'grid size-[22px] shrink-0 place-items-center rounded-full'
  switch (state) {
    case 'analyzing':
      return (
        <div className={base}>
          <Spinner />
        </div>
      )
    case 'review':
      return (
        <div className={cn(base, 'border-2 border-primary bg-primary-soft')}>
          <span className="size-1.5 rounded-full bg-primary" />
        </div>
      )
    case 'queued':
      return (
        <div className={cn(base, 'text-faint')}>
          <Clock className="size-[15px]" />
        </div>
      )
    case 'waiting_reply':
      return (
        <div className={cn(base, 'bg-primary-soft text-primary')}>
          <MessageCircleQuestion className="size-3" />
        </div>
      )
    case 'paused':
      return (
        <div className={cn(base, 'bg-warning-soft text-warning')}>
          <Pause className="size-[11px]" />
        </div>
      )
    case 'passed':
      return (
        <div className={cn(base, 'text-faint')}>
          <SkipForward className="size-3" />
        </div>
      )
    case 'accepted':
      return (
        <div className={cn(base, 'bg-success-soft text-success')}>
          <Check className="size-3" />
        </div>
      )
    case 'rejected':
      return (
        <div className={cn(base, 'bg-danger-soft text-danger')}>
          <X className="size-3" />
        </div>
      )
  }
}

const STATE_TONE = {
  review: 'soft',
  analyzing: 'soft',
  waiting_reply: 'soft', // 球在别人手里:用主色,和「已暂停」的琥珀色(需要你介入)区分开
  queued: 'gray',
  paused: 'warn',
  passed: 'gray',
  accepted: 'good',
  rejected: 'bad',
} as const

/** 缺陷状态标签。 */
export function StateBadge({ defect }: { defect: Pick<Defect, 'state'> }) {
  return <Tag tone={STATE_TONE[defect.state]}>{STATE_LABEL[defect.state]}</Tag>
}

/** 缺陷所属清单的标签,最多显示 max 个;不在任何清单里就不显示(清单是可选的)。 */
export function ListChips({ lists, defectId, max = 2 }: { lists: DefectList[]; defectId: string; max?: number }) {
  const mine = lists.filter((l) => l.defectIds.includes(defectId))
  if (!mine.length) return null
  return (
    <>
      {mine.slice(0, max).map((l) => (
        <Tag key={l.id} tone="list" title={l.name}>
          {l.name}
        </Tag>
      ))}
      {mine.length > max && <Tag>+{mine.length - max}</Tag>}
    </>
  )
}

/** 置顶标签:自己被置顶是「置顶」,因为所在清单被置顶是「随清单置顶」。 */
export function PinTag({ defect }: { defect: Pick<Defect, 'pin'> }) {
  if (!defect.pin) return null
  return <Tag tone="urgent">{defect.pin === 'list' ? '随清单置顶' : '置顶'}</Tag>
}

import { Check, Clock, MessageCircleQuestion, Pause, SkipForward, X } from 'lucide-react'
import { cn } from 'cn'
import { PRIORITY_COLOR, stateLabel } from '@/lib/defect'
import { useAccepting } from '@/lib/use-accepting'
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
export function StateIcon({ state, accepting = false }: { state: DefectState; accepting?: boolean }) {
  const base = 'grid size-[22px] shrink-0 place-items-center rounded-full'
  if (accepting) {
    return (
      <div className={base}>
        <Spinner />
      </div>
    )
  }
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
  waiting_reply: 'soft', // 球在别人手里:用主色,和需要你介入的琥珀色、红色区分开
  queued: 'gray',
  paused: 'warn',
  passed: 'gray',
  accepted: 'good',
  rejected: 'bad',
} as const

/** 缺陷状态标签。已暂停按原因拆开:让位中(灰,自动恢复)、信息不足(琥珀)、处理出错(红),后两种要你处理。 */
export function StateBadge({ defect }: { defect: Pick<Defect, 'id' | 'state' | 'pause' | 'accepting'> }) {
  const accepting = useAccepting(defect)
  if (accepting) {
    return (
      <Tag tone="accent" title="正在接受并发布,点开详情可以查看进度">
        <Spinner className="mr-1 size-3" />
        接受中
      </Tag>
    )
  }
  const label = stateLabel(defect)
  const tone = defect.state !== 'paused' ? STATE_TONE[defect.state] : label === '让位中' ? 'gray' : label === '信息不足' ? 'warn' : 'bad'
  return <Tag tone={tone}>{label}</Tag>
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

/** 置顶标签:在置顶列表里的缺陷。 */
export function PinTag({ defect }: { defect: Pick<Defect, 'pinned'> }) {
  if (!defect.pinned) return null
  return <Tag tone="urgent">置顶</Tag>
}

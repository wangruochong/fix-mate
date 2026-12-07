import { ChevronDown, ChevronRight, FolderOpen, GitBranch, MessageCircleQuestion, Pause, Play, Zap } from 'lucide-react'
import { useRef, useState } from 'react'
import { cn } from 'cn'
import { actions } from '@/api/actions'
import { useAppData, useSetup } from '@/api/queries'
import { EmptyBlock } from '@/components/common/feedback'
import { PriorityDot, StateBadge, StateIcon, UrgentTag } from '@/components/common/defect-bits'
import { Tag } from '@/components/common/tag'
import { PageContainer } from '@/components/page'
import { Button } from '@/components/ui/button'
import type { Defect } from '@/types/defect'
import { groupDefects, rowExtra, waitingBanner } from '@/lib/work'
import { useUi } from '@/store/ui'

function DefectRow({ defect: d }: { defect: Defect }) {
  const { lists } = useAppData()
  const selected = useUi((s) => s.drawer?.kind === 'detail' && s.drawer.defectId === d.id)
  const openDetail = useUi((s) => s.openDetail)
  const stop = (fn: () => void) => (e: React.MouseEvent) => {
    e.stopPropagation()
    fn()
  }
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => openDetail(d.id)}
      onKeyDown={(e) => e.key === 'Enter' && openDetail(d.id)}
      className={cn(
        'mb-2 flex cursor-pointer items-center gap-3.5 rounded-lg border bg-card px-4 py-[13px] transition-colors hover:border-faint',
        selected && 'border-primary/40 bg-primary-soft hover:border-primary/40',
      )}
    >
      <StateIcon state={d.state} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 text-xs">
          <span className="font-mono text-xs text-muted-foreground">{d.id}</span>
          <PriorityDot priority={d.priority} />
          <UrgentTag defect={d} lists={lists} />
          {d.state === 'review' && d.needsRecheck && <Tag tone="warn">待复核</Tag>}
        </div>
        <div className="my-0.5 truncate text-[14.5px] font-semibold">{d.title}</div>
        <div className="truncate text-xs text-faint">
          {d.type} · {d.requirement}
          {rowExtra(d)}
        </div>
      </div>
      <div className="flex flex-none items-center gap-2">
        {d.state === 'analyzing' && (
          <Button variant="outline" size="icon-sm" title="暂停修复" onClick={stop(() => void actions.pauseDefect(d.id))}>
            <Pause />
          </Button>
        )}
        {d.state === 'paused' && d.pause?.cause !== 'preempted' && (
          <Button variant="outline" size="icon-sm" title="继续修复" onClick={stop(() => void actions.resumeDefect(d.id))}>
            <Play />
          </Button>
        )}
        <StateBadge defect={d} lists={lists} />
      </div>
    </div>
  )
}

/** 一个分组:标题、数量,可以折叠。空组不显示。 */
function Group({ id, title, hint, defects, collapsible = false, highlight = false }: { id: string; title: string; hint: string; defects: Defect[]; collapsible?: boolean; highlight?: boolean }) {
  const [open, setOpen] = useState(!collapsible)
  if (!defects.length) return null
  const Chevron = open ? ChevronDown : ChevronRight
  return (
    <section id={id} aria-label={title} className={cn('mb-5 scroll-mt-4 rounded-lg', highlight && 'ring-2 ring-primary/30 ring-offset-4')}>
      <button
        type="button"
        aria-expanded={open}
        disabled={!collapsible}
        onClick={() => setOpen(!open)}
        className="mb-2 flex w-full items-center gap-2 text-left disabled:cursor-default"
      >
        {collapsible && <Chevron className="size-4 text-faint" />}
        <h2 className="text-[13.5px] font-semibold">{title}</h2>
        <Tag tone="soft">{defects.length}</Tag>
        <span className="text-xs text-faint">{hint}</span>
      </button>
      {open && defects.map((d) => <DefectRow key={d.id} defect={d} />)}
    </section>
  )
}

/** 缺陷页:回答「我现在有哪些缺陷、哪些要我做什么」。清单只是右上角一个可选的过滤器。 */
export function DefectsPage() {
  const { defects, lists } = useAppData()
  const setup = useSetup().data
  const viewListId = useUi((s) => s.viewListId)
  const setViewListId = useUi((s) => s.setViewListId)
  const detailOpen = useUi((s) => s.drawer?.kind === 'detail')
  const go = useUi((s) => s.go)
  const [flash, setFlash] = useState(false)
  const flashTimer = useRef<ReturnType<typeof setTimeout>>(undefined)

  const filter = lists.find((l) => l.id === viewListId)
  const g = groupDefects(defects, lists, viewListId)
  const shown = g.needsYou.length + g.ai.length + g.waiting.length + g.done.length
  const banner = waitingBanner(g.waiting)
  const settings = setup?.settings
  const autoOn = settings?.autoProcess ?? true

  const showWaiting = () => {
    document.getElementById('group-waiting')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    setFlash(true)
    clearTimeout(flashTimer.current)
    flashTimer.current = setTimeout(() => setFlash(false), 1600)
  }

  const undone = shown - g.done.length
  return (
    <PageContainer>
      <div className="pt-[30px] pb-[18px]">
        <div className="flex items-start gap-4">
          <div>
            <h1 className="mb-0.5 text-2xl font-bold tracking-[0.2px]">缺陷</h1>
            <div className="text-muted-foreground">
              {undone > 0 ? `${undone} 个还没处理完` : '都处理完了'}
              {filter && `(只看「${filter.name}」)`}
            </div>
          </div>
          <div className="flex-1" />
          {!detailOpen && (
            <span className="inline-flex h-7 items-center gap-1.5 rounded-md bg-subtle px-2.5 text-[12.5px] text-muted-foreground">
              <FolderOpen className="size-3.5" /> {setup?.repoName || '未设置项目'} <GitBranch className="size-3.5" /> {settings?.mainBranch ?? 'main'}
            </span>
          )}
        </div>
      </div>

      <div className="mb-3 flex flex-wrap items-center gap-2.5">
        <button
          type="button"
          onClick={() => go('settings')}
          title="去设置里调整自动处理"
          className={cn('inline-flex h-7 items-center gap-1.5 rounded-md px-2.5 text-[12.5px] hover:bg-primary-soft', autoOn ? 'bg-subtle text-muted-foreground' : 'bg-warning-soft text-warning')}
        >
          <Zap className="size-3.5" />
          {autoOn ? `自动处理已开启 · 今天 ${setup?.autoToday ?? 0}/${settings?.autoDailyLimit ?? 10}` : '自动处理已关闭'}
        </button>
        <span className="flex-1" />
        {lists.length > 0 && (
          <label className="flex items-center gap-2 text-[12.5px] text-muted-foreground">
            清单
            <select
              aria-label="只看某个清单"
              className="h-7 rounded-md border border-input bg-card px-2 text-[12.5px] text-foreground"
              value={filter?.id ?? ''}
              onChange={(e) => setViewListId(e.target.value || null)}
            >
              <option value="">全部缺陷</option>
              {lists.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.name}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>

      {banner && (
        <div role="note" aria-label="等待补充提示" className="mb-4 flex items-center gap-2.5 rounded-lg bg-primary-soft px-3.5 py-2 text-[13px] text-primary-text">
          <MessageCircleQuestion className="size-4 flex-none" />
          <span className="min-w-0 flex-1 truncate">
            {banner.count} 个缺陷在等 {banner.names.map((n) => `@${n}`).join('、')} 补充信息 · 最久已等 {banner.longest}
          </span>
          <Button variant="ghost" size="sm" onClick={showWaiting}>
            查看
          </Button>
        </div>
      )}

      <Group id="group-needs-you" title="需要你处理" hint="待审核,或需要你继续" defects={g.needsYou} />
      <Group id="group-ai" title="AI 正在处理" hint="不用管,会按到达顺序处理" defects={g.ai} />
      <Group id="group-waiting" title="等对方回复" hint="已在评论区提问,等对方补充" defects={g.waiting} highlight={flash} />
      <Group id="group-done" title="已处理" hint="已接受、已拒绝或已跳过" defects={g.done} collapsible />

      {shown === 0 && (
        <EmptyBlock
          icon={Zap}
          title={filter ? '这个清单里还没有缺陷' : '没有待处理的缺陷'}
          desc={filter ? '去「清单」页编辑它,或在缺陷详情里把缺陷加进来。' : '新缺陷会自动出现在这里并开始处理。'}
        />
      )}
    </PageContainer>
  )
}

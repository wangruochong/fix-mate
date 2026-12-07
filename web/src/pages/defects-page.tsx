import { Check, ChevronDown, ChevronRight, FolderOpen, GitBranch, Layers, MessageCircleQuestion, Pause, Pencil, Pin, Play, Plus, Trash2, Zap } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { cn } from 'cn'
import { actions } from '@/api/actions'
import { useAppData, useSetup } from '@/api/queries'
import { EmptyBlock } from '@/components/common/feedback'
import { PinTag, PriorityDot, StateBadge, StateIcon } from '@/components/common/defect-bits'
import { Tag } from '@/components/common/tag'
import { PageContainer } from '@/components/page'
import { PinButton } from '@/components/pin-button'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import type { Defect } from '@/types/defect'
import type { DefectList } from '@/types/list'
import { isUndone } from '@/types/defect'
import { groupDefects, listPinInfo, rowExtra, waitingBanner } from '@/lib/work'
import { useUi } from '@/store/ui'

/**
 * 背景先从原色柔和地渐变到淡淡的主色,再慢慢渐变回原色(两头都是原色,所以起止都没有突变)。
 * 只用 Web Animations,不改 DOM 状态,所以不会和选中等样式打架。
 */
function fadeBackground(el: HTMLElement | null) {
  if (!el?.animate) return
  const base = getComputedStyle(el).backgroundColor
  el.animate(
    [
      { backgroundColor: base, offset: 0 },
      { backgroundColor: `color-mix(in srgb, var(--primary) 16%, ${base})`, offset: 0.22 },
      { backgroundColor: base, offset: 1 },
    ],
    { duration: 2000, easing: 'ease-in-out' },
  )
}

function DefectRow({ defect: d, index, flash }: { defect: Defect; index?: number; flash?: boolean }) {
  const selected = useUi((s) => s.drawer?.kind === 'detail' && s.drawer.defectId === d.id)
  const openDetail = useUi((s) => s.openDetail)
  const ref = useRef<HTMLDivElement>(null)

  // 置顶或取消置顶后,这一行的位置变了:短暂显示一个淡出的背景,让用户一眼找到它。
  // 触发条件:置顶状态变了,或者在处理顺序里一下子移动了不止一位(例如「立即处理」一个已经置顶的缺陷)。
  // 被顺带挤开一位的行不闪;第一次显示也不闪。
  const last = useRef({ pinned: d.pinned, index })
  useEffect(() => {
    const was = last.current
    last.current = { pinned: d.pinned, index }
    const jumped = was.index !== undefined && index !== undefined && Math.abs(was.index - index) > 1
    if (was.pinned !== d.pinned || jumped) fadeBackground(ref.current)
  }, [d.pinned, index])
  const stop = (fn: () => void) => (e: React.MouseEvent) => {
    e.stopPropagation()
    fn()
  }
  return (
    <div
      id={`row-${d.id}`}
      ref={ref}
      role="button"
      tabIndex={0}
      onClick={() => openDetail(d.id)}
      onKeyDown={(e) => e.key === 'Enter' && openDetail(d.id)}
      className={cn(
        'mb-2 flex cursor-pointer items-center gap-3.5 rounded-lg border bg-card px-4 py-[13px] transition-colors hover:border-faint',
        selected && 'border-primary/40 bg-primary-soft hover:border-primary/40',
        flash && 'ring-2 ring-primary/30 ring-offset-2',
      )}
    >
      {index !== undefined && <span className="w-[18px] flex-none text-right font-mono text-xs text-faint" title="处理顺序">{index}</span>}
      <StateIcon state={d.state} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 text-xs">
          <span className="font-mono text-xs text-muted-foreground">{d.id}</span>
          <PriorityDot priority={d.priority} />
          <PinTag defect={d} />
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
        <PinButton defect={d} />
        <StateBadge defect={d} />
      </div>
    </div>
  )
}

/** 一个分组:标题、数量,可以折叠。空组不显示。 */
function Group({ id, title, hint, defects, numbered = false, collapsible = false, flashId }: { id: string; title: string; hint: string; defects: Defect[]; numbered?: boolean; collapsible?: boolean; flashId?: string }) {
  const [open, setOpen] = useState(!collapsible)
  if (!defects.length) return null
  const Chevron = open ? ChevronDown : ChevronRight
  return (
    <section id={id} aria-label={title} className="mb-5 scroll-mt-4">
      <button type="button" aria-expanded={open} disabled={!collapsible} onClick={() => setOpen(!open)} className="mb-2 flex w-full items-center gap-2 text-left disabled:cursor-default">
        {collapsible && <Chevron className="size-4 text-faint" />}
        <h2 className="text-[13.5px] font-semibold">{title}</h2>
        <Tag tone="soft">{defects.length}</Tag>
        <span className="text-xs text-faint">{hint}</span>
      </button>
      {open && defects.map((d, i) => <DefectRow key={d.id} defect={d} index={numbered ? i + 1 : undefined} flash={d.id === flashId} />)}
    </section>
  )
}

/**
 * 清单过滤器:选「全部缺陷」或某个清单,只看它里面的缺陷。
 * 每个清单右侧有「置顶」按钮(置顶后清单里没处理完的缺陷都排到置顶区)、编辑和删除;底部可以新建清单。
 */
function ListFilter({ lists, defects, current, undone }: { lists: DefectList[]; defects: Defect[]; current?: DefectList; undone: number }) {
  const setViewListId = useUi((s) => s.setViewListId)
  const openEditor = useUi((s) => s.openEditor)
  const openDialog = useUi((s) => s.openDialog)
  const [open, setOpen] = useState(false)
  const pick = (id: string | null) => {
    setViewListId(id)
    setOpen(false)
  }
  const iconBtn = 'grid size-7 flex-none place-items-center rounded-md text-faint hover:bg-subtle hover:text-foreground'
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger className="inline-flex h-8 items-center gap-2 rounded-md border bg-card px-3 text-[13px] hover:border-faint" aria-label="选择清单">
        <Layers className="size-3.5 text-muted-foreground" />
        {current ? current.name : '全部缺陷'}
        <ChevronDown className="size-3.5 text-muted-foreground" />
      </PopoverTrigger>
      <PopoverContent align="end" sideOffset={8} className="w-[380px] gap-0 overflow-hidden rounded-lg p-0 pb-1.5 shadow-pop">
        <h5 className="px-3.5 pt-[11px] pb-2 text-xs font-semibold text-faint">只看哪些缺陷</h5>
        <button type="button" onClick={() => pick(null)} className="mx-1.5 mb-1 flex w-[calc(100%-12px)] items-center gap-2.5 rounded-md px-2.5 py-[9px] text-left hover:bg-primary-soft">
          <div className="min-w-0 flex-1">
            <b className="block text-[13.5px] font-semibold">全部缺陷</b>
            <span className="text-xs text-muted-foreground">{undone} 个没处理完</span>
          </div>
          {!current ? <Check className="size-4 text-primary" /> : <i className="w-4 flex-none" />}
        </button>
        {lists.map((l) => {
          const { pinnable, pinned, allPinned } = listPinInfo(l, defects)
          const label = allPinned ? '取消置顶' : '置顶'
          return (
            <div key={l.id} className="mx-1.5 mb-1 flex items-center gap-1 rounded-md pr-1 hover:bg-primary-soft">
              <button type="button" onClick={() => pick(l.id)} className="flex min-w-0 flex-1 items-center gap-2.5 px-2.5 py-[9px] text-left">
                <div className="min-w-0 flex-1">
                  <b className="block truncate text-[13.5px] font-semibold">{l.name}</b>
                  <span className="text-xs text-muted-foreground">
                    {l.defectIds.length} 个缺陷{pinned > 0 && ` · ${pinned} 个已置顶`}
                  </span>
                </div>
                {current?.id === l.id ? <Check className="size-4 text-primary" /> : <i className="w-4 flex-none" />}
              </button>
              <button
                type="button"
                disabled={pinnable === 0}
                className={cn(iconBtn, allPinned && 'text-urgent', pinnable === 0 && 'opacity-40')}
                title={pinnable === 0 ? '里面没有需要置顶的缺陷' : allPinned ? '取消里面所有缺陷的置顶' : '把里面没处理完的缺陷都置顶'}
                aria-label={`${label}清单 ${l.name}`}
                onClick={() => void (allPinned ? actions.unpinList(l.id) : actions.pinList(l.id)).catch(() => {})}
              >
                <Pin className={cn('size-4', allPinned && 'fill-current')} />
              </button>
              <button type="button" className={iconBtn} title="编辑清单" aria-label={`编辑清单 ${l.name}`} onClick={() => { setOpen(false); openEditor(l.id) }}>
                <Pencil className="size-4" />
              </button>
              <button type="button" className={iconBtn} title="删除清单" aria-label={`删除清单 ${l.name}`} onClick={() => { setOpen(false); openDialog({ kind: 'deleteList', listId: l.id }) }}>
                <Trash2 className="size-4" />
              </button>
            </div>
          )
        })}
        <div className="mt-1 border-t px-1.5 pt-1.5">
          <Button variant="ghost" size="sm" className="w-full justify-start" onClick={() => { setOpen(false); openEditor() }}>
            <Plus />
            新建清单
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  )
}

/** 缺陷页:缺陷按「待审核 / 处理中 / 已处理」分组。处理中从上到下就是处理顺序;清单只是可选的筛选和整体置顶。 */
export function DefectsPage() {
  const { defects, lists } = useAppData()
  const setup = useSetup().data
  const viewListId = useUi((s) => s.viewListId)
  const detailOpen = useUi((s) => s.drawer?.kind === 'detail')
  const go = useUi((s) => s.go)
  const [flashId, setFlashId] = useState<string>()
  const flashTimer = useRef<ReturnType<typeof setTimeout>>(undefined)

  const filter = lists.find((l) => l.id === viewListId)
  const g = groupDefects(defects, lists, viewListId)
  const shown = g.review.length + g.working.length + g.waiting.length + g.done.length
  const banner = waitingBanner(g.waiting)
  const settings = setup?.settings
  const autoOn = settings?.autoProcess ?? true
  const undone = defects.filter(isUndone).length

  const showWaiting = () => {
    const target = g.waiting.find((d) => d.state === 'waiting_reply')
    if (!target) return
    document.getElementById(`row-${target.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    setFlashId(target.id)
    clearTimeout(flashTimer.current)
    flashTimer.current = setTimeout(() => setFlashId(undefined), 1600)
  }

  const left = shown - g.done.length
  return (
    <PageContainer>
      <div className="pt-[30px] pb-[18px]">
        <div className="flex items-start gap-4">
          <div>
            <h1 className="mb-0.5 text-2xl font-bold tracking-[0.2px]">缺陷</h1>
            <div className="text-muted-foreground">
              {left > 0 ? `${left} 个还没处理完` : '都处理完了'}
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
        <ListFilter lists={lists} defects={defects} current={filter} undone={undone} />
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

      <Group id="group-review" title="待审核" hint="AI 修好了,等你审核" defects={g.review} />
      <Group id="group-working" title="处理中" hint="从上到下就是处理顺序,置顶的排在前面" defects={g.working} numbered />
      <Group id="group-waiting" title="等待中" hint="等对方回复,或等你继续;不占用 AI,不在处理顺序里" defects={g.waiting} flashId={flashId} />
      <Group id="group-done" title="已处理" hint="已接受、已拒绝或已跳过" defects={g.done} collapsible />

      {shown === 0 && (
        <EmptyBlock
          icon={Zap}
          title={filter ? '这个清单里还没有缺陷' : '没有待处理的缺陷'}
          desc={filter ? '在清单的编辑里加入缺陷,或在缺陷详情里把缺陷加进来。' : '新缺陷会自动出现在这里并开始处理。'}
        />
      )}
    </PageContainer>
  )
}

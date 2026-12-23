import { Check, CheckCircle2, ChevronDown, FolderOpen, GitBranch, Hourglass, Inbox, Layers, Pencil, Pin, Play, Plus, RefreshCw, Trash2, Zap, type LucideIcon } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { cn } from 'cn'
import { actions } from '@/api/actions'
import { useAppData, useSetup } from '@/api/queries'
import { EmptyBlock } from '@/components/common/feedback'
import { useAccepting } from '@/lib/use-accepting'
import { PinTag, PriorityDot, ProjectTag, StateBadge, StateIcon } from '@/components/common/defect-bits'
import { Tag } from '@/components/common/tag'
import { DefectSearch } from '@/components/defect-search'
import { GroupNav } from '@/components/group-nav'
import { PageContainer } from '@/components/page'
import { PinButton } from '@/components/pin-button'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import type { Defect } from '@/types/defect'
import type { DefectList } from '@/types/list'
import { isUndone } from '@/types/defect'
import { continueLabel, defectProject, matchesProject, needsReprocess } from '@/lib/defect'
import { formatCost } from '@/lib/format'
import { usesLegacyWorkspace, workspaceBranch } from '@/lib/settings'
import { groupDefects, listPinInfo, rowExtra } from '@/lib/work'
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

/**
 * 搜索选中、点「查看」定位到某一行时的选中特效:一圈主色描边加淡淡的主色背景,马上出现,然后柔和地淡出消失。
 * 延迟 250ms 开始淡出,让用户先看到它(这时列表正在滚动过去)。
 */
function highlightRow(el: HTMLElement | null) {
  if (!el?.animate) return
  const base = getComputedStyle(el).backgroundColor
  el.animate(
    [
      { boxShadow: '0 0 0 3px color-mix(in srgb, var(--primary) 55%, transparent)', backgroundColor: `color-mix(in srgb, var(--primary) 14%, ${base})` },
      { boxShadow: '0 0 0 3px color-mix(in srgb, var(--primary) 0%, transparent)', backgroundColor: base },
    ],
    { duration: 2600, delay: 250, easing: 'ease-out', fill: 'backwards' },
  )
}

function DefectRow({ defect: d, index }: { defect: Defect; index?: number }) {
  const selected = useUi((s) => s.drawer?.kind === 'detail' && s.drawer.defectId === d.id)
  const openDetail = useUi((s) => s.openDetail)
  const setup = useSetup().data
  const autoOn = setup?.settings.autoProcess ?? true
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
  const accepting = useAccepting(d)
  const branch = d.targetBranch || workspaceBranch(setup) || '主分支'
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
        'mb-2 flex scroll-mt-[68px] max-[1379px]:scroll-mt-[112px] cursor-pointer items-center gap-3.5 rounded-lg border bg-card px-4 py-[13px] transition-colors hover:border-faint',
        selected && 'border-primary/40 bg-primary-soft hover:border-primary/40',
      )}
    >
      {index !== undefined && <span className="w-[18px] flex-none text-right font-mono text-xs text-faint" title="处理顺序">{index}</span>}
      <StateIcon state={d.state} accepting={!!accepting} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 text-xs">
          <span className="font-mono text-xs text-muted-foreground">{d.id}</span>
          <PriorityDot priority={d.priority} />
          <PinTag defect={d} />
          <ProjectTag defect={d} />
          {d.sourceChanged && <Tag tone="warn" title="飞书上改了这条缺陷的内容(已同步到这里)。需要的话点「重新处理」,让 AI 按最新内容再判断">飞书内容有更新</Tag>}
          {d.state === 'review' && d.needsRecheck && <Tag tone="warn" className="block max-w-[200px] truncate leading-5" title={`${branch} 上基线之后有提交改过这个方案改的文件。接受时会自动拉取最新 ${branch} 并核对`}>{branch} 有相关改动</Tag>}
        </div>
        <div className="my-0.5 truncate text-[14.5px] font-semibold">{d.title}</div>
        <div className="truncate text-xs text-faint">
          {d.type} · {d.requirement}
          {/* 转给你的缺陷(处理出错、信息不足):原因用颜色强调,不要淹没在灰色小字里 */}
          {d.state === 'paused' && d.pause?.cause !== 'preempted' ? (
            <span className={cn('font-medium', d.pause?.reason === 'error' || !d.pause?.reason ? 'text-danger' : 'text-warning')}>{rowExtra(d, autoOn, branch)}</span>
          ) : (
            rowExtra(d, autoOn, branch)
          )}
        </div>
      </div>
      <div className="flex flex-none items-center gap-2">
        {d.state === 'paused' && d.pause?.cause !== 'preempted' && (
          <Button variant="outline" size="icon-sm" title={`${continueLabel(d)}:重新排队`} aria-label={continueLabel(d)} onClick={stop(() => void (needsReprocess(d) ? actions.reprocess(d.id).catch(() => {}) : actions.resumeDefect(d.id)))}>
            <Play />
          </Button>
        )}
        <PinButton defect={d} />
        <StateBadge defect={d} />
      </div>
    </div>
  )
}

/** 分组标题行的配色:图标块、数量徽章、渐变底色和边框各一套(写全类名,Tailwind 才认得出来) */
const GROUP_TONE = {
  warning: { tile: 'bg-warning text-white', count: 'bg-warning-soft text-warning', wash: 'from-warning-soft/80', border: 'border-warning/25' },
  primary: { tile: 'bg-primary text-white', count: 'bg-primary-soft text-primary-text', wash: 'from-primary-soft', border: 'border-primary/20' },
  muted: { tile: 'bg-muted-foreground text-white', count: 'bg-subtle text-muted-foreground', wash: 'from-subtle', border: 'border-border' },
  success: { tile: 'bg-success text-white', count: 'bg-success-soft text-success', wash: 'from-success-soft/80', border: 'border-success/25' },
} as const

/**
 * 一个分组:标题行(图标、标题、数量、说明、折叠箭头),点标题行折叠或展开。空组不显示。
 * 标题行是一张淡淡染了组色的卡片:左边一块带颜色的图标,让四个组一眼分得开(需要你处理=橙,处理中=蓝,等回复=灰,已处理=绿),
 * 又比缺陷行轻,不抢缺陷的注意力。折叠状态由页面控制,因为搜索、导航定位到折叠组里的缺陷时要能把它展开。
 */
function Group({ id, title, hint, icon: Icon, tone, defects, numbered = false, open, onOpenChange }: { id: string; title: string; hint: string; icon: LucideIcon; tone: keyof typeof GROUP_TONE; defects: Defect[]; numbered?: boolean; open: boolean; onOpenChange: (open: boolean) => void }) {
  if (!defects.length) return null
  const c = GROUP_TONE[tone]
  return (
    <section id={id} aria-label={title} className="mb-6 scroll-mt-[64px] max-[1379px]:scroll-mt-[108px]">
      <button
        type="button"
        aria-expanded={open}
        aria-label={`${open ? '折叠' : '展开'}${title}`}
        onClick={() => onOpenChange(!open)}
        className={cn('group/head mb-2.5 flex w-full items-center gap-3 rounded-xl border bg-gradient-to-r to-card px-3.5 py-2.5 text-left shadow-[0_1px_2px_rgb(0_0_0/0.04)] transition-shadow hover:shadow-[0_2px_8px_rgb(0_0_0/0.08)]', c.wash, c.border)}
      >
        <span className={cn('grid size-8 flex-none place-items-center rounded-[10px] shadow-sm', c.tile)}>
          <Icon className="size-[18px]" />
        </span>
        <h2 className="text-[15px] font-semibold tracking-[0.2px]">{title}</h2>
        <span className={cn('inline-flex h-[22px] min-w-[22px] items-center justify-center rounded-full px-2 text-xs font-semibold', c.count)}>{defects.length}</span>
        <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{hint}</span>
        <ChevronDown className={cn('size-4 flex-none text-muted-foreground transition-transform group-hover/head:text-foreground', !open && '-rotate-90')} />
      </button>
      {open && defects.map((d, i) => <DefectRow key={d.id} defect={d} index={numbered ? i + 1 : undefined} />)}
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
        <span className="max-w-[120px] truncate">{current ? current.name : '全部缺陷'}</span>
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

function ProjectFilter({ projects, current }: { projects: string[]; current: string | null }) {
  const setViewProject = useUi((s) => s.setViewProject)
  const options = Array.from(new Set(current === null ? projects : [...projects, current]))
    .sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }))
  return (
    <select
      aria-label="筛选项目"
      className="h-8 max-w-[136px] flex-none truncate rounded-md border bg-card px-2 text-[13px] outline-none hover:border-faint focus-visible:ring-2 focus-visible:ring-ring/30"
      value={current === null ? '' : `project:${current}`}
      onChange={(e) => setViewProject(e.target.value ? e.target.value.slice('project:'.length) : null)}
    >
      <option value="">全部项目</option>
      {options.map((p) => <option key={p} value={`project:${p}`}>{p || '未标明项目'}</option>)}
    </select>
  )
}

const GROUPS = [
  { id: 'group-needs-you', label: '需要你处理', hint: '待审核,或系统处理不了、转给你的', icon: Inbox, tone: 'warning' },
  { id: 'group-working', label: '处理中', hint: '从上到下就是处理顺序,置顶的排在前面', icon: RefreshCw, tone: 'primary' },
  { id: 'group-waiting', label: '等对方回复', hint: '已在评论区提问;不占用 AI,不在处理顺序里', icon: Hourglass, tone: 'muted' },
  { id: 'group-done', label: '已处理', hint: '已接受、已拒绝或已跳过', icon: CheckCircle2, tone: 'success' },
] as const satisfies readonly { id: string; label: string; hint: string; icon: LucideIcon; tone: string }[]

/**
 * 缺陷页:缺陷按「需要你处理 / 处理中 / 等对方回复 / 已处理」分组。处理中从上到下就是处理顺序;清单只是可选的筛选和批量置顶。
 * 顶部的工具条固定不动(搜索、自动处理、清单);左侧是分组导航;搜索和导航都是把列表滚动到目标位置。
 */
export function DefectsPage() {
  const { defects, lists } = useAppData()
  const setup = useSetup().data
  const viewListId = useUi((s) => s.viewListId)
  const viewProject = useUi((s) => s.viewProject)
  const detailOpen = useUi((s) => s.drawer?.kind === 'detail')
  const go = useUi((s) => s.go)
  // 各分组是否展开;「已处理」默认折叠
  const [open, setOpen] = useState<Record<string, boolean>>({ 'group-done': false })
  const isOpen = (id: string) => open[id] ?? true
  const [activeGroup, setActiveGroup] = useState<string>()
  const pending = useRef<{ kind: 'row' | 'group'; id: string } | null>(null)
  // 点导航、搜索选中、点通知定位后,高亮固定为目标所在的分组,直到用户自己滚动(滚轮、触摸、翻页键):
  // 滚动途中不跟着闪过别的分组;目标分组滚不到顶部(下面内容不够)时,也不会因为按位置算而高亮成前一个分组。
  // 不能用定时器解锁:关掉详情侧栏时页面变宽会触发一次滚动事件,那时按位置一算又回到前一个分组了(用户遇到过)
  // 锁定的是缺陷(搜索、通知定位)时记下它:它换了分组(处理完转到「需要你处理」),锁就失效,回到按位置高亮
  const navLock = useRef<{ group: string; defectId?: string } | null>(null)

  const filter = lists.find((l) => l.id === viewListId)
  const projectDefects = viewProject === null ? defects : defects.filter((d) => matchesProject(d, viewProject))
  const g = groupDefects(projectDefects, lists, viewListId)
  const shownDefects = [...g.needsYou, ...g.working, ...g.waiting, ...g.done]
  const shown = shownDefects.length
  const settings = setup?.settings
  const legacy = setup && usesLegacyWorkspace(setup)
  const projectNames = [...(settings?.projects ?? []).map((p) => p.name), ...defects.map(defectProject)]
  const readyProjects = setup?.workspaces?.filter(({ workspace }) => workspace.status === 'ready').length ?? 0
  const autoOn = settings?.autoProcess ?? true
  const undone = defects.filter(isUndone).length
  const counts = [g.needsYou.length, g.working.length, g.waiting.length, g.done.length]
  const navItems = GROUPS.map((x, i) => ({ id: x.id, label: x.label, icon: x.icon, count: counts[i] }))

  /** 缺陷在哪个分组里 */
  const groupOf = (defectId: string) => GROUPS.find((_, i) => [g.needsYou, g.working, g.waiting, g.done][i].some((d) => d.id === defectId))?.id

  /**
   * 滚动到目标:标题或行刚好在固定工具条下面(列表太短滚不到那么高时,滚到底为止)。
   * 目标是某一个缺陷(搜索选中、点「查看」)而它所在的分组折叠着,就先展开再滚动,否则看不到它;
   * 目标只是一个分组(点导航)时只滚动到标题,不改折叠状态,折叠是用户自己的决定。
   */
  const scrollTo = (target: { kind: 'row' | 'group'; id: string }) => {
    const groupId = target.kind === 'row' ? groupOf(target.id) : undefined
    if (groupId && !isOpen(groupId)) {
      pending.current = target
      setOpen((o) => ({ ...o, [groupId]: true }))
      return
    }
    const el = document.getElementById(target.kind === 'row' ? `row-${target.id}` : target.id)
    if (!el) return
    el.scrollIntoView({ behavior: 'smooth', block: 'start' })
    if (target.kind === 'row') highlightRow(el)
    // 导航高亮切到目标所在的分组。不能只靠滚动去带:列表不够长时,目标分组的标题滚不到顶部,
    // 按滚动位置算出来的还是前一个分组(用户反馈:点通知定位到了新缺陷,左边导航却没切过去)
    const activeId = target.kind === 'row' ? groupId : target.id
    if (activeId) {
      navLock.current = { group: activeId, defectId: target.kind === 'row' ? target.id : undefined }
      setActiveGroup(activeId)
    }
  }
  // 点通知打开缺陷时(openAndLocate),在列表里定位到它:和搜索选中一样展开分组、滚过去、闪一下。
  // 新缺陷的通知可能比列表数据先到:等刷新后再定位;清除挡住这个缺陷的筛选。
  const locate = useUi((s) => s.locate)
  const locatedDefect = locate && defects.find((d) => d.id === locate.defectId)
  const shownIds = shownDefects.map((d) => d.id).join(',')
  useEffect(() => {
    if (!locate || !locatedDefect) return
    const id = locate.defectId
    if (!shownDefects.some((d) => d.id === id)) {
      if (filter && !filter.defectIds.includes(id)) useUi.getState().setViewListId(null)
      if (!matchesProject(locatedDefect, viewProject)) useUi.getState().setViewProject(null)
      return
    }
    useUi.getState().clearLocate()
    requestAnimationFrame(() => scrollTo({ kind: 'row', id }))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [locate, locatedDefect, shownIds])

  // 刚展开折叠的分组后(渲染完成再滚动),继续完成被打断的滚动
  useEffect(() => {
    const target = pending.current
    if (!target) return
    const groupId = target.kind === 'row' ? groupOf(target.id) : undefined
    if (groupId && !isOpen(groupId)) return
    pending.current = null
    requestAnimationFrame(() => scrollTo(target))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  // 导航高亮跟着滚动:最后一个标题已经滚到工具条下面的分组
  // 锁定的缺陷现在在哪个分组:它变了(比如处理完转到「需要你处理」)也要重新算一次
  const lockedDefectGroup = navLock.current?.defectId ? groupOf(navLock.current.defectId) : ''
  const countsKey = `${counts.join(',')}|${lockedDefectGroup}`
  useEffect(() => {
    const scroller = document.getElementById('page-scroll')
    if (!scroller) return
    const update = () => {
      const lock = navLock.current
      // 锁定的缺陷已经换了分组,或锁定的分组已经空了:锁失效
      if (lock && ((lock.defectId && groupOf(lock.defectId) !== lock.group) || !counts[GROUPS.findIndex((x) => x.id === lock.group)])) {
        navLock.current = null
      }
      if (navLock.current) return setActiveGroup(navLock.current.group)
      const line = scroller.getBoundingClientRect().top + 90
      let current: string | undefined
      for (const x of GROUPS) {
        const el = document.getElementById(x.id)
        if (el && el.getBoundingClientRect().top <= line) current = x.id
      }
      setActiveGroup(current ?? GROUPS.find((_, i) => counts[i] > 0)?.id)
    }
    // 用户自己动手滚动了:解除锁定,恢复按位置高亮
    const release = (e: Event) => {
      if (e instanceof KeyboardEvent && !['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(e.key)) return
      navLock.current = null
    }
    update()
    scroller.addEventListener('scroll', update, { passive: true })
    scroller.addEventListener('wheel', release, { passive: true })
    scroller.addEventListener('touchmove', release, { passive: true })
    window.addEventListener('keydown', release)
    return () => {
      scroller.removeEventListener('scroll', update)
      scroller.removeEventListener('wheel', release)
      scroller.removeEventListener('touchmove', release)
      window.removeEventListener('keydown', release)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [countsKey, open])

  const left = shown - g.done.length
  return (
    <PageContainer>
      <div className="pt-[30px] pb-[10px]">
        <div className="flex items-start gap-4">
          <div>
            <h1 className="mb-0.5 text-2xl font-bold tracking-[0.2px]">缺陷</h1>
            <div className="text-muted-foreground">
              {viewProject !== null && !shown ? '没有符合筛选的缺陷' : left > 0 ? `${left} 个还没处理完` : '都处理完了'}
              {filter && `(只看「${filter.name}」)`}
            </div>
          </div>
          <div className="flex-1" />
          {!detailOpen && setup && (
            <span className="inline-flex h-7 items-center gap-1.5 rounded-md bg-subtle px-2.5 text-[12.5px] text-muted-foreground">
              <FolderOpen className="size-3.5" />
              {legacy ? <> {setup.repoName || '未设置项目'} <GitBranch className="size-3.5" /> {settings?.mainBranch ?? 'main'}</> : `${readyProjects} 个 Git 项目已就绪`}
            </span>
          )}
        </div>
      </div>

      {/* 工具条固定在顶部:往下滚动时搜索和清单仍然在手边;列表滚动的目标位置就在它下面 */}
      <div className="sticky top-0 z-20 -mx-2 mb-2 flex h-14 items-center gap-2.5 bg-background px-2">
        <DefectSearch defects={shownDefects} onPick={(id) => scrollTo({ kind: 'row', id })} className="min-w-0 max-w-[340px] flex-1" />
        <span className="flex-1" />
        <button
          type="button"
          onClick={() => go('settings')}
          title="今天已处理的个数、花在 Claude 上的费用。点击去设置里调整自动处理"
          className={cn('inline-flex h-8 flex-none items-center gap-1.5 rounded-md px-2.5 text-[12.5px] hover:bg-primary-soft', autoOn ? 'bg-subtle text-muted-foreground' : 'bg-warning-soft text-warning', detailOpen && 'px-2')}
        >
          <Zap className={cn('size-3.5', autoOn && 'text-success')} />
          <span className={cn(detailOpen && 'sr-only')}>{autoOn ? `自动处理已开启 · 今天 ${setup?.autoToday ?? 0}${settings?.autoDailyLimit ? `/${settings.autoDailyLimit}` : ''} 个 · ${formatCost(setup?.costToday ?? 0)}${settings?.autoDailyBudget ? `/${formatCost(settings.autoDailyBudget)}` : ''}` : `自动处理已关闭 · 今天已花 ${formatCost(setup?.costToday ?? 0)}`}</span>
        </button>
        {(!legacy || viewProject !== null || projectNames.some(Boolean)) && <ProjectFilter projects={projectNames} current={viewProject} />}
        <ListFilter lists={lists} defects={defects} current={filter} undone={undone} />
      </div>

      {/* 详情侧栏打开时页面变窄,分组导航先让出位置 */}
      {!detailOpen && (
        // 窄窗口:放不下竖排导航,改成列表上方一排固定的小标签
        <div className="sticky top-14 z-10 -mx-2 mb-3 bg-background px-2 pb-2 min-[1380px]:hidden">
          <GroupNav horizontal items={navItems} active={activeGroup} onSelect={(id) => scrollTo({ kind: 'group', id })} />
        </div>
      )}
      <div className="relative">
        {/* 宽窗口:导航挂在内容列左边的空白处,标题、搜索框和列表对齐同一条左边线,和其它页面一致 */}
        {!detailOpen && (
          <div className="absolute inset-y-0 right-full mr-6 hidden w-[150px] min-[1380px]:block">
            <GroupNav items={navItems} active={activeGroup} onSelect={(id) => scrollTo({ kind: 'group', id })} className="sticky top-[72px]" />
          </div>
        )}
        <div className="min-w-0">
          {GROUPS.map((x, i) => (
            <Group
              key={x.id}
              id={x.id}
              title={x.label}
              hint={x.hint}
              icon={x.icon}
              tone={x.tone}
              defects={[g.needsYou, g.working, g.waiting, g.done][i]}
              numbered={x.id === 'group-working'}
              open={isOpen(x.id)}
              onOpenChange={(v) => setOpen((o) => ({ ...o, [x.id]: v }))}
            />
          ))}

          {shown === 0 && (
            <EmptyBlock
              icon={Zap}
              title={viewProject !== null ? '没有符合项目筛选的缺陷' : filter ? '这个清单里还没有缺陷' : '没有待处理的缺陷'}
              desc={viewProject !== null ? '可以选择其他项目或切回「全部项目」。' : filter ? '在清单的编辑里加入缺陷,或在缺陷详情里把缺陷加进来。' : '新缺陷会自动出现在这里并开始处理。'}
            />
          )}
        </div>
      </div>
    </PageContainer>
  )
}

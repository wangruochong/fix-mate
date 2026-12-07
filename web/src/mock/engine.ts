import { listHasProgress } from '@/lib/defect'
import { isUndone, type Defect, type Fix, type PauseCause } from '@/types/defect'
import type { AppNotification, NotificationKind, ServerEvent } from '@/types/events'
import type { DefectList, ListState } from '@/types/list'
import { activeList, listState, toApiLists } from './derive'
import { seedDefects, seedLists, type ListRecord } from './seed'

/** AI 每推进一步的间隔。 */
export const STEP_INTERVAL = 1600
/** 复核耗时。 */
const RECHECK_DELAY = 1800

const NEW_POOL: Pick<Defect, 'title' | 'type' | 'priority' | 'requirement' | 'version' | 'creatorName'>[] = [
  { title: '启动页偶现白屏超过 3 秒', type: 'Bug', priority: 'Critical', requirement: '账号体系改版', version: 'v3.8.0', creatorName: '张德宁' },
  { title: '订单列表筛选后分页错乱', type: 'Bug', priority: 'Major', requirement: '支付链路优化 · 海外多币种结算与风控联动改造(二期)', version: 'v3.8.0', creatorName: '李辰' },
  { title: '希望增加更多主题配色', type: '建议', priority: 'Minor', requirement: '设置页重构', version: 'v3.8.0', creatorName: '王雪' },
]

/** 模拟里「我」的名字:创建人是我时不 @,直接转给我手动处理。 */
const ME = '王若冲'
/** AI 向创建人提问时用的假问题,第几轮问第几组。 */
const ASK_POOL = [
  ['是在 Android 还是 iOS 上出现的?什么机型和系统版本?', '能稳定复现吗?具体的操作步骤是什么?'],
  ['谢谢,还差一点:出问题时界面上有报错提示或截图吗?', '是从哪个入口进入的这个页面?'],
  ['最后确认一下:这个问题是最近哪个版本开始出现的?'],
]
const MAX_ROUNDS = 3
const WAIT_DAYS = 3
const DAY = 24 * 3600_000
const NUDGE_GAP = DAY
export interface EngineOptions {
  random?: () => number
  now?: () => number
  /** 种子里没有入清单的排队缺陷,是否放进自动处理队列(测试想要一个干净的自动队列时关掉) */
  autoBacklog?: boolean
}

/**
 * 浏览器内的模拟后端:保存全部数据,实现清单调度、紧急插队、暂停恢复、接受流程等业务规则。
 * 真实后端用 Python 实现同一份接口,界面不需要改动。
 */
export class Engine {
  defects: Defect[] = []
  lists: ListRecord[] = []
  notifications: AppNotification[] = []
  /** 模拟 main 分支的版本号,每接受一个缺陷加一 */
  mainRev = 0

  private seqN = 3
  private listSeq = 4
  private notifySeq = 0
  private newN = 0
  private lastActiveId: string | null | undefined
  private lastStates = new Map<string, ListState>()
  private accepting = new Set<string>()
  /** 缺陷暂停时 main 的版本,恢复时用来判断是否要同步最新 main(不对外暴露) */
  private pausedAtRev = new Map<string, number>()
  private listeners = new Set<(e: ServerEvent) => void>()
  private timer: ReturnType<typeof setInterval> | undefined
  private random: () => number
  private now: () => number
  private autoBacklog: boolean
  /** 自动处理队列:按到达顺序排队,优先级最低(用户的清单和紧急清单都排在它前面)。不是清单,不在清单页出现。 */
  private autoQueue: string[] = []
  private autoOn = true
  private autoLimit = 10
  private autoToday = 0
  private askCreator = true
  /** 用户手动「继续处理」/ 对方回复后继续的缺陷:不再占用每日额度 */
  private forced = new Set<string>()
  private nudgedAt = new Map<string, number>()

  constructor(opts: EngineOptions = {}) {
    this.random = opts.random ?? Math.random
    this.now = opts.now ?? Date.now
    this.autoBacklog = opts.autoBacklog ?? true
    this.reset()
  }

  /* ---------- 基础 ---------- */

  reset() {
    this.defects = seedDefects()
    this.lists = seedLists()
    this.notifications = []
    this.mainRev = 0
    this.seqN = 3
    this.listSeq = 4
    this.newN = 0
    this.lastActiveId = undefined
    this.lastStates.clear()
    this.accepting.clear()
    this.forced.clear()
    this.nudgedAt.clear()
    this.autoToday = 0
    this.autoQueue = this.autoBacklog
      ? this.defects.filter((d) => d.state === 'queued' && this.listsOf(d.id).length === 0).map((d) => d.id)
      : []
    this.tick()
  }

  subscribe(fn: (e: ServerEvent) => void) {
    this.listeners.add(fn)
    return () => this.listeners.delete(fn)
  }

  private emit(e: ServerEvent) {
    for (const fn of [...this.listeners]) fn(e)
  }

  /** 开始定时推进 AI 处理。 */
  start() {
    if (this.timer) return
    this.timer = setInterval(() => this.step(), STEP_INTERVAL)
  }

  stop() {
    clearInterval(this.timer)
    this.timer = undefined
  }

  private iso() {
    return new Date(this.now()).toISOString()
  }

  private byId() {
    return new Map(this.defects.map((d) => [d.id, d]))
  }

  private get(id: string) {
    return this.defects.find((d) => d.id === id)
  }

  private list(id: string) {
    const l = this.lists.find((x) => x.id === id)
    if (!l) throw new Error(`清单不存在:${id}`)
    return l
  }

  private defect(id: string) {
    const d = this.get(id)
    if (!d) throw new Error(`缺陷不存在:${id}`)
    return d
  }

  private listsOf(id: string) {
    return this.lists.filter((l) => l.defectIds.includes(id))
  }

  private urgent() {
    return this.lists.find((l) => l.urgent)!
  }

  private state(l: ListRecord) {
    return listState(l, this.lists, this.byId())
  }

  private active() {
    return activeList(this.lists, this.byId())
  }

  private defectsOf(l: ListRecord) {
    return l.defectIds.map((id) => this.get(id)).filter((d): d is Defect => !!d)
  }

  private notify(title: string, body: string, kind: NotificationKind, defectId?: string, quiet = false) {
    if (!quiet) {
      this.notifications.unshift({
        id: `N-${++this.notifySeq}`,
        title,
        body,
        kind,
        defectId,
        unread: true,
        createdAt: this.iso(),
      })
    }
    this.emit({ type: 'toast', title, body, kind, defectId, quiet })
  }

  private changed() {
    this.emit({ type: 'changed' })
  }

  /* ---------- 查询 ---------- */

  getDefects() {
    return this.defects
  }

  getLists(): DefectList[] {
    return toApiLists(this.lists, this.defects)
  }

  getNotifications() {
    return this.notifications
  }

  /** 还在自动处理队列里的缺陷:没处理完、也没被加进任何清单。 */
  getAutoQueue() {
    return this.autoQueue.filter((id) => {
      const d = this.get(id)
      return d !== undefined && isUndone(d) && this.listsOf(id).length === 0
    })
  }

  getAutoStatus() {
    return { on: this.autoOn, today: this.autoToday, limit: this.autoLimit, askCreator: this.askCreator }
  }

  setAutoProcess(on: boolean) {
    this.autoOn = on
    this.tick()
  }

  setAutoDailyLimit(n: number) {
    this.autoLimit = Math.max(1, Math.floor(n))
    this.tick()
  }

  setAskCreator(on: boolean) {
    this.askCreator = on
    this.changed()
  }

  /** 模拟过了一天:额度重置,因额度用完留在队列里的缺陷继续处理。 */
  nextDay() {
    this.autoToday = 0
    this.tick()
  }

  markAllRead() {
    this.notifications.forEach((n) => (n.unread = false))
    this.changed()
  }

  /* ---------- 清单 ---------- */

  /** 开始或继续一个清单:排到处理队列队尾,不打断正在处理的清单。 */
  startList(id: string) {
    const l = this.list(id)
    const before = this.state(l)
    if (before === 'running' || before === 'queued') return
    const resumed = listHasProgress(this.defectsOf(l))
    l.on = true
    l.seq = ++this.seqN
    this.tick()
    const after = this.state(l)
    const a = this.active()
    if (after === 'running') this.notify(`${resumed ? '继续' : '开始'}处理「${l.name}」`, 'AI 会按顺序逐个修复', 'new', undefined, true)
    else if (after === 'queued' && a) this.notify(`「${l.name}」已加入处理队列`, `前面还有「${a.name}」,轮到后会自动开始`, 'new', undefined, true)
  }

  pauseList(id: string, silent = false) {
    const l = this.list(id)
    l.on = false
    for (const d of this.defectsOf(l)) if (d.state === 'analyzing') this.pause(d, 'user')
    if (!silent) {
      this.notify(`已暂停「${l.name}」`, '进度已保存,继续时从暂停处接着处理', 'skip', undefined, true)
      this.tick()
    }
  }

  /** 让清单插到队首,正在处理的清单暂时让位。对待处理的清单等于开始并插队。 */
  jumpList(id: string) {
    const l = this.list(id)
    const a = this.active()
    const seqs = this.lists.filter((x) => x.on && !x.urgent).map((x) => x.seq)
    const min = seqs.length ? Math.min(...seqs) : 1
    l.on = true
    l.seq = min - 1
    this.tick()
    this.notify(`已优先处理「${l.name}」`, a && a !== l ? `「${a.name}」暂时让位,进度已保存` : 'AI 会按顺序逐个修复', 'new', undefined, true)
  }

  createList(input: { name: string; defectIds: string[] }) {
    const id = `L-${String(++this.listSeq).padStart(4, '0')}`
    this.lists.push({ id, name: input.name.trim(), createdAt: this.iso(), on: false, seq: 0, defectIds: [...input.defectIds] })
    this.notify(`已创建清单「${input.name.trim()}」`, `${input.defectIds.length} 个缺陷 · 点击卡片即可查看并开始处理`, 'ok', undefined, true)
    this.tick()
    return id
  }

  updateList(id: string, input: { name: string; defectIds: string[] }) {
    const l = this.list(id)
    if (l.urgent) throw new Error('紧急清单不能编辑')
    l.name = input.name.trim()
    l.defectIds = [...input.defectIds]
    this.notify(`已保存「${l.name}」`, `${l.defectIds.length} 个缺陷`, 'ok', undefined, true)
    this.tick()
  }

  deleteList(id: string) {
    const l = this.list(id)
    if (l.urgent) throw new Error('紧急清单不能删除')
    if (this.state(l) === 'running') this.pauseList(id, true)
    this.lists = this.lists.filter((x) => x.id !== id)
    this.notify(`已删除清单「${l.name}」`, '清单里的缺陷仍可以在搜索中找到', 'skip', undefined, true)
    this.tick()
  }

  addToList(listId: string, defectId: string) {
    const l = this.list(listId)
    const d = this.defect(defectId)
    const was = this.state(l)
    const wasUndone = isUndone(d)
    if (!l.defectIds.includes(defectId)) l.defectIds.push(defectId)
    // 处理完成的清单加入新的未处理缺陷后,自动排到队尾
    if (was === 'done' && wasUndone && l.on) l.seq = ++this.seqN
    const now = this.state(l)
    let msg = defectId
    if (was === 'done' && wasUndone) {
      msg =
        now === 'running'
          ? '清单已自动重新开始处理,AI 会处理新加入的缺陷'
          : now === 'queued'
            ? '清单重新进入处理队列,轮到后会自动处理'
            : '清单保持暂停,继续后会处理它'
    } else if (now === 'running') msg = '已排到清单末尾,会按顺序处理'
    this.notify(`已添加到「${l.name}」`, msg, 'ok', undefined, true)
    this.tick()
  }

  removeFromList(listId: string, defectId: string) {
    const l = this.list(listId)
    l.defectIds = l.defectIds.filter((x) => x !== defectId)
    this.notify(`已从「${l.name}」中删除`, defectId, 'skip', undefined, true)
    this.tick()
  }

  /* ---------- 缺陷 ---------- */

  private pause(d: Defect, cause: PauseCause, note?: string) {
    d.state = 'paused'
    this.pausedAtRev.set(d.id, this.mainRev)
    d.pause = {
      cause,
      at: this.iso(),
      note,
      confidence: (d.step ?? 0) >= 1 ? 86 + Math.floor(this.random() * 10) : undefined,
    }
  }

  pauseDefect(id: string) {
    const d = this.defect(id)
    const running = this.listsOf(id).find((l) => this.state(l) === 'running')
    if (running) {
      this.pauseList(running.id)
    } else {
      this.pause(d, 'user')
      this.changed()
    }
  }

  resumeDefect(id: string) {
    const ls = this.listsOf(id)
    const l =
      ls.find((x) => this.state(x) === 'pending') ??
      ls.find((x) => ['running', 'queued'].includes(this.state(x))) ??
      ls[0]
    if (l) this.startList(l.id)
    else this.resumeAuto(id)
  }

  /** 自动处理队列里的缺陷被暂停后,用户点继续:重新排队,不再占额度。 */
  private resumeAuto(id: string) {
    const d = this.defect(id)
    if (d.state !== 'paused') return
    d.pause = undefined
    d.state = 'queued'
    this.forced.add(id)
    this.tick()
  }

  /** 立即处理:加入紧急清单。front 会打断当前的紧急缺陷,back 排在紧急队列后面。 */
  addUrgent(id: string, position: 'front' | 'back') {
    const u = this.urgent()
    if (position === 'front') u.defectIds = [id, ...u.defectIds.filter((x) => x !== id)]
    else if (!u.defectIds.includes(id)) u.defectIds.push(id)
    u.on = true
    if (position === 'front') {
      for (const x of this.defects) {
        if (x.state === 'analyzing' && x.id !== id && u.defectIds.includes(x.id)) this.pause(x, 'preempted')
      }
    }
    this.notify('已加入紧急处理', `${id} ${position === 'front' ? '马上开始处理' : '会在紧急队列中依次处理'}`, 'warn', undefined, true)
    this.tick()
  }

  reject(id: string, input: { keepChanges: boolean; reason?: string }) {
    const d = this.defect(id)
    d.state = 'rejected'
    d.outcome = { kind: 'rejected', keepChanges: input.keepChanges, reason: input.reason?.trim() || undefined }
    this.notify(`已拒绝 ${id}`, input.keepChanges ? 'AI 修改已保留到工作区' : 'AI 修改已丢弃', 'skip')
    this.tick()
  }

  pass(id: string, reason: string) {
    const d = this.defect(id)
    if (!reason.trim()) throw new Error('跳过要写原因')
    d.state = 'passed'
    d.outcome = { kind: 'passed', auto: false, reason: reason.trim() }
    this.notify(`已跳过 ${id}`, reason.trim(), 'skip')
    this.tick()
  }

  /** 重新处理:已跳过或已拒绝的缺陷清掉上次的结论,重新排队(模拟里不会真的读飞书)。 */
  reprocess(id: string) {
    const d = this.defect(id)
    if (d.state !== 'passed' && d.state !== 'rejected') throw new Error('只有已跳过或已拒绝的缺陷可以重新处理')
    d.state = 'queued'
    d.outcome = undefined
    d.fix = undefined
    d.step = undefined
    d.pause = undefined
    d.needsRecheck = undefined
    d.cached = undefined
    d.acceptError = undefined
    this.notify(`已重新处理 ${id}`, '已按飞书上的最新内容重新排队', 'ok', id)
    this.tick()
  }

  /** 接受流程共 7 步,通过 accept-progress 事件逐步汇报,最后一步完成后缺陷变为已接受。 */
  accept(id: string) {
    const d = this.defect(id)
    if (d.state !== 'review' || !d.fix || this.accepting.has(id)) return
    this.accepting.add(id)
    const ota = `3.8.0.${2400 + Math.floor(this.random() * 90)}`
    let n = 0
    this.emit({ type: 'accept-progress', defectId: id, step: 0 })
    const next = () => {
      n++
      if (n === 7) {
        d.state = 'accepted'
        d.needsRecheck = undefined
        d.outcome = { kind: 'accepted', ota, commit: d.fix!.commit }
        this.mainRev++
        this.accepting.delete(id)
        this.emit({ type: 'accept-progress', defectId: id, step: 7, ota })
        this.notify(`已接受 ${id}`, `OTA ${ota} 已打包,飞书已评论 #${ota}`, 'ok', id)
        this.tick()
      } else {
        this.emit({ type: 'accept-progress', defectId: id, step: n, ota: n > 4 ? ota : undefined })
        setTimeout(next, n === 4 ? 1800 : 650)
      }
    }
    setTimeout(next, 650)
  }

  recheck(id: string) {
    const d = this.defect(id)
    if (d.state !== 'review' || !d.fix || d.rechecking) return
    d.rechecking = true
    this.changed()
    setTimeout(() => {
      d.rechecking = false
      d.needsRecheck = false
      d.fix!.recheck = '已结合最新 main(含已合入的相关修改)与缓存结论重新评估:原方案调整为复用已有的校验函数,冲突已消除。'
      d.fix!.conflicts = []
      d.fix!.commit = this.hex(7)
      this.notify('复核完成', `${id} 的方案已基于最新代码更新`, 'ok', id)
      this.changed()
    }, RECHECK_DELAY)
  }

  /** 模拟从飞书收到一个新缺陷,默认不在任何清单里。 */
  simulateNewDefect() {
    const t = NEW_POOL[this.newN++ % NEW_POOL.length]
    const d: Defect = {
      ...t,
      id: `${t.type === '建议' ? 'SUG' : 'BUG'}-${2490 + this.newN}`,
      reporter: '',
      createdAt: this.iso(),
      description: `(模拟的新缺陷)${t.title}。`,
      state: 'queued',
    }
    this.defects.unshift(d)
    if (this.autoOn) {
      this.autoQueue.push(d.id)
      this.notify('收到新缺陷 · 已排队自动处理', `${d.id} · ${d.priority} · ${d.title}`, 'new', d.id)
    } else {
      this.notify('收到新缺陷 · 尚未加入清单', `${d.id} · ${d.priority} · ${d.title}`, 'warn', d.id)
    }
    this.tick()
    return d
  }

  /* ---------- 信息不足:@ 创建人并等待补充 ---------- */

  private waiting(id: string) {
    const d = this.defect(id)
    if (d.state !== 'waiting_reply' || !d.wait) throw new Error(`${id} 不在等待补充`)
    return { d, w: d.wait }
  }

  /** AI 判断信息不足:@ 创建人提问并进入等待。创建人就是我,或关了「@ 创建人」时,转给我手动处理。 */
  simulateNeedsInfo(id: string, opts: { byMe?: boolean } = {}) {
    const d = this.defect(id)
    const name = d.creatorName ?? d.reporter
    if (opts.byMe || !this.askCreator || name === ME) {
      this.pause(d, 'user', '信息不足,需要你自己补充或确认后再继续')
      this.notify(`${id} 信息不足,请你来补充`, opts.byMe || name === ME ? '创建人就是你自己,没有 @ 别人' : '「信息不足时 @ 创建人」已关闭', 'warn', id)
      this.tick()
      return
    }
    const at = this.iso()
    const questions = ASK_POOL[0]
    d.wait = {
      askedName: name,
      round: 1,
      maxRounds: MAX_ROUNDS,
      askedAt: at,
      deadlineAt: new Date(this.now() + WAIT_DAYS * DAY).toISOString(),
      lastCheckedAt: at,
      questions,
      thread: [{ who: 'ai', name: 'FixMate', at, text: this.askText(questions) }],
    }
    d.pause = undefined
    d.state = 'waiting_reply'
    this.notify(`已 @ ${name} 请补充信息`, `${id} · ${d.title}`, 'ask', id)
    this.tick()
  }

  private askText(questions: string[]) {
    return `信息还不够,请补充:${questions.map((q, i) => `${i + 1}. ${q}`).join(' ')}`
  }

  /** 模拟对方在评论区回复。enough=false 表示回复了但信息仍不够,再问一轮;问满 3 轮转为已跳过。 */
  simulateReply(id: string, enough: boolean) {
    const { d, w } = this.waiting(id)
    const at = this.iso()
    w.thread.push({ who: 'human', name: w.askedName, at, text: enough ? '补充了:复现步骤和机型都在描述里更新了,请看。' : '我也不太清楚具体情况,先写这些。' })
    w.lastCheckedAt = at
    if (enough) {
      d.state = 'queued'
      d.step = 0
      this.forced.add(id)
      this.notify(`${w.askedName} 已回复,继续处理 ${id}`, d.title, 'new', id)
    } else if (w.round >= w.maxRounds) {
      d.state = 'passed'
      d.outcome = { kind: 'passed', auto: true, reason: `已问了 ${w.maxRounds} 轮,信息仍然不足,自动跳过。可以直接联系 ${w.askedName} 后再手动重新处理。` }
      this.notify(`AI 已跳过 ${id}`, `问满 ${w.maxRounds} 轮仍然信息不足`, 'skip', id)
    } else {
      w.round++
      const questions = ASK_POOL[Math.min(w.round - 1, ASK_POOL.length - 1)]
      w.questions = questions
      w.askedAt = at
      w.deadlineAt = new Date(this.now() + WAIT_DAYS * DAY).toISOString()
      w.thread.push({ who: 'ai', name: 'FixMate', at, text: this.askText(questions) })
      this.notify(`已再次 @ ${w.askedName} · 第 ${w.round} 轮`, `${id} 还需要补充信息`, 'ask', id)
    }
    this.tick()
  }

  /** 模拟等满 3 天没人回复。 */
  simulateTimeout(id: string) {
    const { d } = this.waiting(id)
    d.state = 'passed'
    d.outcome = { kind: 'passed', auto: true, reason: `等了 ${WAIT_DAYS} 天没有回复,自动跳过。可以联系创建人后再手动重新处理。` }
    this.notify(`AI 已跳过 ${id}`, `等了 ${WAIT_DAYS} 天没人回复`, 'skip', id)
    this.tick()
  }

  /** 不等了:用现有的信息重新判断。 */
  continueWaiting(id: string) {
    const { d } = this.waiting(id)
    d.state = 'queued'
    d.step = 0
    this.forced.add(id)
    this.notify(`不等了,继续处理 ${id}`, '会用现有的信息重新判断', 'new', id, true)
    this.tick()
  }

  /** 催一下:再 @ 一次,不增加轮次;24 小时内只能催一次。 */
  nudge(id: string) {
    const { w } = this.waiting(id)
    const last = this.nudgedAt.get(id)
    if (last !== undefined && this.now() - last < NUDGE_GAP) throw new Error('24 小时内只能催一次')
    this.nudgedAt.set(id, this.now())
    w.thread.push({ who: 'ai', name: 'FixMate', at: this.iso(), text: `@${w.askedName} 还在等你补充,方便的话看一下上面的问题。` })
    this.notify(`已再 @ ${w.askedName} 催一下`, id, 'ask', id, true)
    this.changed()
  }

  /** 批量加入缺陷,用于压力测试。 */
  addDefects(list: Defect[]) {
    this.defects.unshift(...list)
    this.changed()
  }

  /* ---------- 调度 ---------- */

  /** AI 推进一步:每个处理中的缺陷前进一个步骤,走完后进入待审核。 */
  step() {
    let changed = false
    for (const d of this.defects.filter((x) => x.state === 'analyzing')) {
      d.step = (d.step ?? 0) + 1
      changed = true
      if (d.type === '建议' && d.step >= 1) {
        d.state = 'passed'
        d.outcome = {
          kind: 'passed',
          auto: true,
          reason: 'AI 判断:这是一条产品体验类建议,没有确定的代码修改目标,已自动跳过。如需处理请手动调整。',
        }
        this.notify(`AI 已跳过 ${d.id}`, '不是可通过改代码解决的确定问题', 'skip', d.id)
      } else if (d.step >= 3) {
        d.state = 'review'
        d.rebased = undefined
        d.needsRecheck = this.listsOf(d.id).some((l) => l.defectIds.some((x) => x !== d.id && this.get(x)?.state === 'review'))
        d.fix ??= this.generateFix(d)
        if (d.needsRecheck) d.cached = { at: this.iso(), baseCommit: 'a3f9c21', text: d.fix.conclusion.map((s) => (typeof s === 'string' ? s : 'code' in s ? s.code : s.bold)).join('') }
        this.notify(`方案已就绪 · ${d.id}`, d.title, 'new', d.id)
      }
    }
    if (changed) this.tick()
  }

  /**
   * 核心调度:把不在活跃清单里的处理中缺陷暂停,再从活跃清单里取第一个未处理完的缺陷开始处理。
   * 每次状态可能变化后都要调用。
   */
  tick() {
    const a = this.active()
    const auto = new Set(this.getAutoQueue())
    for (const d of this.defects) {
      if (d.state === 'analyzing' && !(a && a.defectIds.includes(d.id)) && !(!a && auto.has(d.id))) {
        this.pause(d, auto.has(d.id) || this.listsOf(d.id).some((l) => l.on) ? 'preempted' : 'user')
      }
    }
    if (!a && this.autoOn && !this.defects.some((d) => d.state === 'analyzing')) this.startAuto(auto)
    if (a) {
      const ds = this.defectsOf(a)
      if (!ds.some((d) => d.state === 'analyzing')) {
        const next = ds.find((d) => d.state === 'queued' || d.state === 'paused')
        if (next) {
          if (next.state === 'queued') next.step = 0
          else if (next.pause?.cause === 'preempted' && this.mainRev > (this.pausedAtRev.get(next.id) ?? 0)) next.rebased = true
          next.pause = undefined
          next.state = 'analyzing'
        }
      }
    }
    const activeId = a?.id ?? null
    if (activeId !== this.lastActiveId) {
      if (this.lastActiveId !== undefined) {
        const last = this.lists.find((l) => l.id === this.lastActiveId)
        if (a?.urgent) this.notify('紧急处理中', 'AI 已切换去处理紧急缺陷,其它清单暂时让位,进度已保存', 'warn')
        else if (last?.urgent && a) this.notify(`已自动恢复「${a.name}」`, '紧急缺陷处理完成,从上次暂停处继续', 'ok', undefined, true)
      }
      this.lastActiveId = activeId
    }
    for (const l of this.lists) {
      const s = this.state(l)
      const prev = this.lastStates.get(l.id)
      if (prev !== undefined && prev !== s && s === 'done' && prev !== 'pending') {
        const n = this.defectsOf(l).filter((d) => d.state === 'review').length
        this.notify(l.urgent ? '紧急缺陷已处理完' : `「${l.name}」处理完成`, n ? `还有 ${n} 个缺陷等你审核` : '都已处理完毕', 'done')
      }
      this.lastStates.set(l.id, s)
    }
    this.changed()
  }

  /** 没有清单要处理时,按到达顺序取自动处理队列里的下一个;每天最多开始 N 个新的。 */
  private startAuto(queue: Set<string>) {
    for (const id of this.autoQueue) {
      const d = this.get(id)
      if (!d || !queue.has(id)) continue
      const resumed = d.state === 'paused' && d.pause?.cause === 'preempted'
      if (d.state !== 'queued' && !resumed) continue
      const free = this.forced.has(id) || resumed
      if (!free && this.autoToday >= this.autoLimit) continue
      if (!free) this.autoToday++
      if (d.state === 'queued') d.step = 0
      d.pause = undefined
      d.state = 'analyzing'
      this.forced.delete(id)
      return
    }
  }

  /* ---------- 生成假方案 ---------- */

  hex(n: number) {
    return Array.from({ length: n }, () => Math.floor(this.random() * 16).toString(16)).join('')
  }

  private generateFix(d: Defect): Fix {
    const module = d.requirement.replace(/\s/g, '').slice(0, 8)
    return {
      confidence: 85 + Math.floor(this.random() * 10),
      branch: `fixmate/${d.id}`,
      commit: this.hex(7),
      judge: '问题描述明确,可通过修改代码解决。',
      summary: [['定位到相关模块并修复'], ['补充必要的测试']],
      conclusion: ['已分析根因并完成修复,详见 diff。'],
      files: [
        {
          name: `src/modules/${module}/index.ts`,
          additions: 8,
          deletions: 3,
          lines: [
            { kind: 'hunk', text: '@@ -20,6 +20,11 @@' },
            { kind: 'del', text: '-   return legacy(x)' },
            { kind: 'add', text: '+   return safe(x)' },
          ],
        },
      ],
      conflicts: [],
    }
  }
}

export const engine = new Engine()

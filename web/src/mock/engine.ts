import { isUndone, type Defect, type Fix, type FixConflict, type PassCategory, type PauseCause, type PauseReason, type RejectCategory } from '@/types/defect'
import { PASS_CATEGORY_LABEL } from '@/lib/defect'
import type { AppNotification, NotificationKind, OtaState, ServerEvent, SystemNotifyKind } from '@/types/events'
import type { DefectList } from '@/types/list'
import { MAX_MENTIONS, mentionCount } from '@/lib/work'
import { computeStats } from '@/lib/stats'
import type { StatOutcome, StatRecord, Stats, StatsRange } from '@/types/stats'
import { seedStatRecords } from './stats-seed'
import { seedDefects, seedLists, seedPins, type ListRecord } from './seed'

/** AI 每推进一步的间隔。 */
export const STEP_INTERVAL = 1600
/** 复核耗时。 */
const RECHECK_DELAY = 1800

const NEW_POOL: Pick<Defect, 'title' | 'type' | 'priority' | 'requirement' | 'version' | 'creatorName'>[] = [
  { title: '启动页偶现白屏超过 3 秒', type: 'Bug', priority: 'Critical', requirement: '账号体系改版', version: 'v3.8.0', creatorName: '张德宁' },
  { title: '订单列表筛选后分页错乱', type: 'Bug', priority: 'Major', requirement: '支付链路优化 · 海外多币种结算与风控联动改造(二期)', version: 'v3.8.0', creatorName: '李辰' },
  { title: '希望增加更多主题配色', type: '建议', priority: 'Minor', requirement: '设置页重构', version: 'v3.8.0', creatorName: '王雪' },
]

/** 打 OTA 包的一次任务:版本号,和等着这个包的接受流程。 */
interface OtaJob {
  version: string
  waiters: OtaWaiter[]
}
interface OtaWaiter {
  /** 状态变了(等待的包轮到开始打) */
  onState: (state: OtaState, version: string) => void
  /** 这个包打完了 */
  onDone: (version: string) => void
}
const OTA_BUILD_MS = 1800
const MIN_MS = 60_000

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
  /** 不放种子数据,从一个空的引擎开始(测试想要干净的初始状态时用) */
  blank?: boolean
}

/**
 * 浏览器内的模拟后端:保存全部数据,实现处理顺序(置顶 + 到达顺序)、暂停恢复、接受流程等业务规则。
 * 真实后端用 Python 实现同一份接口,界面不需要改动。
 */
export class Engine {
  defects: Defect[] = []
  lists: ListRecord[] = []
  notifications: AppNotification[] = []
  /** 模拟 main 分支的版本号,每接受一个缺陷加一 */
  mainRev = 0

  private listSeq = 4
  private notifySeq = 0
  private newN = 0
  /** 置顶列表,按置顶的先后顺序。处理顺序 = 正在处理的 + 置顶列表 + 其余按到达顺序 */
  private pins: string[] = []
  private accepting = new Set<string>()
  /** 缺陷暂停时 main 的版本,恢复时用来判断是否要同步最新 main(不对外暴露) */
  private pausedAtRev = new Map<string, number>()
  private listeners = new Set<(e: ServerEvent) => void>()
  private timer: ReturnType<typeof setInterval> | undefined
  private random: () => number
  private now: () => number
  private blank: boolean
  private autoOn = true
  /** 每天最多自动开始处理几个,0 表示不限制(发版周一天可能来几十个,所以默认不限制,以花费上限为主) */
  private autoLimit = 0
  /** 每天最多花费(美元),0 表示不限制 */
  private autoBudget = 20
  private autoToday = 0
  /** 今天已花的费用(美元) */
  private costToday = 0
  private askCreator = true
  /** 用户手动「继续处理」/ 对方回复后继续的缺陷:不受总开关和每日额度限制 */
  private forced = new Set<string>()
  private nudgedAt = new Map<string, number>()
  /** OTA 通道:最多 1 个在打 + 1 个在等 */
  private ota: { running: OtaJob | null; waiting: OtaJob | null } = { running: null, waiting: null }
  private otaSeq = 0
  /** 统计用:历史上已经处理完的缺陷(不在缺陷页里出现),和引擎运行中记下的时间点 */
  private hist: StatRecord[] = []
  private marks = new Map<string, Partial<Pick<StatRecord, 'assessedAt' | 'fixable' | 'readyAt' | 'resolvedAt'> & { errors: number; resumed: boolean }>>()
  /** 实际打了几次包(测试用:并入等待中的包不会多打) */
  otaBuilds = 0

  constructor(opts: EngineOptions = {}) {
    this.random = opts.random ?? Math.random
    this.now = opts.now ?? Date.now
    this.blank = opts.blank ?? false
    this.reset()
  }

  /* ---------- 基础 ---------- */

  reset() {
    this.defects = this.blank ? [] : seedDefects()
    this.lists = this.blank ? [] : seedLists()
    this.pins = this.blank ? [] : seedPins()
    this.notifications = []
    this.mainRev = 0
    this.listSeq = 4
    this.newN = 0
    this.accepting.clear()
    this.forced.clear()
    this.nudgedAt.clear()
    this.ota = { running: null, waiting: null }
    this.otaSeq = 0
    this.otaBuilds = 0
    this.hist = this.blank ? [] : seedStatRecords(this.now())
    this.marks.clear()
    this.autoToday = 0
    this.costToday = this.blank ? 0 : 0.73 // 演示数据里今天已经花了一点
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

  private notify(title: string, body: string, kind: NotificationKind, defectId?: string, quiet = false, system?: SystemNotifyKind) {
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
    this.emit({ type: 'toast', title, body, kind, defectId, quiet, system })
  }

  private changed() {
    this.emit({ type: 'changed' })
  }

  /* ---------- 查询 ---------- */

  /**
   * 缺陷的处理顺序:正在处理的排第一,其次是置顶列表(单个缺陷、被置顶清单里没处理完的缺陷),
   * 最后其余缺陷按到达顺序。只包含没处理完的缺陷;已处理的缺陷不在其中。
   */
  queue(): Defect[] {
    const undone = this.defects.filter(isUndone)
    const seen = new Set<string>()
    const out: Defect[] = []
    const add = (d: Defect | undefined) => {
      if (d && isUndone(d) && !seen.has(d.id)) {
        seen.add(d.id)
        out.push(d)
      }
    }
    undone.filter((d) => d.state === 'analyzing').forEach(add)
    for (const id of this.pins) add(this.get(id))
    ;[...undone].sort((a, b) => a.createdAt.localeCompare(b.createdAt)).forEach(add)
    return out
  }

  /** 这个缺陷是不是在置顶列表里。 */
  private pinOf(d: Defect) {
    return this.pins.includes(d.id)
  }

  /** 全部缺陷:没处理完的按处理顺序排在前面,已处理的在后面,每个带上自己的置顶情况。 */
  getDefects(): Defect[] {
    const queued = this.queue()
    const ids = new Set(queued.map((d) => d.id))
    return [...queued, ...this.defects.filter((d) => !ids.has(d.id))].map((d) => {
      if (isUndone(d) && this.pinOf(d)) d.pinned = true
      else delete d.pinned
      return d
    })
  }

  getLists(): DefectList[] {
    return this.lists.map((l) => ({ id: l.id, name: l.name, createdAt: l.createdAt, defectIds: [...l.defectIds] }))
  }

  getNotifications() {
    return this.notifications
  }

  getAutoStatus() {
    return { on: this.autoOn, today: this.autoToday, limit: this.autoLimit, budget: this.autoBudget, askCreator: this.askCreator, costToday: this.costToday }
  }

  setAutoProcess(on: boolean) {
    this.autoOn = on
    this.tick()
  }

  setAutoDailyLimit(n: number) {
    this.autoLimit = Math.max(0, Math.floor(n))
    this.tick()
  }

  setAutoDailyBudget(usd: number) {
    this.autoBudget = Math.max(0, usd)
    this.tick()
  }

  setAskCreator(on: boolean) {
    this.askCreator = on
    this.changed()
  }

  /** 模拟过了一天:额度重置,因额度用完留在队列里的缺陷继续处理。 */
  nextDay() {
    this.autoToday = 0
    this.costToday = 0
    this.tick()
  }

  /** 记下一个缺陷处理中的时间点(统计用)。已经记过的不覆盖。 */
  private mark(id: string, patch: NonNullable<ReturnType<typeof this.marks.get>>) {
    const cur = this.marks.get(id) ?? {}
    for (const [k, v] of Object.entries(patch)) if (!(k in cur)) (cur as Record<string, unknown>)[k] = v
    this.marks.set(id, cur)
  }

  /** 缺陷现在的情况换成一条统计记录。没记过时间点的(演示数据)按到达时间往后推一个合理的值。 */
  private statRecordOf(d: Defect): StatRecord {
    const m = this.marks.get(d.id) ?? {}
    const arrivedAt = Date.parse(d.createdAt)
    const o = d.outcome
    const outcome: StatOutcome =
      o?.kind === 'accepted' ? 'accepted'
      : o?.kind === 'rejected' ? 'rejected'
      : o?.kind === 'passed' ? (!o.auto ? 'passedByYou' : o.category === 'ai_unfixable' ? 'passedByAi' : 'passedTimeout')
      : 'inProgress'
    const assessed = m.assessedAt ?? (d.fix || (d.step ?? 0) >= 1 || o?.kind === 'passed' ? arrivedAt + 5 * MIN_MS : undefined)
    return {
      id: d.id,
      type: d.type,
      version: d.version,
      arrivedAt,
      assessedAt: assessed,
      fixable: m.fixable ?? (o?.kind === 'passed' && o.category === 'ai_unfixable' ? false : d.fix || (d.step ?? 0) >= 1 ? true : undefined),
      readyAt: m.readyAt ?? (d.fix ? arrivedAt + 20 * MIN_MS : undefined),
      resolvedAt: m.resolvedAt ?? (outcome === 'inProgress' ? undefined : arrivedAt + 3 * 60 * MIN_MS),
      outcome,
      rejectCategory: o?.kind === 'rejected' ? o.category : undefined,
      passCategory: o?.kind === 'passed' ? o.category : undefined,
      cost: d.cost ?? 0,
      errors: m.errors ?? (d.pause?.reason === 'error' ? 1 : 0),
      asked: !!d.wait,
      mentions: d.wait ? mentionCount(d.wait) : 0,
      resumed: !!m.resumed,
    }
  }

  /** 统计页的数据:历史记录加上现在所有缺陷,按范围和版本汇总。 */
  getStats(range: StatsRange, version?: string): Stats {
    return computeStats([...this.hist, ...this.defects.map((d) => this.statRecordOf(d))], { range, version, now: this.now() })
  }

  markAllRead() {
    this.notifications.forEach((n) => (n.unread = false))
    this.changed()
  }

  /* ---------- 清单:只是一个可选的分组,用来筛选缺陷和批量置顶 ---------- */

  /** 置顶一个缺陷:追加到置顶列表末尾,马上开始处理(正在处理的非置顶缺陷会让位,进度已保存)。 */
  pinDefect(id: string) {
    const d = this.defect(id)
    if (!isUndone(d)) throw new Error('已处理完的缺陷不需要置顶')
    if (!this.pins.includes(id)) this.pins.push(id)
    this.notify(`已置顶 ${id}`, '会排在其它置顶缺陷之后处理', 'ok', undefined, true)
    this.tick()
  }

  /**
   * 立即处理:暂停正在处理的缺陷(保存进度,稍后自动恢复),把这个缺陷放到置顶列表最前面并马上开始。
   * 和「置顶」的区别:置顶追加到末尾、不打断置顶的缺陷;立即处理插到最前、打断一切。
   */
  processNow(id: string) {
    const d = this.defect(id)
    if (d.state === 'waiting_reply') throw new Error('正在等对方补充信息,不能立即处理。可以点「继续处理」用现有信息判断')
    if (!['queued', 'paused', 'analyzing'].includes(d.state)) throw new Error('这个缺陷不需要处理')
    this.pins = [id, ...this.pins.filter((x) => x !== id)]
    const cur = this.defects.find((x) => x.state === 'analyzing')
    if (cur && cur.id !== id) {
      this.pause(cur, 'preempted')
      this.notify(`立即处理 ${id}`, `${cur.id} 已暂停并保存进度,稍后自动恢复`, 'warn', id)
    } else this.notify(`立即处理 ${id}`, '已放到置顶列表最前面', 'ok', id, true)
    if (d.state === 'paused') {
      d.pause = undefined
      d.state = 'queued'
    }
    this.tick()
  }

  unpinDefect(id: string) {
    this.defect(id)
    this.pins = this.pins.filter((x) => x !== id)
    this.notify(`已取消置顶 ${id}`, '回到按到达顺序处理', 'skip', undefined, true)
    this.tick()
  }

  /** 清单里没处理完、能置顶的缺陷(排队中、处理中、已暂停、等待补充)。 */
  private pinnable(l: ListRecord) {
    return l.defectIds.map((id) => this.get(id)).filter((d): d is Defect => !!d && ['queued', 'analyzing', 'paused', 'waiting_reply'].includes(d.state))
  }

  /**
   * 置顶一个清单:对里面没处理完、还没置顶的缺陷各执行一次置顶,按清单里的顺序追加到置顶列表末尾。
   * 清单没有置顶状态:之后加进清单的缺陷不会自动置顶,已经置顶的缺陷位置不变。返回新置顶了几个。
   */
  pinList(id: string) {
    const l = this.list(id)
    const todo = this.pinnable(l).filter((d) => !this.pins.includes(d.id))
    this.pins.push(...todo.map((d) => d.id))
    this.notify(todo.length ? `已置顶 ${todo.length} 个缺陷` : '没有需要置顶的缺陷', `「${l.name}」`, todo.length ? 'ok' : 'skip', undefined, true)
    this.tick()
    return { count: todo.length }
  }

  /** 取消置顶一个清单:对里面的缺陷各执行一次取消置顶(不管当初是不是通过这个清单置顶的)。返回取消了几个。 */
  unpinList(id: string) {
    const l = this.list(id)
    const ids = new Set(this.pinnable(l).map((d) => d.id))
    const hit = this.pins.filter((x) => ids.has(x))
    this.pins = this.pins.filter((x) => !ids.has(x))
    this.notify(hit.length ? `已取消 ${hit.length} 个缺陷的置顶` : '里面没有置顶的缺陷', `「${l.name}」`, 'skip', undefined, true)
    this.tick()
    return { count: hit.length }
  }

  createList(input: { name: string; defectIds: string[] }) {
    const id = `L-${String(++this.listSeq).padStart(4, '0')}`
    this.lists.push({ id, name: input.name.trim(), createdAt: this.iso(), defectIds: [...input.defectIds] })
    this.notify(`已创建清单「${input.name.trim()}」`, `${input.defectIds.length} 个缺陷`, 'ok', undefined, true)
    this.tick()
    return id
  }

  updateList(id: string, input: { name: string; defectIds: string[] }) {
    const l = this.list(id)
    l.name = input.name.trim()
    l.defectIds = [...input.defectIds]
    this.notify(`已保存「${l.name}」`, `${l.defectIds.length} 个缺陷`, 'ok', undefined, true)
    this.tick()
  }

  deleteList(id: string) {
    const l = this.list(id)
    this.lists = this.lists.filter((x) => x.id !== id)
    this.notify(`已删除清单「${l.name}」`, '清单里的缺陷仍然在,会照常处理', 'skip', undefined, true)
    this.tick()
  }

  addToList(listId: string, defectId: string) {
    const l = this.list(listId)
    this.defect(defectId)
    if (!l.defectIds.includes(defectId)) l.defectIds.push(defectId)
    this.notify(`已添加到「${l.name}」`, defectId, 'ok', undefined, true)
    this.tick()
  }

  removeFromList(listId: string, defectId: string) {
    const l = this.list(listId)
    l.defectIds = l.defectIds.filter((x) => x !== defectId)
    this.notify(`已从「${l.name}」中删除`, defectId, 'skip', undefined, true)
    this.tick()
  }

  /* ---------- 缺陷 ---------- */

  private pause(d: Defect, cause: PauseCause, note?: string, reason?: PauseReason) {
    d.state = 'paused'
    this.pausedAtRev.set(d.id, this.mainRev)
    d.pause = {
      cause,
      reason,
      at: this.iso(),
      note,
      confidence: (d.step ?? 0) >= 1 ? 86 + Math.floor(this.random() * 10) : undefined,
    }
  }

  /**
   * 模拟 AI 修复出错:缺陷变为已暂停并写明原因,不会自动重试也不会自动恢复,要用户处理后点「继续」。
   * (没有「手动暂停」功能:要让 AI 先做别的用置顶或立即处理,不想做了用跳过。)
   */
  simulateError(id: string, note = '修改代码时出错:同步最新 main 时遇到冲突,需要你看一下') {
    const d = this.defect(id)
    if (d.state !== 'analyzing' && d.state !== 'queued') throw new Error('只有处理中或排队中的缺陷会出错')
    this.pause(d, 'user', note, 'error')
    this.marks.set(id, { ...this.marks.get(id), errors: (this.marks.get(id)?.errors ?? 0) + 1 })
    this.notify(`${id} 处理出错,需要你处理`, note, 'warn', id, false, 'needs_you')
    this.tick()
  }

  /** 继续:重新排队,不受总开关和每日额度限制。 */
  resumeDefect(id: string) {
    const d = this.defect(id)
    if (d.state !== 'paused') return
    d.pause = undefined
    d.state = 'queued'
    this.forced.add(id)
    this.tick()
  }

  reject(id: string, input: { keepChanges: boolean; category: RejectCategory; reason?: string }) {
    const d = this.defect(id)
    if (!input.category) throw new Error('请选择拒绝的原因类别')
    d.state = 'rejected'
    this.mark(d.id, { resolvedAt: this.now() })
    d.outcome = { kind: 'rejected', category: input.category, keepChanges: input.keepChanges, reason: input.reason?.trim() || undefined }
    this.notify(`已拒绝 ${id}`, input.keepChanges ? 'AI 修改已保留到工作区' : 'AI 修改已丢弃', 'skip')
    this.tick()
  }

  pass(id: string, input: { category: PassCategory; reason?: string }) {
    const d = this.defect(id)
    if (!input.category) throw new Error('请选择跳过的原因类别')
    const label = PASS_CATEGORY_LABEL[input.category]
    const reason = input.reason?.trim() || label
    d.state = 'passed'
    this.mark(d.id, { resolvedAt: this.now() })
    d.outcome = { kind: 'passed', auto: false, category: input.category, reason }
    this.notify(`已跳过 ${id}`, reason, 'skip')
    this.tick()
  }

  /** 重新处理:已跳过或已拒绝的缺陷清掉上次的结论,重新排队(模拟里不会真的读飞书)。 */
  reprocess(id: string) {
    const d = this.defect(id)
    if (d.state !== 'passed' && d.state !== 'rejected') throw new Error('只有已跳过或已拒绝的缺陷可以重新处理')
    this.marks.delete(id) // 重新处理等于重新开始,之前的时间点作废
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

  /**
   * Jenkins 打 OTA 包的排队规则(同一时间最多 1 个在打 + 1 个在等):
   * - 没有在打:马上开始打;
   * - 在打、没有在等的:创建一个等待的(预先分配版本号),前一个打完后自动开始,**打的时候取当时 main 的最新提交**;
   * - 在打、已经有在等的:并入那个等待的,没有新动作(它打的时候已经包含这个缺陷)。
   * 返回这次请求的状态和版本号;等待的包轮到开始时会再通过 onState('building') 通知一次。
   */
  private requestOta(waiter: OtaWaiter): { state: OtaState; version: string } {
    if (!this.ota.running) {
      const job = { version: this.nextOtaVersion(), waiters: [waiter] }
      this.startOta(job)
      return { state: 'building', version: job.version }
    }
    if (!this.ota.waiting) {
      this.ota.waiting = { version: this.nextOtaVersion(), waiters: [waiter] }
      return { state: 'waiting', version: this.ota.waiting.version }
    }
    this.ota.waiting.waiters.push(waiter)
    return { state: 'merged', version: this.ota.waiting.version }
  }

  private nextOtaVersion() {
    return `3.8.0.${2401 + this.otaSeq++}`
  }

  private startOta(job: OtaJob) {
    this.ota.running = job
    this.otaBuilds++
    setTimeout(() => {
      this.ota.running = null
      job.waiters.forEach((w) => w.onDone(job.version))
      const next = this.ota.waiting
      this.ota.waiting = null
      if (next) {
        next.waiters.forEach((w) => w.onState('building', next.version))
        this.startOta(next)
      }
    }, OTA_BUILD_MS)
  }

  /** 接受流程共 7 步,通过 accept-progress 事件逐步汇报,最后一步完成后缺陷变为已接受。第 5 步打 OTA 包按上面的排队规则。 */
  accept(id: string) {
    const d = this.defect(id)
    if (d.state !== 'review' || !d.fix || this.accepting.has(id)) return
    this.accepting.add(id)
    let ota = ''
    let n = 0
    this.emit({ type: 'accept-progress', defectId: id, step: 0 })
    const next = () => {
      n++
      if (n === 7) {
        d.state = 'accepted'
        this.mark(d.id, { resolvedAt: this.now() })
        d.needsRecheck = undefined
        d.outcome = { kind: 'accepted', ota, commit: d.fix!.commit }
        this.mainRev++
        this.accepting.delete(id)
        this.emit({ type: 'accept-progress', defectId: id, step: 7, ota })
        this.notify(`已接受 ${id}`, `OTA ${ota} 已打包,飞书已评论 #${ota}`, 'ok', id)
        this.tick()
        return
      }
      if (n === 4) {
        // 前四步做完,轮到第 5 步打 OTA 包;打完(或等到并入的包打完)再继续
        const { state, version } = this.requestOta({
          onState: (st, v) => this.emit({ type: 'accept-progress', defectId: id, step: 4, ota: v, otaState: st }),
          onDone: (v) => {
            ota = v
            n = 4
            next()
          },
        })
        this.emit({ type: 'accept-progress', defectId: id, step: 4, ota: version, otaState: state })
        return
      }
      this.emit({ type: 'accept-progress', defectId: id, step: n, ota: n > 4 ? ota : undefined })
      setTimeout(next, 650)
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
    if (this.autoOn) this.notify('收到新缺陷 · 已排队自动处理', `${d.id} · ${d.priority} · ${d.title}`, 'new', d.id, false, 'new_defect')
    else this.notify('收到新缺陷 · 自动处理已关闭', `${d.id} · ${d.priority} · 置顶或点「继续」才会处理`, 'warn', d.id, false, 'new_defect')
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
      this.pause(d, 'user', '信息不足,需要你自己补充或确认后再继续', 'needs_info')
      this.notify(`${id} 信息不足,请你来补充`, opts.byMe || name === ME ? '创建人就是你自己,没有 @ 别人' : '「信息不足时 @ 创建人」已关闭', 'warn', id, false, 'needs_you')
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

  /** 模拟对方在评论区回复。enough=false 表示回复了但信息仍不够,再问一轮;已经 @ 满 3 次(提问和催一下合计)就转为已跳过。 */
  simulateReply(id: string, enough: boolean) {
    const { d, w } = this.waiting(id)
    const at = this.iso()
    w.thread.push({ who: 'human', name: w.askedName, at, text: enough ? '补充了:复现步骤和机型都在描述里更新了,请看。' : '我也不太清楚具体情况,先写这些。' })
    w.lastCheckedAt = at
    if (enough) {
      d.state = 'queued'
      d.step = 0
      this.mark(id, { resumed: true })
      this.forced.add(id)
      this.notify(`${w.askedName} 已回复,继续处理 ${id}`, d.title, 'new', id, false, 'replied')
    } else if (mentionCount(w) >= MAX_MENTIONS) {
      d.state = 'passed'
      this.mark(d.id, { resolvedAt: this.now() })
      d.outcome = { kind: 'passed', auto: true, category: 'ask_exhausted', reason: `已 @ ${MAX_MENTIONS} 次,信息仍然不足,自动跳过。可以直接联系 ${w.askedName} 后再手动重新处理。` }
      this.notify(`AI 已跳过 ${id}`, `已 @ ${MAX_MENTIONS} 次仍然信息不足`, 'skip', id)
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
    this.mark(d.id, { resolvedAt: this.now() })
    d.outcome = { kind: 'passed', auto: true, category: 'timeout', reason: `等了 ${WAIT_DAYS} 天没有回复,自动跳过。可以联系创建人后再手动重新处理。` }
    this.notify(`AI 已跳过 ${id}`, `等了 ${WAIT_DAYS} 天没人回复`, 'skip', id)
    this.tick()
  }

  /** 不等了:用现有的信息重新判断。 */
  continueWaiting(id: string) {
    const { d } = this.waiting(id)
    d.state = 'queued'
    d.step = 0
    this.mark(id, { resumed: true })
    this.forced.add(id)
    this.notify(`不等了,继续处理 ${id}`, '会用现有的信息重新判断', 'new', id, true)
    this.tick()
  }

  /** 催一下:再 @ 一次,不增加轮次,但算一次 @(一个缺陷最多 @ 3 次);24 小时内只能催一次。 */
  nudge(id: string) {
    const { w } = this.waiting(id)
    if (mentionCount(w) >= MAX_MENTIONS) throw new Error(`已 @ 过 ${MAX_MENTIONS} 次,不能再催了`)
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
      if (d.step >= 1) this.mark(d.id, { assessedAt: this.now(), fixable: d.type !== '建议' })
      // 每推进一步花一点钱(真实后端取自 Claude 返回的 total_cost_usd)
      const spent = 0.05 + this.random() * 0.15
      d.cost = Math.round(((d.cost ?? 0) + spent) * 100) / 100
      this.costToday = Math.round((this.costToday + spent) * 100) / 100
      if (d.type === '建议' && d.step >= 1) {
        d.state = 'passed'
        this.mark(d.id, { resolvedAt: this.now() })
        d.outcome = {
          kind: 'passed',
          auto: true,
          category: 'ai_unfixable',
          reason: 'AI 判断:这是一条产品体验类建议,没有确定的代码修改目标,已自动跳过。如需处理请手动调整。',
        }
        this.notify(`AI 已跳过 ${d.id}`, '不是可通过改代码解决的确定问题', 'skip', d.id)
      } else if (d.step >= 3) {
        d.state = 'review'
        this.mark(d.id, { readyAt: this.now() })
        d.rebased = undefined
        d.fix ??= this.generateFix(d)
        // 方案可能过期:和另一个待审核的方案改了同一个文件。那个方案一旦被接受,这个方案基于的代码就变了,接受前要先复核
        d.fix.conflicts = this.overlaps(d)
        d.needsRecheck = d.fix.conflicts.length > 0
        if (d.needsRecheck) d.cached = { at: this.iso(), baseCommit: 'a3f9c21', text: d.fix.conclusion.map((s) => (typeof s === 'string' ? s : 'code' in s ? s.code : s.bold)).join('') }
        this.notify(`方案已就绪 · ${d.id}`, d.title, 'new', d.id, false, 'ready')
      }
    }
    if (changed) this.tick()
  }

  /** 这个缺陷现在能不能开始处理:用户明确要处理的(置顶、点继续)不受限制;其余要总开关开着、且今天的额度没用完。 */
  private canStart(d: Defect) {
    if (d.state === 'paused') return d.pause?.cause === 'preempted' // 被让位的会自动恢复;用户暂停的要手动继续
    if (d.state !== 'queued') return false
    if (this.forced.has(d.id) || this.pinOf(d)) return true
    return this.autoOn && (this.autoLimit === 0 || this.autoToday < this.autoLimit) && (this.autoBudget === 0 || this.costToday < this.autoBudget)
  }

  /**
   * 核心调度:同一时间只有一个缺陷在处理。按处理顺序找到第一个能开始的缺陷,AI 空闲就开始;
   * 如果它是置顶的而正在处理的不是,正在处理的让位(进度已保存,稍后自动恢复)。每次状态可能变化后都要调用。
   */
  tick() {
    const cur = this.defects.find((d) => d.state === 'analyzing')
    const next = this.queue().find((d) => d !== cur && this.canStart(d))
    if (next && (!cur || (this.pinOf(next) && !this.pinOf(cur)))) {
      if (cur) {
        this.pause(cur, 'preempted')
        this.notify(`置顶的 ${next.id} 马上处理`, `${cur.id} 已暂停并保存进度,稍后自动恢复`, 'warn', next.id)
      }
      this.begin(next)
    }
    this.changed()
  }

  private begin(d: Defect) {
    if (d.state === 'queued') {
      d.step = 0
      if (!this.forced.has(d.id) && !this.pinOf(d)) this.autoToday++ // 只有自动开始的新缺陷占每日额度
    } else if (d.pause?.cause === 'preempted' && this.mainRev > (this.pausedAtRev.get(d.id) ?? 0)) d.rebased = true
    d.pause = undefined
    d.state = 'analyzing'
    this.forced.delete(d.id)
  }

  /* ---------- 生成假方案 ---------- */

  hex(n: number) {
    return Array.from({ length: n }, () => Math.floor(this.random() * 16).toString(16)).join('')
  }

  /** 这个缺陷的方案和其它待审核缺陷的方案改了同一个文件的情况(真实后端按基线提交和改动文件判断)。 */
  private overlaps(d: Defect): FixConflict[] {
    const mine = new Set(d.fix?.files.map((f) => f.name))
    return this.defects
      .filter((x) => x.id !== d.id && x.state === 'review' && x.fix)
      .flatMap((x) => x.fix!.files.filter((f) => mine.has(f.name)).map((f) => ({ with: x.id, file: f.name, range: '20–31' })))
  }

  private generateFix(d: Defect): Fix {
    const module = d.requirement.replace(/\s/g, '').slice(0, 8)
    return {
      confidence: 85 + Math.floor(this.random() * 10),
      branch: `fixmate/${d.id}`,
      commit: this.hex(7),
      judge: '问题描述明确,可通过修改代码解决。',
      // 偶现、偶发的问题读代码推断不出稳定的复现路径,用来演示「推断不出来」的样子
      repro:
        /偶现|偶发/.test(d.title)
          ? { status: 'unclear', steps: [], note: '这是偶现问题,描述里没有给出触发条件,从代码里也找不到唯一的触发路径。' }
          : { status: 'inferred', steps: [`打开「${d.requirement}」相关页面`, `按描述操作:${d.title}`, '观察:代码走到了有问题的分支(见修复方案里的改动位置)'] },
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

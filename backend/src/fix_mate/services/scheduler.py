"""调度器:让执行器始终在处理「该处理的那个缺陷」。

分工:
- `domain/schedule.py` 的 `decide()` 回答「现在该暂停谁、该开始谁」(纯规则,输入是缺陷、置顶列表和今天的用量)。
- 本文件负责**执行**这个结论:暂停执行器里的任务、启动新的、把结果写进数据库。
- `services/commands.py` 是用户的操作入口,改完数据后调用 `reconcile()`。

并发约定(整个后端只有这一处需要小心):
1. 所有会修改缺陷或清单的操作,都必须持有 `self.lock`。
2. 执行器的回调(进度、完成)**不直接改数据**,而是放进消息队列,由一个消费协程拿到锁后依次处理。
   这样执行器永远不会因为等锁而卡住,也就不会和「暂停时等执行器停下」互相死等。
3. 每次处理都有 run_id。暂停后到达的旧回调,run_id 对不上,直接丢弃。
"""

import asyncio
import contextlib
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from fix_mate.clock import Clock
from fix_mate.domain.models import (
    CodeSegment,
    Defect,
    PauseCause,
    PauseInfo,
    PauseReason,
    RichText,
    SourceMediaInfo,
)
from fix_mate.domain.schedule import ScheduleContext, Start, decide, first_after_enabling
from fix_mate.domain.settings import AppSettings
from fix_mate.engine.external import assess_session_key
from fix_mate.engine.ports import Failed, Fixed, NeedsInfo, Runner, RunRef, RunResult, Skipped
from fix_mate.services.events import EventBus
from fix_mate.services.notifier import Notifier
from fix_mate.services.recorder import Recorder
from fix_mate.store.repository import Repository

if TYPE_CHECKING:
    from fix_mate.services.asker import Asker
    from fix_mate.services.projects import Projects
    from fix_mate.services.staleness import Staleness

log = logging.getLogger(__name__)

#: 像是 AI 进程被意外掐断的失败,先自动重试几次(10 分钟内累计);再失败才转给用户
MAX_TRANSIENT_RETRIES = 2
TRANSIENT_WINDOW = timedelta(minutes=10)
#: 转给用户时没有具体原因(不该发生)的兜底说明:转给用户一定要写明原因,哪怕只是说没有
NO_REASON_NOTE = "系统没有留下具体原因,请查看日志,或在「补充信息」里写明情况后重试。"

#: 没有任何事件时,调度器隔多久自己醒来看一眼
TICK_SECONDS = 30.0


# ---------------------------------------------------------------- 执行器发来的消息


@dataclass(frozen=True)
class _StepStarted:
    run: RunRef
    step: int


@dataclass(frozen=True)
class _Rebased:
    run: RunRef


@dataclass(frozen=True)
class _Finished:
    run: RunRef


@dataclass(frozen=True)
class _Cost:
    run: RunRef
    usd: float


@dataclass(frozen=True)
class _NotesUsed:
    run: RunRef
    note_ids: tuple[str, ...]


@dataclass(frozen=True)
class _SourceMediaRead:
    run: RunRef
    info: SourceMediaInfo


_Message = _StepStarted | _Rebased | _Finished | _Cost | _NotesUsed | _SourceMediaRead


def plain_text(text: RichText) -> str:
    """富文本转成纯文字,用在缓存的结论摘要里。"""
    return "".join(s if isinstance(s, str) else s.code if isinstance(s, CodeSegment) else s.bold for s in text)


class Scheduler:
    def __init__(
        self,
        repo: Repository,
        runner: Runner,
        bus: EventBus,
        notifier: Notifier,
        clock: Clock,
        rng: random.Random | None = None,
        *,
        recorder: Recorder | None = None,
        settings: Callable[[], AppSettings] | None = None,
        tick_seconds: float | None = TICK_SECONDS,
    ):
        self._repo = repo
        self._runner = runner
        self._bus = bus
        self._notifier = notifier
        self._clock = clock
        self._rng = rng or random.Random()
        #: 事件日志。命令层也用它(同一份),今天的额度从它算
        self.recorder = recorder or Recorder(repo, clock)
        #: 自动处理相关的设置(每次决策时现读,界面改了立即生效)。没有就用默认值
        self.settings = settings or AppSettings

        #: 隔多久自己醒来看一眼(None 表示不定时,测试里手动调 `tick`)。见 `tick`
        self._tick_seconds = tick_seconds
        self._ticker: asyncio.Task | None = None

        #: 信息不足时 @ 创建人并等待的服务。它也要用调度器(锁、重新决策),所以装配时由外面接上
        self.asker: Asker | None = None
        #: 方案可能过期的重算(要读 git)。没有 git 的引擎(早期演示)里为空:方案不会被标过期
        self.staleness: Staleness | None = None
        self.projects: Projects | None = None

        self.lock = asyncio.Lock()
        self._messages: asyncio.Queue[_Message] = asyncio.Queue()
        self._consumer: asyncio.Task | None = None
        self._current: RunRef | None = None
        self._manual_run: RunRef | None = None
        #: 执行器已经汇报、但还没被消费协程处理的结果。暂停时要先看这里,见 pause_now
        self._results: dict[RunRef, RunResult] = {}
        self._run_seq = 0

    # ---------------------------------------------------------------- 生命周期

    async def start(self) -> None:
        """启动时调用:收拾上次异常退出留下的现场,然后开始调度。"""
        self._consumer = asyncio.create_task(self._consume())
        if self._tick_seconds is not None:
            self._ticker = asyncio.create_task(self._tick_forever(self._tick_seconds))
        async with self.lock:
            self.recover_interrupted()
            await self.reconcile()

    async def stop(self) -> None:
        if self._ticker:
            self._ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._ticker
        if self._consumer:
            self._consumer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._consumer
        await self._runner.shutdown()

    async def _tick_forever(self, seconds: float) -> None:
        while True:
            await asyncio.sleep(seconds)
            try:
                await self.tick()
            except Exception:  # 定时醒来只是兜底,出错了下一次再试,不能让它死掉
                log.exception("定时调度失败")

    async def tick(self) -> None:
        """定时醒来:今天的额度用完、队列卡住时,没有任何事件会触发调度,过了本地零点额度重置也没人知道。
        所以隔一会儿自己看一眼,**只在有事可做时**才调度,没有变化就不打扰前端(不发 changed)。"""
        async with self.lock:
            defects = self._candidates()
            decision = decide(defects, self._repo.pin_ids(), self._context())
            if decision.pauses or decision.start:
                await self.reconcile()
        if self.staleness is not None:
            await self.staleness.tick()  # 自己有节流(至多每 5 分钟一次),也不持有锁

    def recover_interrupted(self) -> None:
        """上次进程异常退出时,数据库里可能还有「AI 处理中」的缺陷,但执行器里已经没有任务了。
        统一改成「被插队而暂停」:调度会自动让它们从暂停处恢复。"""
        for d in self._repo.all_defects():
            if d.state == "analyzing":
                self._mark_paused(d, "preempted")

    async def discard_progress(self, defect_id: str, *, safe: bool = False) -> None:
        """丢弃一个缺陷的一切处理进度(检查点、分支、AI 会话)。调用者必须持有 `self.lock`,并保证它此刻没有在处理。"""
        if safe:
            await self._runner.discard(defect_id, safe=True)
        else:
            await self._runner.discard(defect_id)
        self._repo.delete_session_id(defect_id)
        self._repo.delete_session_id(assess_session_key(defect_id))

    async def reset_progress(self, defect_id: str) -> bool:
        """只丢弃已得出的结论(检查点),分支、工作目录里的改动和 AI 会话都保留。返回修复分支是否还在。
        调用者必须持有 `self.lock`,并保证它此刻没有在处理。"""
        return await self._runner.reset(defect_id)

    async def halt(self) -> None:
        """停掉正在进行的处理,不保存进度。用于重置数据。"""
        if self._current:
            await self._runner.pause(self._current)
            self._current = None
            self._manual_run = None
        self._results.clear()

    # ---------------------------------------------------------------- 执行器的回调(只入队,不碰数据)

    def step_started(self, run: RunRef, step: int) -> None:
        self._messages.put_nowait(_StepStarted(run, step))

    def rebased(self, run: RunRef) -> None:
        self._messages.put_nowait(_Rebased(run))

    def cost_spent(self, run: RunRef, usd: float) -> None:
        self._messages.put_nowait(_Cost(run, usd))

    def notes_used(self, run: RunRef, note_ids: list[str]) -> None:
        self._messages.put_nowait(_NotesUsed(run, tuple(note_ids)))

    def source_media_read(self, run: RunRef, info: SourceMediaInfo) -> None:
        self._messages.put_nowait(_SourceMediaRead(run, info))

    def finished(self, run: RunRef, result: RunResult) -> None:
        # 结果同步登记,消息只是通知「该去处理了」。这样即使暂停请求抢在消息被处理之前到达,
        # 也不会把已经做完的修复丢掉(见 pause_now)
        self._results[run] = result
        self._messages.put_nowait(_Finished(run))

    async def drain(self) -> None:
        """测试用:等消息队列里已有的消息都处理完。"""
        await self._messages.join()

    async def _consume(self) -> None:
        while True:
            message = await self._messages.get()
            try:
                async with self.lock:
                    await self._handle(message)
            except Exception:
                log.exception("处理执行器消息失败:%s", message)
            finally:
                self._messages.task_done()

    async def _handle(self, message: _Message) -> None:
        if isinstance(message, _Cost):
            # 花出去的钱不管这次处理后来有没有被暂停或替换都要记账(被打断的那次调用也花了钱),所以不看 run
            self._add_cost(message.run.defect_id, message.usd)
            return
        if isinstance(message, _NotesUsed):
            # 补充确实交给过 AI,不管这次处理后来有没有被暂停,所以也不看 run。重新读库再改:拿到锁时数据已经是最新的
            self._mark_notes_used(message.run.defect_id, message.note_ids)
            return
        if isinstance(message, _SourceMediaRead):
            # AI 确实读到过这些图片,同样不看 run;只改 source_media 这一个字段,别的字段以库里现在的为准
            self._set_source_media(message.run.defect_id, message.info)
            return
        if message.run != self._current:
            return  # 过期的回调:这次处理早已被暂停或替换
        defect = self._repo.get_defect(message.run.defect_id)
        if defect is None:
            return
        match message:
            case _StepStarted(step=step):
                defect.step = step
                self._repo.save_defect(defect)
                self._bus.changed()
            case _Rebased():
                defect.rebased = True
                self._repo.save_defect(defect)
                self._bus.changed()
            case _Finished(run=run):
                result = self._results.pop(run, None)
                if result is None:  # 已经在暂停流程里按结果处理过了
                    return
                self._current = None
                self._manual_run = None
                await self._apply_result(defect, result)
                await self.reconcile()

    def _mark_notes_used(self, defect_id: str, note_ids: tuple[str, ...]) -> None:
        defect = self._repo.get_defect(defect_id)
        if defect is None:
            return
        fresh = [n for n in defect.notes if n.id in note_ids and not n.used]
        if not fresh:
            return
        for n in fresh:
            n.used = True
        self._repo.save_defect(defect)
        self._bus.changed()

    def _set_source_media(self, defect_id: str, info: SourceMediaInfo) -> None:
        defect = self._repo.get_defect(defect_id)
        stored = info if info.model_dump(exclude_defaults=True) else None  # 飞书里什么都没有:不留摘要
        if defect is None or defect.source_media == stored:
            return
        defect.source_media = stored
        self._repo.save_defect(defect)
        self._bus.changed()

    def add_cost(self, defect_id: str, usd: float) -> None:
        self._add_cost(defect_id, usd)

    def _add_cost(self, defect_id: str, usd: float) -> None:
        """累计到缺陷上并记进事件日志(今天的花费额度从日志算)。缺陷累计保留到 0.0001 美元:
        一次判断可能只有几分钱的零头,每次都进位到分会越攒越偏。"""
        defect = self._repo.get_defect(defect_id)
        if defect is None:
            return
        defect.cost = round((defect.cost or 0) + usd, 4)
        self._repo.save_defect(defect)
        self.recorder.cost(defect_id, usd)
        self._bus.changed()

    async def _apply_result(self, defect: Defect, result: RunResult) -> None:
        log.info("%s 这次处理的结果:%s", defect.id, type(result).__name__)
        defect.step = None
        match result:
            case Fixed(fix=fix, base_commit=base):
                defect.state = "review"
                defect.rebased = None
                defect.fix = fix
                # 方案可能过期:记下基线,按 git 判断生成期间 main 上有没有提交改过方案改的文件
                if self.staleness is not None:
                    await self.staleness.on_ready(defect, base)
                else:
                    fix.conflicts, defect.needs_recheck = [], False
                self.recorder.assessed(defect.id, fixable=True)
                self.recorder.ready(defect.id)
                self._notifier.notify(f"方案已就绪 · {defect.id}", defect.title, "new", defect.id, system="ready")
            case Skipped(reason=reason):
                # AI 判断不是改代码能解决的:不自动跳过,转给用户确认。「已跳过」像是已经处理完了,用户不会再看,
                # 可飞书上这条缺陷还挂在他名下。AI 可能判错,用户同意就跳过,不同意补充信息后重新处理
                self.recorder.assessed(defect.id, fixable=False)
                self.hand_off(defect, "not_code", reason or "AI 判断不是靠改代码能解决的问题,但没有给出具体理由。")
                self._repo.remove_pin(defect.id)  # 它在等用户确认,不该占着置顶位置
                self._repo.remove_forced(defect.id)
                self._notifier.notify(
                    f"AI 判断 {defect.id} 不是代码问题,请你确认", reason, "warn", defect.id, system="needs_you"
                )
                return
            case NeedsInfo(questions=questions, repro=repro):
                # 信息不足:@ 创建人等回复(或转给用户);缺陷的保存、事件和通知都由它负责
                if self.asker is None:
                    self.hand_off(defect, "needs_info", "信息不足,需要你自己补充或确认后再继续。")
                else:
                    await self.asker.on_needs_info(defect, questions, repro)
                return
            case Failed(message=message, transient=True) if self._recent_errors(defect.id) < MAX_TRANSIENT_RETRIES:
                # 像是 AI 进程被意外掐断(程序重启、Ctrl+C):保存进度后自动重试,不打扰用户。连着出错才转给用户
                log.warning("%s 的 AI 进程意外中断,自动重试:%s", defect.id, message)
                self.recorder.error(defect.id)
                self._mark_paused(defect, "preempted", note="AI 进程意外中断,已保存进度,稍后自动重试")
                return
            case Failed(message=message):
                # 出错的缺陷转给用户,原因留着,要用户处理后点「继续」(失败状态的完整设计还没定)
                self._mark_paused(defect, "user", note=f"处理出错:{message}", reason="error")
                self.recorder.error(defect.id)
                self._notifier.notify(f"处理 {defect.id} 时出错", message, "warn", defect.id, system="needs_you")
                return
        self._repo.save_defect(defect)

    def record_resolved(self, defect: Defect) -> None:
        """缺陷有了最终结果(defect.outcome 已填好):记进事件日志;它不再需要置顶或强制处理,重新处理后回到按到达顺序。"""
        assert defect.outcome is not None
        self.recorder.resolved(defect.id, defect.outcome)
        self._repo.remove_pin(defect.id)
        self._repo.remove_forced(defect.id)
        self._repo.remove_manual_start(defect.id)

    # ---------------------------------------------------------------- 核心:让现实符合决策

    async def reconcile(self) -> None:
        """根据最新数据重新决策并执行。调用者必须持有 `self.lock`。

        每次状态可能变化之后都要调用:用户操作、缺陷处理完成、收到新缺陷。
        """
        while True:
            defects = self._candidates()
            pins = self._repo.pin_ids()
            decision = decide(defects, pins, self._context())
            if decision.pauses:
                # 让正在处理的停下最多要等十几秒:先通知前端,新来的缺陷(比如 Blocker)马上就能在列表里看到,不用等到停完
                self._bus.changed()
                for pause in decision.pauses:
                    await self.pause_now(defects[pause.defect_id], pause.cause, yielded=True)
                    if pause.by:
                        why = (
                            "置顶的" if pause.by in pins else f"{defects[pause.by].priority} 级别的"
                        )  # 否则是 Blocker 让位
                        self._notifier.notify(
                            f"{why} {pause.by} 马上处理",
                            f"{pause.defect_id} 已暂停并保存进度,{self.resume_hint()}",
                            "warn",
                            pause.by,
                        )
                continue  # 旧的停下之后,再决定一次
            if decision.start:
                started = self._start(
                    decision.start, defects[decision.start.defect_id], pinned=decision.start.defect_id in pins
                )
                if not started:
                    continue  # 这个缺陷直接跳过了,没有占用执行者:接着选下一个
            break
        self._bus.changed()

    async def auto_processing_enabled(self) -> None:
        """只在自动处理刚打开时交回队列。调用者持有锁且已保存新设置。"""
        run = self._current
        if run is not None and run == self._manual_run:
            current = self._repo.get_defect(run.defect_id)
            self._manual_run = None  # 只为这次切换比较一次;继续运行就不再当作手动任务
            if current is not None:
                nxt = first_after_enabling(self._candidates(), self._repo.pin_ids(), self._context(), current)
                if nxt.id != current.id:
                    await self.pause_now(current, "preempted", yielded=True)
                    paused = self._repo.get_defect(current.id)
                    if paused and paused.pause and paused.pause.yielded:
                        self._notifier.notify(
                            "已开启自动处理", f"{current.id} 已保存进度,按队列先处理 {nxt.id}",
                            "warn", nxt.id,
                        )  # fmt: skip
                else:
                    self._bus.changed()
                    return
        await self.reconcile()

    def _start_issue(self, defect: Defect) -> str | None:
        return self.projects.issue(defect) if self.projects else defect.skip_reason

    def _candidates(self) -> dict[str, Defect]:
        defects = self._repo.all_defects()
        running = any(d.state == "analyzing" for d in defects)
        # 不能运行的任务不抢占;空闲后再走 _start,按原规则将其转给用户。
        return {
            d.id: d for d in defects
            if d.state == "analyzing" or (
                (self.projects is None or not self.projects.preparing_for(d))
                and (not running or not self._start_issue(d))
            )
        }  # fmt: skip

    def _context(self) -> ScheduleContext:
        s = self.settings()
        return ScheduleContext(
            auto_process=s.auto_process,
            auto_daily_limit=s.auto_daily_limit,
            auto_daily_budget=s.auto_daily_budget,
            auto_today=self.recorder.auto_today(),
            cost_today=self.recorder.cost_today(),
            forced=frozenset(self._repo.forced_ids()),
            manual_starts=frozenset(self._repo.manual_start_ids()),
        )

    def auto_process_on(self) -> bool:
        return self._context().auto_process

    def resume_hint(self) -> str:
        """让位的缺陷之后怎么恢复,通知里用。"""
        return "稍后自动恢复" if self.auto_process_on() else "自动处理已关闭,需要你点「继续处理」"

    async def pause_now(self, defect: Defect, cause: PauseCause, *, yielded: bool = False) -> None:
        """立刻让一个正在处理的缺陷暂停:先让执行器停下,再记录暂停。yielded:是为了给别的缺陷让位。"""
        fresh = self._repo.get_defect(defect.id) or defect
        run = self._current
        if run and run.defect_id == defect.id:
            await self._runner.pause(run)
            self._current = None
            self._manual_run = None
            # 暂停请求到达时,这次处理可能恰好已经做完。结果丢不得:按结果处理,不再暂停。
            result = self._results.pop(run, None)
            if result is not None:
                await self._apply_result(fresh, result)
                return
        self._mark_paused(fresh, cause, yielded=yielded)

    async def interrupt_and_continue(self, defect: Defect) -> None:
        """打断正在处理的缺陷,保存进度,然后**马上接着做**(有了新的信息要带进去)。

        不能只靠暂停再 reconcile:暂停之后它不再是「正在处理」,若别的缺陷到达得更早(比如刚重新处理的),
        会被排到前面,这次打断就变成了让位。所以暂停完直接从暂停处恢复它。
        """
        manual = self._current is not None and self._current == self._manual_run
        await self.pause_now(defect, "preempted")
        fresh = self._repo.get_defect(defect.id)
        paused_by_us = (
            fresh is not None and fresh.state == "paused" and fresh.pause and fresh.pause.cause == "preempted"
        )
        if fresh is not None and paused_by_us and self._current is None:  # 恰好做完的结果已按结果处理,不再开始
            started = self._start(Start(fresh.id, resume=True), fresh, pinned=fresh.id in self._repo.pin_ids())
            if started and manual:
                self._manual_run = self._current

    async def fail_now(self, defect: Defect, message: str) -> None:
        """让正在处理的缺陷立刻出错(开发调试用):停下执行器,按处理失败转给用户。"""
        await self.pause_now(defect, "preempted")
        fresh = self._repo.get_defect(defect.id)
        if fresh is not None and fresh.state == "paused":  # 恰好处理完了的,结果已经按结果处理,不再出错
            await self._apply_result(fresh, Failed(message))
            await self.reconcile()

    def hand_off(self, defect: Defect, reason: PauseReason, note: str) -> None:
        """系统处理不了,转给用户:暂停并写明原因,不会自动重试,要用户处理后点「继续」。"""
        log.info("%s 转给用户处理(%s):%s", defect.id, reason, note[:200])
        self._mark_paused(defect, "user", note=note, reason=reason)

    def _recent_errors(self, defect_id: str) -> int:
        """这个缺陷最近(10 分钟内)记下的出错次数。"""
        since = self._clock() - TRANSIENT_WINDOW
        return sum(
            1 for e in self._repo.all_events() if e.defect_id == defect_id and e.kind == "error" and e.at >= since
        )

    def _mark_paused(
        self,
        defect: Defect,
        cause: PauseCause,
        note: str | None = None,
        reason: PauseReason | None = None,
        yielded: bool = False,
    ) -> None:
        if cause == "user" and not (note or "").strip():
            note = NO_REASON_NOTE  # 转给用户一定要有原因,没有具体的也要说清楚没有
        defect.state = "paused"
        defect.pause = PauseInfo(
            cause=cause,
            reason=reason,
            yielded=True if yielded else None,
            at=self._clock(),
            note=note,
            confidence=86 + self._rng.randrange(10) if (defect.step or 0) >= 1 else None,
        )
        self._repo.save_defect(defect)

    def _start(self, start: Start, defect: Defect, *, pinned: bool) -> bool:
        """开始处理一个缺陷。返回 False 表示它处理不了、已直接跳过,没有占用执行者。"""
        issue = self._start_issue(defect)
        if issue:
            self._skip_before_running(defect, issue)
            return False
        if self.projects:
            self.projects.bind_for_run(defect)  # 绑定先于会话、检查点和 Git 工作目录创建
        # 只有自动开始的新缺陷占每日个数额度:置顶的、用户点了继续的、从暂停处恢复的都不算
        forced = defect.id in self._repo.forced_ids()
        manual = not (pinned or forced) and defect.id in self._repo.manual_start_ids()
        if defect.state == "queued" and not pinned and not manual and not forced:
            self.recorder.auto_started(defect.id)
        self._repo.remove_forced(defect.id)
        self._repo.remove_manual_start(defect.id)
        snapshot = defect.model_copy(deep=True)  # 给执行器的是启动前的样子,里面有暂停信息
        if not start.resume:
            defect.step = 0
        defect.pause = None
        defect.state = "analyzing"
        self._repo.save_defect(defect)
        self._run_seq += 1
        self._current = RunRef(defect.id, self._run_seq)
        self._manual_run = self._current if manual and not self.auto_process_on() else None
        log.info("开始处理 %s(%s)", defect.id, "从上次的进度接着做" if start.resume else "从头开始")
        self._runner.start(self._current, snapshot, start.resume, self)
        return True

    def _skip_before_running(self, defect: Defect, reason: str) -> None:
        """轮到它但处理不了:转给用户并写明原因(不自动跳过,飞书上它还是你的)。reconcile 的循环会接着选下一个。"""
        if not self._repo.get_work_target(defect.id):
            defect.step = None
        self.hand_off(defect, "blocked", reason)
        self._repo.remove_pin(defect.id)  # 它在等用户,不该占着置顶位置
        self._repo.remove_forced(defect.id)
        self._repo.remove_manual_start(defect.id)
        self._notifier.notify(f"{defect.id} 现在没法处理,请你看一下", reason, "warn", defect.id, system="needs_you")

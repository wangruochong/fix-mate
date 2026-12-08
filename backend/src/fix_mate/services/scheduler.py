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
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fix_mate.clock import Clock
from fix_mate.domain.models import (
    CachedConclusion,
    CodeSegment,
    Defect,
    Fix,
    FixConflict,
    FixFile,
    Passed,
    PauseCause,
    PauseInfo,
    PauseReason,
    RichText,
)
from fix_mate.domain.schedule import ScheduleContext, Start, decide
from fix_mate.domain.settings import AppSettings
from fix_mate.engine.ports import Failed, Fixed, NeedsInfo, Runner, RunRef, RunResult, Skipped
from fix_mate.services.events import EventBus
from fix_mate.services.notifier import Notifier
from fix_mate.services.recorder import Recorder
from fix_mate.store.repository import Repository

if TYPE_CHECKING:
    from fix_mate.services.asker import Asker

log = logging.getLogger(__name__)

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


_Message = _StepStarted | _Rebased | _Finished | _Cost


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

        self.lock = asyncio.Lock()
        self._messages: asyncio.Queue[_Message] = asyncio.Queue()
        self._consumer: asyncio.Task | None = None
        self._current: RunRef | None = None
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
            defects = {d.id: d for d in self._repo.all_defects()}
            decision = decide(defects, self._repo.pin_ids(), self._context())
            if decision.pauses or decision.start:
                await self.reconcile()

    def recover_interrupted(self) -> None:
        """上次进程异常退出时,数据库里可能还有「AI 处理中」的缺陷,但执行器里已经没有任务了。
        统一改成「被插队而暂停」:调度会自动让它们从暂停处恢复。"""
        for d in self._repo.all_defects():
            if d.state == "analyzing":
                self._mark_paused(d, "preempted")

    async def discard_progress(self, defect_id: str) -> None:
        """丢弃一个缺陷的一切处理进度。调用者必须持有 `self.lock`,并保证它此刻没有在处理。"""
        await self._runner.discard(defect_id)

    async def halt(self) -> None:
        """停掉正在进行的处理,不保存进度。用于重置数据。"""
        if self._current:
            await self._runner.pause(self._current)
            self._current = None
        self._results.clear()

    # ---------------------------------------------------------------- 执行器的回调(只入队,不碰数据)

    def step_started(self, run: RunRef, step: int) -> None:
        self._messages.put_nowait(_StepStarted(run, step))

    def rebased(self, run: RunRef) -> None:
        self._messages.put_nowait(_Rebased(run))

    def cost_spent(self, run: RunRef, usd: float) -> None:
        self._messages.put_nowait(_Cost(run, usd))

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
                await self._apply_result(defect, result)
                await self.reconcile()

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
        defect.step = None
        match result:
            case Fixed(fix=fix, base_commit=base):
                defect.state = "review"
                defect.rebased = None
                defect.fix = fix
                # 方案可能过期:和另一个待审核的方案改了同一个文件,那个方案一旦被接受,这个方案基于的代码就变了
                fix.conflicts = self._find_conflicts(defect, fix)
                defect.needs_recheck = bool(fix.conflicts)
                if defect.needs_recheck:
                    defect.cached = CachedConclusion(
                        at=self._clock(), base_commit=base, text=plain_text(fix.conclusion)
                    )
                self.recorder.assessed(defect.id, fixable=True)
                self.recorder.ready(defect.id)
                self._notifier.notify(f"方案已就绪 · {defect.id}", defect.title, "new", defect.id, system="ready")
            case Skipped(reason=reason):
                defect.state = "passed"
                defect.outcome = Passed(auto=True, category="ai_unfixable", reason=reason)
                self.recorder.assessed(defect.id, fixable=False)
                self.record_resolved(defect)
                self._notifier.notify(f"AI 已跳过 {defect.id}", "不是可通过改代码解决的确定问题", "skip", defect.id)
            case NeedsInfo(questions=questions, repro=repro):
                # 信息不足:@ 创建人等回复(或转给用户);缺陷的保存、事件和通知都由它负责
                if self.asker is None:
                    self.hand_off(defect, "needs_info", "信息不足,需要你自己补充或确认后再继续。")
                else:
                    await self.asker.on_needs_info(defect, questions, repro)
                return
            case Failed(message=message):
                # 出错的缺陷转给用户,原因留着,要用户处理后点「继续」(失败状态的完整设计还没定)
                self._mark_paused(defect, "user", note=f"处理出错:{message}", reason="error")
                self.recorder.error(defect.id)
                self._notifier.notify(f"处理 {defect.id} 时出错", message, "warn", defect.id, system="needs_you")
                return
        self._repo.save_defect(defect)

    def _find_conflicts(self, defect: Defect, fix: Fix) -> list[FixConflict]:
        """这个方案和其它待审核方案改了同一个文件的情况。

        现在只比对文件名(同一个文件就算);真正按基线提交之后 main 上的改动来判断是后面的事,所以集中在这一处。
        """
        mine = {f.name: f for f in fix.files}
        return [
            FixConflict(with_=other.id, file=f.name, range=_changed_span(mine[f.name]))
            for other in self._repo.all_defects()
            if other.id != defect.id and other.state == "review" and other.fix
            for f in other.fix.files
            if f.name in mine
        ]

    def record_resolved(self, defect: Defect) -> None:
        """缺陷有了最终结果(defect.outcome 已填好):记进事件日志;它不再需要置顶或强制处理,重新处理后回到按到达顺序。"""
        assert defect.outcome is not None
        self.recorder.resolved(defect.id, defect.outcome)
        self._repo.remove_pin(defect.id)
        self._repo.remove_forced(defect.id)

    # ---------------------------------------------------------------- 核心:让现实符合决策

    async def reconcile(self) -> None:
        """根据最新数据重新决策并执行。调用者必须持有 `self.lock`。

        每次状态可能变化之后都要调用:用户操作、缺陷处理完成、收到新缺陷。
        """
        while True:
            defects = {d.id: d for d in self._repo.all_defects()}
            pins = self._repo.pin_ids()
            decision = decide(defects, pins, self._context())
            if decision.pauses:
                for pause in decision.pauses:
                    await self.pause_now(defects[pause.defect_id], pause.cause)
                    if pause.by:
                        self._notifier.notify(
                            f"置顶的 {pause.by} 马上处理",
                            f"{pause.defect_id} 已暂停并保存进度,稍后自动恢复",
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

    def _context(self) -> ScheduleContext:
        s = self.settings()
        return ScheduleContext(
            auto_process=s.auto_process,
            auto_daily_limit=s.auto_daily_limit,
            auto_daily_budget=s.auto_daily_budget,
            auto_today=self.recorder.auto_today(),
            cost_today=self.recorder.cost_today(),
            forced=frozenset(self._repo.forced_ids()),
        )

    async def pause_now(self, defect: Defect, cause: PauseCause) -> None:
        """立刻让一个正在处理的缺陷暂停:先让执行器停下,再记录暂停。"""
        fresh = self._repo.get_defect(defect.id) or defect
        run = self._current
        if run and run.defect_id == defect.id:
            await self._runner.pause(run)
            self._current = None
            # 暂停请求到达时,这次处理可能恰好已经做完。结果丢不得:按结果处理,不再暂停。
            result = self._results.pop(run, None)
            if result is not None:
                await self._apply_result(fresh, result)
                return
        self._mark_paused(fresh, cause)

    async def fail_now(self, defect: Defect, message: str) -> None:
        """让正在处理的缺陷立刻出错(开发调试用):停下执行器,按处理失败转给用户。"""
        await self.pause_now(defect, "preempted")
        fresh = self._repo.get_defect(defect.id)
        if fresh is not None and fresh.state == "paused":  # 恰好处理完了的,结果已经按结果处理,不再出错
            await self._apply_result(fresh, Failed(message))
            await self.reconcile()

    def hand_off(self, defect: Defect, reason: PauseReason, note: str) -> None:
        """系统处理不了,转给用户:暂停并写明原因,不会自动重试,要用户处理后点「继续」。"""
        self._mark_paused(defect, "user", note=note, reason=reason)

    def _mark_paused(
        self, defect: Defect, cause: PauseCause, note: str | None = None, reason: PauseReason | None = None
    ) -> None:
        defect.state = "paused"
        defect.pause = PauseInfo(
            cause=cause,
            reason=reason,
            at=self._clock(),
            note=note,
            confidence=86 + self._rng.randrange(10) if (defect.step or 0) >= 1 else None,
        )
        self._repo.save_defect(defect)

    def _start(self, start: Start, defect: Defect, *, pinned: bool) -> bool:
        """开始处理一个缺陷。返回 False 表示它处理不了、已直接跳过,没有占用执行者。"""
        if defect.skip_reason:  # 导入时就知道处理不了(比如缺少所属项目):不浪费 AI,直接跳过并说明原因
            self._skip_before_running(defect)
            return False
        # 只有自动开始的新缺陷占每日个数额度:置顶的、用户点了继续的、从暂停处恢复的都不算
        if defect.state == "queued" and not pinned and defect.id not in self._repo.forced_ids():
            self.recorder.auto_started(defect.id)
        self._repo.remove_forced(defect.id)
        snapshot = defect.model_copy(deep=True)  # 给执行器的是启动前的样子,里面有暂停信息
        if not start.resume:
            defect.step = 0
        defect.pause = None
        defect.state = "analyzing"
        self._repo.save_defect(defect)
        self._run_seq += 1
        self._current = RunRef(defect.id, self._run_seq)
        self._runner.start(self._current, snapshot, start.resume, self)
        return True

    def _skip_before_running(self, defect: Defect) -> None:
        """轮到它但处理不了:标为已跳过。reconcile 的循环会接着选下一个。"""
        reason = defect.skip_reason or ""
        defect.state = "passed"
        defect.pause = None
        defect.outcome = Passed(auto=True, category="ai_unfixable", reason=reason)
        self._repo.save_defect(defect)
        self.record_resolved(defect)
        self._notifier.notify(f"已跳过 {defect.id}", reason, "skip", defect.id)


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _changed_span(file: FixFile) -> str:
    """这个文件里被改动的行范围(新文件里的行号),如 42–67。diff 里读不出来就是空。"""
    spans = []
    for line in file.lines:
        if line.kind == "hunk" and (m := _HUNK.match(line.text)):
            start = int(m.group(1))
            spans.append((start, start + max(int(m.group(2) or 1) - 1, 0)))
    if not spans:
        return ""
    low, high = min(s[0] for s in spans), max(s[1] for s in spans)
    return f"{low}–{high}"

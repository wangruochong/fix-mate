"""费用:从 Claude 返回的 total_cost_usd,到缺陷上的累计、事件日志、今天的额度,以及换天后调度自己醒来。"""

import asyncio
from datetime import timedelta

import pytest

from fix_mate.adapters.claude import ClaudeError
from fix_mate.adapters.fakes import FakeCodeFixer
from fix_mate.clock import FakeClock
from fix_mate.engine.external import CodeFixerError
from fix_mate.engine.fix_graph import FixNodes
from fix_mate.engine.ports import RunRef
from fix_mate.services.recorder import Recorder
from fix_mate.services.stats import fold_events
from tests.conftest import NOW, MemorySessions, arrive, make_defect
from tests.test_claude_fixer import DEFECT, assistant, fixer_with, result
from tests.test_setup import make_service

ASSESS = {"verdict": "fixable", "confidence": 80, "reason": "r", "questions": [], "repro": None}
FIX = {"summary": [], "conclusion": "x"}


def costs(w, defect_id: str | None = None) -> list[float]:
    return [e.data["delta"] for e in w.repo.all_events() if e.kind == "cost" and defect_id in (None, e.defect_id)]


class TestClaudeAdapterCost:
    async def test_assess_reports_the_cost_of_the_call(self, tmp_path):
        fixer, _, _ = fixer_with([assistant(), result(structured=ASSESS, total_cost_usd=0.0123)])
        assert (await fixer.assess(DEFECT, tmp_path)).cost == pytest.approx(0.0123)

    async def test_fix_reports_the_cost_of_the_call(self, tmp_path):
        fixer, _, _ = fixer_with([assistant(), result(structured=FIX, total_cost_usd=0.4)])
        report = await fixer.fix(
            DEFECT, tmp_path, session_id=None, on_session=lambda _: None, interrupt=asyncio.Event()
        )
        assert report.cost == pytest.approx(0.4)

    async def test_a_missing_cost_is_zero_not_a_crash(self, tmp_path):
        fixer, _, _ = fixer_with([assistant(), result(structured=ASSESS)])  # total_cost_usd 缺省是 None
        assert (await fixer.assess(DEFECT, tmp_path)).cost == 0
        fixer, _, _ = fixer_with([result(structured=FIX)])
        report = await fixer.fix(
            DEFECT, tmp_path, session_id=None, on_session=lambda _: None, interrupt=asyncio.Event()
        )
        assert report.cost == 0

    async def test_an_interrupted_call_still_reports_what_it_cost(self, tmp_path):
        script = [
            assistant("s"),
            "wait-for-interrupt",
            result("error_during_execution", is_error=True, total_cost_usd=0.07),
        ]
        fixer, _, _ = fixer_with(script)
        interrupt = asyncio.Event()
        task = asyncio.create_task(
            fixer.fix(DEFECT, tmp_path, session_id=None, on_session=lambda _: None, interrupt=interrupt)
        )
        await asyncio.sleep(0.05)
        interrupt.set()
        report = await asyncio.wait_for(task, 5)
        assert report.interrupted and report.cost == pytest.approx(0.07)

    async def test_a_failed_call_carries_its_cost_on_the_error(self, tmp_path):
        fixer, _, _ = fixer_with([result("error_max_turns", is_error=True, total_cost_usd=0.31)])
        with pytest.raises(ClaudeError, match="探索次数") as e:
            await fixer.assess(DEFECT, tmp_path)
        assert e.value.cost == pytest.approx(0.31) and isinstance(e.value, CodeFixerError)

    async def test_an_answer_in_the_wrong_format_also_carries_its_cost(self, tmp_path):
        fixer, _, _ = fixer_with([result(structured=None, total_cost_usd=0.2)])
        with pytest.raises(ClaudeError, match="规定格式") as e:
            await fixer.assess(DEFECT, tmp_path)
        assert e.value.cost == pytest.approx(0.2)


class TestNodesReportCost:
    """修复图的节点在每次调用 AI 之后立刻汇报,出错的调用也汇报。"""

    class Failing(FakeCodeFixer):
        async def assess(self, defect, repo_dir, comments=(), *a, **kw):
            raise CodeFixerError("boom", cost=0.3)

    def nodes(self, fixer, spent):
        class Ws:
            async def checkout_for_assess(self):
                return None

        return FixNodes(
            fixer=fixer, workspace=Ws(), sessions=MemorySessions(), load_defect=lambda _: make_defect("A"),  # type: ignore[arg-type]
            repo_dir=None, pause=asyncio.Event(), on_cost=spent.append,
        )  # fmt: skip

    async def test_assess_falls_back_to_the_main_checkout_and_says_so_when_the_latest_code_cannot_be_fetched(self):
        from fix_mate.adapters.git import GitError

        class Offline:
            async def checkout_for_assess(self):
                raise GitError("网络不通")

        nodes = FixNodes(
            fixer=FakeCodeFixer(delay=0), workspace=Offline(), sessions=MemorySessions(), load_defect=lambda _: make_defect("A"),  # type: ignore[arg-type]
            repo_dir=None, pause=asyncio.Event(), on_cost=[].append,
        )  # fmt: skip
        result = await nodes.assess({"defect_id": "A"})
        assert "没能取到远端最新代码(网络不通)" in result["judge"]

    async def test_a_pause_that_arrives_during_the_slow_preparation_stops_before_the_ai_starts(self):
        """取代码、取评论这些准备工作可能要很久;期间收到的暂停要在启动 AI 之前响应。"""
        from fix_mate.engine.fix_graph import PauseRequested

        pause = asyncio.Event()

        class Slow:
            async def checkout_for_assess(self):
                pause.set()  # 准备期间用户加了补充,要求暂停
                return None

        spent: list[float] = []
        nodes = FixNodes(
            fixer=FakeCodeFixer(delay=0), workspace=Slow(), sessions=MemorySessions(), load_defect=lambda _: make_defect("A"),  # type: ignore[arg-type]
            repo_dir=None, pause=pause, on_cost=spent.append,
        )  # fmt: skip
        with pytest.raises(PauseRequested):
            await nodes.assess({"defect_id": "A"})
        assert spent == []  # AI 根本没有启动

    async def test_assess_reports_its_cost(self):
        spent: list[float] = []
        await self.nodes(FakeCodeFixer(delay=0), spent).assess({"defect_id": "A"})
        assert spent == [0.125]

    async def test_a_failing_call_reports_its_cost_before_the_error_propagates(self):
        spent: list[float] = []
        with pytest.raises(CodeFixerError):
            await self.nodes(self.Failing(delay=0), spent).assess({"defect_id": "A"})
        assert spent == [0.3]

    async def test_a_resumed_session_reports_only_what_this_call_added(self):
        """Claude 返回的是会话累计费用:接着旧会话时只算这次新花的,不能把以前的再算一遍。"""
        spent: list[float] = []
        sessions = MemorySessions()
        fixer = FakeCodeFixer(delay=0)  # 假的也按累计返回:第一次 0.125,第二次 0.25,第三次 0.375
        nodes = FixNodes(
            fixer=fixer, workspace=None, sessions=sessions, load_defect=lambda _: make_defect("A"),  # type: ignore[arg-type]
            repo_dir=None, pause=asyncio.Event(), on_cost=spent.append,
        )  # fmt: skip
        await nodes._billed(
            fixer.assess(make_defect("A"), None, session_id=None, on_session=lambda s: sessions.save("assess:A", s)),
            "assess:A",
            False,
        )  # type: ignore[arg-type]
        for _ in range(2):
            session = sessions.get("assess:A")
            await nodes._billed(fixer.assess(make_defect("A"), None, session_id=session), "assess:A", True)  # type: ignore[arg-type]
        assert spent == [0.125, 0.125, 0.125]  # 每次只算新增的 0.125,合计 0.375 而不是 0.125 + 0.25 + 0.375

    async def test_a_fresh_session_starts_counting_from_zero_again(self):
        spent: list[float] = []
        sessions = MemorySessions()
        sessions.save("assess:A#cost", "9.0")  # 以前的会话留下的累计值
        fixer = FakeCodeFixer(delay=0)
        nodes = FixNodes(
            fixer=fixer, workspace=None, sessions=sessions, load_defect=lambda _: make_defect("A"),  # type: ignore[arg-type]
            repo_dir=None, pause=asyncio.Event(), on_cost=spent.append,
        )  # fmt: skip
        await nodes._billed(fixer.assess(make_defect("A"), None, session_id=None), "assess:A", False)  # type: ignore[arg-type]
        assert spent == [0.125]  # 新会话,不减旧的累计值

    async def test_a_free_call_reports_nothing(self):
        spent: list[float] = []
        await self.nodes(FakeCodeFixer(delay=0, cost=0), spent).assess({"defect_id": "A"})
        assert spent == []


class TestSchedulerAccumulatesCost:
    async def test_every_step_adds_to_the_defect_and_writes_a_cost_event(self, empty_world):
        w = empty_world
        await arrive(w, "a")
        await w.advance(2)
        assert w.defect("a").cost == pytest.approx(0.25)
        assert costs(w, "a") == [0.125, 0.125]
        await w.advance(1)  # 走完,进入待审核
        assert w.defect("a").cost == pytest.approx(0.375) and sum(costs(w)) == pytest.approx(0.375)

    async def test_the_cost_of_a_paused_run_still_counts_even_if_it_arrives_late(self, empty_world):
        """被暂停的那次处理已经「过期」,它最后汇报的花费也是真金白银,不能丢。"""
        w = empty_world
        await arrive(w, "a", "b")
        stale = w.scheduler._current
        await w.commands.pin_defect("b")  # a 让位
        assert w.scheduler._current != stale
        w.scheduler.cost_spent(stale, 0.2)  # 被打断的那次调用迟到的账单
        await w.settle()
        assert w.defect("a").cost == pytest.approx(0.2) and costs(w, "a") == [0.2]

    async def test_the_defect_total_keeps_sub_cent_amounts(self, empty_world):
        w = empty_world
        await arrive(w, "a")
        for _ in range(3):
            w.scheduler.cost_spent(w.scheduler._current, 0.004)
        await w.settle()
        assert w.defect("a").cost == pytest.approx(0.012)  # 每次进位到分的话,三笔 0.004 会变成 0

    async def test_cost_for_a_defect_that_is_gone_is_dropped(self, empty_world):
        w = empty_world
        w.scheduler.cost_spent(RunRef("ghost", 1), 1.0)
        await w.settle()
        assert costs(w) == []

    async def test_cost_reaches_the_stats_records(self, empty_world):
        w = empty_world
        d = await w.commands.simulate_new_defect()
        await w.advance(3)
        [record] = fold_events(w.repo.all_events())
        assert record.id == d.id and record.cost == pytest.approx(0.375) and record.ready_at is not None


class TestTodaysUsageInTheSetupState:
    async def test_state_shows_todays_count_and_cost_from_the_log(self, tmp_path):
        service, repo, _ = make_service(tmp_path)
        clock = FakeClock(NOW)
        recorder = Recorder(repo, clock)
        service._recorder = recorder
        recorder.auto_started("a")
        recorder.auto_started("b")
        recorder.cost("a", 0.125)
        recorder.cost("a", 0.2)
        state = await service.state()
        assert state.auto_today == 2 and state.cost_today == pytest.approx(0.33)  # 0.325 取到分
        clock.advance(hours=24)
        state = await service.state()
        assert state.auto_today == 0 and state.cost_today == 0  # 换天就清零,不需要「重置」

    async def test_without_a_recorder_the_numbers_are_zero(self, tmp_path):
        service, _, _ = make_service(tmp_path)
        state = await service.state()
        assert (state.auto_today, state.cost_today) == (0, 0)


class TestQuotaAndBudgetEndToEnd:
    """额度的规则在 `domain/schedule.py::can_start`;这里验证它连着真实的计数(事件日志)和费用一起工作。"""

    async def test_the_budget_is_spent_by_real_costs_and_stops_the_next_automatic_start(self, empty_world):
        w = empty_world
        w.settings.auto_daily_budget = 0.3
        await arrive(w, "a", "b")
        await w.advance(2)  # a 已经花了 0.25,还没到上限
        assert w.scheduler.recorder.cost_today() == pytest.approx(0.25)
        await w.advance(1)  # 0.375 ≥ 0.3:a 修好了,b 不自动开始
        assert w.defect("a").state == "review" and w.defect("b").state == "queued"
        await w.commands.pin_defect("b")  # 置顶不受限制
        assert w.defect("b").state == "analyzing"

    async def test_a_continue_click_is_not_limited_either(self, empty_world):
        from fix_mate.engine.ports import Failed

        w = empty_world
        await arrive(w, "a")
        w.scheduler.finished(w.scheduler._current, Failed("x"))  # a 出错,转给用户
        await w.settle()
        w.settings.auto_daily_limit = 1  # 今天的 1 个额度已经被 a 用掉
        await w.commands.resume("a")
        assert w.defect("a").state == "analyzing"

    async def test_zero_limits_mean_unlimited_with_real_costs(self, empty_world):
        w = empty_world
        w.settings.auto_daily_limit = 0
        w.settings.auto_daily_budget = 0
        await arrive(w, "a", "b", "c")
        for _ in range(3):
            await w.advance(3)  # 每个缺陷 0.375,三个合计远超默认的 20 美元也不拦(只是这里没有那么多)
        assert {w.defect(i).state for i in "abc"} == {"review"}
        assert w.scheduler.recorder.auto_today() == 3

    async def test_counting_uses_auto_started_events_of_the_local_day(self, empty_world):
        w = empty_world
        w.settings.auto_daily_limit = 2
        await arrive(w, "a", "b", "c")
        await w.advance(3)
        assert w.defect("b").state == "analyzing"  # 第 2 个
        await w.advance(3)
        assert w.defect("c").state == "queued"  # 今天 2 个用完
        assert w.scheduler.recorder.auto_today() == 2


class TestTheSchedulerWakesUpOnItsOwn:
    """额度用完、队列卡住时没有任何事件触发调度;过了本地零点,调度器要自己醒来继续。"""

    async def stuck_world(self, w):
        w.settings.auto_daily_limit = 1
        await arrive(w, "a", "b")
        await w.advance(3)
        assert w.defect("a").state == "review" and w.defect("b").state == "queued"

    async def test_a_tick_after_local_midnight_starts_the_waiting_defect(self, empty_world):
        w = empty_world
        await self.stuck_world(w)
        w.clock.advance(hours=8)  # 本地 00:00(夹具是 UTC+8,开始时本地 16:00)
        await w.scheduler.tick()
        assert w.defect("b").state == "analyzing"

    async def test_a_tick_on_the_same_day_does_nothing_and_stays_quiet(self, empty_world):
        w = empty_world
        await self.stuck_world(w)
        queue = w.bus.subscribe()
        while not queue.empty():
            queue.get_nowait()
        w.clock.advance(hours=7, minutes=59)  # 本地 23:59
        await w.scheduler.tick()
        await asyncio.sleep(0.01)
        assert w.defect("b").state == "queued" and queue.empty()  # 没有变化,不打扰前端

    async def test_a_tick_with_nothing_queued_is_a_no_op(self, empty_world):
        queue = empty_world.bus.subscribe()
        await empty_world.scheduler.tick()
        await asyncio.sleep(0.01)
        assert queue.empty()

    async def test_the_background_ticker_calls_tick_on_an_interval(self, empty_world):
        w = empty_world
        await self.stuck_world(w)
        w.clock.advance(hours=8)
        w.scheduler._ticker = asyncio.create_task(w.scheduler._tick_forever(0.01))  # 收尾时 scheduler.stop() 会取消它
        for _ in range(100):
            if w.defect("b").state != "queued":
                break
            await asyncio.sleep(0.01)
        assert w.defect("b").state == "analyzing"

    async def test_a_tick_that_fails_does_not_kill_the_ticker(self, empty_world, monkeypatch):
        w = empty_world
        calls = []

        async def boom():
            calls.append(1)
            raise RuntimeError("x")

        monkeypatch.setattr(w.scheduler, "tick", boom)
        task = asyncio.create_task(w.scheduler._tick_forever(0.01))
        await asyncio.sleep(0.08)
        task.cancel()
        assert len(calls) >= 2


class TestEventsAreSelfContained:
    async def test_arrival_carries_type_and_version_and_the_time_the_user_saw_it(self, world):
        world.clock.advance(minutes=3)
        await world.commands.import_defects([make_defect("BUG-9001", type="建议", version="v3.9.0")])
        [e] = [e for e in world.repo.all_events() if e.defect_id == "BUG-9001"]
        assert (e.kind, e.data, e.at) == ("arrived", {"type": "建议", "version": "v3.9.0"}, NOW + timedelta(minutes=3))
        [record] = [r for r in fold_events(world.repo.all_events()) if r.id == "BUG-9001"]
        assert (record.type, record.version, record.outcome) == ("建议", "v3.9.0", "inProgress")

    async def test_reprocess_is_logged_so_stats_start_a_fresh_cycle(self, world):
        await world.commands.pass_("BUG-2481", "later")
        await world.commands.reprocess("BUG-2481")
        assert [e.kind for e in world.repo.all_events() if e.defect_id == "BUG-2481"][-2:] == [
            "resolved",
            "reprocessed",
        ]


class TestAssessReasonReachesTheFixer:
    async def test_the_reason_from_assess_is_passed_to_write_code(self, tmp_path):
        seen = {}

        class Capturing(FakeCodeFixer):
            async def fix(self, defect, workdir, **kw):
                seen.update(kw)
                return await super().fix(defect, workdir, **kw)

        class Ws:
            async def checkout_for_assess(self):
                return None

        nodes = FixNodes(
            fixer=Capturing(delay=0), workspace=Ws(), sessions=MemorySessions(), load_defect=lambda _: make_defect("A"),  # type: ignore[arg-type]
            repo_dir=None, pause=asyncio.Event(), on_cost=[].append,
        )  # fmt: skip
        state = await nodes.assess({"defect_id": "A"})
        assert state["reason"] and "注意" not in state["reason"]  # 理由原文,不带附注
        await nodes.write_code({"defect_id": "A", "workdir": str(tmp_path), **state})
        assert seen["assessment"] == state["reason"]

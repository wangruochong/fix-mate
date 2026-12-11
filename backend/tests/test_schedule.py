"""调度规则的测试。用例来自前端 `web/src/mock/mock.test.ts` 里和纯规则相关的部分。"""

from datetime import timedelta

from fix_mate.domain.models import PauseInfo
from fix_mate.domain.schedule import Decision, Pause, ScheduleContext, Start, can_start, decide, queue_order
from fix_mate.seed import seed_defects, seed_pins
from tests.conftest import NOW, by_id, make_defect


def ids(defects) -> list[str]:
    return [d.id for d in defects]


def at(minutes: int):
    """到达时间:数字越大越晚。"""
    return NOW + timedelta(minutes=minutes)


def user_paused(id, **kw):
    return make_defect(id, "paused", pause=PauseInfo(cause="user", at=NOW), **kw)


def preempted(id, **kw):
    return make_defect(id, "paused", step=1, pause=PauseInfo(cause="preempted", at=NOW), **kw)


class TestQueueOrder:
    def test_unpinned_defects_go_by_priority_then_arrival(self):
        ds = by_id(
            make_defect("minor-early", priority="Minor", created_at=at(1)),
            make_defect("major-late", priority="Major", created_at=at(5)),
            make_defect("blocker-latest", priority="Blocker", created_at=at(9)),
            make_defect("major-early", priority="Major", created_at=at(2)),
            make_defect("critical", priority="Critical", created_at=at(7)),
        )
        assert ids(queue_order(ds, [])) == ["blocker-latest", "critical", "major-early", "major-late", "minor-early"]

    def test_pins_still_come_before_priority(self):
        ds = by_id(
            make_defect("blocker", priority="Blocker"), make_defect("pinned-minor", priority="Minor", created_at=at(5))
        )
        assert ids(queue_order(ds, ["pinned-minor"])) == ["pinned-minor", "blocker"]

    def test_analyzing_first_then_pins_in_order_then_arrival_order(self):
        ds = by_id(
            make_defect("a", created_at=at(1)),
            make_defect("b", created_at=at(2)),
            make_defect("c", created_at=at(3)),
            make_defect("run", "analyzing", created_at=at(4)),
        )
        assert ids(queue_order(ds, ["c", "b"])) == ["run", "c", "b", "a"]

    def test_arrival_order_is_oldest_first(self):
        ds = by_id(make_defect("late", created_at=at(9)), make_defect("early", created_at=at(1)))
        assert ids(queue_order(ds, [])) == ["early", "late"]

    def test_defects_that_are_done_are_not_in_the_queue_even_if_pinned(self):
        ds = by_id(make_defect("a", "review"), make_defect("b", "accepted"), make_defect("c"))
        assert ids(queue_order(ds, ["a", "b", "c"])) == ["c"]

    def test_a_pinned_defect_that_is_running_is_not_repeated(self):
        ds = by_id(make_defect("a", "analyzing"), make_defect("b"))
        assert ids(queue_order(ds, ["a", "b"])) == ["a", "b"]

    def test_unknown_pins_are_ignored(self):
        assert ids(queue_order(by_id(make_defect("a")), ["ghost", "a"])) == ["a"]

    def test_waiting_and_paused_defects_are_queued_too(self):
        ds = by_id(make_defect("w", "waiting_reply", created_at=at(1)), user_paused("p", created_at=at(2)))
        assert ids(queue_order(ds, [])) == ["w", "p"]

    def test_seed_data_order(self):
        ds = {d.id: d for d in seed_defects()}
        order = ids(queue_order(ds, seed_pins()))
        assert order[:3] == ["BUG-2476", "BUG-2469", "BUG-2420"]  # 正在处理的、置顶的、其余里优先级最高的(Blocker)
        assert "BUG-2455" not in order  # 已处理的不在队列里


class TestCanStart:
    ctx = ScheduleContext()

    def test_a_queued_defect_starts_when_auto_process_is_on(self):
        assert can_start(make_defect("a"), self.ctx, pinned=False)

    def test_auto_process_off_blocks_unpinned_defects_only(self):
        ctx = ScheduleContext(auto_process=False)
        assert not can_start(make_defect("a"), ctx, pinned=False)
        assert can_start(make_defect("a"), ctx, pinned=True)

    def test_forced_defects_ignore_the_switch_and_both_limits(self):
        ctx = ScheduleContext(
            auto_process=False,
            auto_daily_limit=1,
            auto_today=1,
            auto_daily_budget=5,
            cost_today=9,
            forced=frozenset({"a"}),
        )
        assert can_start(make_defect("a"), ctx, pinned=False)
        assert not can_start(make_defect("b"), ctx, pinned=False)

    def test_one_that_gave_way_waits_when_auto_process_is_off_unless_forced(self):
        ctx = ScheduleContext(auto_process=False)
        yielded = make_defect("a", "paused", step=1, pause=PauseInfo(cause="preempted", at=NOW, yielded=True))
        assert not can_start(yielded, ctx, pinned=False)
        assert not can_start(yielded, ctx, pinned=True)  # 置顶也不行
        assert can_start(yielded, ScheduleContext(auto_process=False, forced=frozenset({"a"})), pinned=False)
        assert can_start(yielded, ScheduleContext(), pinned=False)

    def test_one_that_gave_way_is_not_held_back_by_the_daily_limits(self):
        ctx = ScheduleContext(auto_daily_limit=1, auto_today=1, auto_daily_budget=5, cost_today=9)
        yielded = make_defect("a", "paused", step=1, pause=PauseInfo(cause="preempted", at=NOW, yielded=True))
        assert can_start(yielded, ctx, pinned=False)  # 恢复不占新名额,它的钱也早算过了

    def test_an_interruption_that_is_not_a_yield_resumes_even_with_auto_process_off(self):
        assert can_start(preempted("a"), ScheduleContext(auto_process=False), pinned=False)

    def test_daily_count_limit(self):
        ctx = ScheduleContext(auto_daily_limit=2, auto_today=1)
        assert can_start(make_defect("a"), ctx, pinned=False)
        assert not can_start(make_defect("a"), ScheduleContext(auto_daily_limit=2, auto_today=2), pinned=False)

    def test_zero_means_unlimited(self):
        ctx = ScheduleContext(auto_daily_limit=0, auto_today=999, auto_daily_budget=0, cost_today=999)
        assert can_start(make_defect("a"), ctx, pinned=False)

    def test_daily_budget_limit(self):
        assert can_start(make_defect("a"), ScheduleContext(auto_daily_budget=5, cost_today=4.99), pinned=False)
        assert not can_start(make_defect("a"), ScheduleContext(auto_daily_budget=5, cost_today=5), pinned=False)

    def test_pinned_defects_ignore_the_limits(self):
        ctx = ScheduleContext(auto_daily_limit=1, auto_today=1, auto_daily_budget=1, cost_today=2)
        assert can_start(make_defect("a"), ctx, pinned=True)

    def test_only_preempted_pauses_resume_by_themselves(self):
        assert can_start(preempted("a"), self.ctx, pinned=False)
        assert can_start(preempted("a"), ScheduleContext(auto_process=False), pinned=False)
        assert not can_start(user_paused("a"), self.ctx, pinned=True)  # 转给用户的,连置顶也不会自动重试

    def test_other_states_never_start(self):
        for state in ("analyzing", "waiting_reply", "review", "accepted", "rejected", "passed"):
            assert not can_start(make_defect("a", state), self.ctx, pinned=True), state


class TestDecide:
    ctx = ScheduleContext()

    def test_starts_the_first_startable_defect_from_the_beginning(self):
        ds = by_id(make_defect("a", "accepted"), make_defect("b", created_at=at(1)), make_defect("c", created_at=at(2)))
        assert decide(ds, [], self.ctx) == Decision(start=Start("b", resume=False))

    def test_resumes_a_preempted_defect_from_its_progress(self):
        ds = by_id(preempted("a"), make_defect("b", created_at=at(1)))
        assert decide(ds, [], self.ctx) == Decision(start=Start("a", resume=True))

    def test_a_defect_the_user_resumed_keeps_its_progress(self):
        ds = by_id(make_defect("a", step=2))  # 转给用户的缺陷点继续后:排队中,但保留了进度
        assert decide(ds, [], self.ctx) == Decision(start=Start("a", resume=True))

    def test_does_nothing_while_a_defect_is_running(self):
        ds = by_id(make_defect("a", "analyzing"), make_defect("b", created_at=at(1)))
        assert decide(ds, [], self.ctx) == Decision()

    def test_defects_waiting_for_review_or_reply_do_not_block_the_next_one(self):
        ds = by_id(make_defect("a", "review"), make_defect("w", "waiting_reply"), make_defect("b", created_at=at(1)))
        assert decide(ds, [], self.ctx).start == Start("b", resume=False)

    def test_nothing_to_do_when_nothing_can_start(self):
        ds = by_id(make_defect("a"), user_paused("b"))
        assert decide(ds, [], ScheduleContext(auto_process=False)) == Decision()

    def test_user_paused_defects_are_skipped_and_the_next_one_runs(self):
        ds = by_id(user_paused("a", created_at=at(0)), make_defect("b", created_at=at(1)))
        assert decide(ds, [], self.ctx) == Decision(start=Start("b", resume=False))

    def test_a_pinned_defect_preempts_a_running_unpinned_one(self):
        ds = by_id(make_defect("a", "analyzing"), make_defect("b", created_at=at(1)))
        # 先只要求暂停,不会同时启动新缺陷
        assert decide(ds, ["b"], self.ctx) == Decision(pauses=(Pause("a", "preempted", by="b"),))

    def test_the_pinned_one_starts_once_the_running_one_is_paused(self):
        ds = by_id(preempted("a"), make_defect("b", created_at=at(1)))
        assert decide(ds, ["b"], self.ctx) == Decision(start=Start("b", resume=False))

    def test_the_preempted_defect_resumes_after_the_pinned_one_is_done(self):
        ds = by_id(preempted("a"), make_defect("b", "review"))
        assert decide(ds, ["b"], self.ctx) == Decision(start=Start("a", resume=True))

    def test_a_pinned_defect_does_not_interrupt_another_pinned_one(self):
        ds = by_id(make_defect("a", "analyzing"), make_defect("b", created_at=at(1)))
        assert decide(ds, ["a", "b"], self.ctx) == Decision()

    def test_pin_order_decides_who_goes_first(self):
        ds = by_id(
            make_defect("a", created_at=at(1)), make_defect("b", created_at=at(2)), make_defect("c", created_at=at(3))
        )
        assert decide(ds, ["c", "b"], self.ctx).start == Start("c", resume=False)

    def test_a_defect_that_is_not_startable_does_not_preempt(self):
        ds = by_id(make_defect("a", "analyzing"), user_paused("b"))
        assert decide(ds, ["b"], self.ctx) == Decision()

    def test_pinned_defects_start_even_when_the_daily_limits_are_used_up(self):
        ctx = ScheduleContext(auto_daily_limit=1, auto_today=1)
        ds = by_id(make_defect("a", created_at=at(1)), make_defect("b", created_at=at(2)))
        assert decide(ds, [], ctx) == Decision()
        assert decide(ds, ["b"], ctx) == Decision(start=Start("b", resume=False))

    def test_seed_needs_no_scheduling_action(self):
        ds = {d.id: d for d in seed_defects()}
        assert decide(ds, seed_pins(), self.ctx) == Decision()


class TestBlockerPreempts:
    """只有 Blocker 到达才自动让位:正在处理的不是 Blocker、也没置顶。"""

    def ctx(self):
        return ScheduleContext(auto_process=True)

    def test_a_blocker_preempts_a_running_lower_priority_defect(self):
        ds = by_id(
            make_defect("run", "analyzing", priority="Minor"), make_defect("b", priority="Blocker", created_at=at(5))
        )
        assert decide(ds, [], self.ctx()) == Decision(pauses=(Pause("run", "preempted", by="b"),))

    def test_a_critical_does_not_preempt(self):
        ds = by_id(
            make_defect("run", "analyzing", priority="Minor"), make_defect("c", priority="Critical", created_at=at(5))
        )
        assert decide(ds, [], self.ctx()) == Decision()

    def test_a_blocker_does_not_preempt_another_blocker(self):
        ds = by_id(
            make_defect("run", "analyzing", priority="Blocker"), make_defect("b", priority="Blocker", created_at=at(5))
        )
        assert decide(ds, [], self.ctx()) == Decision()

    def test_a_pinned_running_defect_is_not_preempted_by_a_blocker(self):
        ds = by_id(
            make_defect("run", "analyzing", priority="Minor"), make_defect("b", priority="Blocker", created_at=at(5))
        )
        assert decide(ds, ["run"], self.ctx()) == Decision()

    def test_a_blocker_that_cannot_start_does_not_preempt(self):
        ds = by_id(
            make_defect("run", "analyzing", priority="Minor"), make_defect("b", priority="Blocker", created_at=at(5))
        )
        assert decide(ds, [], ScheduleContext(auto_process=False)) == Decision()

    def test_the_preempted_one_resumes_after_the_blocker_is_done(self):
        ds = by_id(preempted("low", priority="Minor"), make_defect("b", "accepted", priority="Blocker"))
        assert decide(ds, [], self.ctx()).start == Start("low", resume=True)

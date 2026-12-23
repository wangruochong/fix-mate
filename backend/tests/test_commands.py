"""用户操作的行为测试。用例对应前端 `web/src/mock/mock.test.ts`,同一份行为在后端要同样成立。"""

import asyncio
from datetime import timedelta
from typing import ClassVar

import pytest

from fix_mate.domain import events_log as ev
from fix_mate.domain.models import AcceptError, AcceptRecord
from fix_mate.engine.ports import Failed
from fix_mate.services.errors import DomainError, NotFound
from fix_mate.services.stats import fold_events
from tests.conftest import NOW, arrive, make_defect


def kinds(world, defect_id: str | None = None) -> list[str]:
    """事件种类按先后排列。费用事件每步都有,和这里关心的状态变化无关,另有专门的测试。"""
    return [
        e.kind for e in world.repo.all_events() if (defect_id is None or e.defect_id == defect_id) and e.kind != "cost"
    ]


class TestAiProgress:
    async def test_defect_that_finishes_moves_to_review_and_next_one_starts(self, world):
        assert world.defect("BUG-2476").state == "analyzing"
        await world.advance(2)
        assert world.defect("BUG-2476").state == "review"
        assert world.defect("BUG-2469").state == "analyzing"
        assert world.defect("BUG-2469").step == 0

    async def test_a_fix_that_touches_no_file_of_another_review_needs_no_recheck(self, world):
        await world.advance(2)
        d = world.defect("BUG-2476")  # 改的是「支付链路」模块,别的待审核方案没碰它
        assert d.needs_recheck is False and d.fix.conflicts == []

    async def test_two_reviews_touching_the_same_file_are_not_flagged_against_each_other(self, empty_world):
        """旧规则(和别的待审核方案改了同一个文件就标过期)已经取消:现在只看基线之后 main 上的提交,见 test_staleness.py。"""
        w = empty_world
        for i in ("BUG-1", "BUG-2"):  # 同一个需求 → 假执行器改同一个文件
            await w.commands.add_defects([make_defect(i, requirement="账号体系改版")])
        await w.advance(6)
        assert w.defect("BUG-1").state == w.defect("BUG-2").state == "review"
        assert w.defect("BUG-2").needs_recheck is False and w.defect("BUG-2").fix.conflicts == []

    async def test_step_is_reported_when_a_step_starts(self, world):
        assert world.defect("BUG-2469").state == "queued"
        await world.advance(2)  # 2476 走完
        await world.advance(1)
        assert world.defect("BUG-2469").step == 1

    async def test_suggestions_are_handed_to_you_with_the_ai_reason(self, world):
        """AI 判断不是代码问题:不自动跳过(跳过的缺陷用户不会再看,可飞书上它还是你的),转给你并附上 AI 的理由。"""
        await world.commands.process_now("SUG-1120")
        await world.advance(1)
        d = world.defect("SUG-1120")
        assert d.state == "paused" and d.pause.cause == "user" and d.pause.reason == "not_code"
        assert d.outcome is None and d.pause.note  # AI 的理由一定要有
        assert any(n.title == "AI 判断 SUG-1120 不是代码问题,请你确认" for n in world.notifications())


class TestHandedToYouAlwaysHasAReason:
    """转给你(进「需要你处理」)的缺陷,详情里一定要有原因:AI 的意见或系统的说明。已经有的不动,没有的补上。"""

    async def test_an_ai_verdict_without_a_reason_still_gets_an_explanation(self, empty_world):
        from fix_mate.engine.ports import Skipped

        w = empty_world
        a, *_ = await three(w)
        w.scheduler.finished(w.scheduler._current, Skipped(""))
        await w.settle()
        d = w.defect(a)
        assert d.pause.reason == "not_code" and d.pause.note.strip()

    async def test_an_existing_reason_is_left_alone(self, empty_world):
        w = empty_world
        a, *_ = await three(w)
        w.scheduler.finished(w.scheduler._current, Failed("磁盘满了"))
        await w.settle()
        assert w.defect(a).pause.note == "处理出错:磁盘满了"

    async def test_any_hand_off_with_a_blank_note_is_filled_in(self, empty_world):
        from fix_mate.services.scheduler import NO_REASON_NOTE

        w = empty_world
        a, *_ = await three(w)
        defect = w.defect(a)
        w.scheduler._mark_paused(defect, "user", note="  ", reason="error")
        assert w.defect(a).pause.note == NO_REASON_NOTE


class TestSkipBeforeRunning:
    """导入时就发现处理不了的缺陷(比如缺少所属项目):轮到它时转给用户并写明原因,不交给 AI,也不堵住队列。"""

    REASON = "缺少所属项目信息:没有关联需求。无法确定用哪个 Jenkins job 打包,已自动跳过。"

    async def test_it_is_handed_over_with_its_reason_and_the_next_one_runs(self, world):
        await world.commands.add_defects(
            [make_defect("BUG-9001", skip_reason=self.REASON), make_defect("BUG-9002", project="TP1")]
        )
        await world.commands.process_now("BUG-9002")
        await world.commands.process_now("BUG-9001")  # 排在最前,轮到它时被直接跳过
        await world.settle()

        blocked = world.defect("BUG-9001")
        assert blocked.state == "paused" and blocked.pause.cause == "user" and blocked.pause.reason == "blocked"
        assert blocked.pause.note == self.REASON  # 原因原样写在缺陷上
        assert world.pins() == ["BUG-9002", "BUG-2476", "BUG-2469"]  # 它在等用户,不再占着置顶位置
        assert kinds(world, "BUG-9001") == []  # 没有交给 AI,所以没有判断和自动开始的记录

    async def test_the_ai_never_sees_it(self, world):
        received: list[str] = []
        real_start = world.executor.start
        world.executor.start = lambda run, defect, *rest: (received.append(defect.id), real_start(run, defect, *rest))[
            1
        ]

        await world.commands.add_defects([make_defect("BUG-9001", skip_reason=self.REASON)])
        await world.commands.process_now("BUG-9001")
        await world.settle()
        assert "BUG-9001" not in received  # 执行器从来没有收到过它

        await world.commands.add_defects([make_defect("BUG-9002", project="TP1")])  # 对照:正常的缺陷照常交给执行器
        await world.commands.process_now("BUG-9002")
        await world.settle()
        assert "BUG-9002" in received

    async def test_the_user_is_told_why(self, world):
        await world.commands.add_defects([make_defect("BUG-9001", skip_reason=self.REASON)])
        await world.commands.process_now("BUG-9001")
        await world.settle()
        assert any(
            n.title == "BUG-9001 现在没法处理,请你看一下" and self.REASON in n.body for n in world.notifications()
        )

    async def test_a_blocked_defect_does_not_use_up_the_daily_count(self, empty_world):
        w = empty_world
        w.settings.auto_daily_limit = 1
        await w.commands.add_defects([make_defect("BUG-1", skip_reason=self.REASON), make_defect("BUG-2")])
        await w.settle()
        assert w.defect("BUG-1").state == "paused" and w.defect("BUG-2").state == "analyzing"


async def three(w):
    """三个依次到达的缺陷:a 正在处理,b 排队,c 是建议类(一步就被自动跳过)。"""
    await arrive(w, "a", "b", "c", types={"c": "建议"})
    return "a", "b", "c"


class TestPinDefect:
    async def test_without_pins_defects_are_processed_in_arrival_order(self, empty_world):
        w = empty_world
        a, b, c = await three(w)
        assert w.order() == [a, b, c]
        assert w.defect(a).state == "analyzing"

    async def test_pinning_a_queued_defect_makes_the_running_unpinned_one_give_way(self, empty_world):
        w = empty_world
        a, b, c = await three(w)
        await w.commands.pin_defect(c)
        assert w.defect(c).state == "analyzing"
        paused = w.defect(a)
        assert paused.state == "paused" and paused.pause.cause == "preempted" and paused.pause.reason is None
        assert w.order() == [c, a, b]
        assert any(n.title == f"置顶的 {c} 马上处理" and a in n.body for n in w.notifications())

    async def test_a_blocker_arriving_says_it_is_a_blocker_not_a_pinned_one(self, empty_world):
        w = empty_world
        a, *_ = await three(w)
        await w.commands.add_defects([make_defect("BUG-BLOCK", priority="Blocker", created_at=NOW + timedelta(days=1))])
        await w.settle()
        assert w.defect(a).state == "paused" and w.defect("BUG-BLOCK").state == "analyzing"
        titles = [n.title for n in w.notifications()]
        assert "Blocker 级别的 BUG-BLOCK 马上处理" in titles and not any(t.startswith("置顶的") for t in titles)

    async def test_the_ui_is_told_before_the_running_one_finishes_giving_way(self, empty_world):
        """让位要等正在处理的停下(可能十几秒):新来的缺陷不能等到那时才出现在列表里。"""
        w = empty_world
        a, *_ = await three(w)
        changes: list[int] = []
        seen_when_pausing: list[int] = []
        real_changed, real_pause = w.bus.changed, w.executor.pause
        w.bus.changed = lambda: (changes.append(1), real_changed())[1]

        async def pause(run):
            seen_when_pausing.append(len(changes))  # 开始等它停下时,前端应该已经被通知过
            await real_pause(run)

        w.executor.pause = pause
        await w.commands.add_defects([make_defect("BUG-BLOCK", priority="Blocker", created_at=NOW + timedelta(days=1))])
        assert seen_when_pausing and seen_when_pausing[0] > 0 and w.defect(a).state == "paused"

    async def test_the_one_that_gave_way_resumes_from_its_step_when_the_pinned_one_is_done(self, empty_world):
        w = empty_world
        a, b, _ = await three(w)
        await w.advance(1)  # a 走到第 1 步
        await w.commands.pin_defect(b)
        await w.advance(3)
        assert w.defect(b).state == "review"
        assert (w.defect(a).state, w.defect(a).step) == ("analyzing", 1)

    async def test_with_auto_process_off_the_one_that_gave_way_stays_paused_until_told_to_continue(self, empty_world):
        w = empty_world
        a, b, _ = await three(w)
        await w.advance(1)
        w.settings.auto_process = False
        await w.commands.pin_defect(b)
        assert w.defect(a).state == "paused" and w.defect(a).pause.yielded
        await w.advance(3)
        assert w.defect(b).state == "review"
        assert w.defect(a).state == "paused"  # 自动处理关着:置顶的处理完了,让位的也不自己恢复
        await w.commands.resume(a)  # 点「继续处理」:强制接着做
        assert (w.defect(a).state, w.defect(a).step) == ("analyzing", 1)

    async def test_process_now_also_brings_back_one_that_gave_way_while_auto_process_is_off(self, empty_world):
        w = empty_world
        a, b, _ = await three(w)
        await w.advance(1)
        w.settings.auto_process = False
        await w.commands.pin_defect(b)
        await w.advance(3)
        assert w.defect(a).state == "paused"
        await w.commands.process_now(a)
        assert w.defect(a).state == "analyzing"

    async def test_an_interruption_that_is_not_a_yield_still_resumes_with_auto_process_off(self, empty_world):
        """重启、AI 进程被掐断造成的中断不是让位,不能因为自动处理关着就卡住。"""
        w = empty_world
        a, *_ = await three(w)
        w.settings.auto_process = False
        w.scheduler.recover_interrupted()
        assert w.defect(a).state == "paused" and not w.defect(a).pause.yielded
        await w.commands.reconcile()
        assert w.defect(a).state == "analyzing"

    async def test_pins_are_appended_so_the_first_pinned_goes_first(self, empty_world):
        w = empty_world
        _, b, c = await three(w)
        await w.commands.pin_defect(c)
        await w.commands.pin_defect(b)
        assert w.order()[:2] == [c, b]
        await w.advance(1)  # c 是建议类,一步就被跳过
        assert w.defect(b).state == "analyzing"  # 轮到置顶的 b,而不是更早到达的 a

    async def test_a_later_pin_does_not_interrupt_a_pinned_running_defect(self, empty_world):
        w = empty_world
        _, b, c = await three(w)
        await w.commands.pin_defect(c)
        await w.commands.pin_defect(b)
        assert w.defect(c).state == "analyzing" and w.defect(b).state == "queued"

    async def test_unpinning_goes_back_to_arrival_order(self, empty_world):
        w = empty_world
        a, b, c = await three(w)
        await w.commands.pin_defect(a)
        await w.commands.pin_defect(c)
        assert w.order() == [a, c, b]
        await w.commands.unpin_defect(c)
        assert w.order() == [a, b, c] and w.commands.defect(c).pinned is None

    async def test_unpinning_the_running_defect_lets_a_pinned_one_take_over(self, world):
        await world.commands.unpin_defect("BUG-2476")  # 2469 还置顶着
        assert world.defect("BUG-2469").state == "analyzing"
        assert world.defect("BUG-2476").pause.cause == "preempted"

    async def test_pinning_twice_does_not_add_it_twice(self, empty_world):
        w = empty_world
        _, b, c = await three(w)
        for d in (b, c, b):
            await w.commands.pin_defect(d)
        assert w.pins() == [b, c]

    async def test_finished_defects_cannot_be_pinned(self, world):
        with pytest.raises(DomainError, match="已处理完的缺陷不需要置顶"):
            await world.commands.pin_defect("BUG-2455")

    async def test_a_defect_waiting_for_a_reply_can_be_pinned_but_does_not_start(self, world):
        await world.commands.pin_defect("BUG-2486")
        assert world.defect("BUG-2486").state == "waiting_reply"
        assert world.commands.defect("BUG-2486").pinned is True

    async def test_pinned_defects_ignore_the_daily_limit(self, empty_world):
        w = empty_world
        _, _, c = await three(w)
        w.settings.auto_daily_limit = 1  # a 已经用掉了额度
        await w.commands.pin_defect(c)
        assert w.defect(c).state == "analyzing"

    async def test_unknown_defect_is_reported(self, world):
        with pytest.raises(NotFound):
            await world.commands.pin_defect("NOPE")
        with pytest.raises(NotFound):
            await world.commands.unpin_defect("NOPE")

    async def test_defects_are_listed_in_processing_order_with_pinned_filled_in(self, world):
        ds = world.commands.defects()
        undone = [d for d in ds if d.is_undone]
        assert [d.id for d in ds[: len(undone)]] == [d.id for d in undone]  # 没处理完的在前面
        assert [d.id for d in undone[:3]] == ["BUG-2476", "BUG-2469", "BUG-2420"]
        assert {d.id for d in ds if d.pinned} == {"BUG-2476", "BUG-2469"}
        assert world.commands.defect("BUG-2455").pinned is None

    async def test_pinned_is_computed_and_never_stored(self, world):
        world.commands.defects()
        assert world.repo.get_defect("BUG-2476").pinned is None
        raw = world.repo._conn.execute("SELECT data FROM defects WHERE id = 'BUG-2476'").fetchone()["data"]
        assert "pinned" not in raw

    async def test_a_finished_defect_gives_up_its_pin(self, world):
        await world.advance(2)  # 2476 修好,进入待审核
        await world.commands.reject("BUG-2476", False, "other")
        assert "BUG-2476" not in world.pins()


class TestProcessNow:
    async def test_pauses_the_running_one_and_puts_this_one_first_in_the_pin_list(self, empty_world):
        w = empty_world
        a, b, _ = await three(w)
        await w.advance(1)
        await w.commands.process_now(b)
        assert w.defect(b).state == "analyzing" and w.commands.defect(b).pinned is True
        paused = w.defect(a)
        assert (paused.state, paused.step, paused.pause.cause) == ("paused", 1, "preempted")
        assert w.order()[0] == b

    async def test_it_interrupts_even_a_pinned_running_defect_and_that_one_resumes_afterwards(self, empty_world):
        w = empty_world
        a, b, c = await three(w)
        await w.commands.pin_defect(a)
        await w.commands.pin_defect(b)
        await w.commands.process_now(c)
        assert w.defect(c).state == "analyzing"
        assert w.defect(a).pause.cause == "preempted"
        assert w.order() == [c, a, b] and w.pins() == [c, a, b]
        await w.advance(1)  # c 是建议类,一步就被自动跳过
        assert w.defect(a).state == "analyzing"  # 轮到置顶列表里的下一个

    async def test_an_already_pinned_defect_moves_to_the_front_without_duplicating(self, empty_world):
        w = empty_world
        _, b, c = await three(w)
        await w.commands.pin_defect(b)
        await w.commands.pin_defect(c)
        await w.commands.process_now(c)
        assert w.pins() == [c, b]

    async def test_a_defect_handed_back_to_you_can_be_processed_now(self, empty_world):
        w = empty_world
        a, *_ = await three(w)
        w.scheduler.finished(w.scheduler._current, Failed("出错了"))
        await w.settle()
        assert w.defect(a).pause.cause == "user"
        await w.commands.process_now(a)
        assert w.defect(a).state == "analyzing"

    async def test_a_defect_waiting_for_a_reply_and_finished_ones_are_refused(self, world):
        with pytest.raises(DomainError, match="等对方补充"):
            await world.commands.process_now("BUG-2486")
        with pytest.raises(DomainError, match="这个缺陷不需要处理"):
            await world.commands.process_now("BUG-2455")
        with pytest.raises(DomainError, match="这个缺陷不需要处理"):
            await world.commands.process_now("BUG-2481")  # 待审核


class TestPinList:
    async def four(self, w):
        await arrive(w, "a", "b", "c", "d")
        list_id = await w.commands.create_list("一组", ["c", "d"])
        return list_id

    async def test_pins_the_undone_defects_in_the_lists_own_order(self, empty_world):
        w = empty_world
        list_id = await self.four(w)
        assert await w.commands.pin_list(list_id) == {"count": 2}
        assert w.pins() == ["c", "d"]
        assert w.order() == ["c", "d", "a", "b"]  # c 马上开始,a 让位
        assert w.defect("c").state == "analyzing"

    async def test_the_list_itself_has_no_pin_state_so_later_additions_are_not_pinned(self, empty_world):
        w = empty_world
        list_id = await self.four(w)
        await w.commands.pin_list(list_id)
        await w.commands.add_to_list(list_id, "b")
        assert w.commands.defect("b").pinned is None
        assert "pinned" not in w.commands.lists()[0].to_json()

    async def test_already_pinned_defects_keep_their_place(self, empty_world):
        w = empty_world
        list_id = await self.four(w)
        await w.commands.pin_defect("d")
        assert await w.commands.pin_list(list_id) == {"count": 1}
        assert w.pins() == ["d", "c"]
        assert await w.commands.pin_list(list_id) == {"count": 0}

    async def test_done_defects_and_those_waiting_for_review_are_not_pinned(self, world):
        await world.commands.pin_list("L-0001")
        assert "BUG-2455" not in world.pins() and "BUG-2481" not in world.pins()  # 已接受、待审核
        assert world.commands.defect("SUG-1120").pinned is True

    async def test_unpinning_a_list_unpins_its_defects_whoever_pinned_them(self, empty_world):
        w = empty_world
        list_id = await self.four(w)
        await w.commands.pin_defect("c")
        await w.commands.pin_defect("a")  # 清单外的,不受影响
        assert await w.commands.unpin_list(list_id) == {"count": 1}
        assert w.pins() == ["a"]

    async def test_pinning_again_after_unpinning_appends_to_the_end(self, empty_world):
        w = empty_world
        list_id = await self.four(w)
        await w.commands.pin_list(list_id)
        await w.commands.pin_defect("a")
        await w.commands.unpin_list(list_id)
        await w.commands.pin_list(list_id)
        assert w.pins() == ["a", "c", "d"]

    async def test_deleting_the_list_keeps_the_pins(self, empty_world):
        w = empty_world
        list_id = await self.four(w)
        await w.commands.pin_list(list_id)
        await w.commands.delete_list(list_id)
        assert w.pins() == ["c", "d"]

    async def test_unknown_list(self, world):
        with pytest.raises(NotFound):
            await world.commands.pin_list("L-9999")
        with pytest.raises(NotFound):
            await world.commands.unpin_list("L-9999")


class TestListsAreOnlyGroups:
    async def test_create_update_and_delete_a_list(self, world):
        list_id = await world.commands.create_list(" 新清单 ", ["BUG-2431"])
        assert next(x for x in world.commands.lists() if x.id == list_id).name == "新清单"
        await world.commands.update_list(list_id, "改名", ["BUG-2431", "BUG-2420"])
        assert next(x for x in world.commands.lists() if x.id == list_id).defect_ids == ["BUG-2431", "BUG-2420"]
        await world.commands.delete_list(list_id)
        assert all(x.id != list_id for x in world.commands.lists())

    async def test_list_ids_keep_counting_up(self, world):
        assert await world.commands.create_list("a", []) == "L-0005"
        assert await world.commands.create_list("b", []) == "L-0006"

    async def test_list_name_is_required(self, world):
        with pytest.raises(DomainError, match="请先给清单起个名字"):
            await world.commands.create_list("   ", [])

    async def test_add_and_remove_defects(self, world):
        await world.commands.add_to_list("L-0004", "BUG-2420")
        assert "BUG-2420" in next(x for x in world.commands.lists() if x.id == "L-0004").defect_ids
        await world.commands.remove_from_list("L-0004", "BUG-2420")
        assert "BUG-2420" not in next(x for x in world.commands.lists() if x.id == "L-0004").defect_ids

    async def test_lists_do_not_affect_what_is_processed(self, empty_world):
        w = empty_world
        await arrive(w, "a")
        assert w.defect("a").state == "analyzing" and w.commands.lists() == []  # 没有清单的缺陷照常处理

    async def test_changing_lists_never_interrupts_the_running_defect(self, world):
        await world.commands.delete_list("L-0001")  # 2476 所在的清单
        await world.commands.remove_from_list("L-0002", "BUG-2481")
        assert world.defect("BUG-2476").state == "analyzing"
        assert "BUG-2476" in world.pins()

    async def test_unknown_ids_are_reported(self, world):
        with pytest.raises(NotFound):
            await world.commands.add_to_list("L-9999", "BUG-2476")
        with pytest.raises(NotFound):
            await world.commands.add_to_list("L-0001", "NOPE")


class TestResume:
    """转给你的缺陷(出错、信息不足):你处理后点继续。"""

    async def test_it_requeues_the_defect_keeping_its_progress_and_not_limited_by_the_quota(self, world):
        world.settings.auto_process = False
        assert world.defect("TST-0933").pause.reason == "error"
        await world.commands.resume("TST-0933")
        d = world.defect("TST-0933")
        assert (d.state, d.step, d.pause) == ("queued", 2, None)
        assert world.repo.forced_ids() == {"TST-0933"}
        await world.advance(2)  # 2476 修好
        await world.advance(3)  # 2469 修好;自动处理关着,但继续的缺陷不受限制
        d = world.defect("TST-0933")
        assert (d.state, d.step) == ("analyzing", 2)  # 从原来的步骤接着做
        assert world.repo.forced_ids() == set()  # 开始处理后不再需要强制

    async def test_it_only_applies_to_defects_handed_to_you(self, world):
        await world.commands.resume("BUG-2469")  # 排队中
        await world.commands.resume("BUG-2455")  # 已接受
        assert world.repo.forced_ids() == set() and world.defect("BUG-2469").state == "queued"

    async def test_a_preempted_defect_needs_no_resume(self, empty_world):
        w = empty_world
        a, b, _ = await three(w)
        await w.commands.pin_defect(b)
        assert w.defect(a).pause.cause == "preempted"
        await w.commands.resume(a)  # 让位的会自动恢复,点继续什么都不做
        assert w.defect(a).state == "paused" and w.repo.forced_ids() == set()

    async def test_a_failure_hands_the_defect_to_you_with_the_reason_and_it_is_not_retried_automatically(
        self, empty_world
    ):
        w = empty_world
        a, b, _ = await three(w)
        w.scheduler.finished(w.scheduler._current, Failed("同步 main 时冲突"))
        await w.settle()
        d = w.defect(a)
        assert (d.state, d.pause.cause, d.pause.reason) == ("paused", "user", "error")
        assert "同步 main 时冲突" in d.pause.note
        assert w.defect(b).state == "analyzing"  # 暂停后 AI 去做下一个
        await w.advance(3)
        assert w.defect(a).state == "paused"  # 不会自动重试
        await w.commands.resume(a)
        assert w.defect(a).state in ("queued", "analyzing")

    async def test_a_transient_failure_is_retried_automatically_then_handed_over_if_it_keeps_failing(self, empty_world):
        """AI 进程被意外掐断(Ctrl+C、重启)不是 AI 真的做不了:先自动重试,连着失败才转给用户。"""
        w = empty_world
        a, _b, _ = await three(w)
        for attempt in (1, 2):
            w.scheduler.finished(w.scheduler._current, Failed("没有收到 AI 的处理结果。", transient=True))
            await w.settle()
            assert w.defect(a).state == "analyzing"  # 暂停后马上自动恢复,不用用户点继续
            assert kinds(w, a).count("error") == attempt
        assert not [n for n in w.notifications() if "出错" in n.title]  # 不打扰用户

        w.scheduler.finished(w.scheduler._current, Failed("没有收到 AI 的处理结果。", transient=True))
        await w.settle()
        d = w.defect(a)
        assert (d.state, d.pause.cause, d.pause.reason) == ("paused", "user", "error")  # 第 3 次起转给用户

    async def test_a_transient_failure_that_is_long_past_does_not_count(self, empty_world):
        w = empty_world
        a, _b, _ = await three(w)
        for _ in range(2):
            w.scheduler.finished(w.scheduler._current, Failed("x", transient=True))
            await w.settle()
        w.clock.advance(minutes=11)  # 10 分钟窗口过去了
        w.scheduler.finished(w.scheduler._current, Failed("x", transient=True))
        await w.settle()
        assert w.defect(a).state == "analyzing"  # 仍然是自动重试,没有转给用户

    async def test_it_is_recorded_in_the_event_log(self, world):
        await world.commands.resume("TST-0933")
        assert kinds(world, "TST-0933") == ["resumed"]


class TestManualStart:
    async def test_enabling_keeps_the_same_run_if_it_is_first(self, empty_world):
        w = empty_world
        w.settings.auto_process = False
        await arrive(w, "a", "b")
        await w.commands.start_manually("a")
        run = w.scheduler._current
        assert w.defect("a").state == "analyzing" and w.pins() == []
        w.settings.auto_process = True
        async with w.scheduler.lock:
            await w.scheduler.auto_processing_enabled()
        assert w.scheduler._current == run
        assert w.scheduler.recorder.auto_today() == 0

    async def test_enabling_yields_to_the_earlier_defect_and_later_resumes(self, empty_world):
        w = empty_world
        w.settings.auto_process = False
        await arrive(w, "a", "b", "c")
        await w.commands.start_manually("c")
        await w.advance(1)
        assert w.defect("c").step == 1
        w.settings.auto_process = True
        async with w.scheduler.lock:
            await w.scheduler.auto_processing_enabled()
        d = w.defect("c")
        assert d.state == "paused" and d.pause.yielded and d.step == 1
        assert w.defect("a").state == "analyzing"
        await w.advance(3)
        assert w.defect("b").state == "analyzing"
        await w.advance(3)
        assert w.defect("c").state == "analyzing" and w.defect("c").step == 1
        assert w.scheduler.recorder.auto_today() == 2

    @pytest.mark.parametrize("blocked_by", ["额度", "工作区"])
    async def test_non_runnable_candidate_does_not_cause_a_pause(self, empty_world, blocked_by):
        w = empty_world
        w.settings.auto_process = False
        first = make_defect("a", priority="Blocker", skip_reason="没有配置项目" if blocked_by == "工作区" else None)
        await w.commands.add_defects([first, make_defect("b")])
        if blocked_by == "额度":
            w.settings.auto_daily_limit = 1
            w.scheduler.recorder.auto_started("past")
        await w.commands.start_manually("b")
        run = w.scheduler._current
        w.settings.auto_process = True
        async with w.scheduler.lock:
            await w.scheduler.auto_processing_enabled()
        assert w.scheduler._current == run and w.defect("b").state == "analyzing"
        await w.scheduler.tick()
        assert w.scheduler._current == run  # 日常调度也不为不可运行的 Blocker 让位

    async def test_manual_blocker_waits_but_immediate_processing_still_preempts(self, empty_world):
        w = empty_world
        w.settings.auto_process = False
        await w.commands.add_defects([make_defect("a"), make_defect("b", priority="Blocker")])
        await w.commands.start_manually("a")
        await w.commands.start_manually("b")
        assert w.defect("a").state == "analyzing" and w.defect("b").state == "queued"
        assert w.pins() == []
        await w.commands.process_now("b")
        assert w.defect("a").state == "paused" and w.defect("b").state == "analyzing"
        assert w.pins() == ["b"]

    async def test_a_forced_reprocess_is_not_a_manual_start(self, empty_world):
        w = empty_world
        w.settings.auto_process = False
        await arrive(w, "a", "b")
        await w.commands.reprocess("b")
        run = w.scheduler._current
        w.settings.auto_process = True
        async with w.scheduler.lock:
            await w.scheduler.auto_processing_enabled()
        assert w.scheduler._current == run and w.defect("b").state == "analyzing"

    async def test_reprocess_replaces_the_pending_manual_start(self, empty_world):
        w = empty_world
        w.settings.auto_process = False
        await arrive(w, "a", "b", "c")
        await w.commands.start_manually("a")
        await w.commands.start_manually("c")
        await w.commands.reprocess("c")
        assert "c" not in w.repo.manual_start_ids()
        await w.advance(3)
        run = w.scheduler._current
        assert w.defect("c").state == "analyzing"
        w.settings.auto_process = True
        async with w.scheduler.lock:
            await w.scheduler.auto_processing_enabled()
        assert w.scheduler._current == run and w.defect("b").state == "queued"


class TestAutoProcessing:
    async def test_a_new_defect_does_not_interrupt_the_running_one(self, world):
        await world.commands.simulate_new_defect()
        assert world.defect("BUG-2476").state == "analyzing"

    async def test_with_auto_process_off_new_defects_wait_but_pinned_ones_run(self, empty_world):
        w = empty_world
        w.settings.auto_process = False
        d = await w.commands.simulate_new_defect()
        assert w.defect(d.id).state == "queued"
        assert any("自动处理已关闭" in n.title for n in w.notifications())
        await w.commands.pin_defect(d.id)
        assert w.defect(d.id).state == "analyzing"

    async def test_new_defects_are_picked_up_right_away_when_the_ai_is_idle(self, empty_world):
        d = await empty_world.commands.simulate_new_defect()
        assert empty_world.defect(d.id).state == "analyzing"
        assert any(n.title == "收到新缺陷 · 已排队自动处理" for n in empty_world.notifications())

    async def test_daily_count_limit_leaves_the_rest_queued_until_the_next_local_day(self, empty_world):
        """额度按本地自然日算:夹具的本地时区是 UTC+8,开始时是本地 16:00。"""
        w = empty_world
        w.settings.auto_daily_limit = 1
        await arrive(w, "a", "b")
        assert w.defect("a").state == "analyzing"
        await w.advance(3)
        assert w.defect("a").state == "review" and w.defect("b").state == "queued"  # 今天的额度用完了
        assert w.scheduler.recorder.auto_today() == 1

        w.clock.advance(hours=7, minutes=59)  # 本地 23:59,还是同一天
        async with w.scheduler.lock:
            await w.scheduler.reconcile()
        assert w.defect("b").state == "queued"

        w.clock.advance(minutes=1)  # 本地 00:00,新的一天
        async with w.scheduler.lock:
            await w.scheduler.reconcile()
        assert w.defect("b").state == "analyzing"
        assert w.scheduler.recorder.auto_today() == 1  # 今天只有 b 这一个

    async def test_only_automatic_starts_count_not_pinned_or_resumed_ones(self, empty_world):
        w = empty_world
        a, b, _ = await three(w)  # a 自动开始
        await w.commands.pin_defect(b)  # b 置顶开始,a 让位
        await w.advance(3)  # b 修好,a 恢复
        assert w.defect(a).state == "analyzing"
        assert [e.defect_id for e in w.repo.all_events() if e.kind == ev.AUTO_STARTED] == [a]  # 恢复和置顶都不算

    async def test_daily_budget_stops_automatic_starts_but_not_pinned_ones(self, empty_world):
        w = empty_world
        w.settings.auto_daily_budget = 1.0
        w.scheduler.recorder.cost("x", 1.0)  # 今天已经花了 1 美元
        await arrive(w, "a", "b")
        assert w.defect("a").state == "queued"
        await w.commands.pin_defect("b")
        assert w.defect("b").state == "analyzing"

    async def test_zero_budget_means_unlimited(self, empty_world):
        w = empty_world
        w.settings.auto_daily_budget = 0
        w.scheduler.recorder.cost("x", 999)
        await arrive(w, "a")
        assert w.defect("a").state == "analyzing"

    async def test_yesterdays_cost_does_not_count_today(self, empty_world):
        w = empty_world
        w.settings.auto_daily_budget = 1.0
        w.scheduler.recorder.cost("x", 5)
        w.clock.advance(hours=24)
        await arrive(w, "a")
        assert w.defect("a").state == "analyzing"
        assert w.scheduler.recorder.cost_today() == 0


class TestEventLog:
    async def test_a_defect_going_through_the_whole_flow_leaves_its_trail(self, empty_world):
        w = empty_world
        d = await w.commands.simulate_new_defect()
        await w.advance(3)
        await w.commands.pass_(d.id, "other", "不需要")
        assert kinds(w, d.id) == ["arrived", "auto_started", "assessed", "ready", "resolved"]
        resolved = next(e for e in w.repo.all_events() if e.kind == "resolved")
        assert resolved.data == {"outcome": "passed", "category": "other"}
        assessed = next(e for e in w.repo.all_events() if e.kind == "assessed")
        assert assessed.data == {"fixable": True}

    async def test_events_carry_the_time_from_the_clock(self, empty_world):
        w = empty_world
        await w.commands.simulate_new_defect()
        w.clock.advance(hours=1)
        await w.commands.simulate_new_defect()
        assert [e.at for e in w.repo.all_events() if e.kind == "arrived"] == [NOW, NOW + timedelta(hours=1)]

    async def test_an_ai_not_code_verdict_records_unfixable_but_is_not_resolved(self, world):
        await world.commands.process_now("SUG-1120")
        await world.advance(1)
        events = [(e.kind, e.data) for e in world.repo.all_events() if e.defect_id == "SUG-1120" and e.kind != "cost"]
        assert events == [  # 置顶开始的不算自动开始,所以没有 auto_started
            ("assessed", {"fixable": False}),  # 转给你确认,还没有最终结果,所以没有 resolved
        ]

    async def test_a_failure_records_an_error(self, empty_world):
        w = empty_world
        a, *_ = await three(w)
        w.scheduler.finished(w.scheduler._current, Failed("x"))
        await w.settle()
        assert kinds(w, a) == ["auto_started", "error"]

    async def test_reject_accept_and_pass_record_the_outcome(self, world):
        await world.commands.reject("BUG-2481", False, "wrong_fix", "不对")
        await world.commands.accept("BUG-2462")
        await world.wait_until(lambda: world.defect("BUG-2462").state == "accepted")
        resolved = {e.defect_id: e.data for e in world.repo.all_events() if e.kind == "resolved"}
        assert resolved == {
            "BUG-2481": {"outcome": "rejected", "category": "wrong_fix"},
            "BUG-2462": {"outcome": "accepted"},
        }

    async def test_imported_defects_arrive_in_the_log_once(self, world):
        await world.commands.import_defects([make_defect("BUG-9001")])
        await world.commands.import_defects([make_defect("BUG-9001")])
        assert kinds(world, "BUG-9001") == ["arrived"]

    async def test_reset_clears_the_log_pins_and_forced_ids_and_reseeds_the_history(self, world):
        await world.commands.resume("TST-0933")
        await world.commands.reset()
        assert world.repo.forced_ids() == set()
        assert world.pins() == ["BUG-2476", "BUG-2469"]  # 重置后是演示数据里的置顶
        events = world.repo.all_events()
        assert "TST-0933" not in {e.defect_id for e in events}  # 重置前的日志没有留下
        history = fold_events(events)  # 重置后重新灌入约 90 天的历史,统计页有东西看
        assert len(history) == 62 and {r.version for r in history} == {"v3.7.1", "v3.7.2", "v3.8.0"}
        assert not {d.id for d in world.repo.all_defects()} & {r.id for r in history}  # 历史缺陷只存在于事件日志里

    async def test_reset_twice_gives_the_same_history(self, world):
        await world.commands.reset()
        first = [(e.defect_id, e.kind, e.data) for e in world.repo.all_events()]
        await world.commands.reset()
        assert [(e.defect_id, e.kind, e.data) for e in world.repo.all_events()] == first


class TestReview:
    async def test_accept_runs_seven_steps_then_marks_accepted(self, world):
        await world.commands.accept("BUG-2481")
        await world.wait_until(lambda: world.defect("BUG-2481").state == "accepted")
        d = world.defect("BUG-2481")
        assert d.outcome.kind == "accepted" and d.outcome.ota.startswith("3.8.0.")
        assert world.executor.main_rev == 1

    async def test_accept_is_not_run_twice(self, world):
        await world.commands.accept("BUG-2481")
        await world.commands.accept("BUG-2481")
        await world.wait_until(lambda: world.defect("BUG-2481").state == "accepted")
        assert world.executor.main_rev == 1

    async def test_a_defect_that_is_being_accepted_says_so_until_the_flow_ends(self, world):
        """页面刷新后也要能看出哪个缺陷在接受中:读取时按内存里的接受状态算出 accepting。"""
        from fix_mate.engine.ports import AcceptResult

        release = asyncio.Event()

        class Accepter:
            async def accept(self, defect, on_progress, prefix=""):
                on_progress(3, None)
                await release.wait()
                return AcceptResult(ota="3.8.0.9999", commit="abc1234")

            async def forget(self, defect_id):
                pass

            def unavailable_reason(self):
                return None

        world.commands._accepter = Accepter()
        assert world.commands.defect("BUG-2481").accepting is None
        await world.commands.accept("BUG-2481")
        await asyncio.sleep(0)
        info = world.commands.defect("BUG-2481").accepting
        assert info is not None and info.ota is None
        assert world.commands.defect("BUG-2476").accepting is None  # 别的缺陷不受影响
        release.set()
        await world.wait_until(lambda: world.defect("BUG-2481").state == "accepted")
        assert world.commands.defect("BUG-2481").accepting is None

    async def test_the_progress_events_are_published(self, world):
        from fix_mate.engine.ports import AcceptResult

        class Accepter:
            async def accept(self, defect, on_progress, prefix=""):
                on_progress(4, None)  # 前 4 步已完成,正在打包,还没有版本号
                on_progress(5, "3.8.0.9999")
                return AcceptResult(ota="3.8.0.9999", commit="abc1234")

            async def forget(self, defect_id):
                pass

            def unavailable_reason(self):
                return None

        world.commands._accepter = Accepter()
        queue = world.bus.subscribe()
        await world.commands.accept("BUG-2481")
        await world.wait_until(lambda: world.defect("BUG-2481").state == "accepted")
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        progress = [(e.step, e.ota) for e in events if e.type == "accept-progress"]
        assert progress[:2] == [(4, None), (5, "3.8.0.9999")]

    async def test_only_reviewed_defects_can_be_accepted(self, world):
        with pytest.raises(DomainError):
            await world.commands.accept("BUG-2469")

    async def test_reject_can_keep_changes_and_trims_the_reason(self, world):
        await world.commands.reject("BUG-2481", True, "too_broad", "  范围偏大 ")
        out = world.defect("BUG-2481").outcome
        assert (out.kind, out.keep_changes, out.reason) == ("rejected", True, "范围偏大")

    async def test_pass_takes_a_category_and_the_reason_defaults_to_its_label(self, world):
        await world.commands.pass_("BUG-2481", "cannot_reproduce", "  本地试了三次都没有  ")
        out = world.defect("BUG-2481").outcome
        assert (out.kind, out.auto, out.category, out.reason) == (
            "passed",
            False,
            "cannot_reproduce",
            "本地试了三次都没有",
        )

    async def test_pass_without_a_reason_uses_the_label_of_the_category(self, world):
        await world.commands.pass_("BUG-2481", "not_code", "  ")
        out = world.defect("BUG-2481").outcome
        assert (out.category, out.reason) == ("not_code", "不是代码问题")

    async def test_a_defect_handed_to_you_can_be_passed_directly(self, world):
        assert world.defect("TST-0933").state == "paused"
        await world.commands.pass_("TST-0933", "not_code", "不用修了")
        d = world.defect("TST-0933")
        assert (d.state, d.pause, d.outcome.kind) == ("passed", None, "passed")

    async def test_a_preempted_or_queued_defect_cannot_be_passed(self, world):
        with pytest.raises(DomainError):
            await world.commands.pass_("BUG-2469", "later")  # 排队中

    @pytest.mark.parametrize("category", ["ai_unfixable", "ask_exhausted", "timeout", "nope"])
    async def test_pass_refuses_categories_only_the_system_uses(self, world, category):
        with pytest.raises(DomainError, match="原因类别"):
            await world.commands.pass_("BUG-2481", category)
        assert world.defect("BUG-2481").state == "review"

    async def test_reject_records_the_category_without_requiring_a_reason(self, world):
        await world.commands.reject("BUG-2481", False, "side_effect")
        out = world.defect("BUG-2481").outcome
        assert (out.kind, out.category, out.reason) == ("rejected", "side_effect", None)


class TestOpenReview:
    """去审核:只对待审核的缺陷,接受中不能切分支,没有打开器就说明当前不支持。"""

    class Reviewer:
        def __init__(self):
            self.opened: list[str] = []

        async def open(self, defect_id):
            self.opened.append(defect_id)

    def attach(self, world):
        reviewer = self.Reviewer()
        world.commands._reviewer = reviewer
        return reviewer

    async def test_opens_the_review_for_a_defect_waiting_for_review(self, world):
        reviewer = self.attach(world)
        await world.commands.open_review("BUG-2481")
        assert reviewer.opened == ["BUG-2481"]

    async def test_only_defects_waiting_for_review_can_be_opened(self, world):
        reviewer = self.attach(world)
        with pytest.raises(DomainError, match="只有待审核"):
            await world.commands.open_review("BUG-2455")  # 已接受
        assert reviewer.opened == []

    async def test_it_is_allowed_while_an_accept_is_running(self, world):
        """审核目录是独立的 worktree,不碰接受流程用的主工作区,所以不需要互斥。"""
        reviewer = self.attach(world)
        world.commands._accepting.add("BUG-2462")
        await world.commands.open_review("BUG-2481")
        assert reviewer.opened == ["BUG-2481"]

    async def test_without_an_opener_it_explains_the_mode_does_not_support_it(self, world):
        with pytest.raises(DomainError, match="当前模式不支持"):
            await world.commands.open_review("BUG-2481")


class TestReprocess:
    """重新处理:补充了信息后,从飞书重读最新内容,清掉上次的结论(保留会话、分支、补充、费用),重新排队。"""

    @staticmethod
    def with_feishu(world, **updates):
        """给命令层接上假飞书。飞书上的这条缺陷已经改过(比如补了描述)。"""
        from fix_mate.adapters.fakes import FakeFeishu

        inbox = [d.model_copy(update=updates if d.id == "BUG-2481" else {}) for d in world.repo.all_defects()]
        feishu = FakeFeishu(inbox)
        world.commands._feishu = feishu
        return feishu

    async def skip(self, world, defect_id="BUG-2481"):
        await world.commands.pass_(defect_id, "unclear_requirement", "描述太少")
        assert world.defect(defect_id).state == "passed"

    async def test_a_skipped_defect_is_refreshed_from_feishu_and_requeued(self, world):
        self.with_feishu(
            world, title="【Journey】pepper_path 活动入口不显示红点", description="补充:点开活动后红点没了"
        )
        await self.skip(world)
        await world.commands.reprocess("BUG-2481")
        d = world.defect("BUG-2481")
        assert d.title == "【Journey】pepper_path 活动入口不显示红点" and d.description == "补充:点开活动后红点没了"
        assert d.outcome is None and d.fix is None
        assert d.state in ("queued", "analyzing")  # 按到达顺序重新排队

    async def test_a_rejected_defect_can_be_reprocessed_too(self, world):
        self.with_feishu(world)
        await world.commands.reject("BUG-2481", False, "misread", "判断错了")
        await world.commands.reprocess("BUG-2481")
        assert world.defect("BUG-2481").outcome is None

    async def test_only_the_feishu_fields_are_overwritten(self, world):
        """处理状态和所在清单是 FixMate 的,以本地为准。"""
        self.with_feishu(world, state="accepted", id="BUG-2481")  # 飞书侧的字段里不应该有「状态」的概念
        await self.skip(world)
        in_lists = {r.id for r in world.commands.lists() if "BUG-2481" in r.defect_ids}
        await world.commands.reprocess("BUG-2481")
        assert world.defect("BUG-2481").state != "accepted"
        assert {r.id for r in world.commands.lists() if "BUG-2481" in r.defect_ids} == in_lists

    @pytest.mark.parametrize(
        "defect_id",
        ["BUG-2469", "BUG-2476", "BUG-2486", "TST-0933", "BUG-2481", "BUG-2450", "SUG-1103"],
        ids=["queued", "analyzing", "waiting_reply", "paused", "review", "rejected", "passed"],
    )
    async def test_every_state_but_accepted_can_be_reevaluated(self, world, defect_id):
        self.with_feishu(world)
        await world.commands.reprocess(defect_id)
        d = world.defect(defect_id)
        assert d.state in ("queued", "analyzing") and d.outcome is None and d.fix is None
        assert d.wait is None and d.pause is None and d.needs_recheck is None
        assert "reprocessed" in kinds(world, defect_id)

    async def test_an_accepted_defect_cannot_be_reevaluated(self, world):
        """已接受的已经 push 并打了包,不能重来。"""
        self.with_feishu(world)
        assert world.defect("BUG-2455").state == "accepted"
        with pytest.raises(DomainError, match="已接受的缺陷不能重新处理"):
            await world.commands.reprocess("BUG-2455")

    async def test_a_defect_being_accepted_cannot_be_reevaluated(self, world):
        world.commands._accepting.add("BUG-2481")
        with pytest.raises(DomainError, match="正在接受并发布"):
            await world.commands.reprocess("BUG-2481")
        assert world.defect("BUG-2481").state == "review"

    async def test_conclusions_are_cleared_from_a_review_defect(self, world):
        self.with_feishu(world)
        d = world.defect("BUG-2481")
        d.accept_error = AcceptError(step=3, message="x")
        d.rebased, d.needs_recheck = True, True
        world.repo.save_defect(d)
        world.repo.save_accept_record("BUG-2481", AcceptRecord())
        world.repo.save_fix_base("BUG-2481", "abc")
        await world.commands.reprocess("BUG-2481")
        d = world.defect("BUG-2481")
        assert (d.fix, d.accept_error, d.rebased, d.needs_recheck) == (None,) * 4
        assert world.repo.get_fix_base("BUG-2481") is None
        assert world.repo.unfinished_accepts().get("BUG-2481") is None

    async def test_information_is_kept_notes_cost_arrival_pins_and_both_sessions(self, world):
        self.with_feishu(world)
        note = await world.commands.add_note("BUG-2481", "补充一下", [])
        d = world.defect("BUG-2481")
        d.cost = 1.5
        world.repo.save_defect(d)
        before = world.defect("BUG-2481")
        world.repo.save_session_id("BUG-2481", "fix-session")
        world.repo.save_session_id("assess:BUG-2481", "assess-session")
        pins = world.pins()
        await world.commands.reprocess("BUG-2481")
        d = world.defect("BUG-2481")
        assert [n.id for n in d.notes] == [note.id] and d.cost == 1.5 and d.created_at == before.created_at
        assert world.repo.get_session_id("BUG-2481") == "fix-session"
        assert world.repo.get_session_id("assess:BUG-2481") == "assess-session"
        assert world.pins() == pins

    async def test_when_the_branch_is_gone_the_fix_session_goes_but_the_assess_session_stays(self, world):
        self.with_feishu(world)

        async def no_branch(defect_id):
            return False

        world.executor.reset = no_branch
        world.repo.save_session_id("BUG-2481", "fix-session")
        world.repo.save_session_id("assess:BUG-2481", "assess-session")
        await world.commands.reprocess("BUG-2481")
        assert world.repo.get_session_id("BUG-2481") is None
        assert world.repo.get_session_id("assess:BUG-2481") == "assess-session"

    async def test_rejecting_without_keeping_changes_drops_both_sessions_but_keeping_them_does_not(self, world):
        for defect_id, keep in (("BUG-2481", False), ("BUG-2462", True)):
            world.repo.save_session_id(defect_id, "fix-session")
            world.repo.save_session_id(f"assess:{defect_id}", "assess-session")
            await world.commands.reject(defect_id, keep, "misread", "判断错了")
            assert (world.repo.get_session_id(defect_id) is None) is (not keep)
            assert (world.repo.get_session_id(f"assess:{defect_id}") is None) is (not keep)

    async def test_a_running_defect_is_stopped_first_and_its_progress_is_not_lost(self, world):
        self.with_feishu(world)
        paused: list[str] = []
        real_pause = world.executor.pause

        async def spy(run):
            paused.append(run.defect_id)
            await real_pause(run)

        world.executor.pause = spy
        await world.commands.reprocess("BUG-2476")  # 正在处理的
        assert paused == ["BUG-2476"]
        assert world.defect("BUG-2476").state in ("queued", "analyzing")

    async def test_a_feishu_failure_leaves_a_running_defect_untouched(self, world):
        feishu = self.with_feishu(world)
        feishu.failures["fetch_one"] = RuntimeError("网络不通")
        with pytest.raises(DomainError, match="网络不通"):
            await world.commands.reprocess("BUG-2476")
        assert world.defect("BUG-2476").state == "analyzing"  # 没有被暂停

    async def test_it_queues_by_the_usual_rules_arrival_order_unless_pinned(self, empty_world):
        w = empty_world
        await arrive(w, "a", "b", "c")
        await w.advance(3)  # a 做完待审核,b 在处理
        assert (w.defect("a").state, w.defect("b").state) == ("review", "analyzing")
        await w.commands.reprocess("a")
        assert w.defect("a").state == "queued" and w.order() == ["b", "a", "c"]  # 正在处理的第一,其余按到达顺序
        await w.commands.pin_defect("c")  # 置顶的会让正在处理的 b 让位
        assert w.order() == ["c", "a", "b"] and w.pins() == ["c"]  # 让位的 b 之后按到达顺序排在 a 后面

    async def test_it_is_forced_so_it_is_not_held_back_by_the_auto_process_switch(self, empty_world):
        """用户主动点的重新处理,和「继续」一样不受自动处理总开关和每日额度限制(排队顺序仍照常规则)。"""
        w = empty_world
        await arrive(w, "a")
        await w.advance(3)
        assert w.defect("a").state == "review"
        w.settings.auto_process = False
        await w.commands.reprocess("a")
        assert w.defect("a").state == "analyzing"  # 自动处理关着也照样开始处理

    async def test_repeated_reprocess_events_fold_into_a_fresh_cycle_for_a_non_terminal_defect(self, empty_world):
        w = empty_world
        await arrive(w, "a")
        w.scheduler.recorder.arrived(w.defect("a"))
        await w.advance(3)
        await w.commands.reprocess("a")
        await w.advance(3)  # 第二轮又做到待审核
        await w.commands.reprocess("a")
        [record] = fold_events(w.repo.all_events())
        assert record.outcome == "inProgress" and record.resolved_at is None
        assert record.ready_at is None and record.assessed_at is None  # 新一轮从头记
        assert kinds(w, "a").count("reprocessed") == 2

    async def test_a_defect_that_left_the_feishu_queue_is_refused_and_left_as_it_was(self, world):
        from fix_mate.adapters.fakes import FakeFeishu

        world.commands._feishu = FakeFeishu([])  # 飞书里这条已经被改派、关闭或终止
        await self.skip(world)
        with pytest.raises(DomainError, match="已经不在你的待处理里"):
            await world.commands.reprocess("BUG-2481")
        assert world.defect("BUG-2481").state == "passed"  # 保持原状

    async def test_a_feishu_failure_is_reported_and_the_old_state_is_kept(self, world):
        """读不到最新内容时不能悄悄用旧内容重来:AI 会基于同样的信息再次跳过。"""
        feishu = self.with_feishu(world)
        feishu.failures["fetch_one"] = RuntimeError("网络不通")
        await self.skip(world)
        with pytest.raises(DomainError, match=r"读取飞书上的最新内容失败.*网络不通"):
            await world.commands.reprocess("BUG-2481")
        assert world.defect("BUG-2481").state == "passed"

    async def test_without_feishu_it_only_resets_the_local_state(self, world):
        await self.skip(world)
        before = world.defect("BUG-2481").title
        await world.commands.reprocess("BUG-2481")
        d = world.defect("BUG-2481")
        assert d.title == before and d.outcome is None

    async def test_an_unknown_defect_is_not_found(self, world):
        with pytest.raises(NotFound):
            await world.commands.reprocess("BUG-0")


class TestNotifications:
    async def test_a_new_defect_is_not_in_any_list_and_notifies(self, world):
        before = len(world.notifications())
        d = await world.commands.simulate_new_defect()
        assert not any(d.id in x.defect_ids for x in world.commands.lists())
        assert len(world.notifications()) == before + 1

    async def test_quiet_feedback_is_not_stored(self, world):
        before = len(world.notifications())
        await world.commands.pin_defect("BUG-2431")
        assert len(world.notifications()) == before

    async def test_mark_all_read(self, world):
        await world.commands.simulate_new_defect()
        await world.commands.mark_notifications_read()
        assert all(not n.unread for n in world.notifications())

    async def test_giving_way_to_a_pinned_defect_notifies_who_was_paused(self, world):
        await world.commands.process_now("BUG-2438")
        n = next(n for n in world.notifications() if n.title == "立即处理 BUG-2438")
        assert n.kind == "warn" and "BUG-2476 已暂停并保存进度" in n.body and n.defect_id == "BUG-2438"

    async def test_the_old_list_done_and_urgent_notifications_are_gone(self, world):
        await world.advance(2)
        titles = [n.title for n in world.notifications()]
        assert not any("处理完成" in t or "紧急" in t for t in titles)


class TestReset:
    async def test_reset_restores_the_seed_data(self, world):
        await world.commands.simulate_new_defect()
        await world.commands.reset()
        await world.settle()
        assert len(world.commands.defects()) == 15
        assert world.pins() == ["BUG-2476", "BUG-2469"]
        assert world.defect("BUG-2476").state == "analyzing"

    async def test_defect_that_was_processing_in_the_seed_really_runs_after_reset(self, world):
        """演示数据里有一个「处理中」的缺陷,重置后它必须真的在跑,而不是卡在原地。"""
        await world.commands.reset()
        await world.settle()
        await world.advance(2)
        assert world.defect("BUG-2476").state == "review"


class TestRecovery:
    async def test_defect_left_analyzing_by_a_crash_is_recovered(self, world):
        """进程异常退出后,数据库里有「处理中」的缺陷但没有执行器任务,重启后要能接着处理。"""
        from fix_mate.services.scheduler import Scheduler

        await world.scheduler.stop()
        d = world.defect("BUG-2476")
        assert d.state == "analyzing"  # 模拟崩溃:库里还是处理中
        fresh = Scheduler(
            world.repo,
            world.executor.__class__(interval=None, speed=1000),
            world.bus,
            world.scheduler._notifier,
            world.clock,
        )
        await fresh.start()
        recovered = world.defect("BUG-2476")
        assert recovered.state == "analyzing" and recovered.step == 1  # 被恢复,从原来的步骤继续
        await fresh.stop()


class TestPauseRacingWithCompletion:
    async def test_a_fix_that_finished_just_before_the_pause_is_not_lost(self, world):
        """暂停请求到达时,这次处理恰好已经做完(结果还在消息队列里没被处理)。

        不能把缺陷标成「已暂停」而丢掉做完的修复。
        """
        import asyncio

        await world.advance(1)  # BUG-2476 走到最后一步前
        async with world.scheduler.lock:  # 占住锁:消费协程拿不到,「完成」的消息会一直留在队列里
            world.executor.advance()
            for _ in range(10):
                await asyncio.sleep(0)  # 让执行器的任务走完并汇报结果
            await world.scheduler.pause_now(world.defect("BUG-2476"), "preempted")
            await world.scheduler.reconcile()
        await world.settle()
        assert world.defect("BUG-2476").state == "review"
        assert world.defect("BUG-2476").fix is not None
        assert world.defect("BUG-2469").state == "analyzing"  # 接着处理下一个


class TestAcceptFailure:
    """接受失败不增加状态:缺陷仍是待审核,带着「卡在哪一步」,用户再点接受会重试。"""

    def failing_accepter(self, world, fail_times):
        from fix_mate.engine.ports import AcceptFailed, AcceptResult

        class Accepter:
            calls = 0
            forgotten: ClassVar[list[str]] = []

            async def accept(self, defect, on_progress, prefix=""):
                Accepter.calls += 1
                if Accepter.calls <= fail_times:
                    raise AcceptFailed(3, "推送到远端失败:网络不通")
                return AcceptResult(ota="3.8.0.9999", commit="abc1234")

            async def forget(self, defect_id):
                Accepter.forgotten.append(defect_id)

            def unfinished(self):
                return {"BUG-2481": 4}

            def unavailable_reason(self):
                return None

        world.commands._accepter = Accepter()
        return Accepter

    async def test_a_failed_accept_keeps_the_defect_in_review_and_records_where_it_stopped(self, world):
        self.failing_accepter(world, fail_times=1)
        queue = world.bus.subscribe()
        await world.commands.accept("BUG-2481")
        await world.wait_until(lambda: world.defect("BUG-2481").accept_error is not None)

        d = world.defect("BUG-2481")
        assert d.state == "review"
        assert (d.accept_error.step, d.accept_error.message) == (3, "推送到远端失败:网络不通")
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        assert any(e.type == "accept-progress" and e.error == "推送到远端失败:网络不通" and e.step == 3 for e in events)
        assert any(n.kind == "warn" and "接受 BUG-2481 失败" in n.title for n in world.notifications())

    async def test_retrying_clears_the_error_and_accepts(self, world):
        accepter = self.failing_accepter(world, fail_times=1)
        await world.commands.accept("BUG-2481")
        await world.wait_until(lambda: world.defect("BUG-2481").accept_error is not None)

        await world.commands.accept("BUG-2481")  # 用户再点一次
        await world.wait_until(lambda: world.defect("BUG-2481").state == "accepted")
        d = world.defect("BUG-2481")
        assert d.accept_error is None and d.outcome.ota == "3.8.0.9999"
        assert accepter.forgotten == ["BUG-2481"]  # 成功后清掉了接受进度

    async def test_restart_preserves_a_saved_accept_failure(self, world):
        self.failing_accepter(world, fail_times=1)
        await world.commands.accept("BUG-2481")
        await world.wait_until(lambda: world.defect("BUG-2481").accept_error is not None)
        original = world.defect("BUG-2481").accept_error
        await world.commands.recover_accepts()
        assert world.defect("BUG-2481").accept_error == original

    async def test_unfinished_accepts_are_flagged_after_a_restart(self, world):
        self.failing_accepter(world, fail_times=0)
        await world.commands.recover_accepts()
        d = world.defect("BUG-2481")
        assert d.state == "review" and d.accept_error.step == 4
        assert "无法确认" in d.accept_error.message


class TestNotes:
    async def test_add_text_and_image_note_is_saved_and_published(self, world):
        from tests.png_samples import PNG

        note = await world.commands.add_note("BUG-2469", " 复现步骤:先登录 ", [PNG])
        d = world.defect("BUG-2469")
        assert [n.id for n in d.notes] == [note.id] and d.notes[0].text == "复现步骤:先登录"
        assert d.notes[0].images[0].name == f"{note.id}-1.png" and d.notes[0].used is False
        assert world.commands.note_image_path("BUG-2469", note.id, d.notes[0].images[0].name).read_bytes() == PNG

    @pytest.mark.parametrize(
        "defect_id",
        ["BUG-2469", "BUG-2476", "BUG-2486", "TST-0933", "BUG-2481", "BUG-2450", "SUG-1103"],
        ids=["queued", "analyzing", "waiting_reply", "paused", "review", "rejected", "passed"],
    )
    async def test_notes_can_be_added_and_deleted_in_every_state_but_accepted(self, world, defect_id):
        before = world.defect(defect_id)
        note = await world.commands.add_note(defect_id, "补充", [])
        after = world.defect(defect_id)
        assert after.state == before.state and after.step == before.step  # 只记录,不影响处理
        await world.commands.delete_note(defect_id, note.id)
        assert world.defect(defect_id).notes == []

    @staticmethod
    def spy_runs(world):
        """记录执行器被要求暂停、启动了什么:[("pause", 缺陷), ("start", 缺陷, 是否恢复)]。"""
        calls: list[tuple] = []
        real_pause, real_start = world.executor.pause, world.executor.start

        async def pause(run):
            calls.append(("pause", run.defect_id))
            await real_pause(run)

        def start(run, defect, resume, observer):
            calls.append(("start", defect.id, resume))
            real_start(run, defect, resume, observer)

        world.executor.pause, world.executor.start = pause, start
        return calls

    async def test_adding_a_note_returns_before_the_interrupt_finishes(self, world):
        """打断要等 AI 停下(最多 30 秒),添加补充不能跟着等:补充存好就返回。"""
        release = asyncio.Event()
        real_pause = world.executor.pause

        async def slow_pause(run):
            await release.wait()
            await real_pause(run)

        world.executor.pause = slow_pause
        note = await asyncio.wait_for(world.commands.add_note("BUG-2476", "补充", []), 1)
        assert [n.id for n in world.defect("BUG-2476").notes] == [note.id]
        release.set()
        await world.settle()
        assert world.defect("BUG-2476").state == "analyzing"

    async def test_a_note_on_the_running_defect_interrupts_it_and_continues_it_at_once(self, world):
        calls = self.spy_runs(world)
        before = world.defect("BUG-2476")
        assert before.state == "analyzing"
        await world.commands.add_note("BUG-2476", "补充:iOS 上才出现", [])
        await world.settle()
        assert calls == [("pause", "BUG-2476"), ("start", "BUG-2476", True)]  # 打断,然后带着进度接着做
        d = world.defect("BUG-2476")
        assert d.state == "analyzing" and d.pause is None and d.step == before.step
        assert [n.text for n in d.notes] == ["补充:iOS 上才出现"]
        assert world.pins() == ["BUG-2476", "BUG-2469"]  # 顺序没变

    async def test_it_continues_even_when_an_earlier_arrival_is_waiting_in_the_queue(self, world):
        """打断不是让位:刚重新处理的、到达更早的缺陷不能趁机排到前面去。"""
        older = make_defect("BUG-1", created_at=NOW - timedelta(days=30))
        await world.commands.add_defects([older])
        assert world.defect("BUG-2476").state == "analyzing" and world.defect("BUG-1").state == "queued"
        calls = self.spy_runs(world)
        await world.commands.add_note("BUG-2476", "补充", [])
        await world.settle()
        assert world.defect("BUG-2476").state == "analyzing" and world.defect("BUG-1").state == "queued"
        assert calls[-1] == ("start", "BUG-2476", True)

    async def test_a_note_on_a_defect_that_is_not_running_never_touches_the_executor(self, world):
        calls = self.spy_runs(world)
        for defect_id in ("BUG-2469", "BUG-2486", "TST-0933", "BUG-2481", "BUG-2450", "SUG-1103"):
            await world.commands.add_note(defect_id, "补充", [])
        assert calls == []

    async def test_a_note_interrupting_a_run_that_just_finished_keeps_the_result(self, world):
        """暂停请求到达时处理恰好做完了:结果不能丢,也不再重新开始同一个缺陷。"""
        await world.advance(1)
        run = world.scheduler._current
        world.scheduler.finished(run, Failed("x"))  # 执行器刚汇报了结果,调度器还没来得及处理
        await world.commands.add_note("BUG-2476", "补充", [])
        await world.settle()
        d = world.defect("BUG-2476")
        assert d.state == "paused" and d.pause.cause == "user" and "处理出错" in d.pause.note  # 按已有结果处理

    async def test_notes_given_to_the_ai_are_marked_used_without_touching_anything_else(self, world):
        note = await world.commands.add_note("BUG-2476", "补充", [])
        other = await world.commands.add_note("BUG-2476", "还没给 AI 的", [])
        world.scheduler.notes_used(world.scheduler._current, [note.id])
        await world.settle()
        d = world.defect("BUG-2476")
        assert [(n.id, n.used) for n in d.notes] == [(note.id, True), (other.id, False)]
        assert d.state == "analyzing"

    async def test_the_media_summary_is_written_without_touching_anything_else(self, world):
        from fix_mate.domain.models import SourceMediaInfo

        note = await world.commands.add_note("BUG-2476", "补充", [])
        world.scheduler.notes_used(world.scheduler._current, [note.id])  # 先让别的字段有变化
        await world.settle()
        before = world.defect("BUG-2476")
        info = SourceMediaInfo(images=2, videos=["a.mp4"], failed=1)
        world.scheduler.source_media_read(world.scheduler._current, info)
        await world.settle()
        d = world.defect("BUG-2476")
        assert d.source_media == info
        assert d.model_copy(update={"source_media": None}) == before.model_copy(update={"source_media": None})
        assert d.notes[0].used  # 前面写回的标记没被覆盖

        world.scheduler.source_media_read(world.scheduler._current, SourceMediaInfo())  # 飞书里已经什么都没有了
        await world.settle()
        assert world.defect("BUG-2476").source_media is None

    async def test_old_stored_defects_without_the_summary_still_load(self, world):
        from fix_mate.domain.models import Defect

        stored = world.defect("BUG-2481").to_json()
        stored.pop("sourceMedia", None)
        assert Defect.model_validate(stored).source_media is None

    async def test_accepted_defect_refuses_notes(self, world):
        with pytest.raises(DomainError, match="已接受的缺陷不能再添加"):
            await world.commands.add_note("BUG-2455", "补充", [])

    async def test_note_added_before_accept_cannot_be_deleted_after(self, world):
        note = await world.commands.add_note("BUG-2481", "x", [])
        d = world.repo.get_defect("BUG-2481")
        d.state = "accepted"
        world.repo.save_defect(d)
        with pytest.raises(DomainError, match="已接受"):
            await world.commands.delete_note("BUG-2481", note.id)

    async def test_delete_removes_image_files_and_unknown_note_is_404(self, world):
        from tests.png_samples import PNG

        note = await world.commands.add_note("BUG-2469", "", [PNG, PNG])
        store = world.commands._attachments
        assert len(store.paths("BUG-2469", note.id)) == 2
        await world.commands.delete_note("BUG-2469", note.id)
        assert store.paths("BUG-2469", note.id) == []
        with pytest.raises(NotFound):
            await world.commands.delete_note("BUG-2469", note.id)
        with pytest.raises(NotFound):
            await world.commands.add_note("NOPE-1", "x", [])

    async def test_limits_are_enforced_and_leave_nothing_behind(self, world):
        from fix_mate.services.errors import InvalidInput
        from tests.png_samples import PNG

        with pytest.raises(InvalidInput):
            await world.commands.add_note("BUG-2469", "", [])
        with pytest.raises(InvalidInput):
            await world.commands.add_note("BUG-2469", "", [PNG, b"not an image"])
        with pytest.raises(InvalidInput):
            await world.commands.add_note("BUG-2469", "", [PNG] * 6)
        assert world.defect("BUG-2469").notes == []
        for _ in range(30):
            await world.commands.add_note("BUG-2469", "x", [])
        with pytest.raises(InvalidInput, match="最多 30 条"):
            await world.commands.add_note("BUG-2469", "x", [])
        assert len(world.defect("BUG-2469").notes) == 30

    async def test_old_stored_defect_without_notes_loads_empty(self, world):
        import json

        data = world.defect("BUG-2469").to_json()
        data.pop("notes")
        from fix_mate.domain.models import Defect

        assert Defect.model_validate(json.loads(json.dumps(data))).notes == []


class TestFeishuComments:
    """详情页的飞书评论:实时读取,审核时不用再打开飞书。"""

    async def test_comments_are_read_live_and_cleaned_for_display(self, world):
        from datetime import timedelta

        from fix_mate.adapters.fakes import FakeFeishu

        feishu = FakeFeishu(me="u-me")
        world.commands._feishu = feishu
        feishu.add_reply(
            "BUG-2481", "u-li", "李晓雯", "补充:安卓 12 必现 ![](https://project.feishu.cn/goapi/x.png)", at=NOW
        )
        feishu.clock = lambda: NOW + timedelta(minutes=1)
        feishu._post("BUG-2481", "【FixMate】@张三<!-- mention:{} --> 请补充版本")  # FixMate 自己发的
        comments = await world.commands.comments("BUG-2481")
        assert [(c.author, c.text, c.own) for c in comments] == [
            ("李晓雯", "补充:安卓 12 必现 [图片]", False),  # 图片地址浏览器打不开,换成说明
            (feishu.users["u-me"], "【FixMate】@张三 请补充版本", True),  # @ 的元数据去掉
        ]

    async def test_without_feishu_or_when_it_fails_the_reason_is_explained(self, world):
        with pytest.raises(DomainError, match="还没有接入飞书"):
            await world.commands.comments("BUG-2481")
        from fix_mate.adapters.fakes import FakeFeishu

        feishu = FakeFeishu()
        feishu.failures["fetch_thread"] = RuntimeError("网络断了")
        world.commands._feishu = feishu
        with pytest.raises(DomainError, match="读取飞书评论失败:网络断了"):
            await world.commands.comments("BUG-2481")

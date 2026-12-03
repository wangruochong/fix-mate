"""用户操作的行为测试。用例对应前端 `web/src/mock/mock.test.ts`,同一份行为在后端要同样成立。"""

from typing import ClassVar

import pytest

from fix_mate.services.errors import DomainError, NotFound


class TestAiProgress:
    async def test_defect_that_finishes_moves_to_review_and_next_one_starts(self, world):
        assert world.defect("BUG-2476").state == "analyzing"
        await world.advance(2)
        assert world.defect("BUG-2476").state == "review"
        assert world.defect("BUG-2469").state == "analyzing"
        assert world.defect("BUG-2469").step == 0

    async def test_fix_is_flagged_for_recheck_when_list_has_other_reviews(self, world):
        await world.advance(2)
        assert world.defect("BUG-2476").needs_recheck is True
        assert world.defect("BUG-2476").cached is not None

    async def test_step_is_reported_when_a_step_starts(self, world):
        assert world.defect("BUG-2469").state == "queued"
        await world.advance(2)  # 2476 走完
        await world.advance(1)
        assert world.defect("BUG-2469").step == 1

    async def test_suggestions_are_skipped_automatically(self, world):
        await world.commands.set_urgent("SUG-1120", "front")
        await world.advance(1)
        d = world.defect("SUG-1120")
        assert d.state == "passed"
        assert d.outcome.kind == "passed" and d.outcome.auto is True


class TestSkipBeforeRunning:
    """导入时就发现处理不了的缺陷(比如缺少所属项目):轮到它时直接跳过并写明原因,不交给 AI,也不堵住队列。"""

    REASON = "缺少所属项目信息:没有关联需求。无法确定用哪个 Jenkins job 打包,已自动跳过。"

    async def test_it_is_skipped_with_its_reason_and_the_next_one_runs(self, world):
        from tests.conftest import make_defect

        no_project = make_defect("BUG-9001", skip_reason=self.REASON)
        fine = make_defect("BUG-9002", project="TP1")
        await world.commands.add_defects([no_project, fine])
        list_id = await world.commands.create_list("新来的", ["BUG-9001", "BUG-9002"])
        await world.commands.prioritize_list(list_id)
        await world.settle()

        skipped = world.defect("BUG-9001")
        assert skipped.state == "passed"
        assert skipped.outcome.kind == "passed" and skipped.outcome.auto is True
        assert skipped.outcome.reason == self.REASON  # 原因原样写在缺陷上
        assert world.defect("BUG-9002").state == "analyzing"  # 没有堵住队列:下一个已经开始

    async def test_the_ai_never_sees_it(self, world):
        from tests.conftest import make_defect

        received: list[str] = []
        real_start = world.executor.start
        world.executor.start = lambda run, defect, *rest: (received.append(defect.id), real_start(run, defect, *rest))[
            1
        ]

        await world.commands.add_defects([make_defect("BUG-9001", skip_reason=self.REASON)])
        list_id = await world.commands.create_list("新来的", ["BUG-9001"])
        await world.commands.prioritize_list(list_id)
        await world.settle()
        assert "BUG-9001" not in received  # 执行器从来没有收到过它

        await world.commands.add_defects([make_defect("BUG-9002", project="TP1")])  # 对照:正常的缺陷照常交给执行器
        list_id = await world.commands.create_list("正常的", ["BUG-9002"])
        await world.commands.prioritize_list(list_id)
        await world.settle()
        assert "BUG-9002" in received

    async def test_the_user_is_told_why(self, world):
        from tests.conftest import make_defect

        await world.commands.add_defects([make_defect("BUG-9001", skip_reason=self.REASON)])
        list_id = await world.commands.create_list("新来的", ["BUG-9001"])
        await world.commands.prioritize_list(list_id)
        await world.settle()
        assert any(n.title == "已跳过 BUG-9001" and self.REASON in n.body for n in world.notifications())

    async def test_a_list_of_only_unprocessable_defects_finishes(self, world):
        from tests.conftest import make_defect

        await world.commands.add_defects([make_defect(f"BUG-90{i}", skip_reason=self.REASON) for i in range(3)])
        list_id = await world.commands.create_list("都不能处理", ["BUG-900", "BUG-901", "BUG-902"])
        await world.commands.prioritize_list(list_id)
        await world.settle()
        assert all(world.defect(f"BUG-90{i}").state == "passed" for i in range(3))
        assert world.list_state(list_id) == "done"


class TestUrgent:
    async def test_front_interrupts_the_running_defect(self, world):
        await world.commands.set_urgent("BUG-2438", "front")
        await world.settle()
        assert world.defect("BUG-2438").state == "analyzing"
        paused = world.defect("BUG-2476")
        assert paused.state == "paused" and paused.pause.cause == "preempted"
        assert world.list_state("L-URGENT") == "running"
        assert world.list_state("L-0001") == "queued"

    async def test_interrupted_defect_resumes_from_its_step_after_urgent_is_done(self, world):
        await world.commands.set_urgent("BUG-2438", "front")
        await world.advance(3)
        assert world.defect("BUG-2438").state == "review"
        resumed = world.defect("BUG-2476")
        assert resumed.state == "analyzing" and resumed.step == 1
        assert resumed.rebased is None
        assert world.list_state("L-0001") == "running"

    async def test_resumed_defect_syncs_main_when_main_changed_meanwhile(self, world):
        await world.commands.set_urgent("BUG-2438", "front")
        await world.advance(3)
        await world.commands.set_urgent("BUG-2420", "front")
        await world.commands.accept("BUG-2438")
        await world.wait_until(lambda: world.defect("BUG-2438").state == "accepted")
        assert world.executor.main_rev == 1
        await world.advance(3)
        assert world.defect("BUG-2476").state == "analyzing"
        assert world.defect("BUG-2476").rebased is True

    async def test_back_does_not_interrupt_the_current_urgent_defect(self, world):
        await world.commands.set_urgent("BUG-2438", "front")
        await world.commands.set_urgent("BUG-2420", "back")
        await world.settle()
        assert world.defect("BUG-2438").state == "analyzing"
        assert world.defect("BUG-2420").state == "queued"

    async def test_finished_defects_cannot_be_made_urgent(self, world):
        with pytest.raises(DomainError):
            await world.commands.set_urgent("BUG-2455", "front")


class TestListQueue:
    async def test_pausing_a_list_saves_progress_and_resuming_continues(self, world):
        await world.commands.pause_list("L-0001")
        paused = world.defect("BUG-2476")
        assert paused.state == "paused" and paused.pause.cause == "user"
        assert world.list_state("L-0001") == "pending"
        await world.commands.start_list("L-0001")
        await world.settle()
        assert world.list_state("L-0001") == "running"
        assert world.defect("BUG-2476").state == "analyzing"

    async def test_starting_a_list_queues_it_without_interrupting_the_running_one(self, world):
        await world.commands.start_list("L-0002")
        assert world.list_state("L-0002") == "queued"
        assert world.list_state("L-0001") == "running"
        assert world.defect("BUG-2476").state == "analyzing"

    async def test_prioritize_moves_a_list_to_the_front(self, world):
        await world.commands.start_list("L-0002")
        await world.commands.prioritize_list("L-0002")
        await world.settle()
        assert world.list_state("L-0002") == "running"
        assert world.list_state("L-0001") == "queued"
        paused = world.defect("BUG-2476")
        assert paused.state == "paused" and paused.pause.cause == "preempted"
        assert world.defect("TST-0933").state == "analyzing"

    async def test_prioritize_on_a_pending_list_starts_and_jumps_the_queue(self, world):
        await world.commands.prioritize_list("L-0004")
        await world.settle()
        assert world.list_state("L-0004") == "running"
        assert world.list_state("L-0001") == "queued"

    async def test_done_list_restarts_when_a_new_undone_defect_is_added(self, world):
        await world.commands.add_to_list("L-0003", "BUG-2431")
        assert world.list_state("L-0003") == "queued"

    async def test_create_update_and_delete_a_list(self, world):
        list_id = await world.commands.create_list(" 新清单 ", ["BUG-2431"])
        created = next(x for x in world.commands.lists() if x.id == list_id)
        assert created.name == "新清单" and created.state == "pending"
        await world.commands.update_list(list_id, "改名", ["BUG-2431", "BUG-2420"])
        assert next(x for x in world.commands.lists() if x.id == list_id).defect_ids == ["BUG-2431", "BUG-2420"]
        await world.commands.delete_list(list_id)
        assert all(x.id != list_id for x in world.commands.lists())

    async def test_urgent_list_cannot_be_edited_or_deleted(self, world):
        with pytest.raises(DomainError, match="紧急清单不能删除"):
            await world.commands.delete_list("L-URGENT")
        with pytest.raises(DomainError, match="紧急清单不能编辑"):
            await world.commands.update_list("L-URGENT", "x", [])

    async def test_list_name_is_required(self, world):
        with pytest.raises(DomainError, match="请先给清单起个名字"):
            await world.commands.create_list("   ", [])

    async def test_deleting_the_running_list_pauses_its_defect(self, world):
        await world.commands.delete_list("L-0001")
        assert world.defect("BUG-2476").state == "paused"

    async def test_removing_the_running_defect_from_its_list_pauses_it_for_the_user(self, world):
        await world.commands.remove_from_list("L-0001", "BUG-2476")
        paused = world.defect("BUG-2476")
        assert paused.state == "paused" and paused.pause.cause == "user"
        # 清单里的下一个缺陷接着处理
        assert world.defect("BUG-2469").state == "analyzing"

    async def test_unknown_ids_are_reported(self, world):
        with pytest.raises(NotFound):
            await world.commands.start_list("L-9999")
        with pytest.raises(NotFound):
            await world.commands.add_to_list("L-0001", "NOPE")


class TestPauseAndResumeDefect:
    async def test_pausing_a_defect_pauses_its_running_list(self, world):
        await world.commands.pause_defect("BUG-2476")
        assert world.defect("BUG-2476").state == "paused"
        assert world.list_state("L-0001") == "pending"

    async def test_resuming_starts_the_list_again(self, world):
        await world.commands.pause_defect("BUG-2476")
        await world.commands.resume_defect("BUG-2476")
        await world.settle()
        assert world.defect("BUG-2476").state == "analyzing"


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

    async def test_only_reviewed_defects_can_be_accepted(self, world):
        with pytest.raises(DomainError):
            await world.commands.accept("BUG-2469")

    async def test_recheck_clears_the_flag_and_records_the_result(self, world):
        await world.commands.recheck("BUG-2462")
        assert world.defect("BUG-2462").rechecking is True
        await world.wait_until(lambda: not world.defect("BUG-2462").rechecking)
        d = world.defect("BUG-2462")
        assert d.needs_recheck is False
        assert d.fix.recheck and d.fix.conflicts == []

    async def test_recheck_without_a_new_commit_keeps_the_real_commit(self, world):
        """真实引擎下复核不能把真实的提交号换成别的。"""
        from fix_mate.engine.stub import PlaceholderRechecker

        world.commands._rechecker = PlaceholderRechecker(speed=1000)
        before = world.defect("BUG-2462").fix.commit
        await world.commands.recheck("BUG-2462")
        await world.wait_until(lambda: not world.defect("BUG-2462").rechecking)
        assert world.defect("BUG-2462").fix.commit == before
        assert world.defect("BUG-2462").needs_recheck is False

    async def test_reject_can_keep_changes_and_trims_the_reason(self, world):
        await world.commands.reject("BUG-2481", True, "  范围偏大 ")
        out = world.defect("BUG-2481").outcome
        assert (out.kind, out.keep_changes, out.reason) == ("rejected", True, "范围偏大")

    async def test_pass_requires_a_reason(self, world):
        with pytest.raises(DomainError, match="必须写原因"):
            await world.commands.pass_("BUG-2481", "  ")
        await world.commands.pass_("BUG-2481", "无法复现")
        assert world.defect("BUG-2481").outcome.reason == "无法复现"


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
    """重新处理:提交缺陷的人补充了信息后,从飞书重读最新内容,清掉上次的结论,重新排队。"""

    @staticmethod
    def with_feishu(world, **updates):
        """给命令层接上假飞书。飞书上的这条缺陷已经改过(比如补了描述)。"""
        from fix_mate.adapters.fakes import FakeFeishu

        latest = world.defect("BUG-2481").model_copy(update=updates)
        feishu = FakeFeishu([latest])
        world.commands._feishu = feishu
        return feishu

    async def skip(self, world, defect_id="BUG-2481"):
        await world.commands.pass_(defect_id, "描述太少")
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
        assert d.state in ("queued", "analyzing")  # 它仍在清单里,清单在处理时会立刻轮到它

    async def test_a_rejected_defect_can_be_reprocessed_too(self, world):
        self.with_feishu(world)
        await world.commands.reject("BUG-2481", False, "判断错了")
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

    @pytest.mark.parametrize("state", ["review", "analyzing", "queued"])
    async def test_only_skipped_or_rejected_defects_can_be_reprocessed(self, world, state):
        self.with_feishu(world)
        d = world.defect("BUG-2481")
        d.state = state
        world.repo.save_defect(d)
        with pytest.raises(DomainError, match="只有已跳过或已拒绝"):
            await world.commands.reprocess("BUG-2481")

    async def test_an_accepted_defect_cannot_be_reprocessed(self, world):
        """已接受的已经 push 并打了包,不能重来。"""
        self.with_feishu(world)
        assert world.defect("BUG-2455").state == "accepted"
        with pytest.raises(DomainError, match="只有已跳过或已拒绝"):
            await world.commands.reprocess("BUG-2455")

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
        await world.commands.pause_list("L-0001")
        assert len(world.notifications()) == before

    async def test_mark_all_read(self, world):
        await world.commands.simulate_new_defect()
        await world.commands.mark_notifications_read()
        assert all(not n.unread for n in world.notifications())

    async def test_finishing_the_urgent_queue_notifies_and_the_list_resumes_quietly(self, world):
        await world.commands.set_urgent("BUG-2438", "front")
        await world.advance(3)
        titles = [n.title for n in world.notifications()]
        assert "紧急处理中" in titles
        assert "紧急缺陷已处理完" in titles


class TestReset:
    async def test_reset_restores_the_seed_data(self, world):
        await world.commands.simulate_new_defect()
        await world.commands.reset()
        await world.settle()
        assert len(world.commands.defects()) == 13
        assert world.list_state("L-0001") == "running"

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
        fresh = Scheduler(world.repo, world.executor.__class__(interval=None, speed=1000), world.bus,
                          world.scheduler._notifier, lambda: d.created_at)  # fmt: skip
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
            await world.scheduler.pause_now(world.defect("BUG-2476"), "user")
            await world.scheduler.reconcile()
        await world.settle()
        assert world.defect("BUG-2476").state == "review"
        assert world.defect("BUG-2476").fix is not None
        assert world.defect("BUG-2469").state == "analyzing"  # 接着处理清单里的下一个


class TestUserPausedDefects:
    async def test_starting_the_list_again_continues_the_defects_the_user_paused(self, world):
        """TST-0933 是用户手动暂停的,点清单的「继续处理」要真的接着做它。"""
        await world.commands.start_list("L-0002")
        assert world.list_state("L-0002") == "queued"
        await world.commands.prioritize_list("L-0002")
        await world.settle()
        assert world.defect("TST-0933").state == "analyzing"

    async def test_resuming_a_single_defect_continues_it(self, world):
        await world.commands.resume_defect("TST-0933")
        await world.commands.prioritize_list("L-0002")
        await world.settle()
        assert world.defect("TST-0933").state == "analyzing"
        assert world.defect("TST-0933").pause is None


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

    async def test_unfinished_accepts_are_flagged_after_a_restart(self, world):
        self.failing_accepter(world, fail_times=0)
        await world.commands.recover_accepts()
        d = world.defect("BUG-2481")
        assert d.state == "review" and d.accept_error.step == 4
        assert "无法确认" in d.accept_error.message

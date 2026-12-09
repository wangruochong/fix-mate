"""飞书侧的变化:缺陷还在 FixMate 里时,有人在飞书上改了它、把它拿走了,或者重新打开了它。

规则见 `services/feishu_sync.py` 和设计文档「飞书侧的变化」。用脚本化的执行器和假飞书,整条链路都是确定的。
"""

from datetime import timedelta

import pytest

from fix_mate.adapters.fakes import FakeFeishu
from fix_mate.domain.models import Accepted, DefectNote, Passed, Rejected, ToastEvent
from fix_mate.engine.ports import Failed, NeedsInfo
from fix_mate.engine.stub import StubExecutor
from fix_mate.services.feishu_sync import FeishuSync
from fix_mate.services.poller import FeishuPoller
from tests.conftest import NOW, build_world, make_defect
from tests.test_asker import ScriptedRunner

GONE = "已被 张三 解决(状态 RESOLVED)"


@pytest.fixture
async def sw():
    """脚本化执行器(开始处理就立刻给出结果)+ 假飞书,命令层接了飞书。"""
    feishu = FakeFeishu(me="u-me")
    async for w in build_world(seed=False, runner=ScriptedRunner(), feishu=feishu, commands_feishu=True):
        feishu.clock = w.clock
        yield w


@pytest.fixture
async def mw():
    """手动节奏的执行器:处理中的缺陷一直停在「AI 处理中」,直到手动前进。"""
    feishu = FakeFeishu(me="u-me")
    async for w in build_world(
        seed=False, runner=StubExecutor(interval=None, speed=1000, seed=1), feishu=feishu, commands_feishu=True
    ):
        feishu.clock = w.clock
        yield w


class StatusSpy:
    """记下每次 fetch_status 问的是谁。"""

    def __init__(self, feishu: FakeFeishu):
        self.asked: list[str] = []
        original = feishu.fetch_status

        async def spy(defect_id):
            self.asked.append(defect_id)
            return await original(defect_id)

        feishu.fetch_status = spy  # type: ignore[method-assign]


async def sync(w) -> int:
    """轮询一次:拉取完整的待处理,交给命令层同步。"""
    added = await w.commands.sync_from_feishu(await w.feishu.fetch_assigned())
    await w.settle()
    return added


async def arrive(w, defect_id="BUG-1", **kw) -> None:
    """飞书上来了一个缺陷:进收件箱,轮询导入,并等它处理到结果。"""
    kw = {"creator_key": "u-wang", "creator_name": "王梅", "title": "红点不显示", "description": "原来的描述", **kw}
    w.feishu.inbox.append(make_defect(defect_id, created_at=NOW + timedelta(minutes=len(w.repo.all_defects())), **kw))
    await sync(w)


def edit(w, defect_id="BUG-1", **changes) -> None:
    """飞书上有人改了缺陷:改收件箱里的那份。"""
    d = next(d for d in w.feishu.inbox if d.id == defect_id)
    for k, v in changes.items():
        setattr(d, k, v)


def toasts(queue) -> list[ToastEvent]:
    found = []
    while not queue.empty():
        event = queue.get_nowait()
        if isinstance(event, ToastEvent):
            found.append(event)
    return found


def events(w, kind, defect_id="BUG-1"):
    return [e for e in w.repo.all_events() if e.kind == kind and e.defect_id == defect_id]


class TestContentEdits:
    async def test_a_queued_defect_just_gets_the_new_content_silently(self, sw):
        sw.settings.auto_process = False  # 一直排队中
        await arrive(sw)
        assert sw.defect("BUG-1").state == "queued"
        queue = sw.bus.subscribe()
        edit(sw, title="红点偶现不显示", description="新的描述")
        await sync(sw)
        d = sw.defect("BUG-1")
        assert (d.title, d.description, d.state) == ("红点偶现不显示", "新的描述", "queued")
        assert d.source_changed is None
        assert toasts(queue) == []

    async def test_a_defect_with_a_conclusion_is_flagged_and_the_user_is_told_quietly(self, sw):
        await arrive(sw)
        assert sw.defect("BUG-1").state == "review"
        queue = sw.bus.subscribe()
        edit(sw, description="新的描述")
        await sync(sw)
        d = sw.defect("BUG-1")
        assert d.description == "新的描述" and d.source_changed is True
        assert d.state == "review" and d.fix is not None  # 不自动重新评估:方案原样保留
        assert events(sw, "reprocessed") == [] and sw.executor.started == ["BUG-1"]
        [t] = toasts(queue)
        assert (t.kind, t.quiet, t.system, t.defect_id) == ("warn", True, None, "BUG-1")
        assert t.title == "飞书上更新了 BUG-1 的内容" and "重新评估" in t.body and "描述" in t.body
        assert all("飞书上更新了" not in n.title for n in sw.notifications())  # 安静:不进通知列表

    @pytest.mark.parametrize("field", ["title", "description", "requirement", "type"])
    async def test_each_content_field_sets_the_flag(self, sw, field):
        await arrive(sw)
        edit(sw, **{field: "建议" if field == "type" else "改过了"})
        await sync(sw)
        assert sw.defect("BUG-1").source_changed is True

    async def test_priority_and_version_changes_are_synced_without_a_flag(self, sw):
        await arrive(sw)
        queue = sw.bus.subscribe()
        edit(sw, priority="Blocker", version="v9", project="TP1")
        await sync(sw)
        d = sw.defect("BUG-1")
        assert (d.priority, d.version, d.project) == ("Blocker", "v9", "TP1")
        assert d.source_changed is None and toasts(queue) == []

    @pytest.mark.parametrize("how", ["passed", "paused", "waiting", "review"])
    async def test_flagged_in_every_state_that_has_a_conclusion_or_progress(self, sw, how):
        if how == "paused":
            sw.executor.script["BUG-1"] = [Failed("boom")]
        elif how == "waiting":
            sw.executor.script["BUG-1"] = [NeedsInfo(["哪个页面?"])]
        await arrive(sw)
        if how == "passed":
            await sw.commands.pass_("BUG-1", "later")
        edit(sw, title="改过了")
        await sync(sw)
        d = sw.defect("BUG-1")
        assert d.title == "改过了" and d.source_changed is True
        if how == "passed":
            assert isinstance(d.outcome, Passed) and d.state == "passed"  # 结果不动

    async def test_a_defect_in_progress_is_flagged_but_keeps_running(self, mw):
        await arrive(mw)
        assert mw.defect("BUG-1").state == "analyzing"
        edit(mw, title="改过了")
        await sync(mw)
        d = mw.defect("BUG-1")
        assert d.title == "改过了" and d.source_changed is True and d.state == "analyzing"

    async def test_nothing_changed_nothing_is_saved_or_flagged(self, sw):
        await arrive(sw)
        before = sw.defect("BUG-1")
        queue = sw.bus.subscribe()
        await sync(sw)
        assert sw.defect("BUG-1") == before and toasts(queue) == []

    async def test_local_things_are_never_touched_by_a_sync(self, sw):
        await arrive(sw)
        sw.repo.save_defect(
            sw.defect("BUG-1").model_copy(update={"notes": [DefectNote(id="n1", text="我的补充", created_at=NOW)]})
        )
        edit(sw, title="改过了")
        await sync(sw)
        d = sw.defect("BUG-1")
        assert [n.text for n in d.notes] == ["我的补充"] and d.cost == sw.defect("BUG-1").cost and d.fix is not None

    async def test_reprocess_clears_the_flag_and_takes_the_new_content(self, sw):
        await arrive(sw)
        edit(sw, title="改过了")
        await sync(sw)
        assert sw.defect("BUG-1").source_changed is True
        await sw.commands.reprocess("BUG-1")
        await sw.settle()
        d = sw.defect("BUG-1")
        assert d.source_changed is None and d.title == "改过了"

    async def test_an_old_stored_defect_without_the_field_still_loads(self, sw):
        """旧数据里没有 source_changed:读出来是 None,JSON 里也没有这个字段。"""
        from fix_mate.domain.models import Defect

        raw = make_defect("BUG-1").to_json()
        assert "sourceChanged" not in raw
        assert Defect.model_validate(raw).source_changed is None
        assert Defect.model_validate({**raw, "sourceChanged": True}).to_json()["sourceChanged"] is True


class TestGone:
    @pytest.fixture
    def spy(self, sw):
        return StatusSpy(sw.feishu)

    async def gone(self, w, defect_id="BUG-1", reason=GONE):
        w.feishu.gone[defect_id] = reason
        await sync(w)

    @pytest.mark.parametrize("how", ["queued", "paused", "waiting", "review"])
    async def test_a_defect_that_left_my_view_is_skipped_with_an_explanation(self, sw, how):
        if how == "queued":
            sw.settings.auto_process = False
        elif how == "paused":
            sw.executor.script["BUG-1"] = [Failed("boom")]
        elif how == "waiting":
            sw.executor.script["BUG-1"] = [NeedsInfo(["哪个页面?"])]
        await arrive(sw)
        expected = {"queued": "queued", "paused": "paused", "waiting": "waiting_reply", "review": "review"}[how]
        assert sw.defect("BUG-1").state == expected
        sw.repo.add_pin("BUG-1")
        sw.repo.save_defect(
            sw.defect("BUG-1").model_copy(update={"notes": [DefectNote(id="n1", text="我的补充", created_at=NOW)]})
        )
        sw.repo.save_session_id("BUG-1", "s-fix")
        sw.repo.save_session_id("assess:BUG-1", "s-assess")
        sw.repo.save_fix_base("BUG-1", "abc")
        await self.gone(sw)

        d = sw.defect("BUG-1")
        assert d.state == "passed" and d.step is None and d.pause is None and d.fix is None
        assert isinstance(d.outcome, Passed) and (d.outcome.auto, d.outcome.category) == (True, "gone")
        assert d.outcome.reason == (
            f"飞书里这条缺陷已不在你的待处理里:{GONE}。已自动跳过。如果它回到你手上,可以点「重新评估」。"
        )
        assert [n.text for n in d.notes] == ["我的补充"]  # 补充信息保留
        assert sw.repo.get_session_id("BUG-1") is None and sw.repo.get_session_id("assess:BUG-1") is None
        assert sw.repo.get_fix_base("BUG-1") is None
        assert sw.pins() == []
        [e] = events(sw, "resolved")
        assert e.data == {"outcome": "passed", "category": "gone"}
        [n] = [n for n in sw.notifications() if n.defect_id == "BUG-1" and n.kind == "skip"]
        assert n.title == "BUG-1 已不在你的待处理里,已自动跳过" and n.body == GONE

    async def test_an_analyzing_defect_is_stopped_first(self, mw):
        await arrive(mw)
        assert mw.defect("BUG-1").state == "analyzing"
        mw.feishu.gone["BUG-1"] = "已关闭"
        await sync(mw)
        d = mw.defect("BUG-1")
        assert d.state == "passed" and d.outcome.category == "gone"  # type: ignore[union-attr]
        assert "已关闭" in d.outcome.reason  # type: ignore[union-attr]
        assert mw.scheduler._current is None  # 执行器里没有任务了
        # 空出来的执行者会轮到下一个缺陷
        await arrive(mw, "BUG-2")
        assert mw.defect("BUG-2").state == "analyzing"

    async def test_only_the_missing_ones_are_looked_up(self, sw, spy):
        await arrive(sw, "BUG-1")
        await arrive(sw, "BUG-2")
        await sync(sw)
        assert spy.asked == []  # 都在列表里:一次都不读
        sw.feishu.gone["BUG-2"] = GONE
        await sync(sw)
        assert spy.asked == ["BUG-2"]
        assert sw.defect("BUG-1").state == "review" and sw.defect("BUG-2").state == "passed"

    async def test_a_failed_status_lookup_does_nothing_this_round(self, sw):
        await arrive(sw)
        sw.feishu.gone["BUG-1"] = GONE
        sw.feishu.failures["fetch_status"] = RuntimeError("网络不通")
        await sync(sw)
        assert sw.defect("BUG-1").state == "review"
        del sw.feishu.failures["fetch_status"]  # 恢复后下一轮就处理了
        await sync(sw)
        assert sw.defect("BUG-1").state == "passed"

    async def test_still_active_means_a_listing_glitch_and_nothing_happens(self, sw, spy):
        await arrive(sw)
        sw.feishu.inbox.clear()  # 列表里没有它,但单独查还在我的待处理里
        await sync(sw)
        assert spy.asked == ["BUG-1"] and sw.defect("BUG-1").state == "review"

    async def test_finished_defects_are_never_touched_and_never_looked_up(self, sw, spy):
        for i in ("BUG-1", "BUG-2", "BUG-3"):
            await arrive(sw, i)
        await sw.commands.pass_("BUG-1", "later")
        await sw.commands.reject("BUG-2", False, "style")
        sw.repo.save_defect(
            sw.defect("BUG-3").model_copy(update={"state": "accepted", "outcome": Accepted(ota="1", commit="c")})
        )
        for i in ("BUG-1", "BUG-2", "BUG-3"):
            sw.feishu.gone[i] = GONE
        await sync(sw)
        assert spy.asked == []
        assert [sw.defect(i).state for i in ("BUG-1", "BUG-2", "BUG-3")] == ["passed", "rejected", "accepted"]
        assert isinstance(sw.defect("BUG-2").outcome, Rejected)
        assert sw.defect("BUG-1").outcome.category == "later"  # type: ignore[union-attr]

    async def test_a_defect_being_accepted_is_left_alone(self, sw, spy):
        await arrive(sw)
        sw.commands._accepting.add("BUG-1")  # 接受流程在 push、打包、回写飞书
        sw.feishu.gone["BUG-1"] = GONE
        await sync(sw)
        assert spy.asked == [] and sw.defect("BUG-1").state == "review"

    async def test_a_defect_whose_accept_already_started_is_not_thrown_away(self, sw):
        from fix_mate.domain.models import AcceptRecord

        await arrive(sw)
        sw.repo.save_accept_record("BUG-1", AcceptRecord(done=3))  # 上次接受做了三步就失败了(可能已经 push)
        await self.gone(sw)
        assert sw.defect("BUG-1").state == "review"

    async def test_a_failed_fetch_assigned_never_skips_anything(self, sw):
        await arrive(sw)
        sw.feishu.gone["BUG-1"] = GONE
        sw.feishu.failures["fetch_assigned"] = RuntimeError("网络不通")
        poller = FeishuPoller(sw.feishu, sw.commands, 60)
        with pytest.raises(RuntimeError):
            await poller.poll_once()
        assert sw.defect("BUG-1").state == "review"

    async def test_the_poller_applies_it(self, sw):
        await arrive(sw)
        sw.feishu.gone["BUG-1"] = GONE
        assert await FeishuPoller(sw.feishu, sw.commands, 60).poll_once() == 0  # 返回的仍是新增的个数
        assert sw.defect("BUG-1").state == "passed"

    async def test_the_defects_not_in_the_fake_list_are_not_gone_by_default(self, world):
        """演示数据里的缺陷不在假飞书的列表里,但假飞书默认说它们还在待处理里:不能被当成已经不在了。"""
        feishu = FakeFeishu()
        world.commands._sync = FeishuSync(
            world.repo, world.scheduler, feishu, world.scheduler._notifier, world.bus, set
        )
        before = {d.id: d.state for d in world.repo.all_defects()}
        await world.commands.sync_from_feishu(await feishu.fetch_assigned())
        assert {d.id: d.state for d in world.repo.all_defects()} == before


class TestStatus:
    """假飞书的 fetch_status:默认还在待处理里;手动模拟已不在;自己接受过的是已解决。"""

    async def test_default_gone_and_resolved(self):
        feishu = FakeFeishu()
        assert (await feishu.fetch_status("BUG-1")).active is True
        feishu.gone["BUG-1"] = "已被 李四 解决"
        s = await feishu.fetch_status("BUG-1")
        assert s.active is False and s.reason() == "已被 李四 解决"
        await feishu.mark_resolved("BUG-2")
        s = await feishu.fetch_status("BUG-2")
        assert (s.active, s.status) == (False, "RESOLVED")


class TestReopened:
    async def accepted(self, w, defect_id="BUG-1"):
        """一个已经接受、留着各种进度痕迹的缺陷;飞书上把它标成已解决(和真实的接受流程一样)。"""
        await arrive(w, defect_id)
        d = w.defect(defect_id)
        w.repo.save_defect(
            d.model_copy(
                update={
                    "state": "accepted",
                    "outcome": Accepted(ota="3.8.0.1", commit="abc"),
                    "cost": 0.5,
                    "notes": [DefectNote(id="n1", text="我的补充", created_at=NOW)],
                    "source_changed": True,
                }
            )
        )
        w.repo.save_session_id(defect_id, "s-fix")
        w.repo.save_session_id(f"assess:{defect_id}", "s-assess")
        w.repo.save_fix_base(defect_id, "abc")
        await w.feishu.mark_resolved(defect_id)
        return w.defect(defect_id)

    async def test_nothing_happens_while_it_is_resolved_even_if_the_listing_still_shows_it(self, sw):
        """刚接受完,飞书的查询可能还短暂地返回它:状态是 RESOLVED,不是被重新打开。"""
        d = await self.accepted(sw)
        await sw.commands.sync_from_feishu([d.model_copy()])  # 列表里还有它
        await sw.settle()
        assert sw.defect("BUG-1").state == "accepted" and events(sw, "reopened") == []

    async def test_reopening_starts_a_fresh_round(self, sw):
        d = await self.accepted(sw)
        sw.feishu.reopen(d)
        edit(sw, title="重新打开后改了标题")  # 重新打开时顺带改过的内容也跟着同步
        queue = sw.bus.subscribe()
        await sync(sw)

        new = sw.defect("BUG-1")
        assert new.state == "review"  # 重新排队后立刻又处理出了新的方案
        assert new.outcome is None and new.title == "重新打开后改了标题" and new.source_changed is None
        assert new.fix is not None and new.accept_error is None and new.wait is None
        assert new.cost == 0.5 and [n.text for n in new.notes] == ["我的补充"] and new.created_at == d.created_at
        assert sw.repo.get_session_id("BUG-1") is None and sw.repo.get_session_id("assess:BUG-1") is None
        assert sw.repo.get_fix_base("BUG-1") is None and sw.repo.get_accept_record("BUG-1").done == 0
        assert len(events(sw, "reopened")) == 1
        [n] = [n for n in sw.notifications() if n.title.startswith("已接受的")]
        assert n.title == "已接受的 BUG-1 被重新打开" and n.body == "已重新排队"
        assert any(t.defect_id == "BUG-1" for t in toasts(queue))

    async def test_the_new_round_is_queued_with_the_normal_rules(self, sw):
        d = await self.accepted(sw)
        sw.settings.auto_process = False
        sw.feishu.reopen(d)
        await sync(sw)
        new = sw.defect("BUG-1")
        assert new.state == "queued" and new.outcome is None and new.step is None
        assert "BUG-1" not in sw.repo.forced_ids()  # 不强制处理:受自动处理开关和额度限制

    async def test_a_failed_status_lookup_leaves_it_accepted(self, sw):
        d = await self.accepted(sw)
        sw.feishu.reopen(d)
        sw.feishu.failures["fetch_status"] = RuntimeError("网络不通")
        await sync(sw)
        assert sw.defect("BUG-1").state == "accepted"

    async def test_the_reopened_event_restarts_the_stats_round(self, sw):
        from fix_mate.services.stats import fold_events

        d = await self.accepted(sw)
        sw.scheduler.recorder.resolved("BUG-1", d.outcome)  # type: ignore[arg-type]
        sw.feishu.reopen(d)
        await sync(sw)
        [r] = [r for r in fold_events(sw.repo.all_events()) if r.id == "BUG-1"]
        assert r.arrived_at == int(NOW.timestamp() * 1000) and r.resolved_at is None


async def test_forgetting_changes_also_forgets_what_was_resolved(tmp_path):
    """演示数据重置后又会灌入同样编号的缺陷:它们在假飞书上不能还是「已解决」,否则会被当成已不在待处理里。"""
    from fix_mate.adapters.fakes import FakeFeishu

    feishu = FakeFeishu()
    await feishu.mark_resolved("BUG-1")
    assert (await feishu.fetch_status("BUG-1")).active is False
    feishu.forget_changes()
    assert (await feishu.fetch_status("BUG-1")).active is True

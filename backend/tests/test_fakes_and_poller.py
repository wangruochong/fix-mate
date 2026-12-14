import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from fix_mate.adapters.fakes import INSUFFICIENT_REPLY, FakeCodeFixer, FakeFeishu, FakeJenkins
from fix_mate.domain.models import DefectComment
from fix_mate.engine.external import CodeFixerError
from fix_mate.engine.ports import NeedsInfo
from fix_mate.services.poller import FeishuPoller
from tests.conftest import build_world, make_defect
from tests.test_asker import add, reply


def demo_file(root, defect_id, session_id):
    return root / "fixmate-demo" / f"{defect_id}-{session_id[-6:]}.md"


class TestFakeCodeFixer:
    async def test_assess_rejects_suggestions(self, tmp_path):
        fixer = FakeCodeFixer(delay=0)
        assert (await fixer.assess(make_defect("BUG-1"), tmp_path)).fixable is True
        assert (await fixer.assess(make_defect("SUG-1", type="建议"), tmp_path)).fixable is False

    async def test_fix_writes_a_file_and_reports_the_session(self, tmp_path):
        sessions = []
        report = await FakeCodeFixer(delay=0).fix(
            make_defect("BUG-1"), tmp_path, session_id=None, on_session=sessions.append, interrupt=asyncio.Event()
        )
        assert not report.interrupted and report.session_id == sessions[0]
        assert len(demo_file(tmp_path, "BUG-1", report.session_id).read_text().splitlines()) == 3

    async def test_interrupt_stops_early_and_resume_continues_the_same_work(self, tmp_path):
        fixer = FakeCodeFixer(delay=0)
        stop = asyncio.Event()
        stop.set()
        first = await fixer.fix(
            make_defect("BUG-1"), tmp_path, session_id=None, on_session=lambda _: None, interrupt=stop
        )
        assert first.interrupted is True

        resumed = await fixer.fix(
            make_defect("BUG-1"),
            tmp_path,
            session_id=first.session_id,
            on_session=lambda _: None,
            interrupt=asyncio.Event(),
        )
        assert not resumed.interrupted and resumed.session_id == first.session_id
        assert len(demo_file(tmp_path, "BUG-1", first.session_id).read_text().splitlines()) == 3  # 没有重复写

    async def test_a_fresh_session_always_produces_a_new_change(self, tmp_path):
        """全新处理一次必须有改动,即使以前处理过同一个缺陷(文件已经在 main 里)。"""
        fixer = FakeCodeFixer(delay=0)
        kw = {"on_session": lambda _: None, "interrupt": asyncio.Event()}
        one = await fixer.fix(make_defect("BUG-1"), tmp_path, session_id=None, **kw)
        two = await fixer.fix(make_defect("BUG-1"), tmp_path, session_id=None, **kw)
        assert demo_file(tmp_path, "BUG-1", one.session_id) != demo_file(tmp_path, "BUG-1", two.session_id)


class TestFakeCodeFixerVerdicts:
    """假 AI 的判断是可编排的:开发和测试里想要什么结论就能有什么结论。"""

    async def assess(self, fixer, defect, comments=()):
        return await fixer.assess(defect, None, comments)  # type: ignore[arg-type]

    async def test_a_suggestion_is_unfixable_everything_else_fixable(self):
        fixer = FakeCodeFixer(delay=0)
        a = await self.assess(fixer, make_defect("SUG-1", type="建议"))
        assert (a.verdict, a.fixable, a.questions) == ("unfixable", False, ())
        b = await self.assess(fixer, make_defect("BUG-1"))
        assert (b.verdict, b.fixable, b.questions) == ("fixable", True, ())

    async def test_needs_info_on_request_is_one_shot_and_carries_questions(self):
        fixer = FakeCodeFixer(delay=0)
        fixer.request_needs_info("BUG-1")
        a = await self.assess(fixer, make_defect("BUG-1"))
        assert a.verdict == "needs_info" and len(a.questions) == 2 and a.cost == 0.125
        assert (await self.assess(fixer, make_defect("BUG-1"))).verdict == "fixable"  # 只生效一次
        assert (await self.assess(fixer, make_defect("BUG-2"))).verdict == "fixable"  # 只对要求过的缺陷

    async def test_a_reply_that_is_still_insufficient_means_needs_info_again(self):
        fixer = FakeCodeFixer(delay=0)
        comments = [
            DefectComment(author="a", created_at="2026-11-19 09:00:00", content="先说一句"),
            DefectComment(author="b", created_at="2026-11-19 10:00:00", content=INSUFFICIENT_REPLY),
        ]
        assert (await self.assess(fixer, make_defect("BUG-1"), comments)).verdict == "needs_info"
        # 只看最新的一条:后面又有人补充了,就不是了
        comments.append(DefectComment(author="c", created_at="2026-11-19 11:00:00", content="补充了复现步骤"))
        assert (await self.assess(fixer, make_defect("BUG-1"), comments)).verdict == "fixable"

    async def test_the_reproduction_path_mirrors_the_frontend_mock(self):
        fixer = FakeCodeFixer(delay=0)
        normal = (await self.assess(fixer, make_defect("BUG-1", title="红点不显示", requirement="账号"))).repro
        assert normal is not None and normal.status == "inferred" and len(normal.steps) == 3
        assert "红点不显示" in normal.steps[1]
        for title in ("启动页偶现白屏", "偶发闪退"):
            repro = (await self.assess(fixer, make_defect("BUG-1", title=title))).repro
            assert repro is not None and repro.status == "unclear" and repro.steps == [] and repro.note

    async def test_fail_next_fails_exactly_one_call_of_that_defect(self, tmp_path):
        fixer = FakeCodeFixer(delay=0)
        fixer.fail_next("BUG-1")
        with pytest.raises(CodeFixerError, match="模拟的故障") as e:
            await self.assess(fixer, make_defect("BUG-1"))
        assert e.value.cost == 0.125  # 失败的调用也算钱
        assert (await self.assess(fixer, make_defect("BUG-1"))).verdict == "fixable"  # 只失败一次

    async def test_fail_next_also_hits_while_fixing_even_after_the_last_part(self, tmp_path):
        fixer = FakeCodeFixer(delay=0)
        kw = {"on_session": lambda _: None, "interrupt": asyncio.Event()}
        fixer.fail_next("BUG-1")
        with pytest.raises(CodeFixerError):
            await fixer.fix(make_defect("BUG-1"), tmp_path, session_id=None, **kw)

    async def test_fail_next_leaves_other_defects_alone(self):
        fixer = FakeCodeFixer(delay=0)
        fixer.fail_next("BUG-1")
        assert (await self.assess(fixer, make_defect("BUG-2"))).verdict == "fixable"


class TestFakeFeishuMedia:
    async def test_by_default_there_is_nothing(self):
        assert (await FakeFeishu().fetch_media("BUG-1")).empty

    async def test_images_are_real_png_files_and_videos_are_only_names(self, tmp_path):
        from fix_mate.services.attachments import sniff_image

        feishu = FakeFeishu(media_dir=tmp_path)
        feishu.media_on["BUG-1"] = (2, 1)
        found = await feishu.fetch_media("BUG-1")
        assert [i.label for i in found.images] == ["描述图 1", "描述图 2"] and len(found.videos) == 1
        assert all(
            i.path.parent == tmp_path / "BUG-1" and sniff_image(i.path.read_bytes()) == "png" for i in found.images
        )
        assert (await feishu.fetch_media("BUG-2")).empty  # 只有设置过的缺陷才有

    async def test_forgetting_the_changes_clears_it(self, tmp_path):
        feishu = FakeFeishu(media_dir=tmp_path)
        feishu.media_on["BUG-1"] = (1, 0)
        await feishu.fetch_media("BUG-1")
        feishu.forget_changes()
        assert (await feishu.fetch_media("BUG-1")).empty and feishu.media_on == {}


class TestFakeFeishuThread:
    ME = "u-me"

    async def test_me_is_configurable(self):
        assert await FakeFeishu().current_user_key() == "u-me"
        assert await FakeFeishu(me="u-boss").current_user_key() == "u-boss"

    async def test_posted_comments_are_own_and_replies_are_not(self):
        t0 = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)
        feishu = FakeFeishu(clock=lambda: t0)
        feishu.users["u-wang"] = "王梅"
        comment_id = await feishu.comment_mentioning("BUG-1", "请补充", "u-wang")
        feishu.add_reply("BUG-1", "u-wang", "王梅", "好的", t0 + timedelta(minutes=5))
        await feishu.comment("BUG-1", "#3.8.0.1")

        thread = await feishu.fetch_thread("BUG-1")
        assert [(c.is_own, c.author_name) for c in thread] == [
            (True, "演示用户"),
            (True, "演示用户"),
            (False, "王梅"),
        ]  # 按评论时间
        own, theirs = thread[0], thread[2]
        assert own.id == comment_id and own.is_own and own.content == "【FixMate】\n@王梅 请补充"
        assert (theirs.is_own, theirs.author_key, theirs.content, theirs.created_at) == (
            False,
            "u-wang",
            "好的",
            t0 + timedelta(minutes=5),
        )
        assert feishu.mentions == [("BUG-1", "请补充", "u-wang")]
        assert feishu.comments == [("BUG-1", "#3.8.0.1")]  # 普通评论照旧记录

    async def test_the_thread_is_in_time_order_whatever_the_order_added(self):
        feishu = FakeFeishu()
        t0 = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)
        feishu.add_reply("BUG-1", "u1", "甲", "晚", t0 + timedelta(hours=2))
        feishu.add_reply("BUG-1", "u2", "乙", "早", t0)
        assert [c.content for c in await feishu.fetch_thread("BUG-1")] == ["早", "晚"]

    async def test_comments_for_the_ai_include_replies_but_never_fixmates_own(self):
        feishu = FakeFeishu()
        await feishu.comment_mentioning("BUG-1", "请补充", "u-me")
        feishu.add_reply("BUG-1", "u-x", "赵四", "是 iOS", datetime(2026, 11, 19, 9, 0, tzinfo=UTC))
        feishu.comments_on["BUG-1"] = [
            DefectComment(author="QA", created_at="2026-11-19 08:00:00", content="预设的评论")
        ]
        found = await feishu.fetch_comments("BUG-1")
        assert [(c.author, c.content) for c in found] == [("QA", "预设的评论"), ("赵四", "是 iOS")]

    async def test_failures_can_be_injected_for_the_new_methods(self):
        feishu = FakeFeishu()
        for method, call in (
            ("current_user_key", lambda: feishu.current_user_key()),
            ("comment_mentioning", lambda: feishu.comment_mentioning("BUG-1", "x", "u")),
            ("fetch_thread", lambda: feishu.fetch_thread("BUG-1")),
        ):
            feishu.failures[method] = RuntimeError(method)
            with pytest.raises(RuntimeError, match=method):
                await call()

    def test_the_seeded_waiting_defects_have_creators_the_fake_knows(self):
        from fix_mate.seed import seed_creators, seed_defects

        waiting = {d.id: d for d in seed_defects() if d.state == "waiting_reply"}
        assert set(waiting) == {"BUG-2486", "BUG-2488"}
        users = FakeFeishu().users
        users.update(seed_creators())
        for d in waiting.values():
            assert d.creator_key and users[d.creator_key] == d.creator_name == d.wait.asked_name

    def test_the_fake_creators_used_for_new_defects_are_known(self):
        from fix_mate.dev_data import FAKE_CREATORS, make_incoming_defect

        users = FakeFeishu().users
        for n in range(1, 6):
            d = make_incoming_defect(n)
            assert users[d.creator_key] == d.creator_name and d.creator_key in FAKE_CREATORS


class TestFakeServices:
    async def test_feishu_records_calls_and_can_fail_on_demand(self):
        feishu = FakeFeishu()
        await feishu.mark_resolved("BUG-1")
        await feishu.comment("BUG-1", "#3.8.0.1")
        assert feishu.resolved == ["BUG-1"] and feishu.comments == [("BUG-1", "#3.8.0.1")]
        feishu.failures["comment"] = RuntimeError("飞书不可用")
        with pytest.raises(RuntimeError):
            await feishu.comment("BUG-1", "x")

    async def test_jenkins_returns_increasing_versions(self):
        jenkins = FakeJenkins()
        assert [await jenkins.build_ota(None, "a"), await jenkins.build_ota(None, "b")] == ["3.8.0.2401", "3.8.0.2402"]


class TestPoller:
    async def test_new_defects_are_imported_once_and_notify(self, world):
        feishu = FakeFeishu([make_defect("BUG-9001")])
        poller = FeishuPoller(feishu, world.commands, interval=60)
        assert await poller.poll_once() == 1
        assert world.defect("BUG-9001").state == "queued"
        assert not any("BUG-9001" in x.defect_ids for x in world.commands.lists())  # 默认不在任何清单
        assert world.notifications()[0].title == "收到新缺陷 · 已排队自动处理"
        assert await poller.poll_once() == 0  # 再拉一次不会重复

    async def test_existing_defects_keep_their_local_state(self, world):
        feishu = FakeFeishu([make_defect("BUG-2481", state="queued")])  # 飞书上是旧状态
        await FeishuPoller(feishu, world.commands, interval=60).poll_once()
        assert world.defect("BUG-2481").state == "review"  # 本地的处理状态没有被覆盖

    async def test_many_new_defects_become_one_notification(self, world):
        feishu = FakeFeishu([make_defect(f"BUG-{9100 + i}") for i in range(5)])
        before = len(world.notifications())
        assert await FeishuPoller(feishu, world.commands, interval=60).poll_once() == 5
        assert len(world.notifications()) == before + 1

    async def test_a_failure_is_notified_but_not_when_meegle_was_just_cancelled_by_shutdown(self, world):
        """Ctrl+C 会把信号连同子进程一起发出去:正在拉取的 meegle 被掐断,这不是飞书的问题,不能报「同步失败」。"""
        feishu = FakeFeishu()
        poller = FeishuPoller(feishu, world.commands, interval=60, notifier=world.scheduler._notifier)
        title = "从飞书同步缺陷失败"

        feishu.failures["fetch_assigned"] = RuntimeError('飞书操作失败:Post "https://x": context canceled')
        with pytest.raises(RuntimeError):
            await poller.poll_once()
        assert not any(n.title == title for n in world.notifications())
        assert poller.status().last_error  # 状态里还是记下来了

        poller = FeishuPoller(feishu, world.commands, interval=60, notifier=world.scheduler._notifier)
        feishu.failures["fetch_assigned"] = RuntimeError("网络不通")
        with pytest.raises(RuntimeError):
            await poller.poll_once()
        assert any(n.title == title for n in world.notifications())  # 真的失败照常通知

    async def test_failures_do_not_kill_the_polling_task(self, world):
        feishu = FakeFeishu()
        feishu.failures["fetch_assigned"] = RuntimeError("网络不通")
        poller = FeishuPoller(feishu, world.commands, interval=0.01)
        poller.start()
        await asyncio.sleep(0.05)
        del feishu.failures["fetch_assigned"]
        feishu.inbox.append(make_defect("BUG-9200"))
        for _ in range(100):  # 退避后会恢复
            if world.repo.get_defect("BUG-9200"):
                break
            await asyncio.sleep(0.05)
        await poller.stop()
        assert world.repo.get_defect("BUG-9200") is not None


class TestPollerChecksWaitingDefects:
    """每轮轮询顺带检查等待补充的缺陷有没有回复:没有新缺陷、拉取失败,都不能耽误。"""

    @pytest.fixture
    async def aw(self):
        from tests.test_asker import ScriptedRunner

        feishu = FakeFeishu()
        feishu.users["u-wang"] = "王梅"
        async for w in build_world(seed=False, runner=ScriptedRunner(), feishu=feishu):
            feishu.clock = w.clock
            yield w

    async def waiting(self, w):
        w.executor.script["BUG-1"] = [NeedsInfo(["在哪?"])]
        await add(w, "BUG-1")
        assert w.defect("BUG-1").state == "waiting_reply"
        reply(w)

    def poller(self, w, **kw):
        return FeishuPoller(w.feishu, w.commands, interval=60, asker=w.asker, **kw)

    async def test_a_poll_without_new_defects_still_finds_the_reply(self, aw):
        await self.waiting(aw)
        assert await self.poller(aw).poll_once() == 0
        await aw.settle()
        assert aw.defect("BUG-1").state == "review"

    async def test_a_failed_fetch_of_new_defects_does_not_stop_it_and_still_raises(self, aw):
        await self.waiting(aw)
        aw.feishu.failures["fetch_assigned"] = RuntimeError("网络不通")
        poller = self.poller(aw)
        with pytest.raises(RuntimeError):
            await poller.poll_once()
        await aw.settle()
        assert aw.defect("BUG-1").state == "review"
        assert poller.status().last_error == "网络不通"  # 失败照常记下

    async def test_sync_now_checks_too(self, aw):
        await self.waiting(aw)
        await self.poller(aw).sync_now()
        await aw.settle()
        assert aw.defect("BUG-1").state == "review"

    async def test_a_defect_that_left_the_assigned_list_is_still_checked(self, aw):
        await self.waiting(aw)
        assert aw.feishu.inbox == []  # 它已经不在分配给你的列表里
        await self.poller(aw).poll_once()
        await aw.settle()
        assert aw.defect("BUG-1").state == "review"

    async def test_a_failure_of_the_check_never_fails_the_sync(self, aw, monkeypatch):
        async def boom():
            raise RuntimeError("检查失败")

        monkeypatch.setattr(aw.asker, "check_waiting", boom)
        assert await self.poller(aw).poll_once() == 0

    async def test_without_an_asker_nothing_is_checked(self, aw):
        await self.waiting(aw)
        assert await FeishuPoller(aw.feishu, aw.commands, interval=60).poll_once() == 0
        assert aw.defect("BUG-1").state == "waiting_reply"

    async def test_the_polling_loop_runs_it_every_round(self, aw):
        await self.waiting(aw)
        poller = FeishuPoller(aw.feishu, aw.commands, interval=0.01, asker=aw.asker)
        poller.start()
        for _ in range(200):
            if aw.defect("BUG-1").state != "waiting_reply":
                break
            await asyncio.sleep(0.01)
        await poller.stop()
        assert aw.defect("BUG-1").state in ("queued", "analyzing", "review")

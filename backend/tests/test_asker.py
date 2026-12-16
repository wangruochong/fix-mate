"""信息不足时 @ 创建人并等待补充:从 AI 判断信息不足,到对方回复、再问一轮、@ 满 3 次、催一下、超时、转给你。

用脚本化的执行器(每个缺陷按事先写好的结果依次返回)和假飞书、假时钟,整条链路都是确定的。
"""

import random
from datetime import timedelta

import pytest

from fix_mate.adapters.fakes import ENOUGH_REPLY, INSUFFICIENT_REPLY, FakeFeishu
from fix_mate.domain.models import ToastEvent
from fix_mate.engine.ports import Failed, Fixed, NeedsInfo
from fix_mate.engine.stub import StubExecutor
from fix_mate.services.asker import MAX_QUESTIONS, Asker, ask_text, mention_count, question_count
from fix_mate.services.errors import DomainError
from fix_mate.services.notifier import Notifier
from fix_mate.services.scheduler import Scheduler
from fix_mate.services.stats import fold_events
from tests.conftest import NOW, build_world, make_defect

Q1 = ["是在 Android 还是 iOS 上出现的?", "能稳定复现吗?"]
Q2 = ["有报错提示或截图吗?"]
Q3 = ["最近哪个版本开始出现的?"]


class ScriptedRunner(StubExecutor):
    """每个缺陷按脚本依次给出结果(用完就是修好了)。开始处理立刻汇报结果,不花时间。"""

    def __init__(self):
        super().__init__(interval=None, speed=1000, seed=1)
        self.script: dict[str, list] = {}
        #: 每次开始处理的缺陷编号,按先后
        self.started: list[str] = []
        #: 每次开始时是不是「恢复」
        self.resumes: list[bool] = []

    def start(self, run, defect, resume, observer):
        self.started.append(defect.id)
        self.resumes.append(resume)
        queue = self.script.get(defect.id) or []
        result = queue.pop(0) if queue else Fixed(fix=self._make_fix(defect), base_commit="a3f9c21")
        observer.step_started(run, 0)
        observer.finished(run, result)


@pytest.fixture
async def aw():
    """带假飞书和 Asker 的后端。假飞书里「我」是 u-me,王梅是 u-wang。"""
    feishu = FakeFeishu(me="u-me")
    feishu.users["u-wang"] = "王梅"
    async for w in build_world(seed=False, runner=ScriptedRunner(), feishu=feishu):
        feishu.clock = w.clock
        yield w


def drain_toasts(queue) -> list[ToastEvent]:
    found = []
    while not queue.empty():
        event = queue.get_nowait()
        if isinstance(event, ToastEvent):
            found.append(event)
    return found


async def add(w, defect_id="BUG-1", **kw):
    """飞书上来了一个缺陷(创建人默认是王梅),并等处理到结果。"""
    kw = {"creator_key": "u-wang", "creator_name": "王梅", "title": "红点不显示", **kw}
    await w.commands.import_defects(
        [make_defect(defect_id, created_at=NOW + timedelta(minutes=len(w.repo.all_defects())), **kw)]
    )
    await w.settle()


def reply(w, defect_id="BUG-1", text=ENOUGH_REPLY, *, minutes=1, key="u-wang", name="王梅"):
    """创建人在评论区回复了(评论时间比现在晚 minutes 分钟)。"""
    w.feishu.add_reply(defect_id, key, name, text, w.clock.now() + timedelta(minutes=minutes))
    w.clock.advance(minutes=minutes + 1)


def events(w, kind, defect_id="BUG-1"):
    return [e for e in w.repo.all_events() if e.kind == kind and e.defect_id == defect_id]


async def asked(w, *scripts, defect_id="BUG-1", **kw):
    """让缺陷被 AI 判断信息不足、@ 了创建人:脚本是每次判断给出的结果,第一个必须是 NeedsInfo。"""
    w.executor.script[defect_id] = list(scripts)
    await add(w, defect_id, **kw)
    assert w.defect(defect_id).state == "waiting_reply"


async def check(w):
    await w.asker.check_waiting()
    await w.settle()


class TestAsking:
    async def test_an_unclear_defect_gets_an_at_comment_and_waits_without_occupying_the_ai(self, aw):
        aw.executor.script["BUG-1"] = [NeedsInfo(Q1)]
        await add(aw)
        d = aw.defect("BUG-1")

        assert d.state == "waiting_reply" and d.pause is None and d.step is None
        w = d.wait
        assert w is not None
        assert (w.asked_name, w.round, w.max_rounds, w.questions) == ("王梅", 1, 3, Q1)
        assert w.asked_at == NOW + timedelta(minutes=0) and w.last_checked_at == w.asked_at
        assert w.deadline_at == w.asked_at + timedelta(days=3)
        assert [(m.who, m.name) for m in w.thread] == [("ai", "FixMate")]
        assert (
            w.thread[0].text
            == ask_text(Q1)
            == "信息还不够,请补充:\n1. 是在 Android 还是 iOS 上出现的?\n2. 能稳定复现吗?"
        )
        # 评论里 @ 的是创建人的 userkey,内容就是这段提问
        assert aw.feishu.mentions == [("BUG-1", w.thread[0].text, "u-wang")]

    async def test_the_waiting_defect_is_not_startable_and_the_next_one_is_processed(self, aw):
        aw.executor.script["BUG-1"] = [NeedsInfo(Q1)]
        await add(aw, "BUG-1")
        await add(aw, "BUG-2", creator_key="u-wang")
        assert aw.defect("BUG-1").state == "waiting_reply"
        assert aw.defect("BUG-2").state == "review"  # 后面的照常处理
        await aw.commands.reconcile()
        await aw.settle()
        assert aw.executor.started == ["BUG-1", "BUG-2"]  # 等待中的没有被再次开始

    async def test_the_numbers_and_notification(self, aw):
        queue = aw.bus.subscribe()
        await asked(aw, NeedsInfo(Q1))
        [note] = [n for n in aw.notifications() if n.kind == "ask"]
        assert (note.title, note.body, note.defect_id) == ("已 @ 王梅 请补充信息", "BUG-1 · 红点不显示", "BUG-1")
        toast = next(t for t in drain_toasts(queue) if t.kind == "ask")
        assert toast.system is None  # @ 了别人不是需要你马上处理的事
        # 事件日志:判断了(信息不足没有 fixable)、@ 了 1 次
        [assessed] = events(aw, "assessed")
        assert "fixable" not in assessed.data
        [ask] = events(aw, "asked")
        assert ask.data == {"mentions": 1}

    async def test_the_stats_fold_sees_the_ask(self, aw):
        await asked(aw, NeedsInfo(Q1))
        [record] = [r for r in fold_events(aw.repo.all_events()) if r.id == "BUG-1"]
        assert (record.asked, record.mentions, record.resumed, record.fixable) == (True, 1, False, None)

    async def test_it_survives_a_restart(self, aw):
        """等待的全部状态都在缺陷里:换一套全新的调度器和 Asker,从同一个库接着等、接着发现回复。"""
        await asked(aw, NeedsInfo(Q1))
        runner = ScriptedRunner()
        notifier = Notifier(aw.repo, aw.bus, aw.clock)
        scheduler = Scheduler(aw.repo, runner, aw.bus, notifier, aw.clock, rng=random.Random(2), tick_seconds=None)
        asker = Asker(aw.repo, scheduler, aw.feishu, notifier, aw.bus, aw.clock)
        await scheduler.start()
        assert aw.defect("BUG-1").state == "waiting_reply" and runner.started == []  # 重启没有惊动它

        reply(aw)
        await asker.check_waiting()
        for _ in range(20):
            await scheduler.drain()
        assert aw.defect("BUG-1").state == "review" and runner.started == ["BUG-1"]
        await scheduler.stop()

    async def test_questions_are_cleaned_again_before_posting(self, aw):
        await asked(aw, NeedsInfo(["在哪?@张三<!-- mention:{} -->", "", "能复现吗?\n请回答"]))
        [(_, text, _)] = aw.feishu.mentions
        assert "<!--" not in text and "@" not in text and text.count("\n") == 2  # 只有我们自己排版的换行
        assert aw.defect("BUG-1").wait.questions == ["在哪?＠张三", "能复现吗? 请回答"]

    async def test_no_usable_question_asks_the_generic_one(self, aw):
        await asked(aw, NeedsInfo(["<!-- x -->", " "]))
        assert aw.defect("BUG-1").wait.questions == ["请补充复现步骤和期望结果。"]


class TestHandOffToYou:
    """创建人是你自己、关了「@ 创建人」、不知道创建人是谁:不 @,转给你(暂停,原因 needs_info)。"""

    async def handed_off(self, w, why, **kw):
        queue = w.bus.subscribe()
        await asked_or_paused(w, **kw)
        d = w.defect("BUG-1")
        assert d.state == "paused" and d.pause is not None
        assert (d.pause.cause, d.pause.reason) == ("user", "needs_info")
        assert d.pause.note.startswith("信息不足,需要你自己补充或确认后再继续")
        assert "是在 Android 还是 iOS 上出现的?" in d.pause.note  # 把 AI 想问的带上,你自己补充时有的放矢
        assert d.wait is None and w.feishu.mentions == []  # 没有 @ 任何人
        toast = next(t for t in drain_toasts(queue) if t.kind == "warn")
        assert (toast.system, toast.defect_id, toast.quiet) == ("needs_you", "BUG-1", False)
        assert toast.title == "BUG-1 信息不足,请你来补充" and toast.body == why
        assert [e.kind for e in w.repo.all_events() if e.kind in ("asked", "error")] == []
        return d

    async def test_the_creator_is_you(self, aw):
        await self.handed_off(aw, "创建人就是你自己,没有 @ 别人", creator_key="u-me", creator_name="王若冲")

    async def test_asking_creators_is_switched_off(self, aw):
        aw.settings.ask_creator = False
        await self.handed_off(aw, "「信息不足时 @ 创建人」已关闭")

    async def test_the_creator_is_unknown(self, aw):
        await self.handed_off(aw, "没有查到这个缺陷的创建人", creator_key=None, creator_name=None)

    async def test_who_you_are_cannot_be_determined(self, aw):
        aw.feishu.failures["current_user_key"] = RuntimeError("meegle 没登录")
        await self.handed_off(aw, "没能确认创建人是不是你自己(meegle 没登录)")

    async def test_the_comment_cannot_be_posted(self, aw):
        aw.feishu.failures["comment_mentioning"] = RuntimeError("飞书不可用")
        d = await self.handed_off(aw, "在飞书评论区 @ 王梅 失败:飞书不可用")
        assert "没有 @ 创建人:在飞书评论区 @ 王梅 失败:飞书不可用" in d.pause.note  # 原因也写在备注里,详情里看得到

    async def test_you_continue_it_yourself_and_it_is_assessed_again(self, aw):
        aw.settings.ask_creator = False
        await asked_or_paused(aw)
        await aw.commands.resume("BUG-1")
        await aw.settle()
        assert aw.defect("BUG-1").state == "review"


async def asked_or_paused(w, **kw):
    w.executor.script["BUG-1"] = [NeedsInfo(Q1)]
    await add(w, "BUG-1", **kw)


class TestReply:
    async def test_a_reply_requeues_it_forces_it_and_the_next_assessment_goes_through(self, aw):
        await asked(aw, NeedsInfo(Q1))
        aw.settings.auto_process = False  # 对方回复了,不该再被「自动处理」开关挡住
        queue = aw.bus.subscribe()
        reply(aw)
        await check(aw)

        d = aw.defect("BUG-1")
        assert d.state == "review"  # 重新判断后可以修了
        assert aw.executor.started == ["BUG-1", "BUG-1"] and "BUG-1" not in aw.repo.forced_ids()
        assert [(m.who, m.name, m.text) for m in d.wait.thread][1:] == [("human", "王梅", ENOUGH_REPLY)]
        assert [e.kind for e in aw.repo.all_events() if e.defect_id == "BUG-1" and e.kind in ("replied", "asked")] == [
            "asked",
            "replied",
        ]
        toast = next(t for t in drain_toasts(queue) if t.system == "replied")
        assert (toast.title, toast.body, toast.kind, toast.quiet) == (
            "王梅 已回复,继续处理 BUG-1",
            "红点不显示",
            "new",
            False,
        )

    async def test_the_reply_is_forced_even_when_the_budget_is_used_up(self, aw):
        await asked(aw, NeedsInfo(Q1))
        aw.settings.auto_daily_budget = 0.01
        aw.scheduler.recorder.cost("BUG-X", 5.0)  # 今天的花费已经超了
        await add(aw, "BUG-2")
        assert aw.defect("BUG-2").state == "queued"  # 普通的缺陷被额度挡住
        reply(aw)
        await check(aw)
        assert aw.defect("BUG-1").state == "review"  # 对方回复的不受额度限制

    async def test_the_assessment_after_a_reply_can_see_the_reply(self, aw):
        """重新判断走和第一次一样的路:评论区(含回复)是图里实时读取的,不需要另外传。"""
        await asked(aw, NeedsInfo(Q1))
        reply(aw)
        comments = await aw.feishu.fetch_comments("BUG-1")
        assert [c.content for c in comments] == [ENOUGH_REPLY]  # FixMate 自己发的评论不在里面

    async def test_before_any_reply_nothing_changes(self, aw):
        await asked(aw, NeedsInfo(Q1))
        aw.clock.advance(hours=5)
        await check(aw)
        d = aw.defect("BUG-1")
        assert d.state == "waiting_reply" and mention_count(d) == 1
        assert d.wait.last_checked_at == aw.clock.now()  # 只是记下查过了

    async def test_comments_from_before_the_question_and_fixmates_own_are_not_replies(self, aw):
        aw.feishu.add_reply("BUG-1", "u-x", "路人", "早就有的评论", NOW - timedelta(days=1))
        await asked(aw, NeedsInfo(Q1))
        await check(aw)
        assert aw.defect("BUG-1").state == "waiting_reply"

    async def test_anyones_comment_counts_not_only_the_creators(self, aw):
        await asked(aw, NeedsInfo(Q1))
        reply(aw, key="u-other", name="赵四", text="我知道,是 iOS 上的问题")
        await check(aw)
        assert aw.defect("BUG-1").state == "review"
        assert aw.defect("BUG-1").wait.thread[1].name == "赵四"

    async def test_a_comment_without_a_time_is_counted_once(self, aw):
        await asked(aw, NeedsInfo(Q1))
        aw.feishu.add_reply("BUG-1", "u-wang", "王梅", "没有时间的回复", None)
        thread = await aw.feishu.fetch_thread("BUG-1")
        object.__setattr__(thread[-1], "created_at", None)  # 飞书没给时间:退化成「对话里还没有这段文字」
        await check(aw)
        assert aw.defect("BUG-1").state == "review"
        assert [m.text for m in aw.defect("BUG-1").wait.thread].count("没有时间的回复") == 1

    async def test_mention_markup_in_a_reply_is_not_shown(self, aw):
        await asked(aw, NeedsInfo(Q1))
        reply(aw, text='@王若冲<!-- mention:{"id":"x"} --> 在 iOS 上')
        await check(aw)
        assert aw.defect("BUG-1").wait.thread[1].text == "@王若冲 在 iOS 上"

    async def test_an_insufficient_reply_asks_again_with_the_next_round(self, aw):
        await asked(aw, NeedsInfo(Q1), NeedsInfo(Q2))
        queue = aw.bus.subscribe()
        reply(aw, text=INSUFFICIENT_REPLY)
        await check(aw)

        d = aw.defect("BUG-1")
        assert d.state == "waiting_reply" and d.wait.round == 2 and d.wait.questions == Q2
        assert [m.who for m in d.wait.thread] == ["ai", "human", "ai"]
        assert d.wait.deadline_at == d.wait.asked_at + timedelta(days=3)  # 重新计时
        assert [e.data["mentions"] for e in events(aw, "asked")] == [1, 2]
        assert len(aw.feishu.mentions) == 2
        toast = next(t for t in drain_toasts(queue) if t.kind == "ask")
        assert (toast.title, toast.body) == ("已再次 @ 王梅 · 第 2 轮", "BUG-1 还需要补充信息")

    async def test_the_third_question_still_insufficient_hands_it_to_you_because_they_have_been_replying(self, aw):
        await asked(aw, NeedsInfo(Q1), NeedsInfo(Q2), NeedsInfo(Q3), NeedsInfo(["还不清楚"]))
        reply(aw)
        await check(aw)  # 第 2 次提问
        reply(aw)
        await check(aw)  # 第 3 次提问
        d = aw.defect("BUG-1")
        assert d.state == "waiting_reply" and question_count(d) == MAX_QUESTIONS == 3 and d.wait.round == 3

        reply(aw)
        await check(aw)  # 回复了仍然不够,已经问满 3 次,不再问:对方一直在回复,所以转给你,不是自动跳过
        d = aw.defect("BUG-1")
        assert d.state == "paused" and (d.pause.cause, d.pause.reason) == ("user", "needs_info")
        assert "对方也回复了" in d.pause.note
        assert len(aw.feishu.mentions) == 3  # 没有发出第 4 次提问
        assert d.outcome is None and [e.kind for e in aw.repo.all_events() if e.kind == "resolved"] == []
        assert any(n.title == "BUG-1 信息不足,请你来补充" for n in aw.notifications())

    async def test_questions_without_any_reply_are_handed_over_with_the_reason(self, aw):
        """防御:问满了却一条回复都没有(正常到不了):不自动跳过(飞书上它还是你的),转给你并写明没人回复。"""
        from fix_mate.domain.models import WaitMessage

        await asked(aw, NeedsInfo(Q1))
        d = aw.defect("BUG-1")
        d.wait.thread = [WaitMessage(who="ai", name="FixMate", at=aw.clock.now(), text="问") for _ in range(3)]
        aw.repo.save_defect(d)
        await aw.asker.on_needs_info(aw.repo.get_defect("BUG-1"), ["还不清楚"])
        d = aw.defect("BUG-1")
        assert d.state == "paused" and d.pause.cause == "user" and d.pause.reason == "needs_info"
        assert "一直没有回复" in d.pause.note and "还不清楚" in d.pause.note  # 原因和 AI 想问的都在

    async def test_a_nudge_does_not_use_up_a_question_round(self, aw):
        await asked(aw, NeedsInfo(Q1), NeedsInfo(Q2), NeedsInfo(Q3))
        await aw.commands.nudge("BUG-1")
        assert mention_count(aw.defect("BUG-1")) == 2 and question_count(aw.defect("BUG-1")) == 1
        reply(aw, text=INSUFFICIENT_REPLY)
        await check(aw)  # 第 2 次提问
        reply(aw, text=INSUFFICIENT_REPLY)
        await check(aw)  # 第 3 次提问:催一下没有占掉它
        d = aw.defect("BUG-1")
        assert question_count(d) == 3 and d.state == "waiting_reply" and mention_count(d) == 4


class TestNudge:
    async def test_it_mentions_again_without_a_new_round(self, aw):
        await asked(aw, NeedsInfo(Q1))
        queue = aw.bus.subscribe()
        await aw.commands.nudge("BUG-1")
        d = aw.defect("BUG-1")
        assert d.wait.round == 1 and mention_count(d) == 2
        assert d.wait.thread[-1].who == "ai" and d.wait.thread[-1].text.startswith("@王梅 还在等你补充")
        assert aw.feishu.mentions[-1] == ("BUG-1", "还在等你补充,方便的话看一下上面的问题。", "u-wang")
        assert events(aw, "asked")[-1].data == {"mentions": 2, "nudge": True}
        toast = next(t for t in drain_toasts(queue) if t.title == "已再 @ 王梅 催一下")
        assert (toast.kind, toast.quiet, toast.system) == ("ask", True, None)

    async def test_only_once_per_24_hours(self, aw):
        await asked(aw, NeedsInfo(Q1))
        await aw.commands.nudge("BUG-1")
        aw.clock.advance(hours=23)
        with pytest.raises(DomainError, match="24 小时内只能催一次"):
            await aw.commands.nudge("BUG-1")
        assert mention_count(aw.defect("BUG-1")) == 2  # 被拒绝的不算一次 @

    async def test_the_limit_survives_a_restart(self, aw):
        await asked(aw, NeedsInfo(Q1))
        await aw.commands.nudge("BUG-1")
        aw.clock.advance(hours=1)
        notifier = Notifier(aw.repo, aw.bus, aw.clock)
        scheduler = Scheduler(aw.repo, ScriptedRunner(), aw.bus, notifier, aw.clock, tick_seconds=None)
        fresh = Asker(aw.repo, scheduler, aw.feishu, notifier, aw.bus, aw.clock)  # 没有任何内存状态
        with pytest.raises(DomainError, match="24 小时"):
            await fresh.nudge("BUG-1")

    async def test_the_question_itself_does_not_count_as_a_nudge(self, aw):
        await asked(aw, NeedsInfo(Q1))
        await aw.commands.nudge("BUG-1")  # 刚提完问就可以催(提问不算催一下)

    async def test_nudges_are_only_limited_by_the_24_hour_gap_not_by_a_total(self, aw):
        await asked(aw, NeedsInfo(Q1))
        for _ in range(4):
            await aw.commands.nudge("BUG-1")
            aw.clock.advance(hours=25)
        assert question_count(aw.defect("BUG-1")) == 1 and len(aw.feishu.mentions) == 5

    async def test_a_failure_to_post_is_reported_and_changes_nothing(self, aw):
        await asked(aw, NeedsInfo(Q1))
        aw.feishu.failures["comment_mentioning"] = RuntimeError("飞书不可用")
        with pytest.raises(DomainError, match="在飞书评论区 @ 王梅 失败:飞书不可用"):
            await aw.commands.nudge("BUG-1")
        assert mention_count(aw.defect("BUG-1")) == 1 and events(aw, "asked")[-1].data == {"mentions": 1}

    async def test_only_for_waiting_defects(self, aw):
        await add(aw, "BUG-2")
        with pytest.raises(DomainError, match="BUG-2 不在等待补充"):
            await aw.commands.nudge("BUG-2")
        with pytest.raises(DomainError, match="缺陷不存在"):
            await aw.commands.nudge("BUG-404")


class TestContinueWaiting:
    async def test_not_waiting_any_more_assesses_again_with_what_there_is(self, aw):
        await asked(aw, NeedsInfo(Q1))
        aw.settings.auto_process = False
        queue = aw.bus.subscribe()
        await aw.commands.continue_waiting("BUG-1")
        await aw.settle()
        assert aw.defect("BUG-1").state == "review" and aw.executor.started == ["BUG-1", "BUG-1"]
        assert [
            e.kind for e in aw.repo.all_events() if e.defect_id == "BUG-1" and e.kind in ("resumed", "replied")
        ] == ["resumed"]
        toast = next(t for t in drain_toasts(queue) if t.title == "不等了,继续处理 BUG-1")
        assert (toast.kind, toast.quiet) == ("new", True)

    async def test_the_stats_fold_marks_it_resumed_because_it_was_asked_before(self, aw):
        await asked(aw, NeedsInfo(Q1))
        await aw.commands.continue_waiting("BUG-1")
        await aw.settle()
        [record] = [r for r in fold_events(aw.repo.all_events()) if r.id == "BUG-1"]
        assert record.resumed is True

    async def test_only_for_waiting_defects(self, aw):
        await add(aw, "BUG-2")
        with pytest.raises(DomainError, match="BUG-2 不在等待补充"):
            await aw.commands.continue_waiting("BUG-2")

    async def test_the_stats_fold_after_a_reply(self, aw):
        await asked(aw, NeedsInfo(Q1))
        reply(aw)
        await check(aw)
        [record] = [r for r in fold_events(aw.repo.all_events()) if r.id == "BUG-1"]
        assert (record.asked, record.resumed, record.mentions) == (True, True, 1)


class TestTimeout:
    async def test_three_days_without_a_reply_hands_it_to_you(self, aw):
        await asked(aw, NeedsInfo(Q1))
        aw.clock.advance(days=3, seconds=-1)
        await check(aw)
        assert aw.defect("BUG-1").state == "waiting_reply"  # 还没满 3 天
        aw.clock.advance(seconds=1)
        await check(aw)
        d = aw.defect("BUG-1")
        # 不自动跳过:飞书上它还是你的,转给你并写明原因和 AI 当时问的问题
        assert d.state == "paused" and d.pause.cause == "user" and d.pause.reason == "needs_info" and d.outcome is None
        assert "等了 3 天" in d.pause.note and Q1[0] in d.pause.note
        assert events(aw, "resolved") == []
        assert any(n.title == "BUG-1 信息不足,请你来跟进" for n in aw.notifications())

    async def test_a_reply_that_arrives_just_before_the_deadline_wins(self, aw):
        await asked(aw, NeedsInfo(Q1))
        aw.feishu.add_reply("BUG-1", "u-wang", "王梅", ENOUGH_REPLY, NOW + timedelta(days=2))
        aw.clock.advance(days=4)
        await check(aw)
        assert aw.defect("BUG-1").state == "review"

    async def test_the_deadline_is_per_round(self, aw):
        await asked(aw, NeedsInfo(Q1), NeedsInfo(Q2))
        aw.clock.advance(days=2)
        reply(aw, text=INSUFFICIENT_REPLY)
        await check(aw)
        aw.clock.advance(days=2)  # 第 1 轮的截止时间早过了,但第 2 轮才过 2 天
        await check(aw)
        assert aw.defect("BUG-1").state == "waiting_reply"


class TestReprocess:
    async def test_reprocessing_a_timed_out_defect_starts_a_fresh_round_of_mentions(self, aw):
        await asked(aw, NeedsInfo(Q1), NeedsInfo(Q2))
        aw.clock.advance(days=3, seconds=1)
        await check(aw)
        assert aw.defect("BUG-1").state == "paused" and mention_count(aw.defect("BUG-1")) == 1

        await aw.commands.reprocess("BUG-1")
        await aw.settle()
        d = aw.defect("BUG-1")
        assert d.state == "waiting_reply" and d.wait.round == 1 and mention_count(d) == 1  # 又问一轮,@ 次数从头算
        assert [e.data["mentions"] for e in events(aw, "asked")] == [1, 1]


class FlakyFeishu(FakeFeishu):
    """读某个缺陷的评论区会失败的假飞书。"""

    def __init__(self, *, broken: set[str]):
        super().__init__(me="u-me")
        self.broken = broken

    async def fetch_thread(self, defect_id):
        if defect_id in self.broken:
            raise RuntimeError("读评论失败")
        return await super().fetch_thread(defect_id)


class TestRobustness:
    @pytest.fixture
    async def flaky(self):
        feishu = FlakyFeishu(broken={"BUG-1"})
        feishu.users["u-wang"] = "王梅"
        async for w in build_world(seed=False, runner=ScriptedRunner(), feishu=feishu):
            feishu.clock = w.clock
            yield w

    async def test_one_defect_failing_to_read_does_not_break_the_others(self, flaky):
        w = flaky
        w.executor.script["BUG-1"] = [NeedsInfo(Q1)]
        w.executor.script["BUG-2"] = [NeedsInfo(Q1)]
        await add(w, "BUG-1")
        await add(w, "BUG-2")
        reply(w, "BUG-1")
        reply(w, "BUG-2")
        await check(w)
        assert w.defect("BUG-2").state == "review"  # 它的回复照常发现了
        assert w.defect("BUG-1").state == "waiting_reply"  # 读不到的接着等

    async def test_a_defect_that_cannot_be_read_is_not_timed_out(self, flaky):
        """没读到不等于没人回复:不能因为读评论失败就按「等了 3 天没人回复」跳过。"""
        w = flaky
        w.executor.script["BUG-1"] = [NeedsInfo(Q1)]
        await add(w, "BUG-1")
        w.clock.advance(days=4)
        await check(w)
        assert w.defect("BUG-1").state == "waiting_reply"
        w.feishu.broken.clear()
        await check(w)
        assert w.defect("BUG-1").state == "paused"  # 读得到了,确实没人回复:转给你

    async def test_a_defect_the_user_handled_while_reading_is_left_alone(self, aw):
        await asked(aw, NeedsInfo(Q1))
        reply(aw)
        real = aw.feishu.fetch_thread

        async def slow(defect_id):
            thread = await real(defect_id)
            d = aw.defect("BUG-1")
            d.state = "passed"  # 读评论期间用户已经处理了它
            aw.repo.save_defect(d)
            return thread

        aw.feishu.fetch_thread = slow
        await check(aw)
        assert aw.defect("BUG-1").state == "passed" and aw.executor.started == ["BUG-1"]

    async def test_no_waiting_defects_means_no_calls_to_feishu(self, aw):
        aw.feishu.failures["fetch_thread"] = RuntimeError("不该被调用")
        await add(aw, "BUG-1")
        await check(aw)  # 没有等待中的缺陷,不碰飞书


class TestToastCategories:
    """`ToastEvent.system`:需要用户注意的四类事件,窗口不在前台时前端发系统通知。quiet 的反馈不带。"""

    async def test_ready_for_review(self, aw):
        queue = aw.bus.subscribe()
        await add(aw, "BUG-1")
        toast = next(t for t in drain_toasts(queue) if t.title == "方案已就绪 · BUG-1")
        assert (toast.system, toast.quiet) == ("ready", False)

    async def test_handing_off_after_an_error(self, aw):
        aw.executor.script["BUG-1"] = [Failed("改代码时出错")]
        queue = aw.bus.subscribe()
        await add(aw, "BUG-1")
        toast = next(t for t in drain_toasts(queue) if t.title == "处理 BUG-1 时出错")
        assert toast.system == "needs_you"

    async def test_the_reply(self, aw):
        await asked(aw, NeedsInfo(Q1))
        queue = aw.bus.subscribe()
        reply(aw)
        await check(aw)
        assert [t.system for t in drain_toasts(queue) if t.system] == ["replied", "ready"]

    async def test_handing_off_for_missing_information(self, aw):
        aw.settings.ask_creator = False
        queue = aw.bus.subscribe()
        await asked_or_paused(aw)
        assert [t.system for t in drain_toasts(queue) if t.system] == ["new_defect", "needs_you"]

    async def test_a_new_defect_whether_auto_processing_is_on_or_off(self, aw):
        for auto in (True, False):
            aw.settings.auto_process = auto
            queue = aw.bus.subscribe()
            await aw.commands.import_defects([make_defect(f"BUG-{auto}")])
            [toast] = [t for t in drain_toasts(queue) if t.title.startswith("收到新缺陷")]
            assert (toast.system, toast.quiet) == ("new_defect", False)

    async def test_a_new_defect_notification_switched_off_sends_nothing(self, aw):
        notifier = Notifier(
            aw.repo, aw.bus, aw.clock, preferences=lambda: aw.settings.model_copy(update={"notify_new_defect": False})
        )
        queue = aw.bus.subscribe()
        notifier.notify("收到新缺陷", "x", "new", None, category="new_defect", system="new_defect")
        assert drain_toasts(queue) == []

    async def test_quiet_toasts_never_carry_it(self, aw):
        aw.settings.auto_process = False
        queue = aw.bus.subscribe()
        await add(aw, "BUG-1")
        await aw.commands.pin_defect("BUG-1")
        Notifier(aw.repo, aw.bus, aw.clock).notify("x", "y", "ok", None, quiet=True, system="ready")
        quiets = [t for t in drain_toasts(queue) if t.quiet]
        assert quiets and all(t.system is None for t in quiets)

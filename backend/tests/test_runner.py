"""运行器和修复图的测试:真实的 git 仓库 + 假的改代码,验证完整流程、暂停恢复、崩溃重启。"""

import asyncio

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from fix_mate.adapters.fakes import FakeCodeFixer
from fix_mate.engine.checkpoints import open_checkpointer
from fix_mate.engine.external import CodeFixerError
from fix_mate.engine.ports import Failed, Fixed, NeedsInfo, RunRef, Skipped
from fix_mate.engine.runner import GraphRunner
from tests.conftest import MemorySessions, make_defect
from tests.git_helpers import Repos, run


class Recorder:
    """记录运行器汇报的所有事。"""

    def __init__(self):
        self.events: list[tuple] = []
        #: 汇报的每笔花费
        self.costs: list[float] = []
        self.result = None
        self.done = asyncio.Event()

    def step_started(self, run, step):
        self.events.append(("step", step))

    def rebased(self, run):
        self.events.append(("rebased",))

    def cost_spent(self, run, usd):
        self.costs.append(usd)

    def notes_used(self, run, note_ids):
        self.events.append(("notes_used", tuple(note_ids)))

    def source_media_read(self, run, info):
        self.events.append(("source_media", info))

    def finished(self, run, result):
        self.result = result
        self.done.set()

    @property
    def steps(self):
        return [e[1] for e in self.events if e[0] == "step"]

    async def wait_finished(self):
        await asyncio.wait_for(self.done.wait(), 10)
        return self.result

    async def wait_step(self, step):
        for _ in range(500):
            if step in self.steps:
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"等不到第 {step} 步,实际 {self.steps}")


DEFECTS = {
    "BUG-1": make_defect("BUG-1", title="登录页无响应"),
    "SUG-1": make_defect("SUG-1", type="建议", title="希望改文案"),
}


@pytest.fixture
def repos(tmp_path):
    return Repos(tmp_path)


def make_runner(repos, checkpointer=None, sessions=None, fixer=None, **kw):
    return GraphRunner(
        fixer=fixer or FakeCodeFixer(delay=0.03),
        workspace=repos.workspace,
        sessions=sessions or MemorySessions(),
        checkpointer=checkpointer or InMemorySaver(),
        load_defect=lambda defect_id: DEFECTS[defect_id],
        repo_dir=repos.clone,
        **kw,
    )


def demo_name(sessions, defect_id="BUG-1"):
    """假改代码为这个缺陷写的文件名(随 AI 会话变化)。"""
    return f"fixmate-demo/{defect_id}-{sessions.get(defect_id)[-6:]}.md"


def worktree_dir(repos, defect_id="BUG-1"):
    return repos.clone.parent / "worktrees" / defect_id


async def test_a_fixable_defect_runs_through_all_steps_and_ends_with_a_single_commit(repos):
    sessions = MemorySessions()
    rec, runner = Recorder(), make_runner(repos, sessions=sessions)
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    result = await rec.wait_finished()

    assert isinstance(result, Fixed)
    assert rec.steps == [0, 1, 2, 2, 2]  # 判断、建分支、改代码、检查、整理(界面上后三个都是改代码)
    fix = result.fix
    assert fix.branch == "fixmate/BUG-1" and fix.confidence == 90
    assert [f.name for f in fix.files] == [demo_name(sessions)] and fix.files[0].additions == 3
    assert run(repos.clone, "rev-list", "--count", f"{result.base_commit}..{fix.commit}") == "1"
    assert run(repos.clone, "log", "-1", "--format=%s", fix.commit) == "fix: BUG-1 登录页无响应"
    assert not worktree_dir(repos).exists()  # 工作目录已删除,分支保留
    assert run(repos.clone, "branch", "--list", "fixmate/BUG-1")


async def test_assessment_handoff_reaches_the_repair_stage(repos):
    from dataclasses import replace

    from fix_mate.engine.external import AssessmentHandoff

    handoff: AssessmentHandoff = {
        "locations": [{"path": "a.txt", "symbol": "", "evidence": "核对到相关内容"}],
        "image_facts": [{"image_id": "img-local", "observation": "画面显示 A17"}],
    }

    class WithHandoff(FakeCodeFixer):
        async def assess(self, *args, **kwargs):
            return replace(await super().assess(*args, **kwargs), handoff=handoff)

        async def fix(self, *args, **kwargs):
            assert kwargs["handoff"] == handoff and kwargs["assessment"]
            return await super().fix(*args, **kwargs)

    rec = Recorder()
    make_runner(repos, fixer=WithHandoff(delay=0)).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    assert isinstance(await rec.wait_finished(), Fixed)


async def test_an_unfixable_defect_is_skipped_without_creating_a_branch(repos):
    rec, runner = Recorder(), make_runner(repos)
    runner.start(RunRef("SUG-1", 1), DEFECTS["SUG-1"], False, rec)
    result = await rec.wait_finished()

    assert isinstance(result, Skipped) and result.reason  # 理由原文,调度器转给用户确认,不写「已自动跳过」
    assert rec.steps == [0]
    assert run(repos.clone, "branch", "--list", "fixmate/*") == ""


async def test_pausing_during_write_code_saves_progress_and_resuming_finishes_the_work(repos):
    sessions, checkpointer = MemorySessions(), InMemorySaver()
    runner = make_runner(repos, checkpointer, sessions)
    first = Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
    await first.wait_step(2)
    await runner.pause(RunRef("BUG-1", 1))

    assert first.result is None  # 被暂停的不会汇报「结束」
    assert not worktree_dir(repos).exists()  # 目录已删除
    assert "wip: BUG-1" in run(repos.clone, "log", "fixmate/BUG-1", "--format=%s")  # 进度存成了临时提交
    session_before = sessions.get("BUG-1")
    assert session_before

    second = Recorder()
    runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, second)
    result = await second.wait_finished()
    assert isinstance(result, Fixed)
    assert sessions.get("BUG-1") == session_before  # 接着同一个 AI 会话
    # 暂停前后的改动合在了一起,没有重复,而且只有一个提交
    assert result.fix.files[0].additions == 3
    assert run(repos.clone, "rev-list", "--count", f"{result.base_commit}..{result.fix.commit}") == "1"
    assert second.steps[0] == 1 and 0 not in second.steps  # 恢复时重新准备工作目录,但不会让 AI 重新判断一次


async def test_the_cost_of_every_ai_call_is_reported_including_the_interrupted_one(repos):
    runner = make_runner(repos, InMemorySaver(), MemorySessions())
    first = Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
    await first.wait_step(2)
    await runner.pause(RunRef("BUG-1", 1))
    assert first.costs == [0.125, 0.125]  # 判断,以及被打断的那次修复:花出去的钱照样汇报

    second = Recorder()
    runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, second)
    await second.wait_finished()
    assert second.costs == [0.125]  # 恢复后只有接着做的那次修复,不会重新判断


async def test_a_failed_ai_call_reports_its_cost_before_the_failure(repos):
    class Failing(FakeCodeFixer):
        async def assess(self, defect, repo_dir, comments=(), *a, **kw):
            raise CodeFixerError("超出了费用上限", cost=0.5)

    rec, runner = Recorder(), make_runner(repos, fixer=Failing(delay=0))
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    result = await rec.wait_finished()
    assert isinstance(result, Failed) and rec.costs == [0.5]


async def test_pausing_before_the_workspace_exists_is_harmless(repos):
    runner, rec = make_runner(repos), Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    await runner.pause(RunRef("BUG-1", 1))  # 此时多半还在判断阶段
    assert rec.result is None and not worktree_dir(repos).exists()

    again = Recorder()
    runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, again)
    assert isinstance(await again.wait_finished(), Fixed)


async def test_pausing_a_finished_run_does_nothing(repos):
    runner, rec = make_runner(repos), Recorder()
    ref = RunRef("BUG-1", 1)
    runner.start(ref, DEFECTS["BUG-1"], False, rec)
    await rec.wait_finished()
    await runner.pause(ref)  # 已经结束,不应报错也不应卡住


async def test_resuming_after_a_crash_continues_from_the_checkpoint(repos, tmp_path):
    """进程「崩溃」(强制停掉),换全新的检查点连接和运行器,仍能从上次的进度继续。"""
    db = str(tmp_path / "checkpoints.db")
    sessions = MemorySessions()

    async with open_checkpointer(db) as saver:
        runner, rec = make_runner(repos, saver, sessions), Recorder()
        runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        await rec.wait_step(2)
        await runner.shutdown()  # 相当于进程被终止

    async with open_checkpointer(db) as saver:
        runner, rec = make_runner(repos, saver, sessions), Recorder()
        runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, rec)
        result = await rec.wait_finished()
    assert isinstance(result, Fixed) and result.fix.files[0].additions == 3


async def test_resuming_after_main_moved_reports_the_rebase(repos):
    runner, first = make_runner(repos), Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
    await first.wait_step(2)
    await runner.pause(RunRef("BUG-1", 1))
    repos.colleague_commit("b.txt", "别人的改动\n", "colleague")  # 暂停期间 main 前进了

    second = Recorder()
    runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, second)
    result = await second.wait_finished()
    assert ("rebased",) in second.events
    assert isinstance(result, Fixed) and result.base_commit == repos.origin_main()


async def test_a_failure_is_reported_and_the_work_so_far_is_kept(repos):
    class Boom(FakeCodeFixer):
        async def fix(self, defect, workdir, **kw):
            (workdir / "half.txt").write_text("改了一半\n")
            raise RuntimeError("AI 服务不可用")

    runner, rec = make_runner(repos, fixer=Boom(delay=0)), Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    result = await rec.wait_finished()

    assert isinstance(result, Failed) and "AI 服务不可用" in result.message
    assert not worktree_dir(repos).exists()
    assert "half.txt" in run(repos.clone, "show", "--stat", "--format=", "fixmate/BUG-1")  # 改了一半的成果没丢


async def test_a_rebase_conflict_is_reported_as_a_failure(repos):
    sessions = MemorySessions()
    runner, first = make_runner(repos, sessions=sessions), Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
    await first.wait_step(2)
    await runner.pause(RunRef("BUG-1", 1))
    # 暂停前 FakeCodeFixer 只新增了 fixmate-demo 下的文件;让同事也在同一路径加一个内容不同的同名文件
    repos.colleague_commit(demo_name(sessions), "别人写的\n", "conflict")

    second = Recorder()
    runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, second)
    result = await second.wait_finished()
    assert isinstance(result, Failed) and "冲突" in result.message


async def test_starting_fresh_after_a_completed_run_clears_the_old_checkpoint(repos):
    checkpointer = InMemorySaver()
    runner, first = make_runner(repos, checkpointer), Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
    await first.wait_finished()

    second = Recorder()
    runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], False, second)  # 不是恢复,而是重新开始
    assert isinstance(await second.wait_finished(), Fixed)
    assert second.steps[0] == 0  # 从第一步重新开始,没有被旧检查点带偏


async def test_resuming_without_a_checkpoint_starts_from_the_beginning(repos):
    """演示数据里「已暂停」的缺陷没有检查点,要求恢复时应当从头做,而不是报错。"""
    runner, rec = make_runner(repos), Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], True, rec)
    assert isinstance(await rec.wait_finished(), Fixed)
    assert rec.steps[0] == 0


async def test_a_run_that_ignores_the_pause_signal_is_cancelled_as_a_last_resort(repos):
    class Stubborn(FakeCodeFixer):
        async def fix(self, defect, workdir, **kw):
            (workdir / "partial.txt").write_text("没存盘的修改\n")
            await asyncio.sleep(60)  # 不理会暂停信号

    runner, rec = make_runner(repos, fixer=Stubborn(delay=0), pause_timeout=0.2), Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    await rec.wait_step(2)
    await asyncio.wait_for(runner.pause(RunRef("BUG-1", 1)), 5)  # 超时后强制取消,不会一直卡住

    assert rec.result is None and not worktree_dir(repos).exists()
    assert "partial.txt" in run(repos.clone, "show", "--stat", "--format=", "fixmate/BUG-1")  # 强制取消时也保存了进度


async def test_an_ai_that_changed_nothing_is_reported_clearly(repos):
    class Lazy(FakeCodeFixer):
        async def fix(self, defect, workdir, **kw):
            from fix_mate.engine.external import FixReport

            return FixReport(summary=[], conclusion=[], session_id="s")  # 什么都没改

    runner, rec = make_runner(repos, fixer=Lazy(delay=0)), Recorder()
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    result = await rec.wait_finished()
    assert isinstance(result, Failed) and "没有产生任何代码修改" in result.message


class RecordingFixer(FakeCodeFixer):
    """记录 AI 在判断和改代码时收到了哪些评论。"""

    def __init__(self):
        super().__init__(delay=0.01)
        self.assessed_with: list[list] = []
        self.fixed_with: list[list] = []

    async def assess(self, defect, repo_dir, comments=(), *a, **kw):
        self.assessed_with.append(list(comments))
        return await super().assess(defect, repo_dir, comments, *a, **kw)

    async def fix(self, defect, workdir, **kw):
        self.fixed_with.append(list(kw.get("comments", ())))
        return await super().fix(defect, workdir, **kw)


def a_comment(text, at="2026-08-03 15:28:05"):
    from fix_mate.domain.models import DefectComment

    return DefectComment(author="王若冲", created_at=at, content=text)


class TestComments:
    """AI 处理缺陷时要读飞书评论:QA 补充的重现步骤、同事的结论都在里面。实时读取,读不到也不能挡住修复。"""

    async def test_the_comments_reach_the_ai_both_when_judging_and_when_fixing(self, repos):
        fixer, rec = RecordingFixer(), Recorder()

        async def fetch(defect_id):
            return [a_comment("重现步骤:点开活动再返回")]

        make_runner(repos, fixer=fixer, fetch_comments=fetch).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        assert isinstance(await rec.wait_finished(), Fixed)
        assert [c.content for c in fixer.assessed_with[0]] == ["重现步骤:点开活动再返回"]
        assert [c.content for c in fixer.fixed_with[0]] == ["重现步骤:点开活动再返回"]

    async def test_they_are_read_fresh_each_time_not_remembered(self, repos):
        """QA 在用户点开始之前补的信息也要用上,所以不能用导入时的快照。"""
        fixer, calls = RecordingFixer(), []

        async def fetch(defect_id):
            calls.append(defect_id)
            return [a_comment(f"第 {len(calls)} 次读到的")]

        rec = Recorder()
        make_runner(repos, fixer=fixer, fetch_comments=fetch).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        await rec.wait_finished()
        assert calls == ["BUG-1", "BUG-1"]  # 判断前读一次,改代码前再读一次
        assert fixer.assessed_with[0][0].content != fixer.fixed_with[0][0].content

    async def test_a_failure_to_read_does_not_stop_the_fix_and_the_judgement_says_so(self, repos):
        fixer, rec = RecordingFixer(), Recorder()

        async def fetch(defect_id):
            raise RuntimeError("飞书没有及时响应")

        make_runner(repos, fixer=fixer, fetch_comments=fetch).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        result = await rec.wait_finished()
        assert isinstance(result, Fixed)  # 修复照常完成
        assert fixer.assessed_with == [[]] and fixer.fixed_with == [[]]  # AI 没有拿到评论
        assert "飞书评论没能读取" in result.fix.judge and "飞书没有及时响应" in result.fix.judge
        assert "只依据标题和描述" in result.fix.judge

    async def test_without_a_reader_nothing_changes(self, repos):
        fixer, rec = RecordingFixer(), Recorder()
        make_runner(repos, fixer=fixer).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        result = await rec.wait_finished()
        assert isinstance(result, Fixed) and "评论" not in result.fix.judge
        assert fixer.assessed_with == [[]]

    async def test_a_defect_the_team_decided_not_to_fix_is_skipped_with_the_reason_from_the_ai(self, repos):
        """评论里写了「暂时不改」,AI 判为不可修复并引用它(这里用假 AI 模拟它的判断,验证这条路径通畅)。"""
        from fix_mate.engine.external import Assessment

        class DecidedNotToFix(RecordingFixer):
            async def assess(self, defect, repo_dir, comments=(), *a, **kw):
                skip = any("暂时不改" in c.content for c in comments)
                return (
                    Assessment("unfixable", 80, "评论里说了「暂时不改了」,所以不处理。")
                    if skip
                    else Assessment("fixable", 90, "可修复")
                )

        async def fetch(defect_id):
            return [a_comment("上面的方案仍然不成熟,暂时不改了")]

        rec = Recorder()
        make_runner(repos, fixer=DecidedNotToFix(), fetch_comments=fetch).start(
            RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec
        )
        result = await rec.wait_finished()
        assert isinstance(result, Skipped) and "暂时不改" in result.reason


class MediaSpyFixer(FakeCodeFixer):
    """记录判断和改代码时收到的飞书图片。"""

    def __init__(self):
        super().__init__(delay=0)
        self.assessed_media: list = []
        self.fixed_media: list = []

    async def assess(self, defect, repo_dir, comments=(), notes=(), **kw):
        self.assessed_media.append(kw.get("media"))
        return await super().assess(defect, repo_dir, comments, notes, **kw)

    async def fix(self, defect, workdir, **kw):
        self.fixed_media.append(kw.get("media"))
        return await super().fix(defect, workdir, **kw)


class TestSourceMedia:
    """飞书里的图片:判断和改代码都要带上,摘要汇报给调度器;读不到不挡住修复,判断说明里提示。"""

    @staticmethod
    def a_media(tmp_path):
        from fix_mate.engine.external import MediaImage, SourceMedia

        return SourceMedia((MediaImage("描述图 1", tmp_path / "a.png"),), ("v.mp4",), ("a.zip",), failed=1, skipped=2)

    async def test_the_media_reaches_both_calls_and_the_summary_is_reported(self, repos, tmp_path):
        media, fixer, rec, asked = self.a_media(tmp_path), MediaSpyFixer(), Recorder(), []

        async def source_media(defect):
            asked.append(defect.id)
            return media

        make_runner(repos, fixer=fixer, source_media=source_media).start(
            RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec
        )
        assert isinstance(await rec.wait_finished(), Fixed)
        assert fixer.assessed_media == [media] and fixer.fixed_media == [media]
        assert asked == ["BUG-1", "BUG-1"]  # 判断前一次,改代码前一次(第二次命中缓存,不重复下载)
        infos = [e[1] for e in rec.events if e[0] == "source_media"]
        assert len(infos) == 2 and infos[0] == infos[1]  # 两次汇报的摘要相同
        info = infos[0]
        assert (info.images, info.videos, info.others, info.failed, info.skipped) == (1, ["v.mp4"], ["a.zip"], 1, 2)

    async def test_a_failure_to_read_does_not_stop_the_fix_and_the_judgement_says_so(self, repos):
        fixer, rec = MediaSpyFixer(), Recorder()

        async def source_media(defect):
            raise RuntimeError("meegle 的登录已失效")

        make_runner(repos, fixer=fixer, source_media=source_media).start(
            RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec
        )
        result = await rec.wait_finished()
        assert isinstance(result, Fixed)  # 修复照常完成
        assert fixer.assessed_media == [None] and fixer.fixed_media == [None]
        assert "飞书里的图片没能读取" in result.fix.judge and "meegle 的登录已失效" in result.fix.judge
        assert not [e for e in rec.events if e[0] == "source_media"]  # 没读到就不汇报摘要,界面保持原样

    async def test_without_a_source_nothing_is_passed_or_reported(self, repos):
        fixer, rec = MediaSpyFixer(), Recorder()
        make_runner(repos, fixer=fixer).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        result = await rec.wait_finished()
        assert fixer.assessed_media == [None] and "图片" not in result.fix.judge
        assert not [e for e in rec.events if e[0] == "source_media"]


class TestVerdicts:
    """判断有三种结论:能修继续往下,信息不足和不可修复到此为止,各自变成不同的结果。"""

    def test_routing_after_the_assessment_is_three_way(self):
        from langgraph.graph import END

        from fix_mate.engine.fix_graph import route_after_assess, route_at_start

        assert route_after_assess({"verdict": "fixable"}) == "prepare_workspace"
        assert route_after_assess({"verdict": "needs_info"}) == END
        assert route_after_assess({"verdict": "unfixable"}) == END
        # 恢复时:只有判断过「可修复」的才跳过判断。信息不足的缺陷对方回复后重新处理,必须重新判断
        assert route_at_start({"verdict": "fixable"}) == "prepare_workspace"
        assert route_at_start({"verdict": "needs_info"}) == "assess"
        assert route_at_start({"verdict": "unfixable"}) == "assess"
        assert route_at_start({}) == "assess"

    async def test_needs_info_ends_the_run_with_the_questions_and_no_branch(self, repos):
        fixer, rec = FakeCodeFixer(delay=0), Recorder()
        fixer.request_needs_info("BUG-1")
        make_runner(repos, fixer=fixer).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        result = await rec.wait_finished()

        assert isinstance(result, NeedsInfo)
        assert result.questions == [
            "是在 Android 还是 iOS 上出现的?什么机型和系统版本?",
            "能稳定复现吗?具体的操作步骤是什么?",
        ]
        assert result.repro is not None and result.repro.status == "unclear"
        assert rec.steps == [0] and rec.costs == [0.125]  # 只做了判断,花的钱照常汇报
        assert run(repos.clone, "branch", "--list", "fixmate/*") == ""

    async def test_unfixable_is_skipped_with_the_reason(self, repos):
        rec = Recorder()
        make_runner(repos).start(RunRef("SUG-1", 1), DEFECTS["SUG-1"], False, rec)
        result = await rec.wait_finished()
        assert isinstance(result, Skipped) and "没有确定的代码修改目标" in result.reason

    async def test_fixable_carries_the_inferred_reproduction_path_and_the_judgement_text(self, repos):
        rec = Recorder()
        make_runner(repos).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        result = await rec.wait_finished()
        assert isinstance(result, Fixed)
        assert result.fix.judge == "问题描述明确,可通过修改代码解决。"
        assert result.fix.repro is not None and result.fix.repro.status == "inferred"
        assert len(result.fix.repro.steps) == 3

    async def test_after_needs_info_a_second_run_assesses_again_and_goes_on_to_fix(self, repos):
        """对方回复后重新处理:同一个缺陷第二次运行(缺陷里 step 不为空,按「恢复」启动)要重新判断,不能沿用旧结论。"""
        checkpointer = InMemorySaver()
        fixer = FakeCodeFixer(delay=0)
        fixer.request_needs_info("BUG-1")  # 只生效一次
        runner, first = make_runner(repos, checkpointer, fixer=fixer), Recorder()
        runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
        assert isinstance(await first.wait_finished(), NeedsInfo)

        second = Recorder()
        runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, second)
        result = await second.wait_finished()
        assert isinstance(result, Fixed)
        assert second.steps[0] == 0  # 从判断重新开始

    async def test_the_reply_in_the_comments_reaches_the_next_assessment(self, repos):
        from fix_mate.adapters.fakes import INSUFFICIENT_REPLY

        async def fetch(defect_id):
            return [a_comment(INSUFFICIENT_REPLY)]

        rec = Recorder()
        make_runner(repos, fetch_comments=fetch).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        assert isinstance(await rec.wait_finished(), NeedsInfo)  # 回复了但仍然说不清:再次信息不足


def a_note(note_id, text="补充", at=None):
    from datetime import UTC, datetime

    from fix_mate.domain.models import DefectNote

    return DefectNote(id=note_id, text=text, created_at=at or datetime(2026, 8, 4, 9, 0, tzinfo=UTC))


def note_views(defect):
    """和运行时一样:缺陷上的每条补充对应一个 NoteView(这里没有图片)。"""
    from fix_mate.engine.external import NoteView

    return [NoteView(text=n.text, image_paths=(), at=n.created_at) for n in defect.notes]


class SpyFixer(FakeCodeFixer):
    """记录判断和改代码时收到的补充、会话号,以及改代码开始时工作目录里已经有什么。"""

    def __init__(self, delay=0.03):
        super().__init__(delay=delay)
        self.assessed: list[dict] = []
        self.fixed: list[dict] = []

    async def assess(self, defect, repo_dir, comments=(), notes=(), **kw):
        self.assessed.append({"notes": [n.text for n in notes], "session": kw.get("session_id")})
        return await super().assess(defect, repo_dir, comments, notes, **kw)

    async def fix(self, defect, workdir, **kw):
        existing = (
            sorted(p.name for p in (workdir / "fixmate-demo").glob("*")) if (workdir / "fixmate-demo").exists() else []
        )
        self.fixed.append(
            {"notes": [n.text for n in kw.get("notes", ())], "session": kw.get("session_id"), "existing": existing}
        )
        return await super().fix(defect, workdir, **kw)


class TestNotes:
    """补充信息随每次 AI 调用带入;被打断后恢复,带着会话和最新的补充接着做,不从头来。"""

    @pytest.fixture(autouse=True)
    def with_a_note(self, monkeypatch):
        monkeypatch.setitem(
            DEFECTS, "BUG-1", make_defect("BUG-1", title="登录页无响应", notes=[a_note("n1", "第一条")])
        )

    async def test_notes_reach_both_calls_and_are_reported_as_used(self, repos):
        fixer, rec = SpyFixer(), Recorder()
        make_runner(repos, fixer=fixer, note_views=note_views).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        assert isinstance(await rec.wait_finished(), Fixed)
        assert fixer.assessed[0]["notes"] == ["第一条"] and fixer.fixed[0]["notes"] == ["第一条"]
        assert ("notes_used", ("n1",)) in rec.events

    async def test_without_a_note_source_nothing_is_passed_or_reported(self, repos):
        fixer, rec = SpyFixer(), Recorder()
        make_runner(repos, fixer=fixer).start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        await rec.wait_finished()
        assert fixer.assessed[0]["notes"] == [] and not [e for e in rec.events if e[0] == "notes_used"]

    async def test_interrupting_the_assessment_keeps_its_session_and_the_resume_gets_the_new_note(self, repos):
        sessions, checkpointer, fixer = MemorySessions(), InMemorySaver(), SpyFixer(delay=0.5)
        runner = make_runner(repos, checkpointer, sessions, fixer, note_views=note_views)
        first = Recorder()
        runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
        await first.wait_step(0)
        await runner.pause(RunRef("BUG-1", 1))  # 判断还没做完就被打断

        assert first.result is None and first.costs == [0.125]  # 没有结论,但被打断的这次调用花的钱照样汇报
        saved = sessions.get("assess:BUG-1")
        assert saved and sessions.get("BUG-1") is None  # 判断的会话保住了,和修复的会话互不干扰
        assert fixer.assessed[0]["session"] is None

        DEFECTS["BUG-1"].notes.append(a_note("n2", "第二条"))  # 打断时用户补充了信息
        fixer._delay = 0.03
        second = Recorder()
        runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, second)
        assert isinstance(await second.wait_finished(), Fixed)
        assert fixer.assessed[1] == {"notes": ["第一条", "第二条"], "session": saved}  # 接着同一个判断会话
        assert fixer.fixed[0]["notes"] == ["第一条", "第二条"] and second.steps[0] == 0
        assert sessions.get("assess:BUG-1") == saved  # 判断完成后会话也不清掉

    async def test_interrupting_write_code_resumes_the_fix_session_with_the_new_note_and_skips_assess(self, repos):
        sessions, checkpointer, fixer = MemorySessions(), InMemorySaver(), SpyFixer()
        runner = make_runner(repos, checkpointer, sessions, fixer, note_views=note_views)
        first = Recorder()
        runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
        await first.wait_step(2)
        await runner.pause(RunRef("BUG-1", 1))
        fix_session = sessions.get("BUG-1")
        assert fix_session and sessions.get("assess:BUG-1")  # 检查点里已有「可修复」的结论,两个会话都在

        DEFECTS["BUG-1"].notes.append(a_note("n2", "第二条"))
        second = Recorder()
        runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], True, second)
        result = await second.wait_finished()
        assert isinstance(result, Fixed) and len(fixer.assessed) == 1  # 不重新判断
        assert fixer.fixed[1]["session"] == fix_session and fixer.fixed[1]["notes"] == ["第一条", "第二条"]
        assert result.fix.files[0].additions == 3  # 暂停前后的改动合在一起,没有重做

    async def test_a_note_added_while_running_is_used_by_the_next_call(self, repos):
        """补充是每次调用前现取的,不是启动时的快照:判断期间加的,改代码时就带上了。"""
        fixer, rec = SpyFixer(), Recorder()
        runner = make_runner(repos, fixer=fixer, note_views=note_views)
        runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        await rec.wait_step(1)
        DEFECTS["BUG-1"].notes.append(a_note("n2", "第二条"))
        await rec.wait_finished()
        assert fixer.assessed[0]["notes"] == ["第一条"] and fixer.fixed[0]["notes"] == ["第一条", "第二条"]


class TestReevaluate:
    """重新处理(runner.reset + 以 resume=False 重新开始):丢弃结论,保留判断会话、分支和修复会话。"""

    async def test_it_assesses_in_the_old_session_reuses_the_branch_and_continues_the_fix_session(self, repos):
        sessions, checkpointer, fixer = MemorySessions(), InMemorySaver(), SpyFixer()
        runner = make_runner(repos, checkpointer, sessions, fixer)
        first = Recorder()
        runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, first)
        done = await first.wait_finished()
        assert isinstance(done, Fixed)
        assess_session, fix_session = sessions.get("assess:BUG-1"), sessions.get("BUG-1")
        assert assess_session and fix_session and assess_session != fix_session
        old_commit = done.fix.commit

        assert await runner.reset("BUG-1") is True  # 分支还在
        assert await checkpointer.aget_tuple({"configurable": {"thread_id": "BUG-1"}}) is None  # 结论(检查点)丢了
        assert run(repos.clone, "branch", "--list", "fixmate/BUG-1")

        second = Recorder()
        runner.start(RunRef("BUG-1", 2), DEFECTS["BUG-1"], False, second)  # step=None:重新开始,不是恢复
        result = await second.wait_finished()
        assert isinstance(result, Fixed) and second.steps[0] == 0  # 从判断开始
        assert fixer.assessed[1]["session"] == assess_session  # 判断接着上次的会话
        assert fixer.fixed[1]["session"] == fix_session  # 改代码接着修复会话
        assert fixer.fixed[1]["existing"] == [f"BUG-1-{fix_session[-6:]}.md"]  # 工作目录从原来的分支重建,上次的改动还在
        assert sessions.get("assess:BUG-1") == assess_session and sessions.get("BUG-1") == fix_session
        assert result.fix.files[0].additions == 3
        assert run(repos.clone, "rev-list", "--count", f"{result.base_commit}..{result.fix.commit}") == "1"
        assert run(repos.clone, "show", "--format=", "--stat", result.fix.commit) == run(
            repos.clone, "show", "--format=", "--stat", old_commit
        )  # 方案内容没丢(没有新改动时压出来的仍是同一份)

    async def test_it_reports_when_the_branch_is_gone(self, repos):
        runner = make_runner(repos)
        assert await runner.reset("BUG-1") is False  # 从没建过分支
        rec = Recorder()
        runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
        await rec.wait_finished()
        await runner.discard("BUG-1")
        assert await runner.reset("BUG-1") is False

    async def test_a_leftover_worktree_is_saved_as_a_commit_and_removed_but_the_branch_stays(self, repos):
        runner = make_runner(repos)
        prepared = await repos.workspace.prepare("BUG-1")  # 模拟中断留下的工作目录
        (prepared.path / "half.txt").write_text("改了一半\n")
        assert await runner.reset("BUG-1") is True
        assert not worktree_dir(repos).exists()
        assert "half.txt" in run(repos.clone, "show", "--stat", "--format=", "fixmate/BUG-1")  # 改动存进了临时提交


class ScriptedChecker:
    """按顺序给出每次检查的结果。"""

    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.calls = 0

    async def check(self, workdir, base_commit):
        self.calls += 1
        return self.rounds.pop(0) if len(self.rounds) > 1 else self.rounds[0]


class ProblemsRecordingFixer(FakeCodeFixer):
    def __init__(self):
        super().__init__(delay=0.01)
        self.problems: list[str] = []

    async def fix(self, *args, problems="", **kw):
        self.problems.append(problems)
        return await super().fix(*args, problems=problems, **kw)


async def test_the_check_results_end_up_on_the_fix(repos):
    from fix_mate.engine.external import CheckItem

    checker = ScriptedChecker(
        [CheckItem("coffee 语法", "ok", "都能编译"), CheckItem("项目自带检查", "warn", "第 4 行")]
    )
    rec, runner = Recorder(), make_runner(repos, checker=checker)
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    result = await rec.wait_finished()
    assert [(c.name, c.status) for c in result.fix.checks] == [("coffee 语法", "ok"), ("项目自带检查", "warn")]
    assert checker.calls == 1  # 只有警告:不让 AI 再修


async def test_a_syntax_error_makes_the_ai_fix_it_once_and_the_final_result_is_kept(repos):
    from fix_mate.engine.external import CheckItem

    checker = ScriptedChecker(
        [CheckItem("coffee 语法", "fail", "A.coffee:1:5: error: missing )")],
        [CheckItem("coffee 语法", "ok", "都能编译")],
    )
    fixer = ProblemsRecordingFixer()
    rec, runner = Recorder(), make_runner(repos, fixer=fixer, checker=checker)
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    result = await rec.wait_finished()
    assert fixer.problems[0] == "" and "missing )" in fixer.problems[1]  # 第二次调用是修检查发现的错误
    assert checker.calls == 2
    [check] = result.fix.checks
    assert check.status == "ok" and "AI 已根据第一次检查的错误修改过一次" in check.detail


async def test_an_error_that_is_still_there_after_one_fix_is_left_for_the_user_and_no_third_try(repos):
    from fix_mate.engine.external import CheckItem

    still = [CheckItem("coffee 语法", "fail", "A.coffee:1:5: error")]
    checker, fixer = ScriptedChecker(still), ProblemsRecordingFixer()
    rec, runner = Recorder(), make_runner(repos, fixer=fixer, checker=checker)
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    result = await rec.wait_finished()
    assert isinstance(result, Fixed) and result.fix.checks[0].status == "fail"  # 仍然出方案,让用户看到
    assert len(fixer.problems) == 2 and checker.calls == 2


async def test_without_a_checker_the_fix_simply_has_no_checks(repos):
    rec, runner = Recorder(), make_runner(repos)
    runner.start(RunRef("BUG-1", 1), DEFECTS["BUG-1"], False, rec)
    assert (await rec.wait_finished()).fix.checks == []

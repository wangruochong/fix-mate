"""运行器和修复图的测试:真实的 git 仓库 + 假的改代码,验证完整流程、暂停恢复、崩溃重启。"""

import asyncio

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from fix_mate.adapters.fakes import FakeCodeFixer
from fix_mate.engine.checkpoints import open_checkpointer
from fix_mate.engine.external import CodeFixerError
from fix_mate.engine.ports import Failed, Fixed, NeedsInfo, RunRef, Skipped
from fix_mate.engine.runner import GraphRunner
from tests.conftest import make_defect
from tests.git_helpers import Repos, run


class MemorySessions:
    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, defect_id):
        return self.data.get(defect_id)

    def save(self, defect_id, session_id):
        self.data[defect_id] = session_id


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
    assert rec.steps == [0, 1, 2, 2]  # 判断、建分支、改代码、整理(界面上仍是改代码)
    fix = result.fix
    assert fix.branch == "fixmate/BUG-1" and fix.confidence == 90
    assert [f.name for f in fix.files] == [demo_name(sessions)] and fix.files[0].additions == 3
    assert run(repos.clone, "rev-list", "--count", f"{result.base_commit}..{fix.commit}") == "1"
    assert run(repos.clone, "log", "-1", "--format=%s", fix.commit) == "fix: BUG-1 登录页无响应"
    assert not worktree_dir(repos).exists()  # 工作目录已删除,分支保留
    assert run(repos.clone, "branch", "--list", "fixmate/BUG-1")


async def test_an_unfixable_defect_is_skipped_without_creating_a_branch(repos):
    rec, runner = Recorder(), make_runner(repos)
    runner.start(RunRef("SUG-1", 1), DEFECTS["SUG-1"], False, rec)
    result = await rec.wait_finished()

    assert isinstance(result, Skipped) and "已自动跳过" in result.reason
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
        async def assess(self, defect, repo_dir, comments=()):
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

    async def assess(self, defect, repo_dir, comments=()):
        self.assessed_with.append(list(comments))
        return await super().assess(defect, repo_dir, comments)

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
            async def assess(self, defect, repo_dir, comments=()):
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

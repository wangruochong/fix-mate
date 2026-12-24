"""集成测试:调度器 + 命令 + 真实的 AI 引擎(LangGraph)+ 真实的 git 仓库 + 假的改代码。

验证整条链路:从「缺陷排队被自动处理」到「缺陷进入待审核」,以及置顶让位、暂停、崩溃后的恢复。
"""

import asyncio
from dataclasses import dataclass

import pytest

from fix_mate.adapters.fakes import FakeCodeFixer
from fix_mate.clock import FakeClock
from fix_mate.domain.settings import AppSettings
from fix_mate.engine.checkpoints import open_checkpointer
from fix_mate.engine.external import NoteView
from fix_mate.engine.runner import GraphRunner
from fix_mate.engine.stub import StubExecutor
from fix_mate.services.attachments import AttachmentStore
from fix_mate.services.commands import Commands
from fix_mate.services.events import EventBus
from fix_mate.services.notifier import Notifier
from fix_mate.services.scheduler import Scheduler
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository, RepositorySessions
from tests.conftest import NOW, make_defect
from tests.git_helpers import Repos, run


@dataclass
class Real:
    repos: Repos
    repo: Repository
    commands: Commands
    scheduler: Scheduler
    runner: GraphRunner
    saver: object
    settings: AppSettings

    async def start_auto(self):
        """打开自动处理,让调度开始工作。(fixture 里先关着,测试可以先布置好再开始,避免和后台处理抢跑。)"""
        self.settings.auto_process = True
        async with self.scheduler.lock:
            await self.scheduler.reconcile()

    def defect(self, defect_id):
        return self.repo.get_defect(defect_id)

    async def wait_state(self, defect_id, state, timeout=15.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while self.defect(defect_id).state != state:
            assert asyncio.get_running_loop().time() < deadline, (
                f"{defect_id} 一直没有变成 {state},现在是 {self.defect(defect_id).state}"
            )
            await asyncio.sleep(0.01)
        await self.scheduler.drain()

    def worktree(self, defect_id):
        return self.repos.clone.parent / "worktrees" / defect_id

    def branch_log(self, defect_id):
        return run(self.repos.clone, "log", f"fixmate/{defect_id}", "--format=%s").splitlines()


def build(repos, repo, saver, settings) -> tuple[GraphRunner, Scheduler, Commands]:
    bus = EventBus(coalesce_seconds=0)
    clock = FakeClock(NOW)
    notifier = Notifier(repo, bus, clock)
    store = AttachmentStore(repos.clone.parent / "attachments")
    runner = GraphRunner(
        fixer=FakeCodeFixer(delay=0.03),
        workspace=repos.workspace,
        sessions=RepositorySessions(repo),
        checkpointer=saver,
        load_defect=lambda defect_id: repo.get_defect(defect_id),
        repo_dir=repos.clone,
        note_views=lambda d: [
            NoteView(text=n.text, image_paths=tuple(store.paths(d.id, n.id)), at=n.created_at) for n in d.notes
        ],
    )
    scheduler = Scheduler(repo, runner, bus, notifier, clock, settings=lambda: settings)
    stub = StubExecutor(interval=None)
    return runner, scheduler, Commands(repo, scheduler, stub, bus, notifier, clock, attachments=store)


@pytest.fixture
async def real(tmp_path):
    repos = Repos(tmp_path)
    repo = Repository(open_database(":memory:"))
    for d in ("BUG-2", "BUG-3", "BUG-4"):
        repo.save_defect(make_defect(d, title=f"缺陷 {d}"))
    settings = AppSettings(auto_process=False)
    async with open_checkpointer(":memory:") as saver:
        runner, scheduler, commands = build(repos, repo, saver, settings)
        await scheduler.start()
        yield Real(repos, repo, commands, scheduler, runner, saver, settings)
        await commands.shutdown()
        await scheduler.stop()


async def test_queued_defects_are_processed_for_real_one_by_one_in_arrival_order(real):
    await real.start_auto()
    await real.wait_state("BUG-2", "review")
    fix = real.defect("BUG-2").fix
    assert fix.branch == "fixmate/BUG-2" and fix.files[0].name.startswith("fixmate-demo/BUG-2-")
    assert not real.worktree("BUG-2").exists()  # 目录已删除,分支保留
    assert real.branch_log("BUG-2")[0] == "fix: BUG-2 缺陷 BUG-2"

    await real.wait_state("BUG-3", "review")  # 接着处理下一个
    assert real.defect("BUG-3").fix.branch == "fixmate/BUG-3"


@pytest.mark.parametrize("test_path", ["client/test/ZimMiniMerge4ClearLog.coffee", "tools/test_map_task_progress.js"])
async def test_reprocessing_drops_an_empty_test_script_from_the_previous_review(real, test_path):
    class LeavesOldScript(FakeCodeFixer):
        async def fix(self, defect, workdir, **kwargs):
            if defect.id == "BUG-2":
                script = workdir / test_path
                if script.exists():
                    assert script.read_text() == "temporary checks\n"
                    script.write_text("")
                else:
                    script.parent.mkdir(parents=True)
                    script.write_text("temporary checks\n")
            return await super().fix(defect, workdir, **kwargs)

    real.runner._fixer = LeavesOldScript(delay=0.01)
    await real.start_auto()
    await real.wait_state("BUG-2", "review")
    old = real.defect("BUG-2").fix
    assert test_path in {f.name for f in old.files}

    await real.commands.reprocess("BUG-2")
    await real.wait_state("BUG-2", "review")
    current = real.defect("BUG-2").fix
    assert current.commit != old.commit and test_path not in {f.name for f in current.files}
    assert run(real.repos.clone, "ls-tree", "-r", "--name-only", current.commit, "--", test_path) == ""
    assert run(real.repos.clone, "show", f"{old.commit}:{test_path}") == "temporary checks"
    assert real.repos.origin_file("a.txt") == "line1\nline2\nline3"


async def test_a_pinned_defect_pauses_the_running_one_for_real_and_it_resumes_afterwards(real):
    await real.start_auto()
    for _ in range(500):  # 等 BUG-2 真的写出了第一段修改
        if list((real.worktree("BUG-2") / "fixmate-demo").glob("BUG-2-*.md")):
            break
        await asyncio.sleep(0.01)

    await real.commands.process_now("BUG-4")
    paused = real.defect("BUG-2")
    assert paused.state == "paused" and paused.pause.cause == "preempted"
    assert not real.worktree("BUG-2").exists()  # 暂停时目录被删除
    assert "wip: BUG-2" in real.branch_log("BUG-2")  # 做到一半的修改存成了临时提交

    await real.wait_state("BUG-4", "review")  # 置顶的先做完
    await real.wait_state("BUG-2", "review")  # 然后自动恢复被打断的
    fix = real.defect("BUG-2").fix
    assert fix.files[0].additions == 3  # 暂停前后的改动合在一起,没有重复
    assert run(real.repos.clone, "rev-list", "--count", f"origin/main..{fix.commit}") == "1"  # 最终只有一个提交


async def test_rejecting_with_discard_removes_the_branch(real):
    await real.start_auto()
    await real.wait_state("BUG-2", "review")
    assert run(real.repos.clone, "branch", "--list", "fixmate/BUG-2")
    await real.commands.reject("BUG-2", False, "other", "不要了")
    assert run(real.repos.clone, "branch", "--list", "fixmate/BUG-2") == ""


async def test_rejecting_with_keep_changes_keeps_the_branch(real):
    await real.start_auto()
    await real.wait_state("BUG-2", "review")
    await real.commands.reject("BUG-2", True, "other", "保留")
    assert run(real.repos.clone, "branch", "--list", "fixmate/BUG-2")


async def test_after_a_crash_the_interrupted_defect_continues_from_its_saved_progress(real):
    await real.start_auto()
    for _ in range(500):
        if real.worktree("BUG-2").exists():
            break
        await asyncio.sleep(0.01)
    assert real.defect("BUG-2").state == "analyzing"

    # 「崩溃」:停掉旧的调度器和运行器,数据库里仍然记着「处理中」
    await real.commands.shutdown()
    await real.scheduler.stop()
    assert real.defect("BUG-2").state in ("analyzing", "paused")

    # 「重启」:全新的调度器和运行器,共用同样的数据库和检查点
    runner, scheduler, commands = build(real.repos, real.repo, real.saver, real.settings)
    await scheduler.start()
    try:
        fresh = Real(real.repos, real.repo, commands, scheduler, runner, real.saver, real.settings)
        await fresh.wait_state("BUG-2", "review")
        assert fresh.defect("BUG-2").fix.files[0].additions == 3
    finally:
        await commands.shutdown()
        await scheduler.stop()


async def test_a_failure_pauses_the_defect_with_the_reason_and_moves_on(real):
    class Boom(FakeCodeFixer):
        async def assess(self, defect, repo_dir, comments=(), *a, **kw):
            if defect.id == "BUG-2":
                raise RuntimeError("AI 服务不可用")
            return await super().assess(defect, repo_dir, comments, *a, **kw)

    real.runner._fixer = Boom(delay=0.01)
    await real.start_auto()
    await real.wait_state("BUG-2", "paused")
    d = real.defect("BUG-2")
    assert d.pause.cause == "user" and d.pause.reason == "error" and "AI 服务不可用" in d.pause.note
    await real.wait_state("BUG-3", "review")  # 出错的不影响其它缺陷


# ---------------------------------------------------------------- 信息不足:真实的图 + 假改代码 + 假飞书 + Asker


@pytest.fixture
async def asking(tmp_path):
    """和 `real` 一样,但接上了假飞书和 Asker:缺陷的创建人是王梅,AI 判断信息不足时会 @ 她。"""
    from fix_mate.adapters.fakes import FakeFeishu
    from fix_mate.services.asker import Asker
    from fix_mate.services.devtools import DevTools

    repos = Repos(tmp_path)
    repo = Repository(open_database(":memory:"))
    for d in ("BUG-2", "BUG-3"):
        repo.save_defect(make_defect(d, title=f"缺陷 {d}", creator_key="u-wang", creator_name="王梅"))
    settings = AppSettings(auto_process=False)
    bus = EventBus(coalesce_seconds=0)
    clock = FakeClock(NOW)
    feishu = FakeFeishu(clock=clock)
    feishu.users["u-wang"] = "王梅"
    fixer = FakeCodeFixer(delay=0.03)
    notifier = Notifier(repo, bus, clock)
    async with open_checkpointer(":memory:") as saver:
        runner = GraphRunner(
            fixer=fixer,
            workspace=repos.workspace,
            sessions=RepositorySessions(repo),
            checkpointer=saver,
            load_defect=lambda defect_id: repo.get_defect(defect_id),
            repo_dir=repos.clone,
            fetch_comments=feishu.fetch_comments,
        )
        scheduler = Scheduler(repo, runner, bus, notifier, clock, settings=lambda: settings)
        asker = Asker(repo, scheduler, feishu, notifier, bus, clock)
        stub = StubExecutor(interval=None)
        commands = Commands(repo, scheduler, stub, bus, notifier, clock, asker=asker)
        await scheduler.start()
        env = Real(repos, repo, commands, scheduler, runner, saver, settings)
        env.asker, env.feishu, env.fixer, env.clock = asker, feishu, fixer, clock  # type: ignore[attr-defined]
        env.dev = DevTools(repo, scheduler, asker, feishu, clock, fixer)  # type: ignore[attr-defined]
        yield env
        await commands.shutdown()
        await scheduler.stop()


async def test_an_unclear_defect_waits_for_the_creator_and_is_fixed_after_the_reply(asking):
    from datetime import timedelta

    from fix_mate.adapters.fakes import ENOUGH_REPLY

    asking.fixer.request_needs_info("BUG-2")
    await asking.start_auto()
    await asking.wait_state("BUG-2", "waiting_reply")
    await asking.wait_state("BUG-3", "review")  # 等待期间不占 AI:后面的缺陷照常处理完了
    assert run(asking.repos.clone, "branch", "--list", "fixmate/BUG-2") == ""  # 判断信息不足时没有建过分支
    assert asking.feishu.mentions[0][0] == "BUG-2" and asking.feishu.mentions[0][2] == "u-wang"

    asking.feishu.add_reply("BUG-2", "u-wang", "王梅", ENOUGH_REPLY, asking.clock.now() + timedelta(minutes=5))
    asking.clock.advance(minutes=10)
    await asking.asker.check_waiting()
    await asking.wait_state("BUG-2", "review")  # 对方回复后重新判断(一次性要求已用掉),这次可以修了
    d = asking.defect("BUG-2")
    assert d.fix.branch == "fixmate/BUG-2" and d.fix.repro.status == "inferred"
    assert [m.who for m in d.wait.thread] == ["ai", "human"]


async def test_a_reply_that_is_still_unclear_makes_the_ai_ask_again_for_real(asking):
    from datetime import timedelta

    from fix_mate.adapters.fakes import INSUFFICIENT_REPLY

    asking.fixer.request_needs_info("BUG-2")
    await asking.start_auto()
    await asking.wait_state("BUG-2", "waiting_reply")
    asking.feishu.add_reply("BUG-2", "u-wang", "王梅", INSUFFICIENT_REPLY, asking.clock.now() + timedelta(minutes=5))
    asking.clock.advance(minutes=10)
    await asking.asker.check_waiting()
    for _ in range(500):  # 重新判断时 AI 读到评论区最新一条还是说不清,于是再问一轮
        if asking.defect("BUG-2").state == "waiting_reply" and asking.defect("BUG-2").wait.round == 2:
            break
        await asyncio.sleep(0.01)
    d = asking.defect("BUG-2")
    assert d.state == "waiting_reply" and d.wait.round == 2
    assert [m.who for m in d.wait.thread] == ["ai", "human", "ai"]


async def test_dev_fail_makes_the_next_ai_call_fail_and_hands_the_defect_to_you(asking):
    await asking.start_auto()
    await asking.wait_state("BUG-2", "analyzing")
    await asking.dev.fail()
    await asking.wait_state("BUG-2", "paused")
    d = asking.defect("BUG-2")
    assert (d.pause.cause, d.pause.reason) == ("user", "error") and "模拟的故障" in d.pause.note
    await asking.wait_state("BUG-3", "review")  # AI 接着做下一个


async def test_dev_needs_info_stops_a_half_done_fix_and_starts_over_after_the_reply(asking):
    from fix_mate.services.devtools import ASK_POOL

    await asking.start_auto()
    for _ in range(500):  # 等 BUG-2 真的写出了第一段修改
        if list((asking.worktree("BUG-2") / "fixmate-demo").glob("BUG-2-*.md")):
            break
        await asyncio.sleep(0.01)
    await asking.dev.needs_info()

    d = asking.defect("BUG-2")
    assert d.state == "waiting_reply" and d.wait.questions == ASK_POOL[0]
    assert not asking.worktree("BUG-2").exists()
    assert run(asking.repos.clone, "branch", "--list", "fixmate/BUG-2") == ""  # 做到一半的进度作废了
    await asking.wait_state("BUG-3", "review")

    await asking.dev.reply(True)
    await asking.wait_state("BUG-2", "review")
    assert asking.defect("BUG-2").fix.files[0].additions == 3  # 从头做的,没有混进旧的修改


async def test_a_note_added_while_writing_code_interrupts_and_continues_in_the_same_session(real):
    await real.start_auto()
    for _ in range(500):  # 等 BUG-2 真的写出了第一段修改
        if list((real.worktree("BUG-2") / "fixmate-demo").glob("BUG-2-*.md")):
            break
        await asyncio.sleep(0.01)
    session = real.repo.get_session_id("BUG-2")
    assert session and real.defect("BUG-2").step == 2

    await real.commands.add_note("BUG-2", "补充:只在 iOS 上出现", [])
    assert real.defect("BUG-2").state == "analyzing"  # 打断后马上接着做,没有让位
    await real.wait_state("BUG-2", "review")
    d = real.defect("BUG-2")
    assert real.repo.get_session_id("BUG-2") == session  # 同一个修复会话
    assert d.fix.files[0].additions == 3 and [n.used for n in d.notes] == [True]
    assert any(e.kind == "cost" for e in real.repo.all_events()) and d.cost > 0.125 * 2


async def test_reevaluating_keeps_the_sessions_and_the_branch_and_runs_again(real):
    await real.start_auto()
    await real.wait_state("BUG-2", "review")
    await real.wait_state("BUG-3", "review")
    await real.wait_state("BUG-4", "review")
    fix_session, assess_session = real.repo.get_session_id("BUG-2"), real.repo.get_session_id("assess:BUG-2")
    assert fix_session and assess_session
    cost = real.defect("BUG-2").cost
    await real.commands.add_note("BUG-2", "补充", [])

    await real.commands.reprocess("BUG-2")
    assert real.defect("BUG-2").fix is None and real.repo.get_fix_base("BUG-2") is None
    assert run(real.repos.clone, "branch", "--list", "fixmate/BUG-2")  # 分支还在
    await real.wait_state("BUG-2", "review")

    d = real.defect("BUG-2")
    assert real.repo.get_session_id("BUG-2") == fix_session  # 两个会话都接着用
    assert real.repo.get_session_id("assess:BUG-2") == assess_session
    assert d.cost > cost and d.fix.files[0].additions == 3 and [n.used for n in d.notes] == [True]
    assert run(real.repos.clone, "rev-list", "--count", f"origin/main..{d.fix.commit}") == "1"

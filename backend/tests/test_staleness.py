"""方案可能过期:按 git 现算(真实的临时仓库)。基线之后 main 上有提交改过方案改的文件,就算过期。"""

import asyncio

import pytest

from fix_mate.adapters.git import GitError
from fix_mate.domain.models import Fix, FixFile
from fix_mate.engine.ports import Fixed
from fix_mate.services.scheduler import plain_text
from fix_mate.services.staleness import REFRESH_INTERVAL, Staleness, defect_of_subject
from tests.conftest import make_defect
from tests.git_helpers import Repos, run


def make_fix(*files: str, commit: str = "f1x") -> Fix:
    return Fix(
        confidence=90, branch="fixmate/x", commit=commit, judge="", summary=[], conclusion=["结论"],
        files=[FixFile(name=f, additions=1, deletions=0, lines=[]) for f in files], conflicts=[],
    )  # fmt: skip


@pytest.fixture
def repos(tmp_path):
    return Repos(tmp_path)


@pytest.fixture
async def env(empty_world, repos):
    """空的后端 + 真实 git 的 Staleness。基线是 clone 当前的 origin/main(只有 a.txt)。"""
    w = empty_world
    w.repos = repos
    w.staleness = Staleness(w.repo, repos.workspace, w.bus, w.clock, w.scheduler.lock)
    w.scheduler.staleness = w.staleness
    w.base = repos.origin_main()
    return w


def add_review(w, defect_id: str, *files: str, base: str | None = None):
    w.repo.save_defect(make_defect(defect_id, "review", fix=make_fix(*files)))
    w.repo.save_fix_base(defect_id, base or w.base)


def conflicts(w, defect_id: str):
    return [(c.with_, c.file, c.range) for c in w.defect(defect_id).fix.conflicts]


async def refresh(w, *, fetch=True):
    await w.staleness.refresh(fetch=fetch)


async def quiet(w) -> None:
    """等已经排队的「数据变了」事件发完(合并窗口是 0,但要等事件循环转一圈)。"""
    await asyncio.sleep(0.05)


def changed_events(w) -> int:
    queue_events = []
    while not w.events_queue.empty():
        queue_events.append(w.events_queue.get_nowait())
    return sum(e.type == "changed" for e in queue_events)


class TestStaleness:
    async def test_a_commit_on_main_touching_the_same_file_makes_the_fix_stale(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "changed\n", "[BUG-7]别人修了同一个文件")
        await refresh(env)
        d = env.defect("BUG-1")
        assert conflicts(env, "BUG-1") == [("BUG-7", "a.txt", "")]  # 缺陷编号取自 [..][BUG-7] 提交信息
        assert d.needs_recheck is True
        assert d.cached and d.cached.base_commit == env.base and d.cached.text == plain_text(d.fix.conclusion)

    async def test_changes_to_other_files_do_not_make_it_stale(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("other/b.txt", "x\n", "[BUG-7]改别的文件")
        await refresh(env)
        d = env.defect("BUG-1")
        assert d.fix.conflicts == [] and not d.needs_recheck and d.cached is None

    async def test_the_users_own_commit_counts_and_is_named_by_its_hash(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "mine\n", "顺手改了一下")  # 用户自己推的,没有缺陷编号
        await refresh(env)
        [(who, file, rng)] = conflicts(env, "BUG-1")
        assert (file, rng) == ("a.txt", "") and env.repos.origin_main().startswith(who) and len(who) >= 7

    async def test_an_accepted_fixmate_defect_with_a_prefix_is_named(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[pepper_path][BUG-9]带前缀的接受提交")
        await refresh(env)
        assert conflicts(env, "BUG-1") == [("BUG-9", "a.txt", "")]

    async def test_its_own_commit_on_main_does_not_count(self, env):
        """接受时 push 成功、后面打包失败:缺陷还是待审核,但 main 上已有它自己的提交,不能和自己冲突。"""
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-1]自己的提交")
        await refresh(env)
        assert env.defect("BUG-1").fix.conflicts == [] and not env.defect("BUG-1").needs_recheck

    async def test_the_recompute_is_idempotent_and_quiet_when_nothing_changed(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        await refresh(env)
        first = env.defect("BUG-1")
        await quiet(env)
        env.events_queue = env.bus.subscribe()
        await refresh(env)
        await quiet(env)
        assert env.defect("BUG-1") == first and changed_events(env) == 0
        await refresh(env)
        assert env.defect("BUG-1") == first

    async def test_changes_are_published_once(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.events_queue = env.bus.subscribe()
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        await refresh(env)
        await quiet(env)
        assert changed_events(env) == 1

    async def test_only_review_defects_with_a_recorded_base_are_checked(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repo.save_defect(make_defect("BUG-2", "review", fix=make_fix("a.txt")))  # 旧数据:没有基线
        env.repo.save_defect(make_defect("BUG-3", "accepted", fix=make_fix("a.txt")))
        env.repo.save_fix_base("BUG-3", env.base)
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        await refresh(env)
        assert env.defect("BUG-1").needs_recheck and not env.defect("BUG-2").needs_recheck
        assert env.defect("BUG-3").fix.conflicts == []

    async def test_a_defect_whose_base_cannot_be_found_is_skipped_without_breaking_the_others(self, env):
        add_review(env, "BUG-1", "a.txt", base="0" * 40)
        add_review(env, "BUG-2", "a.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        await refresh(env)
        assert not env.defect("BUG-1").needs_recheck and env.defect("BUG-2").needs_recheck

    async def test_a_failed_fetch_falls_back_to_what_is_already_known(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        await env.repos.workspace.fetch_main()

        async def broken():
            raise GitError("网络不通")

        env.repos.workspace.fetch_main = broken
        await refresh(env)
        assert env.defect("BUG-1").needs_recheck is True

    async def test_a_result_for_a_defect_that_changed_meanwhile_is_dropped(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        real = env.repos.workspace.commits_touching

        async def slow(base, files):
            hits = await real(base, files)
            d = env.defect("BUG-1")
            env.repo.save_fix_base("BUG-1", "newer")  # 读 git 期间用户复核了,基线换了
            env.repo.save_defect(d)
            return hits

        env.repos.workspace.commits_touching = slow
        await refresh(env)
        assert not env.defect("BUG-1").needs_recheck

    async def test_a_literal_file_name_is_not_treated_as_a_pathspec(self, env):
        env.repos.colleague_commit("src/b.txt", "x\n", "[BUG-7]x")
        add_review(env, "BUG-1", "src/*.txt")  # 通配符不能匹配到 src/b.txt
        await refresh(env)
        assert env.defect("BUG-1").fix.conflicts == []


class TestTriggers:
    async def test_a_fix_that_becomes_ready_records_its_base_and_is_judged_at_once(self, env):
        """生成期间 main 就已经动了:方案一就绪就是过期的。"""
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        await env.repos.workspace.fetch_main()
        defect = make_defect("BUG-1", "analyzing")
        await env.scheduler._apply_result(defect, Fixed(fix=make_fix("a.txt"), base_commit=env.base))
        saved = env.defect("BUG-1")
        assert saved.state == "review" and saved.needs_recheck is True and saved.cached is not None
        assert conflicts(env, "BUG-1") == [("BUG-7", "a.txt", "")]
        assert env.repo.get_fix_base("BUG-1") == env.base

    async def test_a_fresh_fix_is_not_stale(self, env):
        defect = make_defect("BUG-1", "analyzing")
        await env.scheduler._apply_result(defect, Fixed(fix=make_fix("a.txt"), base_commit=env.base))
        assert env.defect("BUG-1").needs_recheck is False and env.defect("BUG-1").fix.conflicts == []

    async def test_a_base_that_does_not_exist_is_recorded_but_does_not_break_the_fix(self, env):
        defect = make_defect("BUG-1", "analyzing")
        await env.scheduler._apply_result(defect, Fixed(fix=make_fix("a.txt"), base_commit="a3f9c21"))
        assert env.defect("BUG-1").state == "review" and env.repo.get_fix_base("BUG-1") == "a3f9c21"

    async def test_without_git_a_fix_is_never_flagged(self, empty_world):
        w = empty_world  # 没有 staleness:旧规则(和别的待审核方案改了同一个文件)已经取消
        defect = make_defect("BUG-1", "analyzing")
        await w.scheduler._apply_result(defect, Fixed(fix=make_fix("a.txt"), base_commit="abc"))
        assert w.defect("BUG-1").needs_recheck is False and w.repo.get_fix_base("BUG-1") is None

    async def test_an_accept_recomputes_the_other_review_defects(self, env):
        add_review(env, "BUG-1", "a.txt")
        add_review(env, "BUG-2", "z.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-2]这是 BUG-2 被接受时放进 main 的提交")
        await env.repos.workspace.fetch_main()  # main 动了,但还没有人重算
        assert not env.defect("BUG-1").needs_recheck
        env.commands._staleness = env.staleness
        await env.commands.accept("BUG-2")
        await env.wait_until(lambda: env.defect("BUG-2").state == "accepted")
        await env.wait_until(lambda: env.defect("BUG-1").needs_recheck)
        assert conflicts(env, "BUG-1") == [("BUG-2", "a.txt", "")]

    async def test_engine_start_recomputes_existing_review_defects(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        await env.repos.workspace.fetch_main()
        await env.staleness.refresh()  # runtime 装配引擎后调用的就是它(不取远端)
        assert env.defect("BUG-1").needs_recheck is True

    async def test_a_recheck_rebases_the_fix_and_clears_the_flag(self, env):
        add_review(env, "BUG-1", "a.txt")
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        await refresh(env)
        assert env.defect("BUG-1").needs_recheck is True
        env.commands._staleness = env.staleness
        await env.commands.recheck("BUG-1")
        await env.wait_until(lambda: not env.defect("BUG-1").rechecking)
        d = env.defect("BUG-1")
        assert d.needs_recheck is False and d.fix.conflicts == []
        assert env.repo.get_fix_base("BUG-1") == env.repos.origin_main()  # 基线换成了新的 main
        await refresh(env)
        assert env.defect("BUG-1").needs_recheck is False  # 再算还是不过期:只看新基线之后的改动
        env.repos.colleague_commit("a.txt", "y\n", "[BUG-8]又有新的")
        await refresh(env)
        assert conflicts(env, "BUG-1") == [("BUG-8", "a.txt", "")]  # 之后再有新提交,才又过期

    async def test_a_recheck_keeps_the_old_base_when_main_cannot_be_read(self, env):
        add_review(env, "BUG-1", "a.txt")

        async def broken():
            raise GitError("没有网络")

        env.repos.workspace.fetch_main = broken
        env.commands._staleness = env.staleness
        await env.commands.recheck("BUG-1")
        await env.wait_until(lambda: not env.defect("BUG-1").rechecking)
        assert env.repo.get_fix_base("BUG-1") == env.base and env.defect("BUG-1").needs_recheck is False

    async def test_the_scheduler_tick_refreshes_with_a_fetch_at_most_every_five_minutes(self, env):
        add_review(env, "BUG-1", "a.txt")
        add_review(env, "BUG-2", "a.txt")
        await env.scheduler.tick()  # 第一次:取远端,没有新提交
        assert not env.defect("BUG-1").needs_recheck
        env.repos.colleague_commit("a.txt", "x\n", "[BUG-7]x")
        env.clock.advance(minutes=4)
        await env.scheduler.tick()  # 不到 5 分钟:不取
        assert not env.defect("BUG-1").needs_recheck
        env.clock.advance(seconds=REFRESH_INTERVAL.total_seconds() - 4 * 60)
        await env.scheduler.tick()
        assert env.defect("BUG-1").needs_recheck and env.defect("BUG-2").needs_recheck
        assert conflicts(env, "BUG-1") == [("BUG-7", "a.txt", "")]

    async def test_the_tick_does_nothing_without_review_defects(self, env):
        calls = []

        async def fetch():
            calls.append(1)

        env.repos.workspace.fetch_main = fetch
        await env.scheduler.tick()
        assert calls == []


def test_defect_ids_are_read_from_commit_subjects():
    assert defect_of_subject("[BUG-123]标题") == "BUG-123"
    assert defect_of_subject("[pepper_path][BUG-123]标题") == "BUG-123"
    assert defect_of_subject("[两个 词][BUG-1]x") == "BUG-1"
    assert defect_of_subject("Merge branch 'x'") is None
    assert defect_of_subject("修了 [BUG-1] 的问题") is None  # 不在开头,不是 FixMate 的格式
    assert defect_of_subject("[pepper_path]无编号") is None


def test_git_history_is_what_the_tests_see(repos):
    assert run(repos.clone, "log", "--format=%s", "origin/main") == "init"

"""接受前阶段:拉最新 main、判断有没有相关改动、冲突转人工(现场在审核目录)、AI 在最新代码上核对、解决冲突后回流。

真实的 git + 假的 AI/飞书/Jenkins。重点:没有相关改动时不花钱、冲突时不留半成品、方案变没变看改动指纹。
"""

from pathlib import Path

import pytest

from fix_mate.adapters.fakes import FakeCodeFixer, FakeFeishu, FakeJenkins
from fix_mate.adapters.git import GitError, GitWorkspace
from fix_mate.domain.models import Fix
from fix_mate.engine.accepter import GraphAccepter
from fix_mate.engine.external import CheckItem
from fix_mate.services.preaccept import PreAccept, identifiers
from fix_mate.store.repository import RepositoryAcceptProgress
from tests.conftest import MemorySessions, make_defect
from tests.git_helpers import IDENTITY, Repos, run

DEFECT_ID = "BUG-1"


class CountingFixer(FakeCodeFixer):
    """记下每次调用带的参数。"""

    def __init__(self):
        super().__init__(delay=0.001)
        self.calls: list[dict] = []

    async def fix(self, *args, **kw):
        self.calls.append(kw)
        return await super().fix(*args, **kw)


class ScriptedChecker:
    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.calls = 0

    async def check(self, workdir, base_commit):
        self.calls += 1
        return self.rounds.pop(0) if len(self.rounds) > 1 else self.rounds[0]


class Env:
    def __init__(self, tmp_path):
        self.repos = Repos(tmp_path)
        self.review = tmp_path / "review"
        self.workspace = GitWorkspace(self.repos.clone, tmp_path / "worktrees", env=IDENTITY, review_dir=self.review)
        from fix_mate.store.db import open_database
        from fix_mate.store.repository import Repository

        self.repo = Repository(open_database(":memory:"))
        self.fixer = CountingFixer()
        self.sessions = MemorySessions()
        self.costs: list[tuple[str, float]] = []
        self.checker = None
        self.notes: list[str] = []

    def preaccept(self) -> PreAccept:
        return PreAccept(
            repo=self.repo,
            workspace=self.workspace,
            fixer=self.fixer,
            sessions=self.sessions,
            on_cost=lambda defect_id, usd: self.costs.append((defect_id, usd)),
            checker=self.checker,
        )

    async def make_fix(self, content: str = "line1\nline2\nFIXED\n", name: str = "a.txt") -> tuple[Fix, str]:
        """修复:在专属仓库里建分支、改文件、压成一个提交,记下基线。返回方案和基线。"""
        prepared = await self.workspace.prepare(DEFECT_ID)
        (prepared.path / name).write_text(content)
        done = await self.workspace.finish(DEFECT_ID, f"fix: {DEFECT_ID} 标题")
        files = await self.workspace.diff(done.base_commit, done.commit)
        fix = Fix(
            confidence=90, branch=f"fixmate/{DEFECT_ID}", commit=done.commit, judge="", summary=[["改了一处"]],
            conclusion=["结论"], files=files, conflicts=[],
        )  # fmt: skip
        self.repo.save_fix_base(DEFECT_ID, done.base_commit)
        return fix, done.base_commit

    def defect(self, fix: Fix):
        return make_defect(DEFECT_ID, "review", title="标题", fix=fix)

    async def run(self, fix: Fix):
        return await self.preaccept().run(self.defect(fix), self.notes.append)

    @property
    def site(self) -> Path:
        """冲突现场:这个缺陷自己的工作目录。"""
        return self.repos.clone.parent / "worktrees" / DEFECT_ID


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def test_identifiers_are_distinctive_words_from_the_changed_lines():
    from fix_mate.domain.models import DiffLine, FixFile

    lines = [
        DiffLine(kind="hunk", text="@@ -1 +1 @@ ZimIgnoredHunkText"),
        DiffLine(kind="ctx", text="  ZimContextOnly()"),
        DiffLine(kind="del", text="-  if oldValue then ZimMapNpcTask.refresh()"),
        DiffLine(kind="add", text="+  return unless ZimMapNpcTask.canShow and ab_c"),
    ]
    fix = Fix(
        confidence=1, branch="b", commit="c", judge="", summary=[], conclusion=[],
        files=[FixFile(name="f", additions=1, deletions=1, lines=lines)], conflicts=[],
    )  # fmt: skip
    found = identifiers(fix)
    assert "ZimMapNpcTask" in found and "canShow" in found and "ab_c" not in found  # ab_c 太短(不到 5 个字符)
    assert "ZimContextOnly" not in found and "ZimIgnoredHunkText" not in found  # 没改的行、改动块标题不算
    assert "return" not in found and "unless" not in found and "then" not in found  # 语法关键字没有区分度


class TestFastPath:
    async def test_main_has_not_moved_so_nothing_happens(self, env):
        fix, _ = await env.make_fix()
        result = await env.run(fix)
        assert result.kind == "proceed" and result.fix is None
        assert env.fixer.calls == []  # 没花钱

    async def test_main_moved_but_nothing_related_so_nothing_happens(self, env):
        fix, _ = await env.make_fix()
        before = run(env.repos.clone, "rev-parse", f"fixmate/{DEFECT_ID}")
        env.repos.colleague_commit("other/b.txt", "无关的改动\n", "[BUG-9]别的文件")
        result = await env.run(fix)
        assert result.kind == "proceed" and result.fix is None
        assert env.fixer.calls == []
        assert run(env.repos.clone, "rev-parse", f"fixmate/{DEFECT_ID}") == before  # 分支没动

    async def test_a_defect_without_a_base_and_without_the_commit_is_let_through(self, env):
        fix, _ = await env.make_fix()
        env.repo.delete_fix_base(DEFECT_ID)
        broken = fix.model_copy(update={"commit": "e4b7a90"})  # 演示数据里编造的提交号
        result = await env.run(broken)
        assert result.kind == "proceed"


class TestRelatedChanges:
    async def test_a_commit_touching_the_same_file_without_conflict_triggers_the_ai_and_an_unchanged_fix_proceeds(
        self, env
    ):
        fix, _ = await env.make_fix()
        env.repos.colleague_commit("a.txt", "CHANGED\nline2\nline3\n", "[BUG-9]改了第一行")  # 同一个文件,不同的行
        result = await env.run(fix)
        assert result.kind == "proceed" and result.fix is not None
        assert result.fix.commit != fix.commit  # 变基之后是新的提交
        assert result.base == env.repos.origin_main()  # 基线换成最新的 main
        assert len(env.fixer.calls) == 1 and env.fixer.calls[0]["recheck"]  # 只让 AI 核对了一次
        assert "改了第一行" in env.fixer.calls[0]["recheck"] and "a.txt" in env.fixer.calls[0]["recheck"]
        assert env.costs and env.costs[0][0] == DEFECT_ID  # 花的钱记到了缺陷上
        assert any("核对" in n for n in env.notes)

    async def test_a_commit_using_a_name_the_fix_uses_triggers_the_ai_even_in_another_file(self, env):
        fix, _ = await env.make_fix("line1\nZimSpecialHelper()\nline3\n")
        env.repos.colleague_commit("other/b.txt", "ZimSpecialHelper = 2\n", "[BUG-9]别的文件里动了同名的东西")
        result = await env.run(fix)
        assert len(env.fixer.calls) == 1 and "同名" in env.fixer.calls[0]["recheck"]
        assert result.kind == "proceed"

    async def test_the_defects_own_commits_do_not_count_as_related(self, env):
        fix, _ = await env.make_fix()
        env.repos.colleague_commit("a.txt", "x\nFIXED\nline3\n", f"[{DEFECT_ID}]上次接受已经推过的")
        result = await env.run(fix)
        assert env.fixer.calls == [] and result.kind == "proceed"

    async def test_an_ai_that_adjusts_the_fix_means_the_user_must_confirm_again(self, env):
        fix, _ = await env.make_fix()
        env.fixer.adjust_on_recheck(DEFECT_ID)
        env.repos.colleague_commit("a.txt", "CHANGED\nline2\nline3\n", "[BUG-9]改了第一行")
        result = await env.run(fix)
        assert result.kind == "adjusted" and result.fix is not None
        assert "调整" in result.fix.adjusted and "重新" in result.message
        assert any(f.name.endswith("-adjusted.md") for f in result.fix.files)  # 新的改动内容
        assert result.fix.commit != fix.commit and result.base == env.repos.origin_main()

    async def test_a_syntax_error_after_the_check_is_repaired_once(self, env):
        fix, _ = await env.make_fix()
        env.checker = ScriptedChecker(
            [CheckItem("coffee 语法", "fail", "A.coffee:1:5: error: missing )")],
            [CheckItem("coffee 语法", "ok", "都能编译")],
        )
        env.repos.colleague_commit("a.txt", "CHANGED\nline2\nline3\n", "[BUG-9]改了第一行")
        result = await env.run(fix)
        assert [bool(c.get("problems")) for c in env.fixer.calls] == [False, True]  # 第二次是修语法错误
        assert [c.status for c in result.fix.checks] == ["ok"]

    async def test_an_ai_failure_keeps_the_branch_and_removes_the_worktree(self, env):
        fix, _ = await env.make_fix()
        env.repos.colleague_commit("a.txt", "CHANGED\nline2\nline3\n", "[BUG-9]改了第一行")
        env.fixer.fail_next(DEFECT_ID)
        with pytest.raises(Exception, match="模拟的故障"):
            await env.run(fix)
        assert run(env.repos.clone, "branch", "--list", f"fixmate/{DEFECT_ID}")  # 分支还在,下次重试能接着来
        assert not (env.repos.clone.parent / "worktrees" / DEFECT_ID).exists()


class TestConflict:
    async def conflicting(self, env):
        fix, _ = await env.make_fix("line1\nFIXED\nline3\n")
        env.repos.colleague_commit("a.txt", "line1\nTHEIRS\nline3\n", "[BUG-9]别人也改了第二行")
        return fix

    @staticmethod
    def resolve(env, content="line1\nMERGED\nline3\n"):
        """用户的做法:改文件、git add、git rebase --continue。"""
        (env.site / "a.txt").write_text(content)
        run(env.site, "add", "-A")
        run(env.site, "-c", "core.editor=true", "rebase", "--continue")

    async def test_a_rebase_conflict_stops_in_the_defects_own_worktree_and_nothing_else_is_left(self, env):
        fix = await self.conflicting(env)
        result = await env.run(fix)
        assert result.kind == "conflict" and result.files == ["a.txt"]
        assert env.fixer.calls == []  # 冲突了就不让 AI 核对
        # 现场:缺陷自己的工作目录里,变基停在冲突上(没有撤销),文件带着冲突标记
        assert "<<<<<<<" in (env.site / "a.txt").read_text()
        assert run(env.site, "diff", "--name-only", "--diff-filter=U") == "a.txt"
        assert "rebase in progress" in run(env.site, "status")
        # 专属仓库的主工作区是干净的,修复分支还指着原来的修复提交
        assert run(env.repos.clone, "status", "--porcelain") == ""
        assert run(env.repos.clone, "branch", "--show-current") == "main"
        assert run(env.repos.clone, "rev-parse", f"fixmate/{DEFECT_ID}") == fix.commit
        assert not env.review.exists()  # 没有动审核目录

    async def test_the_open_buttons_point_at_the_conflict_worktree_and_leave_it_alone(self, env):
        fix = await self.conflicting(env)
        await env.run(fix)
        opened = await env.workspace.checkout_for_review(DEFECT_ID)  # 「去审核」「在编辑器中打开」
        assert opened == env.site and "<<<<<<<" in (env.site / "a.txt").read_text()  # 没有被覆盖

    async def test_another_defects_review_does_not_touch_this_conflict(self, env):
        """真实风险:审核目录所有缺陷共用,点别的缺陷的「去审核」会清掉用户解决到一半的内容。现场独立之后不会。"""
        fix = await self.conflicting(env)
        await env.run(fix)
        (env.site / "a.txt").write_text("用户解决到一半的内容\n")
        run(env.repos.clone, "branch", "fixmate/BUG-2", "main")  # 另一个待审核缺陷
        await env.workspace.checkout_for_review("BUG-2")
        assert (env.site / "a.txt").read_text() == "用户解决到一半的内容\n"

    async def test_resolving_updates_the_fix_and_hands_it_back_for_a_second_look_without_pushing(self, env):
        fix = await self.conflicting(env)
        await env.run(fix)
        origin_before = env.repos.origin_main()
        self.resolve(env)
        result = await env.preaccept().conflict_resolved(env.defect(fix), env.notes.append)
        assert result.kind == "adjusted" and "冲突已解决" in result.message
        assert result.fix.commit not in (fix.commit, origin_before) and result.fix.adjusted
        assert result.base == origin_before  # 建立在最新 main 之上
        assert [f.name for f in result.fix.files] == ["a.txt"]
        assert env.repos.origin_main() == origin_before  # 什么都没推
        assert not env.site.exists()  # 现场清理了,分支留着
        assert run(env.repos.clone, "rev-parse", f"fixmate/{DEFECT_ID}") == result.fix.commit
        assert run(env.repos.clone, "show", f"{result.fix.commit}:a.txt") == "line1\nMERGED\nline3"

    @pytest.mark.parametrize(
        ("setup", "expected"),
        [
            ("not_continued", "变基还没有结束"),
            ("aborted", "还不在最新 main 之上"),
            ("moved", "还不在最新 main 之上"),
            ("site_gone", "现场不见了"),
        ],
    )
    async def test_resolving_checks_what_the_user_did(self, env, setup, expected):
        fix = await self.conflicting(env)
        await env.run(fix)
        if setup == "not_continued":
            (env.site / "a.txt").write_text("line1\nMERGED\nline3\n")  # 改了,但没有 add 和 --continue
        elif setup == "aborted":
            run(env.site, "rebase", "--abort")
        elif setup == "moved":
            self.resolve(env)
            env.repos.colleague_commit("c.txt", "又来了\n", "[BUG-8]main 又前进了")
        elif setup == "site_gone":
            run(env.repos.clone, "worktree", "remove", "--force", str(env.site))
        with pytest.raises(GitError, match=expected):
            await env.preaccept().conflict_resolved(env.defect(fix), env.notes.append)
        if setup != "site_gone":
            assert env.site.exists()  # 校验没过:现场原样留着,用户可以接着解决

    async def test_a_syntax_error_in_the_users_resolution_is_refused_not_fixed_by_the_ai(self, env):
        fix = await self.conflicting(env)
        await env.run(fix)
        self.resolve(env)
        env.checker = ScriptedChecker([CheckItem("coffee 语法", "fail", "a.coffee:1:5: error: missing )")])
        with pytest.raises(GitError, match=r"语法检查没通过.*missing"):
            await env.preaccept().conflict_resolved(env.defect(fix), env.notes.append)
        assert env.fixer.calls == [] and env.site.exists()  # 用户的解决结果不让 AI 改,现场还在

    async def test_reprocessing_a_conflicted_defect_aborts_the_rebase_instead_of_committing_the_markers(self, env):
        """重新处理会先 save_progress:不能把冲突标记提交成临时提交,也不能让 AI 在冲突现场里接着改。"""
        fix = await self.conflicting(env)
        await env.run(fix)
        await env.workspace.save_progress(DEFECT_ID)
        assert not env.site.exists()  # 目录删了
        assert (
            run(env.repos.clone, "rev-parse", f"fixmate/{DEFECT_ID}") == fix.commit
        )  # 分支还是原来的修复提交,没有多出临时提交

    async def test_asking_again_rebuilds_the_site_from_scratch(self, env):
        fix = await self.conflicting(env)
        await env.run(fix)
        (env.site / "a.txt").write_text("没解决完\n")
        assert await env.workspace.prepare_conflict(DEFECT_ID) == ["a.txt"]  # 重新准备(accept 会被拦,这里直接测底层)
        assert "<<<<<<<" in (env.site / "a.txt").read_text()


class TestThroughCommands:
    """从「点接受」走完整个流程:冲突、解决后回流、方案被调整。"""

    @pytest.fixture
    async def world(self, empty_world, env):
        w = empty_world
        w.env = env
        w.jenkins, w.feishu_fake = FakeJenkins(), FakeFeishu()
        progress = RepositoryAcceptProgress(w.repo)
        env.repo = w.repo
        w.commands._accepter = GraphAccepter(
            workspace=env.workspace, jenkins=w.jenkins, feishu=w.feishu_fake, progress=progress
        )
        w.commands._preaccept = env.preaccept()
        w.commands._reviewer = None
        return w

    async def review_defect(self, w, content="line1\nline2\nFIXED\n"):
        fix, _ = await w.env.make_fix(content)
        w.repo.save_defect(make_defect(DEFECT_ID, "review", title="标题", fix=fix))
        return fix

    async def test_a_conflict_is_reported_with_the_files_and_accepting_is_refused_until_resolved(self, world):
        w = world
        await self.review_defect(w, "line1\nFIXED\nline3\n")
        w.env.repos.colleague_commit("a.txt", "line1\nTHEIRS\nline3\n", "[BUG-9]别人也改了第二行")
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).accept_error is not None)
        d = w.defect(DEFECT_ID)
        assert d.state == "review" and d.accept_error.kind == "conflict" and d.accept_error.files == ["a.txt"]
        assert d.accept_error.step == -1 and DEFECT_ID not in w.commands._accepting
        assert w.jenkins.builds == []  # 什么都没打包
        from fix_mate.services.errors import DomainError

        with pytest.raises(DomainError, match="没解决的冲突"):
            await w.commands.accept(DEFECT_ID)  # 再点接受会覆盖用户解决到一半的现场,不允许

    async def test_resolving_hands_the_fix_back_and_the_second_accept_finishes_through_the_seven_steps(self, world):
        w = world
        await self.review_defect(w, "line1\nFIXED\nline3\n")
        w.env.repos.colleague_commit("a.txt", "line1\nTHEIRS\nline3\n", "[BUG-9]别人也改了第二行")
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).accept_error is not None)
        origin_before = w.env.repos.origin_main()
        TestConflict.resolve(w.env)
        await w.commands.conflict_resolved(DEFECT_ID)
        await w.wait_until(lambda: (w.defect(DEFECT_ID).accept_error or object()).kind == "adjusted")
        d = w.defect(DEFECT_ID)
        assert d.state == "review" and d.fix.adjusted and w.env.repos.origin_main() == origin_before  # 还没推
        assert w.jenkins.builds == []
        await w.commands.accept(DEFECT_ID)  # 用户重新看过,再点接受
        await w.wait_until(lambda: w.defect(DEFECT_ID).state == "accepted")
        assert w.env.repos.origin_file("a.txt") == "line1\nMERGED\nline3"  # 推的是解决后的内容
        assert w.jenkins.builds == [w.env.repos.origin_main()] and w.feishu_fake.resolved == [DEFECT_ID]

    async def test_a_bad_resolution_is_explained_and_the_user_can_try_again(self, world):
        w = world
        await self.review_defect(w, "line1\nFIXED\nline3\n")
        w.env.repos.colleague_commit("a.txt", "line1\nTHEIRS\nline3\n", "[BUG-9]别人也改了第二行")
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).accept_error is not None)
        await w.commands.conflict_resolved(DEFECT_ID)  # 什么都没解决
        await w.wait_until(lambda: DEFECT_ID not in w.commands._accepting)
        e = w.defect(DEFECT_ID).accept_error
        assert (
            e.kind == "conflict" and e.files == ["a.txt"] and "变基还没有结束" in e.message
        )  # 还是冲突状态,原因说清楚了

    async def test_an_adjusted_fix_is_saved_and_not_accepted_until_confirmed(self, world):
        w = world
        fix = await self.review_defect(w)
        w.env.fixer.adjust_on_recheck(DEFECT_ID)
        w.env.repos.colleague_commit("a.txt", "CHANGED\nline2\nline3\n", "[BUG-9]改了第一行")
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).accept_error is not None)
        d = w.defect(DEFECT_ID)
        assert d.state == "review" and d.accept_error.kind == "adjusted" and d.fix.adjusted
        assert d.fix.commit != fix.commit and d.needs_recheck is False
        assert w.jenkins.builds == []
        # 用户确认后再点接受:main 没再动,直接走完
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).state == "accepted")

    async def test_a_fix_that_is_still_right_goes_straight_through(self, world):
        w = world
        await self.review_defect(w)
        w.env.repos.colleague_commit("a.txt", "CHANGED\nline2\nline3\n", "[BUG-9]改了第一行")
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).state == "accepted")
        assert "FIXED" in w.env.repos.origin_file("a.txt") and "CHANGED" in w.env.repos.origin_file("a.txt")

    async def test_a_retry_after_the_steps_started_does_not_run_the_pre_phase_again(self, world):
        w = world
        await self.review_defect(w)
        w.jenkins.fail_next = True if hasattr(w.jenkins, "fail_next") else None
        calls = []
        real = w.commands._preaccept.run

        async def spy(*a, **k):
            calls.append(1)
            return await real(*a, **k)

        w.commands._preaccept.run = spy
        from fix_mate.domain.models import AcceptRecord

        w.repo.save_accept_record(DEFECT_ID, AcceptRecord(done=2))  # 七步已经开始过(比如打包失败后重试)
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).state == "accepted" or w.defect(DEFECT_ID).accept_error)
        assert calls == []


class TestWhatTheUserCanDoAroundAccepting:
    """接受中、接受失败后,只能做当时真正能做的事(用户反馈:接受中的缺陷还能点拒绝、跳过、去审核)。"""

    world = TestThroughCommands.world

    async def review_defect(self, w):
        return await TestThroughCommands.review_defect(self, w)

    async def test_nothing_but_watching_while_it_is_being_accepted(self, world):
        from fix_mate.services.errors import DomainError

        w = world
        await self.review_defect(w)
        w.jenkins._delay = 0.5  # 打包慢一点:接受停在第 5 步
        await w.commands.accept(DEFECT_ID)
        for action in (
            lambda: w.commands.reject(DEFECT_ID, False, "other"),
            lambda: w.commands.pass_(DEFECT_ID, "later"),
            lambda: w.commands.reprocess(DEFECT_ID),
        ):
            with pytest.raises(DomainError, match="正在接受并发布"):
                await action()
        await w.wait_until(lambda: w.defect(DEFECT_ID).state == "accepted", timeout=10)  # 接受照常完成

    async def test_once_pushed_a_failed_accept_can_only_be_retried(self, world):
        from fix_mate.services.errors import DomainError

        w = world
        await self.review_defect(w)
        w.jenkins.failures["build_ota"] = RuntimeError("Jenkins 挂了")
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).accept_error is not None)
        assert w.defect(DEFECT_ID).accept_error.step == 4  # 推送之后的打包失败
        for action in (
            lambda: w.commands.reject(DEFECT_ID, False, "other"),
            lambda: w.commands.pass_(DEFECT_ID, "later"),
            lambda: w.commands.reprocess(DEFECT_ID),
        ):
            with pytest.raises(DomainError, match="已经推送到 main"):
                await action()
        assert w.defect(DEFECT_ID).state == "review"
        del w.jenkins.failures["build_ota"]
        # 只能重试接受,完成剩下的步骤。打包不能安全重做:第一次重试会被拦下请用户确认,再点一次才继续(已有的规则)
        await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: DEFECT_ID not in w.commands._accepting)
        if w.defect(DEFECT_ID).state != "accepted":
            await w.commands.accept(DEFECT_ID)
        await w.wait_until(lambda: w.defect(DEFECT_ID).state == "accepted")

    async def test_rejecting_after_a_failure_before_the_push_cleans_the_local_main(self, world):
        """失败在「放进 main」之后、推送之前:本地 main 上留着这个修复,拒绝后要清掉,不然下一个接受会把它推出去。"""
        from fix_mate.domain.models import AcceptError, AcceptRecord

        w = world
        fix = await self.review_defect(w)
        await w.env.workspace.sync_main()
        picked = await w.env.workspace.cherry_pick(fix.commit)  # 第 2 步做完了
        w.repo.save_accept_record(DEFECT_ID, AcceptRecord(done=2, picked_commit=picked))
        d = w.defect(DEFECT_ID)
        d.accept_error = AcceptError(step=3, message="推送失败")
        w.repo.save_defect(d)
        assert run(w.env.repos.clone, "rev-parse", "main") == picked
        await w.commands.reject(DEFECT_ID, False, "other")
        assert w.defect(DEFECT_ID).state == "rejected"
        assert run(w.env.repos.clone, "rev-parse", "main") == w.env.repos.origin_main()  # 本地 main 对齐回远端了
        assert w.repo.get_accept_record(DEFECT_ID).done == 0  # 接受进度清掉了

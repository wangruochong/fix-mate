"""真实 git 的测试:在临时目录里建一个裸 origin、一个 FixMate 专用克隆、一个模拟同事的克隆。"""

import shutil

import pytest

from fix_mate.adapters.git import ConflictError, GitError, NothingChanged, ReviewTarget, parse_review_targets
from fix_mate.domain.scratch import SCRATCH_DIR
from tests.git_helpers import IDENTITY, Repos, run


@pytest.fixture
def repos(tmp_path):
    return Repos(tmp_path)


async def finished_fix(
    repos: Repos, defect_id: str = "BUG-1", file: str = "a.txt", content: str = "line1\nFIXED\nline3\n"
):
    """准备目录、写一个改动、整理成单个提交。返回整理结果。"""
    prepared = await repos.workspace.prepare(defect_id)
    (prepared.path / file).write_text(content)
    return await repos.workspace.finish(defect_id, f"fix: {defect_id}")


class TestFixPhase:
    async def test_prepare_creates_a_worktree_on_a_new_branch_from_origin_main(self, repos):
        p = await repos.workspace.prepare("BUG-1")
        assert p.path.exists() and p.branch == "fixmate/BUG-1"
        assert p.base_commit == repos.origin_main() and p.rebased is False
        assert run(p.path, "branch", "--show-current") == "fixmate/BUG-1"

    async def test_finish_squashes_everything_into_one_commit_and_reports_the_diff(self, repos):
        p = await repos.workspace.prepare("BUG-1")
        (p.path / "a.txt").write_text("line1\nSTEP1\nline3\n")
        await repos.workspace.save_progress("BUG-1")  # 中间暂停过一次,留下一个临时提交
        p = await repos.workspace.prepare("BUG-1")
        (p.path / "a.txt").write_text("line1\nFIXED\nline3\n")
        (p.path / "new.txt").write_text("hello\n")
        done = await repos.workspace.finish("BUG-1", "fix: BUG-1 登录页")

        assert not p.path.exists()  # 目录已删除
        assert run(repos.clone, "rev-list", "--count", f"{done.base_commit}..{done.commit}") == "1"
        assert run(repos.clone, "log", "-1", "--format=%s", done.commit) == "fix: BUG-1 登录页"
        files = await repos.workspace.diff(done.base_commit, done.commit)
        assert {f.name for f in files} == {"a.txt", "new.txt"}
        a = next(f for f in files if f.name == "a.txt")
        assert (a.additions, a.deletions) == (1, 1)

    async def test_scratch_is_not_in_progress_or_the_final_review(self, repos):
        ws = repos.workspace
        p = await ws.prepare("BUG-1")
        scratch = p.path / SCRATCH_DIR
        scratch.mkdir()
        (scratch / "test_fix.js").write_text("一次性验证")
        formal = p.path / "tests" / "test_fix.js"
        formal.parent.mkdir()
        formal.write_text("正式回归测试")
        (p.path / "a.txt").write_text("源码修复\n")
        await ws.save_progress("BUG-1")

        p = await ws.prepare("BUG-1")
        assert formal.read_text() == "正式回归测试"
        assert not scratch.exists()
        # 检查大小写别名也不会进入修复,但只认根目录下的完整路径名。
        upper = p.path / SCRATCH_DIR.upper()
        upper.mkdir()
        (upper / "evidence.log").write_text("检查结果")
        similar = p.path / f"{SCRATCH_DIR}-notes"
        similar.write_text("不是临时目录")
        before = run(p.path, "rev-parse", "HEAD")
        assert {f.name for f in await ws.diff(p.base_commit, before)} == {"a.txt", "tests/test_fix.js"}
        finished = await ws.finish("BUG-1", "fix")
        assert {f.name for f in await ws.diff(finished.base_commit, finished.commit)} == {
            "a.txt",
            "tests/test_fix.js",
            similar.name,
        }
        assert not p.path.exists()

    async def test_only_scratch_does_not_create_a_commit(self, repos):
        ws = repos.workspace
        p = await ws.prepare("BUG-1")
        scratch = p.path / SCRATCH_DIR
        scratch.mkdir()
        (scratch / "tmp").write_text("临时文件")
        with pytest.raises(NothingChanged):
            await ws.finish("BUG-1", "fix")
        assert run(p.path, "rev-parse", "HEAD") == p.base_commit
        assert not scratch.exists()
        await ws.save_progress("BUG-1")
        assert not p.path.exists() and run(repos.clone, "rev-parse", p.branch) == p.base_commit

    @pytest.mark.parametrize("tracked", [False, True], ids=["staged", "tracked-in-head"])
    async def test_scratch_collision_preserves_index_and_files(self, repos, tracked):
        ws = repos.workspace
        p = await ws.prepare("BUG-1")
        scratch = p.path / SCRATCH_DIR / "existing.txt"
        scratch.parent.mkdir()
        scratch.write_text("保留现场")
        run(p.path, "add", "--", str(scratch))
        if tracked:
            run(p.path, "commit", "-m", "existing directory")
            run(p.path, "rm", "--cached", "--", str(scratch))
        status = run(p.path, "status", "--porcelain")
        with pytest.raises(GitError, match="已被 Git 跟踪或暂存"):
            await ws.save_progress("BUG-1")
        assert scratch.read_text() == "保留现场"
        assert run(p.path, "status", "--porcelain") == status

    async def test_scratch_symlink_is_not_cleaned(self, repos, tmp_path):
        ws = repos.workspace
        p = await ws.prepare("BUG-1")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("不在工作目录内")
        scratch = p.path / SCRATCH_DIR
        scratch.symlink_to(outside, target_is_directory=True)
        with pytest.raises(GitError, match="无法确认"):
            await ws.finish("BUG-1", "fix")
        assert scratch.is_symlink() and (outside / "keep.txt").read_text() == "不在工作目录内"

    async def test_push_replay_with_only_scratch_reuses_its_commit(self, repos):
        ws = repos.workspace
        fix = await finished_fix(repos)
        await ws.sync_main()
        picked = await ws.cherry_pick(fix.commit, "fix: BUG-1")
        await ws.delete_branch("BUG-1")
        repos.colleague_commit("other.txt", "无关改动\n", "colleague")
        run(repos.clone, "fetch", "origin", "main")
        tip = repos.origin_main()
        p, conflicts = await ws.prepare_push_replay("BUG-1", picked, tip)
        assert not conflicts
        candidate = run(p.path, "rev-parse", "HEAD")
        scratch = p.path / SCRATCH_DIR
        scratch.mkdir()
        (scratch / "tmp").write_text("临时验证文件")
        finished = await ws.finish_push_replay("BUG-1", tip, "fix: BUG-1")
        assert finished.commit == candidate and not p.path.exists()

    async def test_review_drops_empty_test_additions_including_old_branch_files(self, repos):
        ws = repos.workspace
        repos.colleague_commit("client/test/existing.coffee", "old test\n", "existing regression test")
        p = await ws.prepare("BUG-1")
        tests = p.path / "client/test"
        legacy = tests / "Legacy [ClearLog].coffee"
        legacy.write_text("temporary verification\n")
        (p.path / "a.txt").write_text("business fix\n")
        first = await ws.finish("BUG-1", "old fix", drop_empty_tests=True)
        assert "client/test/Legacy [ClearLog].coffee" in run(repos.clone, "show", "--name-only", first.commit)

        p = await ws.prepare("BUG-1")
        legacy.write_text("")
        await ws.save_progress("BUG-1")  # 空脚本已经在旧分支 HEAD 中,不是未跟踪文件
        p = await ws.prepare("BUG-1")
        assert legacy.stat().st_size == 0
        (tests / "also_empty.coffee").touch()
        (tests / "existing.coffee").write_text("")
        (tests / "valid.coffee").write_text("assert true\n")
        (tests / ".gitkeep").touch()
        (tests / "__init__.py").touch()
        (tests / "link.coffee").symlink_to("existing.coffee")
        (tests / "executable.js").touch(mode=0o755)
        (p.path / "outside.coffee").touch()
        tools = p.path / "tools"
        tools.mkdir()
        (tools / "test_map_task_progress.js").touch()
        (tools / "test_regression.js").write_text("assert(true)\n")
        (tools / "empty_tool.js").touch()

        new = await ws.finish("BUG-1", "new fix", drop_empty_tests=True)
        files = run(repos.clone, "diff", "--name-status", new.base_commit, new.commit).splitlines()
        assert set(files) == {
            "M\ta.txt",
            "M\tclient/test/existing.coffee",
            "A\tclient/test/valid.coffee",
            "A\tclient/test/.gitkeep",
            "A\tclient/test/__init__.py",
            "A\tclient/test/link.coffee",
            "A\tclient/test/executable.js",
            "A\toutside.coffee",
            "A\ttools/empty_tool.js",
            "A\ttools/test_regression.js",
        }

    async def test_empty_test_rename_is_not_changed_into_a_deletion(self, repos):
        ws = repos.workspace
        repos.colleague_commit("client/test/empty.coffee", "", "existing empty test")
        p = await ws.prepare("BUG-1")
        (p.path / "client/test/empty.coffee").rename(p.path / "client/test/renamed.coffee")
        result = await ws.finish("BUG-1", "rename", drop_empty_tests=True)
        assert run(repos.clone, "diff", "--name-status", "-M", result.base_commit, result.commit) == (
            "R100\tclient/test/empty.coffee\tclient/test/renamed.coffee"
        )

    async def test_only_empty_test_additions_dont_create_a_review(self, repos):
        ws = repos.workspace
        p = await ws.prepare("BUG-1")
        (p.path / "tests").mkdir()
        (p.path / "tests/empty.coffee").touch()
        with pytest.raises(NothingChanged):
            await ws.finish("BUG-1", "fix", drop_empty_tests=True)
        assert run(p.path, "status", "--porcelain") == ""
        assert run(p.path, "rev-parse", "HEAD") == p.base_commit

    async def test_finish_without_opt_in_keeps_empty_test_additions(self, repos):
        ws = repos.workspace
        p = await ws.prepare("BUG-1")
        (p.path / "tests").mkdir()
        (p.path / "tests/empty.coffee").touch()
        result = await ws.finish("BUG-1", "fix")
        assert run(repos.clone, "diff", "--name-only", result.base_commit, result.commit) == "tests/empty.coffee"

    async def test_branch_survives_removing_the_worktree(self, repos):
        await finished_fix(repos)
        assert run(repos.clone, "branch", "--list", "fixmate/BUG-1")

    async def test_save_progress_keeps_unfinished_work_and_resume_restores_it(self, repos):
        p = await repos.workspace.prepare("BUG-1")
        (p.path / "a.txt").write_text("line1\nHALF\nline3\n")
        (p.path / "draft.txt").write_text("未跟踪的新文件\n")
        await repos.workspace.save_progress("BUG-1")
        assert not p.path.exists()  # 脏目录不能直接删,所以先存成了提交

        again = await repos.workspace.prepare("BUG-1")
        assert (again.path / "a.txt").read_text() == "line1\nHALF\nline3\n"
        assert (again.path / "draft.txt").exists()

    async def test_save_progress_without_a_worktree_is_a_no_op(self, repos):
        await repos.workspace.save_progress("BUG-9")

    async def test_resume_rebases_onto_the_new_main_when_it_moved(self, repos):
        p = await repos.workspace.prepare("BUG-1")
        (p.path / "a.txt").write_text("FIRST\nline2\nline3\n")
        await repos.workspace.save_progress("BUG-1")
        repos.colleague_commit("b.txt", "别人的改动\n", "colleague work")  # main 前进了,改的是别的文件

        again = await repos.workspace.prepare("BUG-1")
        assert again.rebased is True and again.base_commit == repos.origin_main()
        assert (again.path / "b.txt").exists()  # 拿到了别人的改动
        assert (again.path / "a.txt").read_text().startswith("FIRST")  # 自己的改动还在

    async def test_resume_does_not_rebase_when_main_did_not_move(self, repos):
        p = await repos.workspace.prepare("BUG-1")
        (p.path / "a.txt").write_text("FIRST\nline2\nline3\n")
        await repos.workspace.save_progress("BUG-1")
        assert (await repos.workspace.prepare("BUG-1")).rebased is False

    async def test_rebase_conflict_is_aborted_and_reported(self, repos):
        p = await repos.workspace.prepare("BUG-1")
        (p.path / "a.txt").write_text("line1\nMINE\nline3\n")
        await repos.workspace.save_progress("BUG-1")
        repos.colleague_commit("a.txt", "line1\nTHEIRS\nline3\n", "same line")
        with pytest.raises(ConflictError):
            await repos.workspace.prepare("BUG-1")
        # 目录已被清掉,分支还在,仓库里没有半成品的变基状态
        assert not (repos.clone.parent / "worktrees" / "BUG-1").exists()
        assert run(repos.clone, "branch", "--list", "fixmate/BUG-1")
        assert run(repos.clone, "worktree", "list").count("\n") == 0  # 只剩主工作区

    async def test_prepare_is_safe_to_repeat_after_an_interruption(self, repos):
        """目录建好了、但还没来得及记录就中断,恢复后重跑 prepare 不能报错,也不能丢掉已有的改动。"""
        first = await repos.workspace.prepare("BUG-1")
        (first.path / "a.txt").write_text("line1\nWORK\nline3\n")
        again = await repos.workspace.prepare("BUG-1")
        assert again.path == first.path
        assert (again.path / "a.txt").read_text() == "line1\nWORK\nline3\n"

    async def test_a_branch_cannot_be_checked_out_in_two_places(self, repos):
        await repos.workspace.prepare("BUG-1")
        with pytest.raises(GitError):  # git 的限制:同一分支不能在两个目录检出
            await repos.workspace._git("worktree", "add", str(repos.clone.parent / "dup"), "fixmate/BUG-1")

    async def test_has_branch_follows_the_branch(self, repos):
        assert await repos.workspace.has_branch("BUG-1") is False
        await repos.workspace.prepare("BUG-1")
        assert await repos.workspace.has_branch("BUG-1") is True
        await repos.workspace.discard("BUG-1")
        assert await repos.workspace.has_branch("BUG-1") is False

    async def test_archive_does_not_force_remove_a_dirty_worktree(self, repos):
        prep = await repos.workspace.prepare("BUG-1")
        (prep.path / "a.txt").write_text("人工未提交改动")
        with pytest.raises(GitError, match="未提交"):
            await repos.workspace.discard("BUG-1", safe=True)
        assert (prep.path / "a.txt").read_text() == "人工未提交改动"
        assert await repos.workspace.has_branch("BUG-1")

    async def test_saved_rejection_keeps_a_backup_when_reopened(self, repos):
        fix = await finished_fix(repos)
        await repos.workspace.preserve_rejected_branch("BUG-1", 42)
        await repos.workspace.discard("BUG-1", safe=True)
        assert await repos.workspace.has_branch("BUG-1") is False
        assert run(repos.clone, "rev-parse", "refs/fixmate/archived/BUG-1/42") == fix.commit

    async def test_discard_removes_branch_and_directory(self, repos):
        p = await repos.workspace.prepare("BUG-1")
        (p.path / "a.txt").write_text("changed\n")
        await repos.workspace.discard("BUG-1")
        assert not p.path.exists() and run(repos.clone, "branch", "--list", "fixmate/BUG-1") == ""
        await repos.workspace.discard("BUG-1")  # 重复丢弃不报错

    async def test_unsafe_defect_ids_are_rejected(self, repos):
        for bad in ["../evil", "BUG-1; rm -rf /", "BUG-1/../x", "", "bug", "-delete"]:
            with pytest.raises(ValueError):
                await repos.workspace.prepare(bad)


class TestAcceptPhase:
    async def test_cherry_pick_and_push_put_the_fix_on_origin_main(self, repos):
        done = await finished_fix(repos)
        await repos.workspace.sync_main()
        await repos.workspace.cherry_pick(done.commit)
        final = await repos.workspace.push_main(done.commit)
        await repos.workspace.delete_branch("BUG-1")
        assert repos.origin_main() == final
        assert repos.origin_file("a.txt") == "line1\nFIXED\nline3"
        assert run(repos.clone, "branch", "--list", "fixmate/BUG-1") == ""

    async def test_sync_main_picks_up_new_commits_from_the_remote(self, repos):
        repos.colleague_commit("c.txt", "x\n", "c")
        await repos.workspace.sync_main()
        assert (repos.clone / "c.txt").exists()

    async def test_cherry_pick_is_safe_to_repeat(self, repos):
        """接受流程在这一步中断后重试,不能把同一个修复放进 main 两次。"""
        done = await finished_fix(repos)
        await repos.workspace.sync_main()
        first = await repos.workspace.cherry_pick(done.commit)
        count_after_first = run(repos.clone, "rev-list", "--count", "HEAD")
        again = await repos.workspace.cherry_pick(done.commit)
        assert again == first
        assert run(repos.clone, "rev-list", "--count", "HEAD") == count_after_first

    async def test_cherry_pick_is_safe_to_repeat_even_after_main_moved_on(self, repos):
        """修复已经放进 main 之后,main 上又有了别人的提交,重试仍然要认出「已经放过了」。"""
        done = await finished_fix(repos)
        repos.colleague_commit("b.txt", "别人的\n", "colleague")  # 让原提交的父提交不是当前 main,放进去会生成新提交
        await repos.workspace.sync_main()
        await repos.workspace.cherry_pick(done.commit)
        await repos.workspace.push_main(done.commit)
        repos.colleague_commit("c.txt", "又一个\n", "colleague again")
        await repos.workspace.sync_main()
        count = run(repos.clone, "rev-list", "--count", "HEAD")
        await repos.workspace.cherry_pick(done.commit)  # 重试
        assert run(repos.clone, "rev-list", "--count", "HEAD") == count

    async def test_cherry_pick_conflict_is_aborted_and_leaves_main_clean(self, repos):
        done = await finished_fix(repos)  # 改了第 2 行
        repos.colleague_commit("a.txt", "line1\nTHEIRS\nline3\n", "same line")  # 别人也改了第 2 行
        await repos.workspace.sync_main()
        before = run(repos.clone, "rev-parse", "HEAD")
        with pytest.raises(ConflictError):
            await repos.workspace.cherry_pick(done.commit)
        assert run(repos.clone, "status", "--porcelain") == ""  # 干净
        assert run(repos.clone, "rev-parse", "HEAD") == before  # main 没动

    async def test_rejected_push_is_redone_once_on_top_of_the_new_remote_main(self, repos):
        done = await finished_fix(repos)
        await repos.workspace.sync_main()
        await repos.workspace.cherry_pick(done.commit)
        repos.colleague_commit("b.txt", "别人的新提交\n", "colleague")  # 在我们推送前,远端有了新提交

        final = await repos.workspace.push_main(done.commit)
        assert repos.origin_main() == final
        assert repos.origin_file("b.txt") == "别人的新提交"  # 别人的提交没有被覆盖
        assert repos.origin_file("a.txt") == "line1\nFIXED\nline3"  # 我们的修复也在

    async def test_push_puts_the_fix_back_if_main_was_reset_after_cherry_picking(self, repos):
        """放进 main 之后、推送之前,专属仓库被整理过(重置到远端),修复丢了。push 前要再确认并补上。"""
        done = await finished_fix(repos)
        await repos.workspace.sync_main()
        await repos.workspace.cherry_pick(done.commit)
        run(repos.clone, "reset", "--hard", "origin/main")  # 模拟被整理过:本地的修复没了
        final = await repos.workspace.push_main(done.commit)
        assert repos.origin_main() == final
        assert repos.origin_file("a.txt") == "line1\nFIXED\nline3"  # 修复确实到了远端

    async def test_push_is_never_forced(self, repos):
        done = await finished_fix(repos)
        await repos.workspace.sync_main()
        await repos.workspace.cherry_pick(done.commit)
        repos.colleague_commit("a.txt", "line1\nTHEIRS\nline3\n", "conflicting")  # 重做时会冲突
        with pytest.raises(ConflictError):
            await repos.workspace.push_main(done.commit)
        assert repos.origin_file("a.txt") == "line1\nTHEIRS\nline3"  # 远端保持别人的版本,没有被覆盖


class TestCommitMessageAndAuthor:
    def test_the_format_with_and_without_a_prefix(self):
        from fix_mate.adapters.git import commit_message

        assert commit_message("BUG-1", "登录页白屏") == "[BUG-1]登录页白屏"
        assert commit_message("BUG-1", "登录页白屏", "pepper_path") == "[pepper_path][BUG-1]登录页白屏"
        assert commit_message("BUG-1", "登录页白屏", "   ") == "[BUG-1]登录页白屏"  # 只有空白等于没填

    def test_a_prefix_cannot_inject_extra_lines_or_fake_brackets(self):
        from fix_mate.adapters.git import commit_message

        evil = commit_message("BUG-1", "标题\n多余的一行", "a]\n[b\nSigned-off-by: x")
        assert "\n" not in evil
        assert evil == "[a b Signed-off-by: x][BUG-1]标题 多余的一行"

    def test_the_author_is_the_user_name_plus_fixmate(self):
        from fix_mate.adapters.git import fixmate_author

        assert fixmate_author("王若冲") == "王若冲-fixmate"
        assert fixmate_author("  Tom  ") == "Tom-fixmate"
        assert fixmate_author("") == "FixMate"  # 读不到用户名时不阻塞流程

    async def test_the_accepted_commit_has_the_new_message_and_author_but_keeps_the_users_email(self, repos):
        from fix_mate.adapters.git import GitWorkspace
        from fix_mate.adapters.git import fixmate_author as author_of

        workspace = GitWorkspace(
            repos.clone, repos.clone.parent / "worktrees", env=IDENTITY | {"GIT_AUTHOR_EMAIL": "me@x.com"},
            author=author_of("王若冲"),
        )  # fmt: skip
        done = await finished_fix(repos, "BUG-1")
        await workspace.cherry_pick(done.commit, "[pepper_path][BUG-1]标题")
        last = run(repos.clone, "log", "-1", "--format=%an|%cn|%ae|%s")
        assert last.startswith("王若冲-fixmate|王若冲-fixmate|") and last.endswith("|[pepper_path][BUG-1]标题")

    async def test_without_a_message_the_original_commit_is_used_as_before(self, repos):
        done = await finished_fix(repos, "BUG-1")
        await repos.workspace.cherry_pick(done.commit)
        assert run(repos.clone, "log", "-1", "--format=%s") == "fix: BUG-1"

    async def test_a_conflict_with_a_message_still_leaves_main_clean(self, repos):
        done = await finished_fix(repos, "BUG-1")
        repos.colleague_commit("a.txt", "line1\nOTHER\nline3\n", "同事也改了这一行")
        await repos.workspace.sync_main()
        with pytest.raises(ConflictError):
            await repos.workspace.cherry_pick(done.commit, "[BUG-1]标题")
        assert run(repos.clone, "status", "--porcelain") == ""  # 没有留下半成品


class TestReviewDirectory:
    """「去审核」用一个专门的审核目录(独立的 worktree,游离 HEAD),不占用主工作区,也不占用修复分支。"""

    @staticmethod
    def with_review(repos):
        from fix_mate.adapters.git import GitWorkspace

        review = repos.clone.parent / "review"
        return GitWorkspace(repos.clone, repos.clone.parent / "worktrees", env=IDENTITY, review_dir=review), review

    async def test_the_review_directory_stops_on_the_fix_commit_without_taking_the_branch(self, repos):
        workspace, review = self.with_review(repos)
        done = await self.fixed(workspace, repos)
        path = await workspace.checkout_for_review("BUG-1")
        assert path == review
        assert run(review, "rev-parse", "HEAD") == done.commit  # 停在修复分支的最新提交
        assert run(review, "branch", "--show-current") == ""  # 游离 HEAD:不占分支名
        assert run(repos.clone, "branch", "--show-current") == "main"  # 主工作区没被动

    @staticmethod
    async def fixed(workspace, repos, defect_id="BUG-1", content="line1\nFIXED\nline3\n"):
        prepared = await workspace.prepare(defect_id)
        (prepared.path / "a.txt").write_text(content)
        return await workspace.finish(defect_id, f"fix: {defect_id}")

    async def test_a_missing_fix_branch_is_explained_and_no_directory_is_created(self, repos):
        workspace, review = self.with_review(repos)
        with pytest.raises(GitError, match="修复分支不存在"):
            await workspace.checkout_for_review("BUG-1")
        assert not review.exists()

    async def test_a_bad_defect_id_is_refused(self, repos):
        workspace, _ = self.with_review(repos)
        with pytest.raises(ValueError, match="不合法的缺陷编号"):
            await workspace.checkout_for_review("../x")

    async def test_review_targets_are_the_files_the_fix_changed_with_their_first_changed_line(self, repos):
        workspace, _ = self.with_review(repos)
        await self.fixed(workspace, repos)  # 修复把 a.txt 的第 2 行改成了 FIXED
        targets = await workspace.review_targets("BUG-1")
        assert targets == [ReviewTarget("a.txt", 2)]

    async def test_review_targets_of_a_missing_branch_are_empty(self, repos):
        workspace, _ = self.with_review(repos)
        assert await workspace.review_targets("BUG-404") == []

    async def test_without_a_review_directory_it_is_refused(self, repos):
        with pytest.raises(GitError, match="没有配置审核目录"):
            await repos.workspace.checkout_for_review("BUG-1")

    async def test_accepting_works_while_the_review_directory_sits_on_the_fix(self, repos):
        """核心:接受最后要删临时分支。审核目录若检出的是分支,这里会失败;游离 HEAD 就不会。"""
        workspace, review = self.with_review(repos)
        done = await self.fixed(workspace, repos)
        await workspace.checkout_for_review("BUG-1")
        await workspace.sync_main()
        await workspace.cherry_pick(done.commit)
        await workspace.delete_branch("BUG-1")
        await workspace.push_main(done.commit)
        assert repos.origin_file("a.txt") == "line1\nFIXED\nline3"
        assert run(repos.clone, "branch", "--list", "fixmate/BUG-1") == ""
        assert run(repos.clone, "branch", "--show-current") == "main"
        assert run(review, "rev-parse", "HEAD") == done.commit  # 分支删了,审核目录里的提交还在

    async def test_discarding_works_while_the_review_directory_sits_on_the_fix(self, repos):
        workspace, _ = self.with_review(repos)
        await self.fixed(workspace, repos)
        await workspace.checkout_for_review("BUG-1")
        await workspace.discard("BUG-1")
        assert run(repos.clone, "branch", "--list", "fixmate/BUG-1") == ""

    async def test_resuming_a_paused_defect_works_while_the_review_directory_sits_on_it(self, repos):
        workspace, _ = self.with_review(repos)
        prepared = await workspace.prepare("BUG-1")
        (prepared.path / "a.txt").write_text("line1\nHALF\nline3\n")
        await workspace.save_progress("BUG-1")  # 暂停:分支保留,目录删除
        await workspace.checkout_for_review("BUG-1")
        again = await workspace.prepare("BUG-1")  # 恢复:要在目录里再检出这个分支,审核目录没占着它
        assert again.path.exists()

    async def test_the_main_checkout_is_untouched_even_with_uncommitted_edits_in_the_review_directory(self, repos):
        workspace, review = self.with_review(repos)
        done = await self.fixed(workspace, repos)
        await workspace.checkout_for_review("BUG-1")
        (review / "a.txt").write_text("用户在 Fork 里随手改的\n")
        await workspace.sync_main()
        await workspace.cherry_pick(done.commit)
        await workspace.push_main(done.commit)
        assert repos.origin_file("a.txt") == "line1\nFIXED\nline3"  # 随手改的没有混进去

    async def test_switching_to_another_defect_reuses_the_directory_and_drops_edits(self, repos):
        workspace, review = self.with_review(repos)
        first = await self.fixed(workspace, repos, "BUG-1")
        second = await self.fixed(workspace, repos, "BUG-2", "line1\nOTHER\nline3\n")
        await workspace.checkout_for_review("BUG-1")
        (review / "a.txt").write_text("留在里面的改动\n")
        await workspace.checkout_for_review("BUG-2")  # 强制切换,不会被未提交的改动挡住
        assert run(review, "rev-parse", "HEAD") == second.commit and run(review, "status", "--porcelain") == ""
        assert first.commit != second.commit
        assert (
            run(repos.clone, "worktree", "list").count("review") == 0
        )  # 是独立的共享克隆,不挂在专属仓库的 worktree 上
        assert run(review, "for-each-ref", "--format=%(refname)").split() == [
            "refs/heads/fixmate/BUG-2"
        ]  # 只留当前这条线

    async def test_the_fix_commit_is_the_newest_commit_there_even_if_other_branches_moved_on(self, repos):
        """Fork 打开仓库默认选中所有分支里最新的提交:审核目录里不能有别的分支,否则选中的就不是这次修复。"""
        workspace, review = self.with_review(repos)
        done = await self.fixed(workspace, repos)
        repos.colleague_commit("b.txt", "同事后来推的\n", "colleague later")
        run(repos.clone, "fetch", "origin")  # 专属仓库里有比修复更新的 origin/main
        await workspace.checkout_for_review("BUG-1")
        assert run(review, "log", "--all", "-1", "--format=%H") == done.commit

    async def test_an_old_linked_worktree_is_replaced_by_the_shared_clone(self, repos):
        workspace, review = self.with_review(repos)
        done = await self.fixed(workspace, repos)
        run(repos.clone, "worktree", "add", "--detach", str(review), done.commit)  # 旧版本留下的样子
        await workspace.checkout_for_review("BUG-1")
        assert (review / ".git").is_dir() and run(review, "rev-parse", "HEAD") == done.commit
        assert run(repos.clone, "worktree", "list").count("review") == 0

    async def test_a_deleted_review_directory_is_recreated(self, repos):
        workspace, review = self.with_review(repos)
        done = await self.fixed(workspace, repos)
        await workspace.checkout_for_review("BUG-1")
        shutil.rmtree(review)  # 用户手动删了它,git 里还留着失效的记录
        await workspace.checkout_for_review("BUG-1")
        assert run(review, "rev-parse", "HEAD") == done.commit

    async def test_pruning_and_cleaning_the_main_repo_do_not_remove_a_live_review_directory(self, repos):
        """开始修复会 worktree prune,准备仓库会 reset --hard 和 clean -ffdx,都不能误删正在用的审核目录。"""
        workspace, review = self.with_review(repos)
        done = await self.fixed(workspace, repos)
        await workspace.checkout_for_review("BUG-1")
        await workspace.prepare("BUG-2")  # 里面会 worktree prune
        run(repos.clone, "reset", "--hard")
        run(repos.clone, "clean", "-ffdx")
        assert run(review, "rev-parse", "HEAD") == done.commit


class TestAuthorOnEveryFixMateCommit:
    """FixMate 产生的每个提交作者都是 `用户名-fixmate`:审核时用户最先看到的是修复分支上的提交,
    它如果是用户本人的名字,看起来就像手写的。邮箱沿用用户自己的,提交仍归在用户账号名下。"""

    @staticmethod
    def with_author(repos, name="王若冲-fixmate"):
        from fix_mate.adapters.git import GitWorkspace

        return GitWorkspace(
            repos.clone, repos.clone.parent / "worktrees", env=IDENTITY | {"GIT_AUTHOR_EMAIL": "me@x.com"},
            author=name,
        )  # fmt: skip

    @staticmethod
    def who(repo, ref):
        return run(repo, "log", "-1", "--format=%an|%cn|%ae", ref)

    async def test_the_fix_commit_on_the_branch_has_the_fixmate_author(self, repos):
        ws = self.with_author(repos)
        prepared = await ws.prepare("BUG-1")
        (prepared.path / "a.txt").write_text("line1\nFIXED\nline3\n")
        done = await ws.finish("BUG-1", "fix: BUG-1")
        assert self.who(repos.clone, done.commit) == "王若冲-fixmate|王若冲-fixmate|me@x.com"

    async def test_the_temporary_commit_made_when_pausing_has_it_too(self, repos):
        ws = self.with_author(repos)
        prepared = await ws.prepare("BUG-1")
        (prepared.path / "a.txt").write_text("line1\nHALF\nline3\n")
        await ws.save_progress("BUG-1")
        assert self.who(repos.clone, "fixmate/BUG-1").startswith("王若冲-fixmate|王若冲-fixmate|")

    async def test_every_commit_on_the_branch_is_by_fixmate_even_after_a_pause_and_resume(self, repos):
        ws = self.with_author(repos)
        prepared = await ws.prepare("BUG-1")
        (prepared.path / "a.txt").write_text("line1\nHALF\nline3\n")
        await ws.save_progress("BUG-1")  # 暂停:临时提交
        again = await ws.prepare("BUG-1")  # 恢复
        (again.path / "a.txt").write_text("line1\nFIXED\nline3\n")
        await ws.finish("BUG-1", "fix: BUG-1")
        authors = run(repos.clone, "log", "main..fixmate/BUG-1", "--format=%an").splitlines()
        assert authors and set(authors) == {"王若冲-fixmate"}  # 分支上没有任何一个提交是用户本人的名字

    async def test_the_branch_commit_and_the_accepted_commit_have_the_same_author(self, repos):
        ws = self.with_author(repos)
        prepared = await ws.prepare("BUG-1")
        (prepared.path / "a.txt").write_text("line1\nFIXED\nline3\n")
        done = await ws.finish("BUG-1", "fix: BUG-1")
        await ws.sync_main()
        await ws.cherry_pick(done.commit, "[BUG-1]标题")
        assert self.who(repos.clone, done.commit) == self.who(repos.clone, "main")  # 审核时和接受后看到的一致

    async def test_without_an_author_the_commits_use_the_users_identity_as_before(self, repos):
        prepared = await repos.workspace.prepare("BUG-1")
        (prepared.path / "a.txt").write_text("line1\nFIXED\nline3\n")
        done = await repos.workspace.finish("BUG-1", "fix: BUG-1")
        assert self.who(repos.clone, done.commit).startswith("FixMate|FixMate|")  # 夹具的身份,没有被覆盖


class TestCheckoutForAssess:
    """判断用的目录:取远端最新,停在主分支最新提交上(游离 HEAD),不碰主工作区。"""

    @staticmethod
    def with_assess(repos):
        from fix_mate.adapters.git import GitWorkspace

        assess = repos.clone.parent / "assess"
        return GitWorkspace(repos.clone, repos.clone.parent / "worktrees", env=IDENTITY, assess_dir=assess), assess

    async def test_it_fetches_and_shows_the_latest_remote_main_even_if_the_main_checkout_is_behind(self, repos):
        workspace, assess = self.with_assess(repos)
        repos.colleague_commit("new.txt", "新内容\n", "同事的新提交")  # 远端前进了,专属仓库的主工作区还没动
        path = await workspace.checkout_for_assess()
        assert path == assess and (assess / "new.txt").read_text() == "新内容\n"
        assert not (repos.clone / "new.txt").exists()  # 主工作区没被改动
        assert run(assess, "rev-parse", "HEAD") == repos.origin_main()

    async def test_the_second_call_moves_the_same_directory_forward(self, repos):
        workspace, assess = self.with_assess(repos)
        await workspace.checkout_for_assess()
        repos.colleague_commit("again.txt", "x\n", "又一个提交")
        assert await workspace.checkout_for_assess() == assess
        assert (assess / "again.txt").exists()

    async def test_without_a_directory_it_reads_the_main_checkout(self, repos):
        assert await repos.workspace.checkout_for_assess() == repos.clone


class TestParseReviewTargets:
    DIFF = (
        "diff --git a/a/B.coffee b/a/B.coffee\n--- a/a/B.coffee\n+++ b/a/B.coffee\n"
        "@@ -2253 +2253 @@ class X\n-x\n+y\n@@ -3000,2 +3001,3 @@\n"
        "diff --git a/c.txt b/c.txt\n--- /dev/null\n+++ b/c.txt\n@@ -0,0 +1,4 @@\n+a\n"
        "diff --git a/gone.txt b/gone.txt\n--- a/gone.txt\n+++ /dev/null\n@@ -1,3 +0,0 @@\n-a\n"
    )

    def test_first_changed_line_per_file_and_deleted_files_are_skipped(self):
        assert parse_review_targets(self.DIFF) == [ReviewTarget("a/B.coffee", 2253), ReviewTarget("c.txt", 1)]

    def test_a_deletion_only_hunk_points_at_the_line_before_but_never_below_one(self):
        diff = "+++ b/d.txt\n@@ -5,2 +0,0 @@\n-a\n-b\n"
        assert parse_review_targets(diff) == [ReviewTarget("d.txt", 1)]

    def test_nothing_in_nothing_out(self):
        assert parse_review_targets("") == []

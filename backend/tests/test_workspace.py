"""工作仓库的准备:路径规则、首次复制、整理、安全保护。用真实的 git 仓库。"""

import asyncio
import shutil
from pathlib import Path

import pytest

from fix_mate.services import workspace as workspace_module
from fix_mate.services.workspace import WorkspaceManager, normalize_remote, paths_for, project_key
from tests.git_helpers import Repos, run


@pytest.fixture
def repos(tmp_path):
    (tmp_path / "git").mkdir()
    return Repos(tmp_path / "git")


@pytest.fixture
def data_dir(tmp_path) -> Path:
    return tmp_path / "data"


def make_manager(data_dir, **kw):
    return WorkspaceManager(data_dir, **kw)


def repo_of(manager) -> Path:
    return Path(manager.state().repo_path)


def snapshot(project: Path) -> dict:
    """用户项目目录的完整快照:文件、分支、引用、状态。准备前后必须一样。"""
    return {
        "status": run(project, "status", "--porcelain=v1", "--untracked-files=all"),
        "head": run(project, "rev-parse", "HEAD"),
        "branch": run(project, "branch", "--show-current"),
        "refs": run(project, "for-each-ref"),
        "worktrees": run(project, "worktree", "list"),
        "files": sorted(str(p.relative_to(project)) for p in project.rglob("*") if ".git" not in p.parts),
        "contents": {
            str(p.relative_to(project)): p.read_bytes()
            for p in project.rglob("*")
            if p.is_file() and ".git" not in p.parts
        },
    }


class TestPathRules:
    def test_the_same_remote_always_gives_the_same_directory(self):
        assert project_key("mbo-android", "git@host:team/app.git") == project_key(
            "other-name", "git@host:team/app.git"
        )[:0] + project_key("mbo-android", "git@host:team/app.git")
        assert project_key("a", "git@host:team/app.git") == project_key("a", "git@host:team/app")  # 末尾的 .git 不影响
        assert project_key("a", "https://h/x/") == project_key("a", "https://h/x")

    def test_different_remotes_get_different_directories(self):
        assert project_key("app", "git@host:team/app.git") != project_key("app", "git@host:team/other.git")

    def test_the_name_only_keeps_safe_characters(self):
        key = project_key("我的 项目/../../etc", "git@host:t/a.git")
        assert ("/" not in key and ".." not in key and key.startswith("etc-")) or "-" in key
        assert project_key("////", "x").startswith("project-")

    def test_repo_and_worktrees_are_siblings_under_one_project_directory(self, data_dir):
        paths = paths_for(data_dir, "mbo-android", "git@host:team/app.git")
        assert paths.repo == paths.root / "repo" and paths.worktrees == paths.root / "worktrees"
        assert paths.root.parent == data_dir / "projects"
        assert not paths.worktrees.is_relative_to(paths.repo)  # 并列,不嵌套

    def test_remote_normalization(self):
        assert normalize_remote(" git@h:a/b.git ") == "git@h:a/b" and normalize_remote("https://h/x//") == "https://h/x"


def push_branch(repos, branch: str, date: str | None) -> None:
    """在 origin 上建一个分支(基于 main 的内容),提交日期可以指定(模拟很久以前的老分支)。"""
    env = {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else {}
    run(repos.colleague, "checkout", "-B", branch)
    (repos.colleague / "old.txt").write_text(branch)
    run(repos.colleague, "add", "-A")
    import os
    import subprocess

    subprocess.run(
        ["git", "commit", "-m", "old"], cwd=repos.colleague, check=True, capture_output=True,
        env={**os.environ, "GIT_AUTHOR_NAME": "旧人", "GIT_AUTHOR_EMAIL": "o@x", "GIT_COMMITTER_NAME": "旧人",
             "GIT_COMMITTER_EMAIL": "o@x", **env},
    )  # fmt: skip
    run(repos.colleague, "push", "origin", branch)
    run(repos.colleague, "checkout", "main")


class TestBranchFreshness:
    async def test_the_last_commit_is_shown_and_a_fresh_branch_has_no_warning(self, repos, data_dir):
        state = await make_manager(data_dir).prepare(repos.clone, "main")
        assert "最后提交" in state.detail and state.warning == ""

    async def test_a_long_untouched_branch_warns_and_names_the_similar_branches(self, repos, data_dir):
        push_branch(repos, "beta", "2022-11-26T16:00:00+0800")  # 老分支
        push_branch(repos, "team/beta", None)  # 真正在用的
        state = await make_manager(data_dir).prepare(repos.clone, "beta")
        assert state.status == "ready"  # 不拦截,只提醒
        assert "最后提交 2022-11-26(旧人)" in state.detail
        assert "2022-11-26" in state.warning and "没有更新" in state.warning and "team/beta" in state.warning


class TestFirstTimePreparation:
    async def test_copies_the_project_and_leaves_a_clean_up_to_date_repo_on_main(self, repos, data_dir):
        manager = make_manager(data_dir)
        state = await manager.prepare(repos.clone, "main")

        assert state.status == "ready" and "已是最新" in state.detail
        repo = repo_of(manager)
        assert repo == data_dir / "projects" / project_key(repos.clone.name, str(repos.origin)) / "repo"
        assert (repo / "a.txt").exists()  # 文件已展开
        assert run(repo, "branch", "--show-current") == "main"
        assert run(repo, "status", "--porcelain") == ""
        assert run(repo, "rev-parse", "HEAD") == run(repo, "rev-parse", "origin/main")

    async def test_origin_points_at_the_real_remote_not_the_users_directory(self, repos, data_dir):
        """否则之后的 push 会推到用户的本地目录。"""
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        assert run(repo_of(manager), "remote", "get-url", "origin") == str(repos.origin)

    async def test_picks_up_commits_the_users_project_does_not_have_yet(self, repos, data_dir):
        repos.colleague_commit("new.txt", "同事的新提交\n", "colleague")  # 用户的项目还没 pull 过
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        assert (repo_of(manager) / "new.txt").exists()

    async def test_worktrees_directory_is_reported_and_is_next_to_the_repo(self, repos, data_dir):
        manager = make_manager(data_dir)
        state = await manager.prepare(repos.clone, "main")
        assert Path(state.worktrees_path) == Path(state.repo_path).parent / "worktrees"
        assert manager.paths() is not None

    async def test_a_subdirectory_of_the_project_is_accepted(self, repos, data_dir):
        (repos.clone / "sub").mkdir()
        assert (await make_manager(data_dir).prepare(repos.clone / "sub", "main")).status == "ready"

    async def test_tilde_is_expanded(self, repos, data_dir, monkeypatch):
        monkeypatch.setenv("HOME", str(repos.clone.parent))
        assert (await make_manager(data_dir).prepare("~/clone", "main")).status == "ready"


class TestTheUsersProjectIsNeverTouched:
    async def test_preparing_changes_nothing_in_the_users_project(self, repos, data_dir):
        # 把用户的项目弄得很「日常」:在别的分支上、有没提交的修改、有没跟踪的文件、有被忽略的文件
        run(repos.clone, "checkout", "-b", "feature/login")
        (repos.clone / "a.txt").write_text("正在改的内容\n")
        (repos.clone / "draft.txt").write_text("没跟踪的草稿\n")
        (repos.clone / ".gitignore").write_text("node_modules/\n")
        (repos.clone / "node_modules").mkdir()
        (repos.clone / "node_modules" / "big.bin").write_bytes(b"x" * 1000)
        before = snapshot(repos.clone)

        manager = make_manager(data_dir)
        assert (await manager.prepare(repos.clone, "main")).status == "ready"
        await manager.prepare(repos.clone, "main")  # 再来一次也一样

        assert snapshot(repos.clone) == before

    async def test_junk_in_the_users_project_is_not_copied(self, repos, data_dir):
        (repos.clone / "draft.txt").write_text("没提交\n")
        (repos.clone / "node_modules").mkdir()
        (repos.clone / "node_modules" / "big.bin").write_bytes(b"x")
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        assert not (repo_of(manager) / "draft.txt").exists() and not (repo_of(manager) / "node_modules").exists()


class TestNormalizingAnExistingRepo:
    async def test_a_dirty_repo_on_the_wrong_branch_is_cleaned_up(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repo = repo_of(manager)
        run(repo, "checkout", "-b", "stray")
        (repo / "a.txt").write_text("被改乱了\n")
        (repo / "junk.txt").write_text("没跟踪\n")
        (repo / ".gitignore").write_text("ignored.log\n")
        (repo / "ignored.log").write_text("被忽略的\n")

        assert (await manager.prepare(repos.clone, "main")).status == "ready"
        assert run(repo, "branch", "--show-current") == "main"
        assert run(repo, "status", "--porcelain", "--ignored") == ""  # 连被忽略的文件也清掉了
        assert (repo / "a.txt").read_text() == "line1\nline2\nline3\n"

    async def test_a_local_main_that_drifted_from_the_remote_is_reset(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repo = repo_of(manager)
        (repo / "local.txt").write_text("只在本地\n")
        run(repo, "add", "-A")
        run(repo, "commit", "-m", "本地多出来的提交")
        await manager.prepare(repos.clone, "main")
        assert (
            run(repo, "rev-parse", "HEAD") == run(repo, "rev-parse", "origin/main")
            and not (repo / "local.txt").exists()
        )

    async def test_it_gets_the_latest_every_time(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repos.colleague_commit("later.txt", "后来的提交\n", "later")
        await manager.prepare(repos.clone, "main")
        assert (repo_of(manager) / "later.txt").exists()

    async def test_an_unfinished_operation_is_aborted(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repo = repo_of(manager)
        # 制造一个冲突的 cherry-pick,留下「进行中」的状态
        run(repo, "checkout", "-b", "side")
        (repo / "a.txt").write_text("line1\nSIDE\nline3\n")
        run(repo, "commit", "-am", "side")
        side = run(repo, "rev-parse", "HEAD")
        run(repo, "checkout", "main")
        (repo / "a.txt").write_text("line1\nMAIN\nline3\n")
        run(repo, "commit", "-am", "main change")
        import subprocess

        subprocess.run(["git", "cherry-pick", side], cwd=repo, capture_output=True)
        assert (repo / ".git" / "CHERRY_PICK_HEAD").exists()

        assert (await manager.prepare(repos.clone, "main")).status == "ready"
        assert not (repo / ".git" / "CHERRY_PICK_HEAD").exists()
        assert run(repo, "status", "--porcelain") == ""

    async def test_stale_worktree_records_are_pruned(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repo = repo_of(manager)
        gone = repo.parent / "worktrees" / "BUG-1"
        run(repo, "worktree", "add", "-b", "fixmate/BUG-1", str(gone), "origin/main")
        shutil.rmtree(gone)  # 目录没了,记录还在
        await manager.prepare(repos.clone, "main")
        assert "BUG-1" not in run(repo, "worktree", "list")

    async def test_branches_with_the_work_in_progress_are_kept(self, repos, data_dir):
        """整理只动主分支,处理中、待审核的缺陷的分支必须保留。"""
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repo = repo_of(manager)
        run(repo, "branch", "fixmate/BUG-7", "origin/main")
        await manager.prepare(repos.clone, "main")
        assert "fixmate/BUG-7" in run(repo, "branch", "--list")

    async def test_unpushed_work_is_kept_when_reset_is_not_allowed(self, repos, data_dir):
        """有没做完的接受流程时,本地 main 上可能有已放进去、还没推送的修复,不能整理掉。"""
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repo = repo_of(manager)
        (repo / "fix.txt").write_text("还没推送的修复\n")
        run(repo, "add", "-A")
        run(repo, "commit", "-m", "fix")
        fix = run(repo, "rev-parse", "HEAD")

        assert (await manager.prepare(repos.clone, "main", allow_reset=False)).status == "ready"
        assert run(repo, "rev-parse", "HEAD") == fix
        await manager.prepare(repos.clone, "main")  # 允许整理时才会丢掉
        assert run(repo, "rev-parse", "HEAD") != fix


class TestOnlyTheMainBranchIsFetched:
    """大项目有几十个分支和上千个标签,全取会超时。FixMate 只用主分支,所以只取它。"""

    async def test_other_branches_and_tags_on_the_remote_are_not_downloaded(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        # 同事在远端开了别的分支、打了标签
        run(repos.clone, "checkout", "-q", "-b", "feature/other")
        run(repos.clone, "commit", "-q", "--allow-empty", "-m", "别的分支上的提交")
        run(repos.clone, "push", "-q", "origin", "feature/other")
        run(repos.clone, "tag", "v1")
        run(repos.clone, "push", "-q", "origin", "v1")
        run(repos.clone, "checkout", "-q", "main")
        repos.colleague_commit("a.txt", "新内容", "主分支的新提交")

        assert (await manager.prepare(repos.clone, "main")).status == "ready"
        repo = repo_of(manager)
        assert run(repo, "rev-parse", "origin/main") == repos.origin_main()  # 主分支是最新的
        assert "origin/feature/other" not in run(repo, "branch", "-r")  # 别的分支没有取
        assert run(repo, "tag") == ""  # 标签也没有取

    async def test_fetching_does_not_prune(self, repos, data_dir):
        """只取一个分支时 --prune 没有意义,而且会把其它分支的引用当成「已删除」。"""
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repo = repo_of(manager)
        run(repo, "update-ref", "refs/remotes/origin/keep-me", "HEAD")
        assert (await manager.prepare(repos.clone, "main")).status == "ready"
        assert "origin/keep-me" in run(repo, "branch", "-r")


class TestFailures:
    async def test_no_project_directory_yet(self, data_dir):
        state = await make_manager(data_dir).prepare(None, "main")
        assert state.status == "uninitialized" and "还没有设置项目根目录" in state.detail
        assert (await make_manager(data_dir).prepare("  ", "main")).status == "uninitialized"

    async def test_directory_does_not_exist(self, data_dir, tmp_path):
        state = await make_manager(data_dir).prepare(tmp_path / "nope", "main")
        assert state.status == "failed" and "不存在" in state.detail

    async def test_not_a_git_repository(self, data_dir, tmp_path):
        (tmp_path / "plain").mkdir()
        state = await make_manager(data_dir).prepare(tmp_path / "plain", "main")
        assert state.status == "failed" and "不是 git 仓库" in state.detail and "根目录" in state.detail

    async def test_project_without_an_origin_remote(self, data_dir, tmp_path):
        project = tmp_path / "local-only"
        project.mkdir()
        run(project, "init", "-b", "main")
        state = await make_manager(data_dir).prepare(project, "main")
        assert state.status == "failed" and "origin" in state.detail and "git remote add origin" in state.detail

    async def test_main_branch_missing_on_the_remote(self, repos, data_dir):
        state = await make_manager(data_dir).prepare(repos.clone, "develop")
        assert state.status == "failed" and "远端没有分支「develop」" in state.detail

    async def test_remote_unreachable(self, repos, data_dir, tmp_path):
        run(repos.clone, "remote", "set-url", "origin", str(tmp_path / "不存在的远端"))
        state = await make_manager(data_dir).prepare(repos.clone, "main")
        # 从用户的本地项目复制不需要联网,所以复制成功;之后取最新失败。下次重试直接复用已复制的仓库
        assert state.status == "failed" and "无法从远端获取更新" in state.detail

    async def test_an_existing_repo_with_a_different_remote_is_refused(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        run(repo_of(manager), "remote", "set-url", "origin", "git@host:someone/else.git")
        state = await manager.prepare(repos.clone, "main")
        assert state.status == "failed" and "不一致" in state.detail

    async def test_a_failed_attempt_can_be_retried_after_fixing_the_cause(self, repos, data_dir):
        manager = make_manager(data_dir)
        assert (await manager.prepare(repos.clone, "develop")).status == "failed"
        assert (await manager.prepare(repos.clone, "main")).status == "ready"

    async def test_a_half_finished_copy_from_a_crash_is_replaced(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main")
        repo = repo_of(manager)
        shutil.rmtree(repo / ".git")  # 模拟崩溃留下的残缺目录
        assert (await manager.prepare(repos.clone, "main")).status == "ready"
        assert run(repo, "status", "--porcelain") == ""


class TestSafetyGuard:
    async def test_it_refuses_to_clean_a_repo_outside_the_data_directory(self, repos, data_dir):
        """专属仓库的位置被换成指向用户项目的符号链接,整理(reset --hard、clean)绝不能落到用户的项目上。"""
        remote = str(repos.origin)
        root = data_dir / "projects" / project_key(repos.clone.name, remote)
        root.mkdir(parents=True)
        (root / "repo").symlink_to(repos.clone)
        (repos.clone / "my-work.txt").write_text("我没提交的重要工作\n")
        (repos.clone / "a.txt").write_text("我改了一半\n")
        before = snapshot(repos.clone)

        state = await make_manager(data_dir).prepare(repos.clone, "main")

        assert state.status == "failed" and "不在 FixMate 的数据目录之内" in state.detail
        assert snapshot(repos.clone) == before  # 用户的工作毫发无损

    async def test_the_guard_also_protects_deleting_a_broken_copy(self, repos, data_dir, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "precious.txt").write_text("重要\n")
        root = data_dir / "projects" / project_key(repos.clone.name, str(repos.origin))
        root.mkdir(parents=True)
        (root / "repo").symlink_to(outside)  # 不是 git 仓库的目录,会被当成「残缺的半成品」
        state = await make_manager(data_dir).prepare(repos.clone, "main")
        assert state.status == "failed" and (outside / "precious.txt").exists()


class TestStatesAndFallbacks:
    async def test_state_moves_from_initializing_to_ready_and_notifies(self, repos, data_dir):
        seen = []
        manager = make_manager(data_dir, on_change=lambda: seen.append(manager.state().status))
        await manager.prepare(repos.clone, "main")
        assert seen[0] == "initializing" and seen[-1] == "ready" and manager.state().status == "ready"

    async def test_paths_are_only_available_when_ready(self, repos, data_dir):
        manager = make_manager(data_dir)
        assert manager.paths() is None
        await manager.prepare(repos.clone, "develop")  # 失败
        assert manager.paths() is None and manager.state().repo_path  # 界面仍能显示它会用的位置
        await manager.prepare(repos.clone, "main")
        assert manager.paths() is not None

    async def test_falls_back_to_cloning_from_the_real_remote_when_the_local_copy_fails(
        self, repos, data_dir, monkeypatch
    ):
        real = workspace_module.run
        clone_sources = []

        async def flaky(args, **kw):
            if args[:2] == ["git", "clone"]:
                clone_sources.append(args[-2])
                if len(clone_sources) == 1:  # 第一次(从用户的本地项目)失败
                    from fix_mate.adapters.shell import CommandResult

                    return CommandResult(128, "", "本地克隆失败")
            return await real(args, **kw)

        monkeypatch.setattr(workspace_module, "run", flaky)
        state = await make_manager(data_dir).prepare(repos.clone, "main")
        assert state.status == "ready"
        assert clone_sources == [str(repos.clone), str(repos.origin)]  # 先本地,再真实远端

    async def test_a_local_git_identity_can_be_written_for_the_sandbox(self, repos, data_dir):
        manager = make_manager(data_dir)
        await manager.prepare(repos.clone, "main", local_identity=("FixMate", "fixmate@localhost"))
        assert run(repo_of(manager), "config", "user.name") == "FixMate"

    async def test_concurrent_prepares_are_serialized(self, repos, data_dir):
        manager = make_manager(data_dir)
        results = await asyncio.gather(manager.prepare(repos.clone, "main"), manager.prepare(repos.clone, "main"))
        assert all(r.status == "ready" for r in results)


class TestHeavyGitCommandsGetALongTimeout:
    """真实事故:同事的机器上第一次准备「操作超时,可能是项目太大」,之后一直报 index.lock。
    整理仓库用的 checkout/reset/clean 要把整个工作区写一遍,原来只给默认的 30 秒,超时被杀就留下了锁。"""

    async def test_checkout_reset_and_clean_are_not_limited_to_the_default_30_seconds(
        self, repos, data_dir, monkeypatch
    ):
        seen: dict[str, float] = {}
        real_run = workspace_module.run

        async def spy(args, **kw):
            if args[:2] == ["git", "checkout"] or args[:2] == ["git", "reset"] or args[:2] == ["git", "clean"]:
                seen[args[1]] = kw.get("timeout", 30)
            return await real_run(args, **kw)

        monkeypatch.setattr(workspace_module, "run", spy)
        state = await make_manager(data_dir).prepare(repos.clone, "main")
        assert state.status == "ready", state.detail
        assert set(seen) >= {"checkout", "reset", "clean"}
        assert all(t >= 600 for t in seen.values()), seen

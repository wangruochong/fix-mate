"""git 残留的锁文件:上一次 git 操作被中断留下 index.lock,之后所有命令都失败,专属仓库一直「准备失败」。
真实事故:同事装了 x86 的 0.1.12,设置里「工作仓库」报 `Unable to create '…/repo/.git/index.lock': File exists`。"""

import os
import time
from pathlib import Path

import pytest

from fix_mate.adapters.git_locks import clear_stale_lock, stale_lock
from fix_mate.services.workspace import WorkspaceManager
from tests.git_helpers import Repos, run

ERROR = (
    "fatal: Unable to create '{path}': File exists.\n\n"
    "Another git process seems to be running in this repository, e.g.\n"
    "an editor opened by 'git commit'. Please make sure all processes\n"
    "are terminated then try again."
)


def age(path: Path, seconds: float) -> Path:
    """把文件的修改时间改成很久以前:残留的锁是被中断的 git 留下的,不是刚刚才建的。"""
    old = time.time() - seconds
    os.utime(path, (old, old))
    return path


class TestStaleLock:
    def test_only_the_lock_named_in_the_error_and_inside_the_managed_dirs(self, tmp_path):
        managed = tmp_path / "data"
        lock = managed / "repo" / ".git" / "index.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text("")
        age(lock, 600)
        assert stale_lock(ERROR.format(path=lock), [managed]) == lock

    def test_a_fresh_lock_may_belong_to_a_live_git_and_is_left_alone(self, tmp_path):
        lock = tmp_path / "repo" / ".git" / "index.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text("")  # 刚刚才建的
        assert stale_lock(ERROR.format(path=lock), [tmp_path]) is None
        assert clear_stale_lock(ERROR.format(path=lock), [tmp_path]) is False and lock.exists()
        age(lock, 30)  # 大仓库检出要二三十秒,还在正常范围内
        assert stale_lock(ERROR.format(path=lock), [tmp_path]) is None
        age(lock, 130)
        assert stale_lock(ERROR.format(path=lock), [tmp_path]) == lock

    def test_a_lock_outside_the_managed_dirs_is_never_touched(self, tmp_path):
        managed = tmp_path / "data"
        managed.mkdir()
        outside = tmp_path / "users-own-project" / ".git" / "index.lock"
        outside.parent.mkdir(parents=True)
        outside.write_text("")
        age(outside, 600)
        assert stale_lock(ERROR.format(path=outside), [managed]) is None
        assert clear_stale_lock(ERROR.format(path=outside), [managed]) is False
        assert outside.exists()

    @pytest.mark.parametrize("error", ["fatal: not a git repository", "", "git checkout 失败:冲突", "Unable to create"])
    def test_other_errors_are_not_locks(self, tmp_path, error):
        assert stale_lock(error, [tmp_path]) is None

    def test_a_lock_that_is_already_gone_is_not_reported(self, tmp_path):
        assert stale_lock(ERROR.format(path=tmp_path / "x" / "index.lock"), [tmp_path]) is None

    def test_clearing_removes_exactly_that_file(self, tmp_path):
        a, b = tmp_path / "index.lock", tmp_path / "keep.txt"
        a.write_text("")
        age(a, 600)
        b.write_text("x")
        assert clear_stale_lock(ERROR.format(path=a), [tmp_path]) is True
        assert not a.exists() and b.exists()


class TestGitWorkspaceRecovers:
    async def test_a_leftover_index_lock_is_removed_and_the_command_retried(self, tmp_path):
        repos = Repos(tmp_path)
        lock = Path(repos.clone) / ".git" / "index.lock"
        lock.write_text("")  # 上一次 checkout 被杀掉留下的
        age(lock, 600)
        await repos.workspace.sync_main()  # 要写索引,会撞上锁
        assert not lock.exists()
        assert run(repos.clone, "branch", "--show-current") == "main"


class TestWorkspaceManagerRecovers:
    async def test_a_leftover_index_lock_in_the_dedicated_repo_does_not_leave_it_failed(self, tmp_path):
        (tmp_path / "git").mkdir()
        repos = Repos(tmp_path / "git")
        manager = WorkspaceManager(tmp_path / "data")
        first = await manager.prepare(repos.clone, "main")
        assert first.status == "ready", first.detail
        lock = Path(first.repo_path) / ".git" / "index.lock"
        lock.write_text("")
        age(lock, 600)
        again = await manager.prepare(repos.clone, "main")
        assert again.status == "ready", again.detail  # 以前这里是「准备失败」,要用户自己去删锁
        assert not lock.exists()


class TestFreshLockIsExplained:
    async def test_a_fresh_lock_is_not_deleted_and_the_user_is_told_what_to_do(self, tmp_path):
        (tmp_path / "git").mkdir()
        repos = Repos(tmp_path / "git")
        manager = WorkspaceManager(tmp_path / "data")
        first = await manager.prepare(repos.clone, "main")
        lock = Path(first.repo_path) / ".git" / "index.lock"
        lock.write_text("")  # 刚建的:可能是 git 正在运行
        again = await manager.prepare(repos.clone, "main")
        assert again.status == "failed" and lock.exists()
        assert "等两分钟" in again.detail and str(lock) in again.detail

"""「去审核」:切到修复分支,再用外部 git 客户端打开专属仓库。用假的运行器,不会真的启动任何程序。"""

from pathlib import Path

import pytest

from fix_mate.adapters.git import GitError
from fix_mate.adapters.review import ReviewOpener
from fix_mate.adapters.shell import CommandNotFound, CommandResult
from fix_mate.domain.settings import AppSettings
from fix_mate.services.errors import DomainError

REPO = Path("/data/projects/app-1/repo")


class FakeWorkspace:
    def __init__(self, error: Exception | None = None):
        self.error, self.checked_out = error, []

    async def checkout_for_review(self, defect_id: str) -> Path:
        if self.error:
            raise self.error
        self.checked_out.append(defect_id)
        return REPO


OK = CommandResult(0, "", "")


class FakeRun:
    def __init__(self, result: CommandResult | Exception = OK):
        self.result, self.calls = result, []

    async def __call__(self, args, **kw):
        self.calls.append(args)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def opener(tool="Fork", *, workspace=None, runner=None, platform="darwin"):
    workspace = workspace or FakeWorkspace()
    runner = runner or FakeRun()
    return (
        ReviewOpener(workspace, lambda: AppSettings(diff_tool=tool), runner=runner, platform=platform),
        workspace,
        runner,
    )


async def test_switches_to_the_fix_branch_then_opens_the_repo_with_the_tool():
    o, workspace, runner = opener("Fork")
    await o.open("BUG-1")
    assert workspace.checked_out == ["BUG-1"]
    assert runner.calls == [["open", "-a", "Fork", str(REPO)]]  # 参数数组,路径是服务端自己算的


async def test_the_tool_is_read_every_time_so_settings_changes_apply_without_a_restart():
    tool = {"name": "Fork"}
    runner = FakeRun()
    o = ReviewOpener(FakeWorkspace(), lambda: AppSettings(diff_tool=tool["name"]), runner=runner, platform="darwin")
    await o.open("BUG-1")
    tool["name"] = "Sublime Merge"
    await o.open("BUG-1")
    assert [c[2] for c in runner.calls] == ["Fork", "Sublime Merge"]


@pytest.mark.parametrize("tool", ["", "   "])
async def test_no_tool_configured_says_where_to_set_it_and_touches_nothing(tool):
    o, workspace, runner = opener(tool)
    with pytest.raises(DomainError, match="还没有设置外部 diff 工具"):
        await o.open("BUG-1")
    assert workspace.checked_out == [] and runner.calls == []


async def test_other_platforms_are_refused_before_switching_branches():
    o, workspace, runner = opener(platform="linux")
    with pytest.raises(DomainError, match="只支持在 macOS"):
        await o.open("BUG-1")
    assert workspace.checked_out == [] and runner.calls == []


async def test_a_missing_fix_branch_is_explained_and_nothing_is_opened():
    o, _, runner = opener(workspace=FakeWorkspace(GitError("修复分支不存在:fixmate/BUG-1。可能已经被接受或丢弃了。")))
    with pytest.raises(DomainError, match="修复分支不存在"):
        await o.open("BUG-1")
    assert runner.calls == []


async def test_an_unknown_app_names_the_setting_to_fix():
    err = "Unable to find application named 'Forkk'"
    o, _, _ = opener("Forkk", runner=FakeRun(CommandResult(1, "", err)))
    with pytest.raises(DomainError, match="找不到应用「Forkk」"):
        await o.open("BUG-1")


async def test_other_launch_failures_include_the_reason():
    o, _, _ = opener(runner=FakeRun(CommandResult(1, "", "boom")))
    with pytest.raises(DomainError, match="打开「Fork」失败:boom"):
        await o.open("BUG-1")


async def test_a_missing_open_command_is_reported():
    o, _, _ = opener(runner=FakeRun(CommandNotFound("open")))
    with pytest.raises(DomainError, match="无法启动外部工具"):
        await o.open("BUG-1")

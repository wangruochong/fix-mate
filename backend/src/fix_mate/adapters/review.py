"""审核时跳转到外部 git 客户端(Fork、Sublime Merge 等)。

用户在详情里点「去审核」:先让专门的审核目录停在该缺陷修复分支的最新提交上,
再用设置里指定的外部工具打开这个目录。修复分支只存在于专属仓库里,没有推到远端,所以要打开的是它。

审核目录是一个独立的 worktree(和 repo、worktrees 平级),用游离 HEAD 停在提交上,
既不占用接受流程用的主工作区,也不占用修复分支(见 GitWorkspace.checkout_for_review)。

只支持 macOS 的 `open -a`。工具名由用户在设置里填,所以:
  - 用参数数组启动,不经过 shell;
  - 要打开的路径只取服务端自己算出来的审核目录,不接受请求里的任何路径。
"""

import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Protocol

from fix_mate.adapters.git import GitError
from fix_mate.adapters.shell import CommandNotFound, CommandResult, CommandTimeout, run
from fix_mate.domain.settings import AppSettings
from fix_mate.services.errors import DomainError

Runner = Callable[..., Awaitable[CommandResult]]


class ReviewWorkspace(Protocol):
    async def checkout_for_review(self, defect_id: str) -> Path: ...


class ReviewOpener:
    def __init__(
        self,
        workspace: ReviewWorkspace,
        settings: Callable[[], AppSettings],
        *,
        runner: Runner = run,
        platform: str | None = None,
    ):
        self._workspace = workspace
        self._settings = settings  # 每次打开时才读,所以设置里改了不需要重新装配引擎
        self._run = runner
        self._platform = platform

    async def open(self, defect_id: str) -> None:
        tool = self._settings().diff_tool.strip()
        if not tool:
            raise DomainError("还没有设置外部 diff 工具。请到设置里填写,例如 Fork。")
        if (self._platform or sys.platform) != "darwin":
            raise DomainError("目前只支持在 macOS 上用外部工具打开修复分支。")
        try:
            repo = await self._workspace.checkout_for_review(defect_id)
        except GitError as e:
            raise DomainError(str(e)) from e
        try:
            result = await self._run(["open", "-a", tool, str(repo)], timeout=15)
        except (CommandNotFound, CommandTimeout) as e:
            raise DomainError("无法启动外部工具。请确认这是 macOS,并且 open 命令可用。") from e
        if not result.ok:
            if "Unable to find application" in result.err:
                raise DomainError(f"找不到应用「{tool}」。请检查设置里的名字(应用名或 .app 路径)。")
            raise DomainError(f"打开「{tool}」失败:{result.err.strip()[:200]}")


#: 弹出 macOS 自带的选择窗口,只能选应用。脚本是固定的,不拼接任何外部输入
_PICK_APP_SCRIPT = (
    'POSIX path of (choose file with prompt "选择用来审核的 git 客户端" '
    'of type {"com.apple.application-bundle"} default location "/Applications")'
)


async def pick_app(*, runner: Runner = run, platform: str | None = None) -> str | None:
    """让用户在 macOS 的选择窗口里选一个应用,返回它的 .app 路径;用户取消就返回 None。

    浏览器拿不到本机文件的路径,所以由后端调起系统自带的选择窗口。用户只能选已存在的应用,
    不会拼错名字,也不会不小心改动。等待用户操作的时间不设上限太久:超过 10 分钟就当作放弃。
    """
    if (platform or sys.platform) != "darwin":
        raise DomainError("目前只支持在 macOS 上选择应用。")
    try:
        result = await runner(["osascript", "-e", _PICK_APP_SCRIPT], timeout=600)
    except CommandNotFound as e:
        raise DomainError("找不到 osascript,无法弹出选择窗口。") from e
    except CommandTimeout:
        return None
    if not result.ok:
        if "User canceled" in result.err or "(-128)" in result.err:  # 用户点了取消:不是错误
            return None
        raise DomainError(f"无法打开选择窗口:{result.err.strip()[:200]}")
    return result.out.strip().rstrip("/") or None  # osascript 返回的路径以 / 结尾

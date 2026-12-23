"""用 macOS 系统对话框选择本机路径,不让浏览器自己猜文件系统路径。"""

import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from fix_mate.adapters.shell import CommandNotFound, CommandResult, CommandTimeout, run
from fix_mate.services.errors import DomainError

Runner = Callable[..., Awaitable[CommandResult]]


async def choose_path(script: str, *, kind: str, runner: Runner = run, platform: str | None = None) -> str | None:
    """script 只能由调用方提供固定的 AppleScript,不能拼接请求参数或设置。"""
    if (platform or sys.platform) != "darwin":
        raise DomainError(f"目前只支持在 macOS 上选择{kind}。")
    try:
        result = await runner(["osascript", "-e", script], timeout=600)
    except CommandNotFound as e:
        raise DomainError("找不到 osascript,无法弹出选择窗口。") from e
    except CommandTimeout:
        return None
    if not result.ok:
        if "User canceled" in result.err or "(-128)" in result.err:
            return None
        raise DomainError(f"无法打开选择窗口:{result.err.strip()[:200]}")
    path = result.out.removesuffix("\n")
    return str(Path(path)) if path else None  # 去掉目录末尾的 /,但保留根目录 / 和路径中的空格


async def pick_project_dir(*, runner: Runner = run, platform: str | None = None) -> str | None:
    """选一个目录,只返回路径。Git 仓库检查仍在保存后的仓库准备阶段做。"""
    return await choose_path(
        'POSIX path of (choose folder with prompt "请选择你日常开发用的 Git 项目根目录")',
        kind="目录",
        runner=runner,
        platform=platform,
    )

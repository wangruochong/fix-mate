"""审核时跳转到外部 git 客户端(Fork、Sublime Merge 等)。

用户在详情里点「去审核」:先让专门的审核目录停在该缺陷修复分支的最新提交上,
再用设置里指定的外部工具打开这个目录。修复分支只存在于专属仓库里,没有推到远端,所以要打开的是它。

审核目录是一个独立的 worktree(和 repo、worktrees 平级),用游离 HEAD 停在提交上,
既不占用接受流程用的主工作区,也不占用修复分支(见 GitWorkspace.checkout_for_review)。

只支持 macOS 的 `open -a`。工具名由用户在设置里填,所以:
  - 用参数数组启动,不经过 shell;
  - 要打开的路径只取服务端自己算出来的审核目录,不接受请求里的任何路径。
"""

import plistlib
import sys
import tempfile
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


#: 已知适合拿来审核改动的 git 客户端、diff 工具和编辑器,按 bundle id 匹配(都是在本机核对过的)。
#: 没法可靠地判断「一个应用能不能当 diff 工具」:Sublime Merge、Beyond Compare 既没声明类别也没声明能打开文件夹,
#: 而终端两个条件都满足却不是 diff 工具。所以只用来决定「选完要不要问一句」,不拦截。漏放的只是多问一句。
KNOWN_REVIEW_APPS = frozenset(
    {
        "com.DanPristupov.Fork",
        "com.sublimemerge",
        "com.ScooterSoftware.BeyondCompare",
        "com.microsoft.VSCode",
        "com.todesktop.230313mzl4w4u92",  # Cursor
        "com.araxis.merge",
        "com.sublimetext.4",
        "com.apple.FileMerge",
    }
)
#: 应用名里带这些词的也当作已知(覆盖没法核实 bundle id 的常见 git 客户端,如 Tower、GitKraken、Sourcetree)
_KNOWN_NAME_HINTS = ("git", "merge", "diff", "compare", "tower", "kraken", "sourcetree", "kaleidoscope")


def is_known_review_app(app_path: str) -> bool:
    """这个应用是不是已知适合审核改动的工具。读不到 Info.plist 时按应用名判断,都不像就是未知(不是错误)。"""
    app = Path(app_path).expanduser()
    try:
        bundle_id = str(plistlib.loads((app / "Contents" / "Info.plist").read_bytes()).get("CFBundleIdentifier") or "")
    except (OSError, plistlib.InvalidFileException, ValueError):
        bundle_id = ""
    if bundle_id in KNOWN_REVIEW_APPS:
        return True
    name = app.name.lower().removesuffix(".app")
    return any(hint in name for hint in _KNOWN_NAME_HINTS)


#: 弹出 macOS 自带的选择窗口,只能选应用。脚本是固定的,不拼接任何外部输入
_PICK_APP_SCRIPT = (
    'POSIX path of (choose file with prompt "选择用来审核的 git 客户端" '
    'of type {"com.apple.application-bundle"} default location "/Applications")'
)


async def pick_app(*, runner: Runner = run, platform: str | None = None) -> str | None:
    """让用户在 macOS 的选择窗口里选一个应用,返回它的 .app 路径;用户取消就返回 None。
    是不是已知的审核工具由 `is_known_review_app` 另行判断(只用来决定要不要提示,不拦截)。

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


# ---------------------------------------------------------------- 应用图标(设置页显示用)

_ICON_SIZE = 128  # 设置页只显示 40px 左右,留够 3 倍屏的清晰度
_icon_cache: dict[str, bytes] = {}


def _icon_file(app: Path) -> Path | None:
    """应用的图标文件(.icns)。文件名来自应用自己的 Info.plist,必须落在它的 Contents/Resources 里。"""
    if app.suffix.lower() != ".app" or not app.is_dir():
        return None
    try:
        info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    name = str(info.get("CFBundleIconFile") or "")
    if not name:
        return None
    resources = (app / "Contents" / "Resources").resolve()
    icon = (resources / (name if name.lower().endswith(".icns") else f"{name}.icns")).resolve()
    if not icon.is_relative_to(resources) or not icon.is_file():  # 挡住 .. 和指到别处的链接
        return None
    return icon


async def app_icon_png(app_path: str, *, runner: Runner = run) -> bytes | None:
    """设置里选中的应用的图标,PNG。找不到(不是 .app、没有图标、转换失败)返回 None。

    路径不从请求里来,只用已保存的设置;结果按应用路径缓存在内存里,同一个应用只转换一次。
    """
    if app_path in _icon_cache:
        return _icon_cache[app_path]
    icon = _icon_file(Path(app_path).expanduser())
    if icon is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "icon.png"
        size = str(_ICON_SIZE)
        try:
            result = await runner(
                ["sips", "-s", "format", "png", str(icon), "--resampleHeightWidth", size, size, "--out", str(out)],
                timeout=15,
            )
        except (CommandNotFound, CommandTimeout):
            return None
        if not result.ok or not out.is_file():
            return None
        data = out.read_bytes()
    _icon_cache[app_path] = data
    return data

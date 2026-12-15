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
from typing import Literal, Protocol

from fix_mate.adapters.git import GitError, ReviewTarget
from fix_mate.adapters.shell import CommandNotFound, CommandResult, CommandTimeout, run
from fix_mate.domain.settings import AppSettings
from fix_mate.services.errors import DomainError

Runner = Callable[..., Awaitable[CommandResult]]


class ReviewWorkspace(Protocol):
    async def checkout_for_review(self, defect_id: str) -> Path: ...

    async def review_targets(self, defect_id: str) -> list[ReviewTarget]: ...


#: 编辑器的命令行工具(在应用包里的位置)和传文件的方式。用它们才能「打开目录的同时打开文件并跳到行」;
#: 没有的编辑器退回到 `open -a`(只能打开目录)。goto:每个文件前面加 `-g`,写成 `路径:行号`;plain:直接写 `路径:行号`
EDITOR_CLIS: tuple[tuple[str, str], ...] = (
    ("Contents/Resources/app/bin/code", "goto"),  # VS Code
    ("Contents/Resources/app/bin/cursor", "goto"),  # Cursor
    ("Contents/Resources/app/bin/code-insiders", "goto"),
    ("Contents/Resources/app/bin/codium", "goto"),  # VSCodium
    ("Contents/SharedSupport/bin/subl", "plain"),  # Sublime Text
)
#: git 客户端 Fork 的命令行工具:`fork_cli -C <仓库> log` 打开仓库并显示「All Commits」的提交列表。
#: 不要用 `log -- <文件>`:那是文件历史,很慢,而且看不到这次修复改了哪些文件(试过,用户明确不要)
FORK_CLI = "Contents/Resources/fork_cli"
#: 一次最多在编辑器里打开几个文件(修复改了很多文件时,不要一下子开几十个标签)
MAX_OPEN_FILES = 8


class ReviewOpener:
    def __init__(
        self,
        workspace: ReviewWorkspace,
        settings: Callable[[], AppSettings],
        *,
        runner: Runner = run,
        platform: str | None = None,
        exists: Callable[[Path], bool] = Path.exists,
    ):
        self._exists = exists
        self._workspace = workspace
        self._settings = settings  # 每次打开时才读,所以设置里改了不需要重新装配引擎
        self._run = runner
        self._platform = platform

    async def open(self, defect_id: str) -> None:
        """去审核:用外部 diff 工具(git 客户端)打开审核目录,看这个修复的改动。"""
        tool = self._settings().diff_tool.strip()
        await self._open_with(
            defect_id, tool, missing="还没有设置外部 diff 工具。请到设置里选择,例如 Fork。", editor=False
        )

    async def open_in_editor(self, defect_id: str) -> None:
        """在编辑器中打开:用代码编辑器打开审核目录,看整个项目(diff 不够清楚时要看完整的上下文)。

        打开的是审核目录而不是缺陷自己的 worktree:缺陷进入待审核后,它在 worktrees/ 里的目录已经删除(只留分支)。
        审核目录是一个完整的 worktree,停在这个缺陷的修复提交上,所有项目文件都在,和「去审核」用的是同一个。
        """
        tool = self._settings().editor_app.strip()
        await self._open_with(
            defect_id, tool, missing="还没有设置代码编辑器。请到设置里选择,例如 VS Code。", editor=True
        )

    async def _open_with(self, defect_id: str, tool: str, *, missing: str, editor: bool) -> None:
        if not tool:
            raise DomainError(missing)
        if (self._platform or sys.platform) != "darwin":
            raise DomainError("目前只支持在 macOS 上用外部工具打开修复分支。")
        try:
            repo = await self._workspace.checkout_for_review(defect_id)
        except GitError as e:
            raise DomainError(str(e)) from e
        targets = await self._targets(defect_id)
        for command in self._commands(tool, repo, targets, editor=editor):
            try:
                result = await self._run(command, timeout=15)
            except (CommandNotFound, CommandTimeout) as e:
                raise DomainError("无法启动外部工具。请确认这是 macOS,并且 open 命令可用。") from e
            if not result.ok:
                if "Unable to find application" in result.err:
                    raise DomainError(f"找不到应用「{tool}」。请检查设置里的名字(应用名或 .app 路径)。")
                raise DomainError(f"打开「{tool}」失败:{result.err.strip()[:200]}")

    async def _targets(self, defect_id: str) -> list[ReviewTarget]:
        """修复改了哪些文件。取不到(分支没了、git 出错)不影响打开目录,只是不能直接定位到文件。"""
        getter = getattr(self._workspace, "review_targets", None)
        if getter is None:
            return []
        try:
            return list(await getter(defect_id))
        except (GitError, OSError):
            return []

    def _app_bundle(self, tool: str) -> Path | None:
        """设置里的应用(名字或 .app 路径)对应的应用包;找不到就是 None。"""
        if tool.startswith(("/", "~")):
            path = Path(tool).expanduser()
            return path if self._exists(path) else None
        for base in (Path("/Applications"), Path.home() / "Applications"):
            path = base / (tool if tool.endswith(".app") else f"{tool}.app")
            if self._exists(path):
                return path
        return None

    def _commands(self, tool: str, repo: Path, targets: list[ReviewTarget], *, editor: bool) -> list[list[str]]:
        """要运行的命令。认得这个应用的命令行工具、并且知道修复改了哪些文件,就直接定位到文件;否则只打开目录。"""
        if not editor and (app := self._app_bundle(tool)) is not None and self._exists(app / FORK_CLI):
            return [[str(app / FORK_CLI), "-C", str(repo), "log"]]
        app = self._app_bundle(tool) if targets else None
        if app is not None and editor:
            for relative, style in EDITOR_CLIS:
                if self._exists(app / relative):
                    args = [str(app / relative), str(repo)]
                    for t in targets[:MAX_OPEN_FILES]:
                        place = f"{repo / t.path}:{t.line}"
                        args += ["-g", place] if style == "goto" else [place]
                    return [args]
        return [["open", "-a", tool, str(repo)]]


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


#: 已知的代码编辑器(bundle id 都是在本机核对过的)。和上面的 git 客户端是两份列表:
#: VS Code、Cursor 这类既能当编辑器、也能看 diff,所以 diff 的判断里也算已知;Fork 是 git 客户端,不是编辑器。
KNOWN_EDITOR_APPS = frozenset(
    {
        "com.microsoft.VSCode",
        "com.todesktop.230313mzl4w4u92",  # Cursor
        "com.sublimetext.4",
        "com.apple.dt.Xcode",
        "com.google.android.studio",
        "com.jetbrains.WebStorm",
    }
)
_KNOWN_EDITOR_NAME_HINTS = (
    "code", "studio", "idea", "webstorm", "pycharm", "phpstorm", "goland", "rider", "clion", "rubymine",
    "xcode", "sublime", "cursor", "zed", "nova", "atom", "vim", "emacs", "textmate", "bbedit",
)  # fmt: skip

#: 要选的是哪一类应用。只能是这两个值之一:它决定选择窗口的提示语、「已知」用哪份列表、图标读哪个设置
AppKind = Literal["diff", "editor"]
_APP_KINDS: tuple[str, ...] = ("diff", "editor")
#: 选择窗口的提示语。每类一段固定的文字,不拼接任何外部输入
_PICK_PROMPTS: dict[str, str] = {
    "diff": "选择用来审核的 git 客户端",
    "editor": "选择代码编辑器",
}


def _check_kind(kind: str) -> None:
    if kind not in _APP_KINDS:
        raise ValueError(f"不认识的 kind:{kind!r}(只能是 {' 或 '.join(_APP_KINDS)})")


def _bundle_id(app: Path) -> str:
    try:
        return str(plistlib.loads((app / "Contents" / "Info.plist").read_bytes()).get("CFBundleIdentifier") or "")
    except (OSError, plistlib.InvalidFileException, ValueError):
        return ""


def is_known_app(app_path: str, kind: AppKind = "diff") -> bool:
    """这个应用是不是已知适合这个用途的工具。读不到 Info.plist 时按应用名判断,都不像就是未知(不是错误)。

    只用来决定选完要不要问用户一句,不拦截:没法可靠地判断一个应用能不能当 diff 工具或编辑器。
    """
    _check_kind(kind)
    app = Path(app_path).expanduser()
    bundle_id = _bundle_id(app)
    name = app.name.lower().removesuffix(".app")
    if kind == "editor":
        return bundle_id in KNOWN_EDITOR_APPS or any(hint in name for hint in _KNOWN_EDITOR_NAME_HINTS)
    # diff:git 客户端、diff 工具,以及能看 diff 的编辑器都算已知
    return (
        bundle_id in KNOWN_REVIEW_APPS
        or bundle_id in KNOWN_EDITOR_APPS
        or any(hint in name for hint in _KNOWN_NAME_HINTS)
    )


def is_known_review_app(app_path: str) -> bool:
    """旧名字,等同于 `is_known_app(app_path, "diff")`。"""
    return is_known_app(app_path, "diff")


def _pick_script(kind: str) -> str:
    return (
        f'POSIX path of (choose file with prompt "{_PICK_PROMPTS[kind]}" '
        'of type {"com.apple.application-bundle"} default location "/Applications")'
    )


async def pick_app(kind: AppKind = "diff", *, runner: Runner = run, platform: str | None = None) -> str | None:
    """让用户在 macOS 的选择窗口里选一个应用,返回它的 .app 路径;用户取消就返回 None。
    是不是已知的工具由 `is_known_app` 另行判断(只用来决定要不要提示,不拦截)。

    浏览器拿不到本机文件的路径,所以由后端调起系统自带的选择窗口。用户只能选已存在的应用,
    不会拼错名字,也不会不小心改动。等待用户操作的时间不设上限太久:超过 10 分钟就当作放弃。
    kind 只能是白名单里的值,提示语按它从固定的表里取,脚本里不会拼进任何外部输入。
    """
    _check_kind(kind)
    if (platform or sys.platform) != "darwin":
        raise DomainError("目前只支持在 macOS 上选择应用。")
    try:
        result = await runner(["osascript", "-e", _pick_script(kind)], timeout=600)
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

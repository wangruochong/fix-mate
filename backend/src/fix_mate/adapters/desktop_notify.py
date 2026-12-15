"""桌面通知(macOS):没有页面连着事件流时,后端替前端发系统通知。

页面开着时由前端按「窗口在不在前台」决定要不要发(见 web/src/lib/notify.ts),后端不重复发。
装了 terminal-notifier 就用它:点击通知能打开页面并定位到缺陷(`/?defect=编号`);
没有就用 osascript 的 display notification(点击不能跳转,这是它的限制)。

标题和正文来自缺陷的标题等外部内容,所以:命令用参数数组启动,不经过 shell;
拼进 AppleScript 字符串前转义反斜杠和双引号,并去掉换行等控制字符;过长的截断。
"""

import logging
import shutil
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import quote

from fix_mate.adapters.shell import CommandResult, run

log = logging.getLogger(__name__)

Runner = Callable[..., Awaitable[CommandResult]]

SOUND = "Glass"
TITLE_LIMIT = 80
BODY_LIMIT = 200


def _clean(text: str, limit: int) -> str:
    """压成一行、去掉控制字符、超长截断。"""
    text = "".join(" " if ch.isspace() else ch for ch in text if ch.isprintable() or ch.isspace())
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def applescript_string(text: str) -> str:
    """AppleScript 字符串字面量里只有反斜杠和双引号需要转义。"""
    return text.replace("\\", "\\\\").replace('"', '\\"')


class DesktopNotifier:
    def __init__(
        self,
        base_url: str,
        *,
        runner: Runner = run,
        platform: str | None = None,
        which: Callable[[str], str | None] = shutil.which,
        helper: Callable[[], Awaitable[Path | None]] | None = None,
    ):
        """base_url:本服务的地址(如 http://127.0.0.1:8787),点击通知时用它打开页面。
        helper:返回 FixMate 通知小应用的路径(见 notifier_app.py);
        没有或返回 None 就退回到 terminal-notifier、osascript。"""
        self._helper = helper
        self._base_url = base_url.rstrip("/")
        self._run = runner
        self._platform = platform
        self._which = which

    async def notify(self, title: str, body: str, defect_id: str | None = None) -> None:
        """发一条系统通知。失败只记日志,绝不抛出:通知是锦上添花,不能影响调用方。"""
        if (self._platform or sys.platform) != "darwin":
            return
        title, body = _clean(title, TITLE_LIMIT), _clean(body, BODY_LIMIT)
        try:
            app = await self._helper() if self._helper else None
            await self._run(self._command(title, body, defect_id, app), timeout=10)
        except Exception:
            log.warning("发送系统通知失败", exc_info=True)

    def _command(self, title: str, body: str, defect_id: str | None, app: Path | None = None) -> list[str]:
        url = f"{self._base_url}/" + (f"?defect={quote(defect_id, safe='')}" if defect_id else "")
        if app is not None:  # 首选:FixMate 自己的小应用(图标是 FixMate 的,点击打开页面并定位到缺陷)
            return ["open", "-g", "-n", str(app), "--args", title, body, url]
        if tool := self._which("terminal-notifier"):
            return [tool, "-title", title, "-message", body, "-open", url]
        # 带提示音:osascript 的通知是灰色的、很不起眼(显示成「脚本编辑器」发的),光靠横幅容易错过
        script = (
            f'display notification "{applescript_string(body)}" with title "{applescript_string(title)}" '
            f'sound name "{SOUND}"'
        )
        return ["osascript", "-e", script]

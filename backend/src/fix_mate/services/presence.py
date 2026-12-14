"""页面的现状:有没有人正在看 FixMate 的窗口、浏览器能不能发系统通知。

页面每隔十几秒、以及窗口前后台切换时报告一次(`POST /api/presence`)。后端据此决定要不要自己发系统通知:
- 只有「浏览器标签页开着」不等于有人在看:用户常常开着标签页却在别的窗口里干活;
- 浏览器通知需要用户在浏览器里点过「允许」,没授权时前端发不出来,这时后端要补发,不能指望前端。
报告太久没更新(标签页被冻结、断网)就当作没有。
"""

from collections.abc import Callable
from datetime import datetime, timedelta

#: 「正在看」的报告多久内算数
WATCHING_TTL = timedelta(seconds=45)
#: 「浏览器能发通知」的报告多久内算数。后台标签页的定时器会被浏览器限速到约一分钟一次,所以比上面的长
BROWSER_NOTIFY_TTL = timedelta(seconds=90)


class Presence:
    def __init__(self, clock: Callable[[], datetime]):
        self._clock = clock
        self._at: datetime | None = None
        self._foreground = False
        self._browser_notify = False

    def report(self, *, foreground: bool, browser_notify: bool) -> None:
        self._at = self._clock()
        self._foreground = foreground
        self._browser_notify = browser_notify

    def _fresh(self, ttl: timedelta) -> bool:
        return self._at is not None and self._clock() - self._at <= ttl

    def watching(self) -> bool:
        """窗口现在在前台,有人在看(应用内已经有提示了,不必再发系统通知)。"""
        return self._foreground and self._fresh(WATCHING_TTL)

    def browser_can_notify(self) -> bool:
        """浏览器已授权、前端会在窗口不在前台时自己发系统通知(后端不必重复)。"""
        return self._browser_notify and self._fresh(BROWSER_NOTIFY_TTL)

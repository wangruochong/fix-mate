"""通知:既记入通知列表,也弹出右上角提示。"""

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Literal

from fix_mate.adapters.desktop_notify import DesktopNotifier
from fix_mate.domain.models import AppNotification, NotificationKind, SystemNotifyKind, ToastEvent
from fix_mate.domain.settings import AppSettings
from fix_mate.services.events import EventBus
from fix_mate.services.presence import Presence
from fix_mate.store.repository import Repository

#: 用户可以在设置里单独关闭的通知类别
Category = Literal["new_defect"]


class Notifier:
    def __init__(
        self,
        repo: Repository,
        bus: EventBus,
        clock: Callable[[], datetime],
        preferences: Callable[[], AppSettings] | None = None,
        desktop: DesktopNotifier | None = None,
        presence: Presence | None = None,
    ):
        self._repo = repo
        self._bus = bus
        self._clock = clock
        self._preferences = preferences
        #: 没有页面连着事件流时发系统通知。没有(测试、开发模式)就不发
        self._desktop = desktop
        #: 页面报告的现状(有没有人在看、浏览器能不能发通知)。没有就只看有没有页面连着事件流
        self._presence = presence
        self._tasks: set[asyncio.Task] = set()

    def notify(
        self,
        title: str,
        body: str,
        kind: NotificationKind,
        defect_id: str | None = None,
        *,
        quiet: bool = False,
        category: Category | None = None,
        system: SystemNotifyKind | None = None,
    ) -> None:
        """quiet 为真时只弹提示,不进入通知列表(用于用户自己操作的确认反馈)。
        category 不为空时,用户在设置里关闭了这一类就完全不发(不存、不弹)。
        system 是需要用户注意的事件类别:页面开着时前端据此(窗口不在前台时)发系统通知;
        没有页面连着事件流时由后端发(`settings.system_notify` 打开才发)。quiet 的提示是用户自己操作的反馈,不带它。"""
        if category and self._preferences and not getattr(self._preferences(), f"notify_{category}"):
            return
        if not quiet:
            n = self._repo.next_counter("notification")
            self._repo.add_notification(
                AppNotification(
                    id=f"N-{n}",
                    title=title,
                    body=body,
                    kind=kind,
                    defect_id=defect_id,
                    unread=True,
                    created_at=self._clock(),
                )
            )
        system = None if quiet else system
        self._bus.publish(
            ToastEvent(title=title, body=body, kind=kind, defect_id=defect_id, quiet=quiet, system=system)
        )
        if system and self._should_notify_desktop():
            self._send_desktop(title, body, defect_id)

    def _should_notify_desktop(self) -> bool:
        """后端什么时候自己发系统通知(设置每次现读,关了就不发):
        - 没有页面连着事件流:发;
        - 有页面连着:窗口在前台(应用内已经有提示)或浏览器已授权(前端会发)就不发,否则补发。
          光是标签页开着不算有人在看,也不能指望没授权的浏览器发得出通知。"""
        if self._desktop is None:
            return False
        if self._preferences is not None and not self._preferences().system_notify:
            return False
        if self._bus.subscriber_count() == 0:
            return True
        if self._presence is None:
            return False
        return not (self._presence.watching() or self._presence.browser_can_notify())

    def _send_desktop(self, title: str, body: str, defect_id: str | None) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # 不在事件循环里(同步测试):没法异步发送
            return
        assert self._desktop is not None
        task = loop.create_task(self._desktop.notify(title, body, defect_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

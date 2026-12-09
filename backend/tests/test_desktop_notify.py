"""系统通知:适配器的命令形状和转义,以及 Notifier 什么时候才让后端发。"""

import asyncio

import pytest

from fix_mate.adapters.desktop_notify import BODY_LIMIT, TITLE_LIMIT, DesktopNotifier, applescript_string
from fix_mate.adapters.shell import CommandResult
from fix_mate.clock import FakeClock
from fix_mate.domain.settings import AppSettings
from fix_mate.services.events import EventBus
from fix_mate.services.notifier import Notifier
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository
from tests.conftest import NOW

BASE = "http://127.0.0.1:8000"


class FakeRunner:
    def __init__(self, error: Exception | None = None):
        self.calls: list[list[str]] = []
        self.error = error

    async def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        if self.error:
            raise self.error
        return CommandResult(0, "", "")


def desktop(runner=None, *, terminal_notifier=False, platform="darwin"):
    runner = runner or FakeRunner()

    def which(name):
        return f"/opt/bin/{name}" if terminal_notifier and name == "terminal-notifier" else None

    return DesktopNotifier(BASE, runner=runner, platform=platform, which=which), runner


class TestDesktopNotifier:
    async def test_osascript_is_the_baseline(self):
        d, runner = desktop()
        await d.notify("方案已就绪 · BUG-1", "登录页白屏", "BUG-1")
        assert runner.calls == [
            ["osascript", "-e", 'display notification "登录页白屏" with title "方案已就绪 · BUG-1"']
        ]

    async def test_terminal_notifier_opens_the_defect_when_clicked(self):
        d, runner = desktop(terminal_notifier=True)
        await d.notify("方案已就绪 · BUG-1", "登录页白屏", "BUG-1")
        assert runner.calls == [
            ["/opt/bin/terminal-notifier", "-title", "方案已就绪 · BUG-1", "-message", "登录页白屏",
             "-open", f"{BASE}/?defect=BUG-1"]
        ]  # fmt: skip

    async def test_terminal_notifier_without_a_defect_opens_the_home_page(self):
        d, runner = desktop(terminal_notifier=True)
        await d.notify("t", "b")
        assert runner.calls[0][-2:] == ["-open", f"{BASE}/"]

    async def test_the_defect_id_is_url_encoded(self):
        d, runner = desktop(terminal_notifier=True)
        await d.notify("t", "b", "A B&x=1")
        assert runner.calls[0][-1] == f"{BASE}/?defect=A%20B%26x%3D1"

    async def test_quotes_and_backslashes_cannot_break_out_of_the_applescript_string(self):
        d, runner = desktop()
        await d.notify('say "hi" \\ end', '路径 C:\\x" & (do shell script "id") & "')
        script = runner.calls[0][2]
        assert script == (
            'display notification "路径 C:\\\\x\\" & (do shell script \\"id\\") & \\"" '
            'with title "say \\"hi\\" \\\\ end"'
        )
        assert runner.calls[0][:2] == ["osascript", "-e"]  # 只有一个脚本参数,没有经过 shell

    async def test_newlines_are_flattened_and_long_text_is_truncated(self):
        d, runner = desktop()
        await d.notify("第一行\n第二行" + "题" * 200, "正文\r\n换行" + "文" * 500)
        script = runner.calls[0][2]
        assert "\n" not in script and "\r" not in script
        title = script.split(' with title "')[1][:-1]
        body = script.split('display notification "')[1].split('" with title')[0]
        assert len(title) == TITLE_LIMIT and title.endswith("…")
        assert len(body) == BODY_LIMIT and body.endswith("…")

    async def test_non_macos_does_nothing(self):
        d, runner = desktop(platform="linux")
        await d.notify("t", "b", "BUG-1")
        assert runner.calls == []

    @pytest.mark.parametrize("error", [FileNotFoundError("osascript"), RuntimeError("boom"), TimeoutError()])
    async def test_failures_are_swallowed(self, error):
        d, runner = desktop(FakeRunner(error))
        await d.notify("t", "b")  # 不抛出
        assert len(runner.calls) == 1

    def test_applescript_escaping(self):
        assert applescript_string('a\\b"c') == 'a\\\\b\\"c'


class Spy:
    """记下 Notifier 让它发的通知。"""

    def __init__(self):
        self.sent: list[tuple[str, str, str | None]] = []

    async def notify(self, title, body, defect_id=None):
        self.sent.append((title, body, defect_id))


class Fixture:
    def __init__(self, **settings):
        self.settings = AppSettings(**settings)
        self.bus = EventBus(coalesce_seconds=0)
        self.spy = Spy()
        self.notifier = Notifier(
            Repository(open_database(":memory:")), self.bus, FakeClock(NOW),
            preferences=lambda: self.settings, desktop=self.spy,
        )  # fmt: skip

    async def notify(self, *args, **kwargs):
        self.notifier.notify(*args, **kwargs)
        for _ in range(5):
            await asyncio.sleep(0)


class TestNotifierDesktop:
    async def test_sent_when_no_page_is_connected(self):
        f = Fixture()
        await f.notify("方案已就绪", "标题", "new", "BUG-1", system="ready")
        assert f.spy.sent == [("方案已就绪", "标题", "BUG-1")]

    async def test_not_sent_while_a_page_is_connected(self):
        f = Fixture()
        queue = f.bus.subscribe()  # 页面开着:前端自己按窗口是否在前台决定
        await f.notify("t", "b", "new", "BUG-1", system="ready")
        assert f.spy.sent == []
        f.bus.unsubscribe(queue)  # 页面关了
        await f.notify("t", "b", "new", "BUG-1", system="ready")
        assert len(f.spy.sent) == 1

    async def test_the_setting_is_read_fresh_every_time(self):
        f = Fixture(system_notify=False)
        await f.notify("t", "b", "new", "BUG-1", system="ready")
        assert f.spy.sent == []
        f.settings = AppSettings(system_notify=True)
        await f.notify("t", "b", "new", "BUG-1", system="ready")
        assert len(f.spy.sent) == 1

    async def test_not_sent_for_quiet_toasts_or_without_a_system_category(self):
        f = Fixture()
        await f.notify("t", "b", "ok", None, quiet=True, system="ready")
        await f.notify("t", "b", "ok", None)
        assert f.spy.sent == []

    async def test_new_defect_also_honors_its_own_switch(self):
        f = Fixture(notify_new_defect=False)
        await f.notify("新缺陷", "x", "new", "BUG-1", category="new_defect", system="new_defect")
        assert f.spy.sent == [] and f.notifier._repo.notifications() == []  # 整类都关了:不存、不弹、不发
        f.settings = AppSettings(notify_new_defect=True, system_notify=False)
        await f.notify("新缺陷", "x", "new", "BUG-1", category="new_defect", system="new_defect")
        assert f.spy.sent == []  # 这一类开着,但系统通知总开关关了
        f.settings = AppSettings(notify_new_defect=True, system_notify=True)
        await f.notify("新缺陷", "x", "new", "BUG-1", category="new_defect", system="new_defect")
        assert len(f.spy.sent) == 1

    async def test_a_failing_desktop_notifier_never_breaks_the_caller(self):
        d, _ = desktop(FakeRunner(RuntimeError("boom")))
        f = Fixture()
        f.notifier._desktop = d
        await f.notify("t", "b", "new", "BUG-1", system="ready")
        assert len(f.notifier._repo.notifications()) == 1  # 通知照常记录

    def test_outside_an_event_loop_it_just_skips(self):
        f = Fixture()
        f.notifier.notify("t", "b", "new", "BUG-1", system="ready")  # 同步调用、没有事件循环:不抛出
        assert f.spy.sent == []

    async def test_without_a_desktop_notifier_nothing_is_sent(self):
        f = Fixture()
        f.notifier._desktop = None
        await f.notify("t", "b", "new", "BUG-1", system="ready")  # 不抛出


def test_the_bus_counts_subscribers():
    bus = EventBus()
    assert bus.subscriber_count() == 0
    a, b = bus.subscribe(), bus.subscribe()
    assert bus.subscriber_count() == 2
    bus.unsubscribe(a)
    bus.unsubscribe(a)  # 重复取消无害
    assert bus.subscriber_count() == 1
    bus.unsubscribe(b)
    assert bus.subscriber_count() == 0

"""FixMate 通知小应用:从安装包复制到数据目录、源码运行时现编、都没有就退回 osascript;DesktopNotifier 优先用它。"""

from pathlib import Path

from fix_mate import __version__
from fix_mate.adapters import notifier_app
from fix_mate.adapters.desktop_notify import DesktopNotifier
from fix_mate.adapters.shell import CommandResult
from tests.test_desktop_notify import FakeRunner, desktop  # noqa: F401


class Runner:
    """记下 ensure_app 执行过的命令。"""

    def __init__(self, result=None):
        self.calls: list[list[str]] = []
        self.result = result or CommandResult(0, "", "")

    async def __call__(self, args, timeout=10, **kw):
        self.calls.append(list(args))
        return self.result


def make_bundled(tmp_path: Path) -> Path:
    app = tmp_path / "pkg" / "FixMate.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "MacOS" / "FixMateNotifier").write_text("binary")
    return app


async def test_the_bundled_app_is_copied_into_the_data_dir_and_registered_once(tmp_path):
    runner, data = Runner(), tmp_path / "data"
    bundled = make_bundled(tmp_path)
    path = await notifier_app.ensure_app(data, runner=runner, bundled=bundled)
    assert path == data / "helper" / "FixMate.app" and (path / "Contents" / "MacOS" / "FixMateNotifier").is_file()
    assert (path.parent / ".fixmate-version").read_text() == __version__ and not (path / ".fixmate-version").exists()
    assert len(runner.calls) == 1 and runner.calls[0][0] == notifier_app.LSREGISTER and str(path) in runner.calls[0]
    await notifier_app.ensure_app(data, runner=runner, bundled=bundled)  # 同一个版本:不再复制、不再登记
    assert len(runner.calls) == 1


async def test_a_new_version_replaces_the_old_copy(tmp_path, monkeypatch):
    runner, data = Runner(), tmp_path / "data"
    bundled = make_bundled(tmp_path)
    await notifier_app.ensure_app(data, runner=runner, bundled=bundled)
    (bundled / "Contents" / "MacOS" / "FixMateNotifier").write_text("new binary")
    monkeypatch.setattr(notifier_app, "__version__", "9.9.9")
    path = await notifier_app.ensure_app(data, runner=runner, bundled=bundled)
    assert (path / "Contents" / "MacOS" / "FixMateNotifier").read_text() == "new binary"
    assert (path.parent / ".fixmate-version").read_text() == "9.9.9" and len(runner.calls) == 2


async def test_without_a_bundled_app_an_existing_copy_is_used(tmp_path, monkeypatch):
    monkeypatch.setattr(notifier_app, "bundled_app", lambda: None)
    data = tmp_path / "data"
    (data / "helper" / "FixMate.app").mkdir(parents=True)
    assert await notifier_app.ensure_app(data, runner=Runner()) == data / "helper" / "FixMate.app"


async def test_without_any_source_there_is_no_app_and_the_caller_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(notifier_app, "bundled_app", lambda: None)
    assert await notifier_app.ensure_app(tmp_path / "data", runner=Runner(), repo_root=tmp_path / "no-repo") is None
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "build-notifier.sh").write_text("#!/bin/sh\n")
    monkeypatch.setattr(notifier_app.shutil, "which", lambda _: None)  # 没有 swiftc
    assert await notifier_app.ensure_app(tmp_path / "data", runner=Runner(), repo_root=repo) is None


async def test_from_source_it_is_compiled_once_with_the_native_arch(tmp_path, monkeypatch):
    monkeypatch.setattr(notifier_app, "bundled_app", lambda: None)
    monkeypatch.setattr(notifier_app.shutil, "which", lambda _: "/usr/bin/swiftc")
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    script = repo / "scripts" / "build-notifier.sh"
    script.write_text("#!/bin/sh\n")
    runner, data = Runner(), tmp_path / "data"
    target = data / "helper" / "FixMate.app"
    path = await notifier_app.ensure_app(data, runner=runner, repo_root=repo)
    assert path is None or path == target
    build = runner.calls[0]
    assert build[0] == str(script) and build[1] in ("arm64", "x86_64") and build[2] == str(target)


async def test_a_failed_compile_means_no_app(tmp_path, monkeypatch):
    monkeypatch.setattr(notifier_app, "bundled_app", lambda: None)
    monkeypatch.setattr(notifier_app.shutil, "which", lambda _: "/usr/bin/swiftc")
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "build-notifier.sh").write_text("#!/bin/sh\n")
    runner = Runner(CommandResult(1, "", "swiftc: error"))
    assert await notifier_app.ensure_app(tmp_path / "data", runner=runner, repo_root=repo) is None
    assert not (tmp_path / "data" / "helper" / "FixMate.app").exists()


class TestDesktopNotifierPrefersTheApp:
    def notifier(self, app, runner):
        async def helper():
            return app

        return DesktopNotifier("http://127.0.0.1:8787", runner=runner, platform="darwin", helper=helper)

    async def test_the_app_is_launched_with_title_body_and_the_defect_url(self):
        runner = FakeRunner()
        await self.notifier(Path("/x/FixMate.app"), runner).notify("方案已就绪", "标题", "BUG-1")
        assert runner.calls == [
            [
                "open",
                "-g",
                "-n",
                "/x/FixMate.app",
                "--args",
                "方案已就绪",
                "标题",
                "http://127.0.0.1:8787/?defect=BUG-1",
            ]
        ]

    async def test_without_a_defect_the_url_is_the_home_page(self):
        runner = FakeRunner()
        await self.notifier(Path("/x/FixMate.app"), runner).notify("t", "b")
        assert runner.calls[0][-1] == "http://127.0.0.1:8787/"

    async def test_no_app_falls_back_to_osascript(self):
        runner = FakeRunner()
        await self.notifier(None, runner).notify("t", "b", "BUG-1")
        assert runner.calls[0][:2] == ["osascript", "-e"]

    async def test_a_broken_helper_never_breaks_the_caller(self):
        async def boom():
            raise RuntimeError("坏了")

        runner = FakeRunner()
        d = DesktopNotifier("http://x", runner=runner, platform="darwin", helper=boom)
        await d.notify("t", "b", "BUG-1")  # 不抛出

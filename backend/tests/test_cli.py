"""命令行:子命令、演示模式的环境变量、端口占用提示、日志、后台服务(launchctl 和端口都用假的)。"""

import plistlib
import sys
from pathlib import Path

import pytest

from fix_mate import cli, service
from fix_mate.config import Settings


def settings(tmp_path: Path, **kw) -> Settings:
    return Settings(data_dir=tmp_path / "data", **kw)


class FakeLaunchctl:
    def __init__(self, *, loaded=False, fail_bootstrap=False):
        self.calls: list[list[str]] = []
        self.loaded = loaded
        self.fail_bootstrap = fail_bootstrap

    def __call__(self, args):
        self.calls.append(args)
        if args[0] == "bootstrap":
            return (1, "Bootstrap failed: 5") if self.fail_bootstrap else (0, "")
        if args[0] == "print":
            if not self.loaded:
                return 113, "Could not find service"
            return (
                0,
                "com.fixmate.server = {\n\tstate = running\n\tpid = 4242\n\tlast exit code = (never exited)\n\tpath = x\n}",
            )
        return 0, ""


class TestParser:
    def test_bare_command_is_run(self):
        args = cli.build_parser().parse_args([])
        assert args.command is None and not args.root_demo

    @pytest.mark.parametrize("command", ["run", "status", "logs", "install", "uninstall"])
    def test_every_subcommand_exists(self, command):
        assert cli.build_parser().parse_args([command]).command == command

    def test_logs_options(self):
        args = cli.build_parser().parse_args(["logs", "-f", "-n", "5"])
        assert args.follow and args.lines == 5

    def test_unknown_command_is_an_error(self):
        with pytest.raises(SystemExit) as e:
            cli.build_parser().parse_args(["bogus"])
        assert e.value.code == 2

    def test_demo_flag_works_after_run_and_at_the_front(self, monkeypatch):
        seen = []
        monkeypatch.setattr(cli, "cmd_run", lambda *, demo, environ: seen.append(demo) or 0)
        assert cli.main(["run", "-d"], environ={}) == 0
        assert cli.main(["-d"], environ={}) == 0
        assert cli.main(["--demo", "run"], environ={}) == 0
        assert cli.main(["run"], environ={}) == 0
        assert seen == [True, True, True, False]

    def test_demo_flag_is_refused_on_other_commands(self, capsys):
        assert cli.main(["-d", "status"], environ={}) == 2
        assert "fixmate run -d" in capsys.readouterr().err


class TestRun:
    def test_demo_mode_sets_the_environment_but_keeps_what_the_user_already_set(self):
        env = {"FIXMATE_DATA_DIR": "/tmp/mine"}
        cli.apply_demo_env(env)
        assert env["FIXMATE_ENV"] == "dev"
        assert env["FIXMATE_DATA_DIR"] == "/tmp/mine"
        assert float(env["FIXMATE_STUB_SPEED"]) == 0.1
        fresh: dict[str, str] = {}
        cli.apply_demo_env(fresh)
        assert fresh["FIXMATE_DATA_DIR"].endswith(".fixmate-demo")

    def test_a_busy_port_is_explained_and_nothing_starts(self, monkeypatch, capsys):
        monkeypatch.setenv("FIXMATE_DATA_DIR", "/nonexistent-fixmate-test")
        started = []
        code = cli.cmd_run(demo=False, environ={}, in_use=lambda h, p: True, serve_fn=started.append)
        assert code == 1 and started == []
        err = capsys.readouterr().err
        assert "8787" in err and "fixmate status" in err

    def test_it_serves_when_the_port_is_free(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FIXMATE_DATA_DIR", str(tmp_path))
        started = []
        assert cli.cmd_run(demo=False, environ={}, in_use=lambda h, p: False, serve_fn=started.append) == 0
        assert len(started) == 1 and started[0].data_dir == tmp_path and not started[0].dev

    def test_demo_run_serves_in_dev_mode(self, monkeypatch, tmp_path):
        for name in ("FIXMATE_ENV", "FIXMATE_DATA_DIR", "FIXMATE_STUB_SPEED"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("FIXMATE_DATA_DIR", str(tmp_path))  # 你自己设置的优先:测试里别写到真实的演示目录
        started = []
        # 演示模式改的是传入的环境(真正运行时就是 os.environ),读配置时要读到它,所以这里传 os.environ 并事后还原
        monkeypatch.setattr(cli.os, "environ", dict(cli.os.environ))
        assert cli.cmd_run(demo=True, environ=cli.os.environ, in_use=lambda h, p: False, serve_fn=started.append) == 0
        assert started[0].dev and started[0].stub_speed == 0.1 and started[0].data_dir == tmp_path


class TestStatus:
    def test_running_and_not_installed(self, tmp_path, capsys, monkeypatch):
        monkeypatch.setattr(service, "plist_path", lambda home=None: tmp_path / "none.plist")
        cli.cmd_status(settings(tmp_path), responding=lambda h, p: True, launchctl=FakeLaunchctl())
        out = capsys.readouterr().out
        assert "服务运行中:http://127.0.0.1:8787" in out and "没有安装" in out and "fixmate.log" in out

    def test_not_running_but_loaded_shows_what_launchd_says(self, tmp_path, capsys, monkeypatch):
        monkeypatch.setattr(service, "plist_path", lambda home=None: tmp_path / "x.plist")
        cli.cmd_status(settings(tmp_path), responding=lambda h, p: False, launchctl=FakeLaunchctl(loaded=True))
        out = capsys.readouterr().out
        assert "没有在 http://127.0.0.1:8787 运行" in out and "已安装并加载" in out
        assert "state = running" in out and "pid = 4242" in out and "path = x" not in out


class TestLogs:
    def write_log(self, tmp_path, n=10):
        d = tmp_path / "data" / "logs"
        d.mkdir(parents=True)
        (d / "fixmate.log").write_text("".join(f"line {i}\n" for i in range(n)), encoding="utf-8")
        return d / "fixmate.log"

    def test_shows_the_last_lines(self, tmp_path, capsys):
        self.write_log(tmp_path)
        assert cli.cmd_logs(settings(tmp_path), follow=False, lines=3) == 0
        assert capsys.readouterr().out.splitlines() == ["line 7", "line 8", "line 9"]

    def test_a_long_file_is_read_from_the_end(self, tmp_path):
        path = self.write_log(tmp_path, n=20000)
        assert cli.tail(path, 2) == ["line 19998", "line 19999"]

    def test_follow_prints_new_lines(self, tmp_path, capsys):
        path = self.write_log(tmp_path, n=2)
        calls = []

        def sleep(_):
            calls.append(1)
            if len(calls) == 1:
                with path.open("a", encoding="utf-8") as f:
                    f.write("new line\n")

        cli.cmd_logs(settings(tmp_path), follow=True, lines=1, sleep=sleep, max_polls=4)
        assert capsys.readouterr().out.splitlines() == ["line 1", "new line"]

    def test_no_log_file_is_explained(self, tmp_path, capsys):
        assert cli.cmd_logs(settings(tmp_path), follow=False, lines=5) == 1
        assert "还没有日志文件" in capsys.readouterr().err


class TestService:
    def install(self, tmp_path, **kw):
        launchctl = kw.pop("launchctl", FakeLaunchctl())
        path = service.install(
            data_dir=tmp_path / "data", host="127.0.0.1", port=8787, home=tmp_path, path_env="/opt/node/bin:/usr/bin",
            launchctl=launchctl, in_use=kw.pop("in_use", lambda h, p: False), program=["/usr/local/bin/fixmate", "run"],
            uid=501, **kw,
        )  # fmt: skip
        return path, launchctl

    def test_install_writes_the_plist_and_starts_it(self, tmp_path):
        path, launchctl = self.install(tmp_path)
        assert path == tmp_path / "Library" / "LaunchAgents" / "com.fixmate.server.plist"
        plist = plistlib.loads(path.read_bytes())
        assert plist["Label"] == "com.fixmate.server"
        assert plist["ProgramArguments"] == ["/usr/local/bin/fixmate", "run"]  # 不再是 bash 脚本
        assert plist["EnvironmentVariables"] == {"PATH": "/opt/node/bin:/usr/bin", "HOME": str(tmp_path)}
        assert plist["RunAtLoad"] and plist["KeepAlive"] and plist["ThrottleInterval"] == 15
        assert plist["StandardOutPath"] == str(tmp_path / "data" / "logs" / "service.log")
        assert [c[0] for c in launchctl.calls] == ["bootout", "bootstrap"]  # 先卸旧的再装
        assert launchctl.calls[1] == ["bootstrap", "gui/501", str(path)]

    def test_install_refuses_a_busy_port(self, tmp_path):
        with pytest.raises(service.ServiceError, match="8787"):
            self.install(tmp_path, in_use=lambda h, p: True)
        assert not (tmp_path / "Library").exists()

    def test_install_refuses_demo_mode(self, tmp_path):
        with pytest.raises(service.ServiceError, match="演示"):
            self.install(tmp_path, demo=True)

    def test_a_launchd_failure_is_reported(self, tmp_path):
        with pytest.raises(service.ServiceError, match="Bootstrap failed"):
            self.install(tmp_path, launchctl=FakeLaunchctl(fail_bootstrap=True))

    def test_uninstall_removes_the_plist_and_keeps_data(self, tmp_path):
        path, _ = self.install(tmp_path)
        (tmp_path / "data" / "keep.txt").write_text("x")
        launchctl = FakeLaunchctl()
        assert service.uninstall(home=tmp_path, launchctl=launchctl, uid=501) is True
        assert not path.exists() and (tmp_path / "data" / "keep.txt").exists()
        assert launchctl.calls == [["bootout", "gui/501/com.fixmate.server"]]
        assert service.uninstall(home=tmp_path, launchctl=launchctl, uid=501) is False  # 没装过也不报错

    def test_status_reads_only_the_useful_lines(self, tmp_path):
        self.install(tmp_path)
        state = service.status(home=tmp_path, launchctl=FakeLaunchctl(loaded=True), uid=501)
        assert state.installed and state.loaded
        assert state.details == ["state = running", "pid = 4242", "last exit code = (never exited)"]
        gone = service.status(home=tmp_path / "other", launchctl=FakeLaunchctl(), uid=501)
        assert not gone.installed and not gone.loaded

    def test_program_arguments(self, monkeypatch):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        assert service.program_arguments() == [sys.executable, "run"]  # 打包成独立程序:就是它自己
        monkeypatch.delattr(sys, "frozen")
        monkeypatch.setattr(service.shutil, "which", lambda _: "/opt/bin/fixmate")
        assert service.program_arguments()[1] == "run" and service.program_arguments()[0].endswith("fixmate")
        monkeypatch.setattr(service.shutil, "which", lambda _: None)
        assert service.program_arguments() == [sys.executable, "-m", "fix_mate", "run"]

    def test_cli_install_and_uninstall_messages(self, tmp_path, capsys, monkeypatch):
        busy = lambda h, p: True  # noqa: E731
        assert (
            cli.cmd_install(settings(tmp_path), in_use=busy, home=tmp_path, launchctl=FakeLaunchctl()) == 1
        )  # 端口被占:提示并失败
        assert "8787" in capsys.readouterr().err
        assert cli.cmd_uninstall(settings(tmp_path), home=tmp_path, launchctl=FakeLaunchctl(), uid=501) == 0
        assert "本来就没有安装" in capsys.readouterr().out


class TestPackaging:
    def test_version_flag(self, capsys):
        with pytest.raises(SystemExit) as e:
            cli.main(["--version"], environ={})
        assert e.value.code == 0 and capsys.readouterr().out.startswith("fixmate ")

    def test_frozen_program_finds_its_front_end_next_to_itself(self, tmp_path, monkeypatch):
        (tmp_path / "web_dist").mkdir()
        (tmp_path / "web_dist" / "index.html").write_text("<html></html>")
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
        assert Settings().web_root == tmp_path / "web_dist"

    def test_an_explicit_web_dir_wins_and_a_missing_one_means_no_front_end(self, tmp_path):
        assert Settings(web_dir=tmp_path).web_root is None  # 没有 index.html
        (tmp_path / "index.html").write_text("<html></html>")
        assert Settings(web_dir=tmp_path).web_root == tmp_path


class TestTestsNeverTouchTheRealSystem:
    def test_launchctl_is_blocked_and_home_is_a_sandbox(self):
        """防止再出现测试真的往用户系统里装服务:不注入假的就一定报错,而且家目录不是真的。"""
        with pytest.raises(AssertionError, match="launchctl"):
            service.run_launchctl(["print", "x"])
        with pytest.raises(AssertionError, match="launchctl"):
            service.status()  # 没注入假的 launchctl
        assert service.default_home() != Path.home() and "pytest" in str(service.default_home())

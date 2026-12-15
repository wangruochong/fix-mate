"""命令行:子命令、演示模式的环境变量、端口占用提示、日志、后台服务(launchctl 和端口都用假的)。"""

import sys
from pathlib import Path

import pytest

from fix_mate import cli, local_server
from fix_mate.config import Settings


def settings(tmp_path: Path, **kw) -> Settings:
    return Settings(data_dir=tmp_path / "data", **kw)


class TestParser:
    def test_bare_command_is_run(self):
        args = cli.build_parser().parse_args([])
        assert args.command is None and not args.root_demo

    @pytest.mark.parametrize("command", ["run", "status", "logs", "notify-test"])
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
        monkeypatch.setattr(cli, "cmd_run", lambda *, demo, environ, port=None: seen.append(demo) or 0)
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

    def test_a_busy_port_is_explained_and_nothing_starts(self, monkeypatch, capsys, tmp_path):
        monkeypatch.setenv("FIXMATE_DATA_DIR", str(tmp_path))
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


class TestPortOption:
    def test_port_flag_is_accepted_on_run_status_and_at_the_front(self):
        parse = cli.build_parser().parse_args
        assert parse(["run", "-p", "8788"]).port == 8788
        assert parse(["status", "--port", "8788"]).port == 8788
        assert parse(["-p", "8788"]).root_port == 8788

    @pytest.mark.parametrize("bad", ["abc", "0", "70000", "-1"])
    def test_a_bad_port_is_an_error(self, bad):
        with pytest.raises(SystemExit) as e:
            cli.build_parser().parse_args(["run", "-p", bad])
        assert e.value.code == 2

    def test_run_uses_the_port_it_was_given(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FIXMATE_DATA_DIR", str(tmp_path))
        monkeypatch.delenv("FIXMATE_PORT", raising=False)
        env = {"FIXMATE_DATA_DIR": str(tmp_path)}
        started = []
        seen = []
        monkeypatch.setattr(
            cli.Settings,
            "from_env",
            classmethod(lambda cls: cls(data_dir=tmp_path, port=int(env.get("FIXMATE_PORT", 8787)))),
        )
        assert (
            cli.cmd_run(
                demo=False, port=8788, environ=env, in_use=lambda h, p: seen.append(p) or False, serve_fn=started.append
            )
            == 0
        )
        assert started[0].port == 8788 and seen == [8788]  # 端口检查和启动用的都是指定的端口

    def test_main_passes_the_port_through_and_refuses_it_on_other_commands(self, monkeypatch, capsys):
        got = []
        monkeypatch.setattr(cli, "cmd_run", lambda **kw: got.append(kw) or 0)
        assert cli.main(["-p", "8788"], environ={}) == 0
        assert cli.main(["run", "-d", "-p", "8789"], environ={}) == 0
        assert [(k["demo"], k["port"]) for k in got] == [(False, 8788), (True, 8789)]
        assert cli.main(["-p", "8788", "status"], environ={}) == 2
        assert "只用于运行" in capsys.readouterr().err

    def test_status_checks_the_given_port(self, monkeypatch, tmp_path):
        env = {"FIXMATE_DATA_DIR": str(tmp_path)}
        monkeypatch.setenv("FIXMATE_DATA_DIR", str(tmp_path))
        monkeypatch.delenv("FIXMATE_PORT", raising=False)
        checked = []
        monkeypatch.setattr(local_server, "responding", lambda h, p: checked.append(p) or True)
        monkeypatch.setattr(
            cli.Settings,
            "from_env",
            classmethod(lambda cls: cls(data_dir=tmp_path, port=int(env.get("FIXMATE_PORT", 8787)))),
        )
        assert cli.main(["status", "-p", "8790"], environ=env) == 0
        assert checked == [8790]


class TestInstanceLock:
    def test_the_same_data_dir_cannot_be_used_by_two_instances(self, tmp_path):
        first = local_server.acquire_instance_lock(tmp_path, 8787)
        with pytest.raises(local_server.InstanceRunning, match="端口 8787"):
            local_server.acquire_instance_lock(tmp_path, 8788)  # 换了端口也不行:锁的是数据目录
        first.close()
        local_server.acquire_instance_lock(tmp_path, 8788).close()  # 前一个退出后就放开了

    def test_different_data_dirs_do_not_conflict(self, tmp_path):
        a = local_server.acquire_instance_lock(tmp_path / "real", 8787)
        b = local_server.acquire_instance_lock(tmp_path / "demo", 8788)  # 演示模式用另一个数据目录
        a.close()
        b.close()

    def test_run_refuses_to_start_a_second_instance_on_the_same_data_dir(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setenv("FIXMATE_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("FIXMATE_PORT", "8791")
        held = local_server.acquire_instance_lock(tmp_path, 8787)
        started = []
        code = cli.cmd_run(demo=False, environ={}, in_use=lambda h, p: False, serve_fn=started.append)
        err = capsys.readouterr().err
        assert code == 1 and started == [] and "已经有一个 FixMate 在用了" in err and "端口 8787" in err
        held.close()
        assert cli.cmd_run(demo=False, environ={}, in_use=lambda h, p: False, serve_fn=started.append) == 0
        assert len(started) == 1

    def test_the_lock_is_released_when_the_server_stops_even_by_an_error(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FIXMATE_DATA_DIR", str(tmp_path))

        def crash(settings):
            raise RuntimeError("崩溃")

        with pytest.raises(RuntimeError):
            cli.cmd_run(demo=False, environ={}, in_use=lambda h, p: False, serve_fn=crash)
        local_server.acquire_instance_lock(tmp_path, 8787).close()  # 没有留下假的占用


class TestStatus:
    def test_running(self, tmp_path, capsys):
        cli.cmd_status(settings(tmp_path), responding=lambda h, p: True)
        out = capsys.readouterr().out
        assert "服务运行中:http://127.0.0.1:8787" in out and "fixmate.log" in out

    def test_not_running(self, tmp_path, capsys):
        cli.cmd_status(settings(tmp_path), responding=lambda h, p: False)
        assert "没有在 http://127.0.0.1:8787 运行" in capsys.readouterr().out

    def test_the_real_checks_see_a_free_port_as_not_in_use_and_not_responding(self):
        assert local_server.port_in_use("127.0.0.1", 1) is False  # 端口 1 没人监听
        assert local_server.responding("127.0.0.1", 1) is False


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

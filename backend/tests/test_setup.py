"""首次设置:环境检查、设置校验、保存、就绪规则。"""

import json

import pytest

from fix_mate.adapters.feishu import FeishuProject
from fix_mate.adapters.secrets import JENKINS_TOKEN, MemorySecrets
from fix_mate.adapters.shell import CommandNotFound, CommandResult
from fix_mate.config import Settings
from fix_mate.domain.settings import AppSettings, JenkinsProject, SyncStatus, WorkspaceState
from fix_mate.services import setup as setup_py
from fix_mate.services.errors import DomainError
from fix_mate.services.setup import (
    SetupService,
    check_claude,
    check_git,
    validate_settings,
)
from fix_mate.services.workspace import WorkspaceManager
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository
from tests.git_helpers import Repos


@pytest.fixture
def repos(tmp_path):
    (tmp_path / "git").mkdir()
    return Repos(tmp_path / "git")


def make_service(tmp_path, *, dev=False, sandbox=True, feishu=None, **kw):
    repo = Repository(open_database(tmp_path / "app.db"))
    secrets = MemorySecrets()
    startup = Settings(data_dir=tmp_path / "data", dev=dev, sandbox=sandbox, **kw)
    service = SetupService(
        repo, secrets, startup, WorkspaceManager(startup.data_dir),
        sync_status=lambda: SyncStatus(connected=False), engine_running=lambda: False,
        feishu=feishu or FeishuProject(space=lambda: "TP项目管理", runner=_no_meegle),  # 不依赖本机有没有装 meegle
    )  # fmt: skip
    return service, repo, secrets


async def _no_meegle(args, timeout):
    raise CommandNotFound("meegle")


class TestGitCheck:
    async def test_passes_when_an_identity_is_configured(self, monkeypatch, tmp_path):
        config = tmp_path / "gitconfig"
        config.write_text("[user]\n\tname = 王若冲\n\temail = a@b.com\n")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        result = await check_git()
        assert result.ok and "王若冲" in result.detail

    async def test_fails_with_instructions_when_there_is_no_identity(self, monkeypatch, tmp_path):
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty"))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        result = await check_git()
        assert not result.ok and "git config --global user.name" in result.detail


class TestClaudeCheck:
    async def test_missing_claude(self, monkeypatch):
        monkeypatch.setattr(setup_py, "find_claude_cli", lambda: None)
        result = await check_claude()
        assert not result.ok and "没有找到 Claude Code" in result.detail

    @pytest.mark.parametrize(
        ("output", "ok", "text"),
        [
            (json.dumps({"loggedIn": True}), True, "已登录"),
            (json.dumps({"loggedIn": False}), False, "还没有登录"),
            ("不是 JSON", False, "无法读取"),
        ],
    )
    async def test_login_status(self, monkeypatch, output, ok, text):
        monkeypatch.setattr(setup_py, "find_claude_cli", lambda: "/opt/claude")

        async def fake_run(*a, **k):
            return CommandResult(0, output, "")

        monkeypatch.setattr(setup_py, "run", fake_run)
        result = await check_claude()
        assert result.ok is ok and text in result.detail
        if not ok:
            assert '"/opt/claude" auth login' in result.detail or "无法读取" in result.detail  # 指明用哪个命令行登录


class TestValidation:
    @pytest.mark.parametrize(
        "change",
        [
            {"main_branch": "-bad"},
            {"main_branch": "a b"},
            {"claude_fix_budget": 0},
            {"claude_timeout": 10},
            {"poll_seconds": 0},
            {"jenkins_url": "ftp://x"},
            {"diff_tool": "-n"},
            {"editor_app": "-n"},
            {"editor_app": "Code\nevil"},
            {"editor_app": "x" * 201},
            {"diff_tool": "Fork\nevil"},
            {"diff_tool": "x" * 201},
            {"jenkins_projects": [JenkinsProject(key="a", job="")]},
        ],
    )
    def test_rejected_settings(self, change):
        with pytest.raises(DomainError):
            validate_settings(AppSettings(**change))

    def test_defaults_are_valid(self):
        validate_settings(AppSettings())


class TestLegacySettings:
    def test_a_single_jenkins_job_from_an_older_version_becomes_a_project(self):
        """旧版本的设置里只有一个 jenkins_job:读出来不能丢了用户填过的值。"""
        old_json = '{"project_dir": "/x", "jenkins_url": "https://ci", "jenkins_job": "android-ota"}'
        settings = AppSettings.model_validate_json(old_json)
        assert settings.jenkins_projects == [JenkinsProject(key="default", job="android-ota")]

    def test_an_explicit_project_list_wins_over_the_old_field(self):
        settings = AppSettings.model_validate({"jenkins_job": "old", "jenkins_projects": [{"key": "a", "job": "new"}]})
        assert settings.jenkins_projects == [JenkinsProject(key="a", job="new")]


class TestSaving:
    async def test_settings_are_saved_trimmed(self, tmp_path, repos):
        service, repo, _ = make_service(tmp_path)
        saved = await service.save(
            AppSettings(
                project_dir=f"  {repos.clone}  ",
                main_branch=" main ",
                jenkins_projects=[JenkinsProject(key=" app ", job=" android-ota ")],
            )
        )
        assert saved.project_dir == str(repos.clone) and saved.jenkins_projects == [
            JenkinsProject(key="app", job="android-ota")
        ]
        assert repo.get_app_settings() == saved

    async def test_the_jenkins_token_goes_to_the_keychain_not_the_database(self, tmp_path):
        service, repo, secrets = make_service(tmp_path)
        await service.save(AppSettings(), jenkins_token="super-secret-token")
        assert secrets.get(JENKINS_TOKEN) == "super-secret-token"
        assert (await service.state()).has_jenkins_token is True
        stored = repo._conn.execute("SELECT data FROM settings").fetchone()["data"]
        assert "super-secret-token" not in stored
        assert "super-secret-token" not in (await service.state()).to_json().__str__()  # 任何返回里都没有

    async def test_saving_without_a_token_keeps_the_existing_one(self, tmp_path):
        service, _, secrets = make_service(tmp_path)
        await service.save(AppSettings(), jenkins_token="tok")
        await service.save(AppSettings(main_branch="develop"))
        assert secrets.get(JENKINS_TOKEN) == "tok"

    async def test_the_token_can_be_removed(self, tmp_path):
        service, _, secrets = make_service(tmp_path)
        await service.save(AppSettings(), jenkins_token="tok")
        await service.save(AppSettings(), clear_jenkins_token=True)
        assert not secrets.has(JENKINS_TOKEN) and (await service.state()).has_jenkins_token is False

    async def test_invalid_settings_are_not_saved(self, tmp_path):
        service, repo, _ = make_service(tmp_path)
        with pytest.raises(DomainError):
            await service.save(AppSettings(poll_seconds=0))
        assert repo.get_app_settings() is None


class TestState:
    async def test_not_ready_without_a_project(self, tmp_path):
        service, _, _ = make_service(tmp_path)
        state = await service.state()
        assert not state.ready and state.mode == "prod" and state.workspace.status == "uninitialized"
        assert state.checks.jenkins.status == "not_connected"  # 没有配置 Jenkins
        assert state.checks.feishu.status == "failed"  # 这台机器上没有 meegle,说明了怎么办
        assert "meegle" in state.checks.feishu.detail
        assert state.repo_name == ""

    async def test_the_workspace_state_and_project_name_are_reported(self, tmp_path, repos):
        service, _, _ = make_service(tmp_path)
        await service.save(AppSettings(project_dir=str(repos.clone)))
        state = await service.state()
        assert state.repo_name == repos.clone.name and not state.ready  # 工作仓库还没准备

    def test_ready_rules(self):
        from fix_mate.domain.settings import CheckResult, Checks

        ok, bad = CheckResult(status="ok", detail=""), CheckResult(status="failed", detail="x")
        nc = CheckResult(status="not_connected", detail="")
        base = {"git": ok, "claude": ok, "feishu": nc, "jenkins": nc}
        ready = WorkspaceState(status="ready", detail="")
        initializing = WorkspaceState(status="initializing", detail="")
        assert SetupService.is_ready(Checks(**base), AppSettings(), ready)  # 飞书和 Jenkins 未接入不影响
        assert not SetupService.is_ready(Checks(**base), AppSettings(), initializing)
        assert not SetupService.is_ready(Checks(**{**base, "git": bad}), AppSettings(), ready)
        assert not SetupService.is_ready(Checks(**{**base, "claude": bad}), AppSettings(fixer="claude"), ready)
        assert SetupService.is_ready(Checks(**{**base, "claude": bad}), AppSettings(fixer="fake"), ready)

    async def test_checks_are_cached_until_refreshed(self, tmp_path):
        service, _, _ = make_service(tmp_path)
        calls = []
        real = setup_py.check_git

        async def counting(**kw):
            calls.append(1)
            return await real(**kw)

        setup_py.check_git, original = counting, setup_py.check_git
        try:
            await service.state()
            await service.state()
            await service.state()
            assert len(calls) == 1  # 反复取状态不会重复联网检查
            await service.refresh()
            assert len(calls) == 2
        finally:
            setup_py.check_git = original

    async def test_checking_one_item_updates_only_that_item(self, tmp_path):
        service, _, _ = make_service(tmp_path)
        before = await service.checks()
        result = await service.check("git")
        assert (await service.checks()).claude == before.claude and (await service.checks()).git == result
        with pytest.raises(DomainError):
            await service.check("repo")


class TestProjectDirectory:
    def test_production_without_a_project_has_none(self, tmp_path):
        assert make_service(tmp_path)[0].project_dir() is None

    def test_development_falls_back_to_the_sandbox_project(self, tmp_path):
        service = make_service(tmp_path, dev=True)[0]
        path = service.project_dir()
        assert path == tmp_path / "data" / "sandbox" / "project" and (path / ".git").exists()
        assert service.uses_sandbox()

    def test_the_sandbox_can_be_turned_off(self, tmp_path):
        service = make_service(tmp_path, dev=True, sandbox=False)[0]
        assert service.project_dir() is None and not service.uses_sandbox()

    async def test_a_configured_directory_wins(self, tmp_path, repos):
        service, _, _ = make_service(tmp_path, dev=True)
        await service.save(AppSettings(project_dir=str(repos.clone)))
        assert service.project_dir() == repos.clone and not service.uses_sandbox()

    async def test_the_git_check_does_not_need_an_identity_in_the_sandbox(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty"))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        service = make_service(tmp_path, dev=True)[0]
        assert (await service.checks()).git.ok


class TestDiffToolValidation:
    def test_a_path_to_an_app_that_does_not_exist_is_refused(self):
        with pytest.raises(DomainError, match="找不到这个应用"):
            validate_settings(AppSettings(diff_tool="/Applications/NoSuchApp.app"))

    def test_an_existing_app_directory_is_accepted(self, tmp_path):
        app = tmp_path / "Fork.app"
        app.mkdir()
        validate_settings(AppSettings(diff_tool=str(app)))

    def test_an_app_name_typed_in_by_hand_in_an_older_version_is_still_accepted(self):
        validate_settings(AppSettings(diff_tool="Fork"))  # 不是路径:不去查文件系统,别破坏旧设置

    def test_empty_means_not_configured(self):
        validate_settings(AppSettings(diff_tool=""))


class TestFeishuUrl:
    """状态里的 feishuUrl:界面用它拼「在飞书中打开」的链接。没连上飞书时为空,界面就不显示按钮,而不是跳到 404。"""

    async def test_it_is_empty_when_feishu_is_not_connected(self, tmp_path):
        service, _, _ = make_service(tmp_path)
        assert (await service.state()).feishu_url == ""

    async def test_it_is_the_space_url_once_feishu_checks_pass(self, tmp_path):
        async def meegle(args, timeout):
            if args[:2] == ["auth", "status"]:
                return CommandResult(0, json.dumps({"authenticated": True, "host": "project.feishu.cn"}), "")
            project = {"name": "TP项目管理", "project_key": "k1", "simple_name": "tp000"}
            return CommandResult(0, json.dumps({"projects": [project], "pagination": {}}), "")

        service, _, _ = make_service(tmp_path, feishu=FeishuProject(space=lambda: "TP项目管理", runner=meegle))
        state = await service.state()
        assert state.checks.feishu.ok and state.feishu_url == "https://project.feishu.cn/tp000"

    async def test_development_mode_uses_a_fake_feishu_and_has_no_page_to_open(self, tmp_path):
        service, _, _ = make_service(tmp_path, dev=True)
        assert (await service.state()).feishu_url == ""


class TestEditorAppValidation:
    """代码编辑器的校验和外部 diff 工具完全一样(共用 _validate_app_setting),规则不会跑偏。"""

    def test_a_path_to_an_app_that_does_not_exist_is_refused(self):
        with pytest.raises(DomainError, match="找不到这个应用"):
            validate_settings(AppSettings(editor_app="/Applications/NoSuchEditor.app"))

    def test_an_existing_app_directory_is_accepted(self, tmp_path):
        app = tmp_path / "Code.app"
        app.mkdir()
        validate_settings(AppSettings(editor_app=str(app)))

    def test_a_hand_typed_name_and_empty_are_accepted(self):
        validate_settings(AppSettings(editor_app="Visual Studio Code"))
        validate_settings(AppSettings(editor_app=""))

    def test_the_error_names_which_setting_is_wrong(self):
        with pytest.raises(DomainError, match="代码编辑器填写不合法"):
            validate_settings(AppSettings(editor_app="-n"))
        with pytest.raises(DomainError, match="外部 diff 工具填写不合法"):
            validate_settings(AppSettings(diff_tool="-n"))

    def test_the_two_settings_are_checked_independently(self, tmp_path):
        app = tmp_path / "Fork.app"
        app.mkdir()
        with pytest.raises(DomainError, match="找不到这个应用"):  # diff_tool 好的,editor_app 不存在
            validate_settings(AppSettings(diff_tool=str(app), editor_app="/Applications/NoSuch.app"))


class TestWhichClaude:
    def test_the_bundled_one_wins_and_the_check_and_the_call_agree(self, tmp_path, monkeypatch):
        from fix_mate.adapters import claude_cli

        bundled = tmp_path / "_bundled"
        bundled.mkdir()
        (bundled / "claude").write_text("#!/bin/sh\n")
        (bundled / "claude").chmod(0o755)
        monkeypatch.setattr(claude_cli.claude_agent_sdk, "__file__", str(tmp_path / "__init__.py"))
        monkeypatch.setattr(claude_cli.shutil, "which", lambda _: "/usr/bin/claude")
        assert claude_cli.find_claude_cli() == str(bundled / "claude")

    def test_falls_back_to_the_one_on_path_and_then_to_nothing(self, tmp_path, monkeypatch):
        from fix_mate.adapters import claude_cli

        monkeypatch.setattr(claude_cli.claude_agent_sdk, "__file__", str(tmp_path / "__init__.py"))  # 没有自带的
        monkeypatch.setattr(claude_cli.shutil, "which", lambda _: "/usr/bin/claude")
        assert claude_cli.find_claude_cli() == "/usr/bin/claude"
        monkeypatch.setattr(claude_cli.shutil, "which", lambda _: None)
        assert claude_cli.find_claude_cli() is None

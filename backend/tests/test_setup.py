"""首次设置:环境检查、设置校验、保存、克隆专用仓库。"""

import json

import pytest

from fix_mate.adapters.secrets import JENKINS_TOKEN, MemorySecrets
from fix_mate.adapters.shell import CommandResult
from fix_mate.config import Settings
from fix_mate.domain.settings import AppSettings, SyncStatus
from fix_mate.services import setup as setup_py
from fix_mate.services.errors import DomainError
from fix_mate.services.setup import (
    SetupService,
    check_claude,
    check_git,
    check_repo,
    validate_remote,
    validate_settings,
)
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository
from tests.git_helpers import Repos, run


@pytest.fixture
def repos(tmp_path):
    (tmp_path / "git").mkdir()
    return Repos(tmp_path / "git")


def make_service(tmp_path, *, dev=False, sandbox=True, **kw):
    repo = Repository(open_database(tmp_path / "app.db"))
    secrets = MemorySecrets()
    service = SetupService(
        repo, secrets, Settings(data_dir=tmp_path / "data", dev=dev, sandbox=sandbox, **kw),
        sync_status=lambda: SyncStatus(connected=False), engine_running=lambda: False,
    )  # fmt: skip
    return service, repo, secrets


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
        monkeypatch.setattr(setup_py.shutil, "which", lambda _: None)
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
        monkeypatch.setattr(setup_py.shutil, "which", lambda _: "/usr/bin/claude")

        async def fake_run(*a, **k):
            return CommandResult(0, output, "")

        monkeypatch.setattr(setup_py, "run", fake_run)
        result = await check_claude()
        assert result.ok is ok and text in result.detail


class TestRepoCheck:
    async def test_not_configured(self):
        assert "还没有设置工作仓库" in (await check_repo(None, "main")).detail

    async def test_directory_does_not_exist(self, tmp_path):
        assert "不存在" in (await check_repo(tmp_path / "nope", "main")).detail

    async def test_not_a_git_repository(self, tmp_path):
        assert "不是 git 仓库" in (await check_repo(tmp_path, "main")).detail

    async def test_no_origin(self, tmp_path):
        run(tmp_path, "init", "-b", "main")
        assert "origin" in (await check_repo(tmp_path, "main")).detail

    async def test_wrong_branch(self, repos):
        run(repos.clone, "checkout", "-b", "feature")
        result = await check_repo(repos.clone, "main")
        assert not result.ok and "feature" in result.detail and "git checkout main" in result.detail

    async def test_dirty_working_tree(self, repos):
        (repos.clone / "a.txt").write_text("改了\n")
        assert "未提交的修改" in (await check_repo(repos.clone, "main")).detail

    async def test_remote_unreachable(self, repos):
        run(repos.clone, "remote", "set-url", "origin", str(repos.clone.parent / "不存在的远端"))
        result = await check_repo(repos.clone, "main")
        assert not result.ok and "无法从远端获取" in result.detail

    async def test_remote_branch_missing(self, repos):
        run(repos.clone, "checkout", "-b", "develop")
        assert "远端没有分支" in (await check_repo(repos.clone, "develop")).detail

    async def test_a_good_clone(self, repos):
        result = await check_repo(repos.clone, "main")
        assert result.ok and "main" in result.detail and "干净" in result.detail


class TestValidation:
    @pytest.mark.parametrize(
        "remote",
        [
            "https://github.com/team/app.git",
            "ssh://git@host/team/app.git",
            "git@github.com:team/app.git",
            "/Users/me/origin.git",
        ],
    )
    def test_accepted_remotes(self, remote):
        validate_remote(remote)

    @pytest.mark.parametrize(
        "remote",
        [
            "--upload-pack=evil",
            "-oProxyCommand=curl x",
            "https://a.com/x; rm -rf /",
            "ftp://host/x",
            "relative/path",
            "",
            "git@host:a b",
            "http://insecure.com/x",
        ],
    )
    def test_rejected_remotes(self, remote):
        with pytest.raises(DomainError):
            validate_remote(remote)

    @pytest.mark.parametrize(
        "change",
        [
            {"main_branch": "-bad"},
            {"main_branch": "a b"},
            {"claude_fix_budget": 0},
            {"claude_timeout": 10},
            {"poll_seconds": 0},
            {"jenkins_url": "ftp://x"},
        ],
    )
    def test_rejected_settings(self, change):
        with pytest.raises(DomainError):
            validate_settings(AppSettings(**change))

    def test_defaults_are_valid(self):
        validate_settings(AppSettings())


class TestSaving:
    async def test_settings_are_saved_trimmed_and_checks_rerun(self, tmp_path, repos):
        service, repo, _ = make_service(tmp_path)
        saved = await service.save(
            AppSettings(repo_dir=f"  {repos.clone}  ", main_branch=" main ", jenkins_job="android-ota ")
        )
        assert saved.repo_dir == str(repos.clone) and saved.jenkins_job == "android-ota"
        assert repo.get_app_settings() == saved
        assert (await service.checks()).repo.ok  # 保存后重新检查了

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
    async def test_not_ready_without_a_repository(self, tmp_path):
        service, _, _ = make_service(tmp_path)
        state = await service.state()
        assert not state.ready and state.mode == "prod" and not state.checks.repo.ok
        assert state.checks.feishu.status == "not_connected" and state.checks.jenkins.status == "not_connected"

    async def test_ready_when_git_repo_and_claude_pass(self, tmp_path, repos, monkeypatch):
        monkeypatch.setattr(setup_py.shutil, "which", lambda _: "/usr/bin/claude")

        async def fake_run(args, **kw):
            if args[0] == "claude":
                return CommandResult(0, json.dumps({"loggedIn": True}), "")
            return await real_run(args, **kw)

        real_run = setup_py.run
        monkeypatch.setattr(setup_py, "run", fake_run)
        service, _, _ = make_service(tmp_path)
        await service.save(AppSettings(repo_dir=str(repos.clone)))
        state = await service.state()
        assert state.checks.repo.ok and state.checks.claude.ok
        assert state.ready is (state.checks.git.ok)  # git 身份取决于本机,其余都通过

    def test_ready_rules(self):
        from fix_mate.domain.settings import CheckResult, Checks

        ok, bad = CheckResult(status="ok", detail=""), CheckResult(status="failed", detail="x")
        nc = CheckResult(status="not_connected", detail="")
        base = {"git": ok, "claude": ok, "repo": ok, "feishu": nc, "jenkins": nc}
        assert SetupService.is_ready(Checks(**base), AppSettings())  # 飞书和 Jenkins 未接入不影响
        assert not SetupService.is_ready(Checks(**{**base, "repo": bad}), AppSettings())
        assert not SetupService.is_ready(Checks(**{**base, "git": bad}), AppSettings())
        assert not SetupService.is_ready(Checks(**{**base, "claude": bad}), AppSettings(fixer="claude"))
        assert SetupService.is_ready(
            Checks(**{**base, "claude": bad}), AppSettings(fixer="fake")
        )  # 用假的就不需要 Claude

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
        result = await service.check("repo")
        assert (await service.checks()).git == before.git and (await service.checks()).repo == result
        with pytest.raises(DomainError):
            await service.check("feishu")


class TestEffectiveRepository:
    def test_production_without_a_configured_repository_has_none(self, tmp_path):
        assert make_service(tmp_path)[0].effective_repo_dir() is None

    def test_development_falls_back_to_the_sandbox(self, tmp_path):
        path = make_service(tmp_path, dev=True)[0].effective_repo_dir()
        assert path == tmp_path / "data" / "sandbox" / "repo" and (path / ".git").exists()

    def test_the_sandbox_can_be_turned_off(self, tmp_path):
        assert make_service(tmp_path, dev=True, sandbox=False)[0].effective_repo_dir() is None

    async def test_a_configured_directory_wins(self, tmp_path, repos):
        service, _, _ = make_service(tmp_path, dev=True)
        await service.save(AppSettings(repo_dir=str(repos.clone)))
        assert service.effective_repo_dir() == repos.clone


class TestClone:
    async def test_clones_the_project_and_records_it_as_the_working_repository(self, tmp_path, repos):
        service, repo, _ = make_service(tmp_path)
        result = await service.clone(str(repos.origin), "main")
        target = tmp_path / "data" / "repo"
        assert result.ok and (target / "a.txt").exists()
        saved = repo.get_app_settings()
        assert (saved.repo_remote, saved.repo_dir, saved.main_branch) == (str(repos.origin), str(target), "main")
        assert (await service.state()).repo_name == "repo"

    async def test_refuses_to_overwrite_an_existing_directory(self, tmp_path, repos):
        service, _, _ = make_service(tmp_path)
        (tmp_path / "data" / "repo").mkdir(parents=True)
        (tmp_path / "data" / "repo" / "我的文件").write_text("重要")
        with pytest.raises(DomainError, match="已经有内容"):
            await service.clone(str(repos.origin), "main")
        assert (tmp_path / "data" / "repo" / "我的文件").exists()  # 没有动它

    async def test_an_empty_existing_directory_is_fine(self, tmp_path, repos):
        service, _, _ = make_service(tmp_path)
        (tmp_path / "data" / "repo").mkdir(parents=True)
        assert (await service.clone(str(repos.origin), "main")).ok

    async def test_a_failed_clone_leaves_nothing_behind(self, tmp_path):
        service, repo, _ = make_service(tmp_path)
        with pytest.raises(DomainError, match="克隆失败"):
            await service.clone(str(tmp_path / "不存在的仓库"), "main")
        assert not (tmp_path / "data" / "repo").exists() and repo.get_app_settings() is None

    async def test_a_missing_branch_fails_cleanly(self, tmp_path, repos):
        service, _, _ = make_service(tmp_path)
        with pytest.raises(DomainError, match="克隆失败"):
            await service.clone(str(repos.origin), "no-such-branch")
        assert not (tmp_path / "data" / "repo").exists()

    @pytest.mark.parametrize(
        "remote", ["--upload-pack=touch /tmp/pwned", "-c core.sshCommand=evil", "https://x.com/a b"]
    )
    async def test_dangerous_remotes_are_refused_before_running_git(self, tmp_path, remote):
        service, _, _ = make_service(tmp_path)
        with pytest.raises(DomainError, match="不合法"):
            await service.clone(remote, "main")

    async def test_dangerous_branch_names_are_refused(self, tmp_path, repos):
        service, _, _ = make_service(tmp_path)
        with pytest.raises(DomainError, match="主分支名"):
            await service.clone(str(repos.origin), "--upload-pack=evil")

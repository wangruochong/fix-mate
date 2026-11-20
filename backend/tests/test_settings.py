"""界面里可以修改的设置,以及密钥存储。"""

import keyring
import pytest
from keyring.backend import KeyringBackend

from fix_mate.adapters.secrets import JENKINS_TOKEN, KeychainSecrets, MemorySecrets, SecretsUnavailable
from fix_mate.config import Settings
from fix_mate.domain.settings import AppSettings
from fix_mate.store.db import open_database
from fix_mate.store.repository import Repository


class TestAppSettingsStorage:
    def test_nothing_is_stored_until_the_user_saves(self, tmp_path):
        assert Repository(open_database(tmp_path / "x.db")).get_app_settings() is None

    def test_saved_settings_round_trip_and_survive_reopening(self, tmp_path):
        path = tmp_path / "x.db"
        Repository(open_database(path)).save_app_settings(
            AppSettings(
                repo_remote="git@host:team/app.git", repo_dir="/data/repo", main_branch="develop", poll_seconds=30
            )
        )
        loaded = Repository(open_database(path)).get_app_settings()
        assert (loaded.repo_remote, loaded.repo_dir, loaded.main_branch, loaded.poll_seconds) == (
            "git@host:team/app.git", "/data/repo", "develop", 30,
        )  # fmt: skip

    def test_saving_again_replaces_the_previous_settings(self, tmp_path):
        repo = Repository(open_database(tmp_path / "x.db"))
        repo.save_app_settings(AppSettings(main_branch="a"))
        repo.save_app_settings(AppSettings(main_branch="b"))
        assert repo.get_app_settings().main_branch == "b"

    def test_json_uses_camel_case_and_always_includes_every_field(self):
        data = AppSettings().to_json()
        assert data["mainBranch"] == "main" and data["notifyNewDefect"] is True
        assert data["repoRemote"] == ""  # 空字符串也会输出,前端不用处理缺字段


class TestInitialDefaultsFromTheEnvironment:
    def test_production_uses_the_real_claude_by_default(self):
        assert Settings().initial_app_settings().fixer == "claude"
        assert Settings().initial_app_settings().poll_seconds == 60

    def test_development_uses_the_fake_fixer_and_polls_quickly(self):
        s = Settings(dev=True).initial_app_settings()
        assert (s.fixer, s.poll_seconds) == ("fake", 3)

    def test_explicit_environment_values_win(self, tmp_path):
        s = Settings(
            dev=True, fixer="claude", repo_dir=tmp_path, claude_model="haiku", poll_seconds=9
        ).initial_app_settings()
        assert (s.fixer, s.repo_dir, s.claude_model, s.poll_seconds) == ("claude", str(tmp_path), "haiku", 9)

    def test_an_unknown_fixer_falls_back_to_the_default(self):
        assert Settings(fixer="nonsense").initial_app_settings().fixer == "claude"


class TestSecrets:
    def test_memory_store(self):
        secrets = MemorySecrets()
        assert not secrets.has(JENKINS_TOKEN)
        secrets.set(JENKINS_TOKEN, "tok")
        assert secrets.get(JENKINS_TOKEN) == "tok" and secrets.has(JENKINS_TOKEN)
        secrets.delete(JENKINS_TOKEN)
        secrets.delete(JENKINS_TOKEN)  # 重复删除不报错
        assert not secrets.has(JENKINS_TOKEN)

    def test_keychain_store_talks_to_the_system_keyring(self):
        class Fake(KeyringBackend):
            priority = 1
            data: dict = {}  # noqa: RUF012

            def get_password(self, service, username):
                return self.data.get((service, username))

            def set_password(self, service, username, password):
                self.data[(service, username)] = password

            def delete_password(self, service, username):
                if (service, username) not in self.data:
                    raise keyring.errors.PasswordDeleteError("没有")
                del self.data[(service, username)]

        previous = keyring.get_keyring()
        keyring.set_keyring(Fake())
        try:
            secrets = KeychainSecrets()
            secrets.set(JENKINS_TOKEN, "tok")
            assert secrets.get(JENKINS_TOKEN) == "tok" and secrets.has(JENKINS_TOKEN)
            assert ("FixMate", JENKINS_TOKEN) in Fake.data  # 用固定的服务名
            secrets.delete(JENKINS_TOKEN)
            secrets.delete(JENKINS_TOKEN)  # 本来就没有,不报错
            assert not secrets.has(JENKINS_TOKEN)
        finally:
            keyring.set_keyring(previous)

    def test_an_unavailable_keychain_gives_a_clear_error(self):
        class Broken(KeyringBackend):
            priority = 1

            def get_password(self, service, username):
                raise keyring.errors.KeyringError("钥匙串被锁定")

            def set_password(self, service, username, password):
                raise keyring.errors.KeyringError("钥匙串被锁定")

            def delete_password(self, service, username):
                raise keyring.errors.KeyringError("钥匙串被锁定")

        previous = keyring.get_keyring()
        keyring.set_keyring(Broken())
        try:
            with pytest.raises(SecretsUnavailable, match="钥匙串被锁定"):
                KeychainSecrets().set(JENKINS_TOKEN, "x")
        finally:
            keyring.set_keyring(previous)

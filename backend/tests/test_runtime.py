"""运行时和设置接口:首次设置、重新装配、飞书轮询、未接入时的保护。用真实的 git 仓库和假的改代码。"""

import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest

from fix_mate.adapters.secrets import JENKINS_TOKEN, MemorySecrets
from fix_mate.api.app import create_app
from fix_mate.config import Settings
from tests.git_helpers import Repos, run


@pytest.fixture
def repos(tmp_path):
    (tmp_path / "git").mkdir()
    return Repos(tmp_path / "git")


@asynccontextmanager
async def running(tmp_path, *, dev=True, sandbox=False, seed=False, **kw):
    """启动一个真实装配的后端(不传 runner,所以走首次设置)。"""
    secrets = MemorySecrets()
    app = create_app(Settings(data_dir=tmp_path / "data", dev=dev, sandbox=sandbox, seed=seed, **kw), secrets=secrets)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            client.runtime = app.state.runtime  # type: ignore[attr-defined]
            client.secrets = secrets  # type: ignore[attr-defined]
            await app.state.runtime.wait_prepared()  # 默认项目(开发沙盒)的工作仓库在后台准备
            yield client


async def put(client, **settings):
    """保存设置,等后台准备完,返回准备完之后的状态(保存失败则返回失败的响应)。"""
    response = await client.put("/api/settings", json={"settings": {"fixer": "fake", **settings}})
    if response.status_code != 200:
        return response
    await client.runtime.wait_prepared()
    return await client.get("/api/setup")


class TestFirstTimeSetup:
    async def test_not_ready_until_a_repository_is_configured(self, tmp_path):
        async with running(tmp_path) as client:
            state = (await client.get("/api/setup")).json()
            assert state["ready"] is False and state["engineRunning"] is False
            assert state["workspace"]["status"] == "uninitialized"
            assert state["checks"]["feishu"]["status"] == "not_connected"
            # 工作类的接口要等引擎运行
            blocked = await client.get("/api/defects")
            assert blocked.status_code == 503 and "首次设置" in blocked.json()["message"]
            assert (await client.get("/api/lists")).status_code == 503

    async def test_saving_a_working_repository_starts_the_engine(self, tmp_path, repos):
        async with running(tmp_path) as client:
            response = await put(client, projectDir=str(repos.clone))
            state = response.json()
            assert response.status_code == 200 and state["ready"] and state["engineRunning"]
            assert (await client.get("/api/defects")).status_code == 200  # 现在可以用了

    async def test_the_workspace_is_prepared_in_the_data_directory_not_in_the_project(self, tmp_path, repos):
        async with running(tmp_path) as client:
            state = (await put(client, projectDir=str(repos.clone))).json()
            workspace = state["workspace"]
            assert workspace["status"] == "ready" and workspace["repoPath"].startswith(str(tmp_path / "data"))
            assert workspace["worktreesPath"].startswith(str(tmp_path / "data"))
            assert state["repoName"] == repos.clone.name

    async def test_a_broken_project_keeps_it_not_ready_and_says_why(self, tmp_path):
        not_a_repo = tmp_path / "plain"
        not_a_repo.mkdir()
        async with running(tmp_path) as client:
            state = (await put(client, projectDir=str(not_a_repo))).json()
            assert not state["ready"] and state["workspace"]["status"] == "failed"
            assert "不是 git 仓库" in state["workspace"]["detail"]
            assert (await client.get("/api/defects")).status_code == 503

    async def test_a_failed_preparation_can_be_retried_after_fixing_the_cause(self, tmp_path, repos):
        async with running(tmp_path) as client:
            await put(client, projectDir=str(repos.clone), mainBranch="develop")
            assert (await client.get("/api/setup")).json()["workspace"]["status"] == "failed"  # 远端没有 develop
            run(repos.colleague, "push", "origin", "main:develop")
            response = await client.post("/api/setup/workspace/prepare")
            assert response.status_code == 200
            await client.runtime.wait_prepared()
            state = (await client.get("/api/setup")).json()
            assert state["workspace"]["status"] == "ready" and state["engineRunning"]

    async def test_a_single_check_can_be_rerun(self, tmp_path, repos):
        async with running(tmp_path) as client:
            assert (await client.post("/api/setup/check", json={"name": "git"})).status_code == 200
            assert (await client.post("/api/setup/check", json={"name": "bogus"})).status_code == 400

    async def test_the_sandbox_makes_development_ready_out_of_the_box(self, tmp_path):
        async with running(tmp_path, sandbox=True) as client:
            state = (await client.get("/api/setup")).json()
            assert state["ready"] and state["engineRunning"]
            assert state["workspace"]["status"] == "ready"


class TestSettings:
    async def test_invalid_settings_are_rejected_with_a_message(self, tmp_path):
        async with running(tmp_path) as client:
            response = await put(client, pollSeconds=0)
            assert response.status_code == 400 and "同步间隔" in response.json()["message"]

    async def test_the_jenkins_token_is_stored_in_the_keychain_and_never_returned(self, tmp_path, repos):
        async with running(tmp_path) as client:
            body = {
                "settings": {"fixer": "fake", "projectDir": str(repos.clone), "jenkinsUrl": "https://ci.example.com"},
                "jenkinsToken": "very-secret",
            }
            response = await client.put("/api/settings", json=body)
            assert client.secrets.get(JENKINS_TOKEN) == "very-secret"
            assert response.json()["hasJenkinsToken"] is True
            assert "very-secret" not in response.text and "very-secret" not in (await client.get("/api/setup")).text

            await client.put("/api/settings", json={"settings": body["settings"], "clearJenkinsToken": True})
            assert (await client.get("/api/setup")).json()["hasJenkinsToken"] is False

    async def test_jenkins_projects_are_saved_and_validated(self, tmp_path, repos):
        async with running(tmp_path) as client:
            projects = [{"key": "android", "job": "android-ota", "commitParam": "COMMIT"}]
            state = (await put(client, projectDir=str(repos.clone), jenkinsProjects=projects)).json()
            assert state["settings"]["jenkinsProjects"] == projects

            duplicate = await put(client, projectDir=str(repos.clone), jenkinsProjects=projects * 2)
            assert duplicate.status_code == 400 and "不能重复" in duplicate.json()["message"]
            blank = await put(
                client, projectDir=str(repos.clone), jenkinsProjects=[{"key": "a", "job": "", "commitParam": "C"}]
            )
            assert blank.status_code == 400 and "job 名称" in blank.json()["message"]

    async def test_changing_jenkins_settings_does_not_restart_the_engine(self, tmp_path, repos):
        """Jenkins 的设置每次打包时才读取,不需要让进行中的缺陷暂停。"""
        async with running(tmp_path) as client:
            await put(client, projectDir=str(repos.clone))
            engine = client.runtime.engine
            await put(client, projectDir=str(repos.clone), jenkinsUrl="https://ci.example.com", jenkinsUser="bot")
            assert client.runtime.engine is engine

    async def test_changing_only_notification_preferences_does_not_restart_the_engine(self, tmp_path, repos):
        async with running(tmp_path) as client:
            await put(client, projectDir=str(repos.clone))
            engine = client.runtime.engine
            await put(client, projectDir=str(repos.clone), notifyNewDefect=False)
            assert client.runtime.engine is engine

    async def test_changing_an_engine_setting_rebuilds_the_engine(self, tmp_path, repos):
        async with running(tmp_path) as client:
            await put(client, projectDir=str(repos.clone))
            engine = client.runtime.engine
            await put(client, projectDir=str(repos.clone), pollSeconds=30)
            assert client.runtime.engine is not engine and client.runtime.engine is not None

    async def test_data_survives_a_reload(self, tmp_path, repos):
        async with running(tmp_path, seed=True) as client:
            await put(client, projectDir=str(repos.clone))
            before = (await client.get("/api/defects")).json()
            await put(client, projectDir=str(repos.clone), pollSeconds=30)
            assert (await client.get("/api/defects")).json() == before or len(
                (await client.get("/api/defects")).json()
            ) == len(before)

    async def test_reloading_pauses_the_running_defect_and_the_new_engine_finishes_it(self, tmp_path):
        """设置改变时,正在处理的缺陷安全暂停、保存进度;新引擎启动后自动恢复,最终修完。"""
        async with running(tmp_path, sandbox=True, seed=True) as client:
            for _ in range(100):  # 等 BUG-2476 真的开始处理
                defect = (await client.get("/api/defects/BUG-2476")).json()
                if defect["state"] == "analyzing":
                    break
                await asyncio.sleep(0.05)
            old_engine = client.runtime.engine

            await put(client, pollSeconds=30)  # 影响引擎的设置:会重新装配
            assert client.runtime.engine is not old_engine

            for _ in range(300):  # 新引擎接着处理,最后进入待审核
                defect = (await client.get("/api/defects/BUG-2476")).json()
                if defect["state"] == "review":
                    break
                await asyncio.sleep(0.1)
            assert defect["state"] == "review" and defect["fix"]["files"]

    async def test_a_save_reports_whether_it_reloaded_the_engine(self, tmp_path):
        """前端据此提示「AI 已用新设置重新准备」,不用自己重复一份哪些设置会重装的清单。"""
        async with running(tmp_path, sandbox=True, seed=True) as client:

            async def save(**changes):
                settings = (await client.get("/api/setup")).json()["settings"]
                response = await client.put("/api/settings", json={"settings": {**settings, **changes}})
                await client.runtime.wait_prepared()
                return response.json()

            assert (await save(pollSeconds=30))["reloaded"] is True  # 同步间隔会让引擎重新装配
            assert (await save(pollSeconds=45))["reloaded"] is True
            assert (await save(pollSeconds=45))["reloaded"] is False  # 什么都没变
            assert (await save(notifyNewDefect=False))["reloaded"] is False  # 通知偏好不需要重装
            assert (await save(jenkinsUrl="https://ci.example.com"))["reloaded"] is False  # Jenkins 每次打包时才读
            # Claude 的模型和强度每次调用时才读:改了不重装引擎,进行中的 AI 处理不被打断
            assert (await save(claudeFixEffort="medium", claudeAssessEffort="low"))["reloaded"] is False
            assert (await save(claudeFixBudget=4))["reloaded"] is True  # 费用上限还是装配时定的

    async def test_changing_the_editor_does_not_reload_the_engine(self, tmp_path):
        """代码编辑器和外部 diff 工具一样,点击时才读,改它不该打断正在处理的缺陷。"""
        async with running(tmp_path, sandbox=True, seed=True) as client:
            await put(client, pollSeconds=30)  # 先保存一次,建立基线
            old_engine = client.runtime.engine
            await put(client, pollSeconds=30, editorApp="Visual Studio Code")
            assert client.runtime.engine is old_engine
            assert (await client.get("/api/setup")).json()["settings"]["editorApp"] == "Visual Studio Code"

    async def test_changing_the_diff_tool_does_not_reload_the_engine(self, tmp_path):
        """外部 diff 工具每次点「去审核」时才读,改它不应该打断正在处理的缺陷。"""
        async with running(tmp_path, sandbox=True, seed=True) as client:
            await put(client, pollSeconds=30)  # 先保存一次,建立基线(第一次保存会因为别的字段变化而重装)
            old_engine = client.runtime.engine
            await put(client, pollSeconds=30, diffTool="Fork")
            assert client.runtime.engine is old_engine
            assert (await client.get("/api/setup")).json()["settings"]["diffTool"] == "Fork"

    async def test_the_repository_cannot_be_changed_while_work_is_in_flight(self, tmp_path, repos):
        async with running(tmp_path, seed=True) as client:  # 演示数据里有待审核的缺陷
            await put(client, projectDir=str(repos.clone))
            other = repos.clone.parent / "other"
            response = await put(client, projectDir=str(other))
            assert response.status_code == 400 and "请先处理完" in response.json()["message"]
            assert (await client.get("/api/setup")).json()["settings"]["projectDir"] == str(repos.clone)  # 没有被改

    async def test_the_repository_can_be_changed_when_nothing_is_in_flight(self, tmp_path, repos):
        async with running(tmp_path) as client:
            await put(client, projectDir=str(repos.clone))
            second = repos.clone.parent / "second"
            second.mkdir()
            run(repos.clone.parent, "clone", str(repos.origin), str(second))
            assert (await put(client, projectDir=str(second))).json()["settings"]["projectDir"] == str(second)


class TestRealFeishuWithoutLogin:
    """生产模式用真实的飞书(meegle)。没装或没登录时,能审核、不会误 push、也不会悄悄失败。"""

    async def test_accepting_fails_before_anything_is_pushed(self, tmp_path, repos):
        async with running(tmp_path, dev=False, seed=True) as client:
            project = {"key": "android", "job": "android-ota", "commitParam": "COMMIT"}
            await put(
                client,
                projectDir=str(repos.clone),
                jenkinsUrl="https://ci.example.com",
                jenkinsUser="bot",
                jenkinsProjects=[project],
            )
            client.secrets.set(JENKINS_TOKEN, "t")  # type: ignore[attr-defined]  # Jenkins 配置完整,失败的只会是飞书
            client.runtime.feishu._run = _meegle_not_installed  # type: ignore[attr-defined]
            origin_before = repos.origin_main()
            assert (await client.post("/api/defects/BUG-2481/accept")).status_code == 200  # 受理;失败在后台
            await _until(_accept_error(client, "BUG-2481"))
            assert repos.origin_main() == origin_before  # 没有 push
            defect = (await client.get("/api/defects/BUG-2481")).json()
            assert defect["state"] == "review" and defect["acceptError"]["step"] == -1
            assert "meegle" in defect["acceptError"]["message"]  # 说明了原因

    async def test_manual_sync_explains_the_problem(self, tmp_path, repos):
        async with running(tmp_path, dev=False) as client:
            await put(client, projectDir=str(repos.clone))
            client.runtime.feishu._run = _meegle_not_installed  # type: ignore[attr-defined]
            response = await client.post("/api/sync")
            assert response.status_code == 400 and "meegle" in response.json()["message"]  # 说明怎么处理

    async def test_reviewing_still_works(self, tmp_path, repos):
        async with running(tmp_path, dev=False, seed=True) as client:
            await put(client, projectDir=str(repos.clone))
            response = await client.post(
                "/api/defects/BUG-2481/reject", json={"keepChanges": False, "category": "other", "reason": "试一下"}
            )
            assert response.status_code == 200


class TestFakeJenkinsSwitch:
    """联调开关 FIXMATE_FAKE_JENKINS:真实模式下只把 Jenkins 换成假的,不打真包。"""

    def test_it_is_read_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("FIXMATE_FAKE_JENKINS", "1")
        assert Settings.from_env().fake_jenkins is True
        monkeypatch.delenv("FIXMATE_FAKE_JENKINS")
        assert Settings.from_env().fake_jenkins is False  # 默认关:真实模式仍然用真实的 Jenkins

    async def test_accepting_uses_a_fake_version_and_never_calls_the_real_jenkins(self, tmp_path, repos, monkeypatch):
        from fix_mate.adapters import jenkins as real

        async def forbidden(*args, **kwargs):
            raise AssertionError("不应该访问真实的 Jenkins")

        monkeypatch.setattr(real.JenkinsClient, "build_ota", forbidden)
        async with running(tmp_path, dev=False, seed=True, fake_jenkins=True) as client:
            await put(client, projectDir=str(repos.clone))
            fake = client.runtime._fake_jenkins  # type: ignore[attr-defined]
            assert await fake.build_ota("TP1", "abc") == "999001"  # 一眼能看出不是真包的版本号
            assert await fake.build_ota("TP4", "def") == "999002"
            assert fake.projects == ["TP1", "TP4"]

    async def test_without_the_switch_the_real_client_is_used(self, tmp_path, repos):
        async with running(tmp_path, dev=False, seed=True) as client:
            await put(client, projectDir=str(repos.clone))
            engine = client.runtime.engine  # type: ignore[attr-defined]
            assert engine is not None and not client.runtime._startup.fake_jenkins  # type: ignore[attr-defined]


async def _meegle_not_installed(args, timeout):
    from fix_mate.adapters.shell import CommandNotFound

    raise CommandNotFound("meegle")


async def _until(condition, timeout=5.0):
    async def wait():
        while not await condition():
            await asyncio.sleep(0.05)

    await asyncio.wait_for(wait(), timeout)


def _accept_error(client, defect_id):
    async def check():
        return (await client.get(f"/api/defects/{defect_id}")).json().get("acceptError")

    return check


class TestFeishuPolling:
    async def test_new_feishu_defects_arrive_through_the_poller(self, tmp_path, repos):
        async with running(tmp_path, poll_seconds=1) as client:
            await put(client, projectDir=str(repos.clone), pollSeconds=1)
            incoming = (await client.post("/api/dev/feishu-new-defect")).json()
            for _ in range(60):  # 轮询器每秒拉取一次
                ids = [d["id"] for d in (await client.get("/api/defects")).json()]
                if incoming["id"] in ids:
                    break
                await asyncio.sleep(0.1)
            assert incoming["id"] in ids
            notes = (await client.get("/api/notifications")).json()
            assert any(incoming["id"] in n["body"] for n in notes)
            assert (await client.get("/api/setup")).json()["sync"]["lastSyncAt"]

    async def test_sync_now_pulls_immediately_and_reports_how_many(self, tmp_path, repos):
        async with running(tmp_path, poll_seconds=60) as client:
            await put(client, projectDir=str(repos.clone), pollSeconds=60)
            await client.post("/api/dev/feishu-new-defect")
            await client.post("/api/dev/feishu-new-defect")
            assert (await client.post("/api/sync")).json()["added"] >= 1
            assert (await client.post("/api/sync")).json()["added"] == 0  # 再同步不会重复

    async def test_a_failure_is_recorded_notified_once_and_recovers(self, tmp_path, repos):
        async with running(tmp_path, poll_seconds=60) as client:
            await put(client, projectDir=str(repos.clone), pollSeconds=60)
            feishu = client.runtime._dev_feishu
            feishu.failures["fetch_assigned"] = RuntimeError("网络不通")
            for _ in range(3):
                assert (await client.post("/api/sync")).status_code == 400
            sync = (await client.get("/api/setup")).json()["sync"]
            assert sync["lastError"] == "网络不通"
            failures = [
                n for n in (await client.get("/api/notifications")).json() if n["title"] == "从飞书同步缺陷失败"
            ]
            assert len(failures) == 1  # 连续失败只通知一次

            feishu.failures.clear()
            assert (await client.post("/api/sync")).status_code == 200
            assert "lastError" not in (await client.get("/api/setup")).json()["sync"]

    async def test_notification_preferences_are_respected(self, tmp_path, repos):
        async with running(tmp_path, poll_seconds=60) as client:
            await put(client, projectDir=str(repos.clone), pollSeconds=60, notifyNewDefect=False)
            await client.post("/api/dev/feishu-new-defect")
            await client.post("/api/sync")
            titles = [n["title"] for n in (await client.get("/api/notifications")).json()]
            assert "收到新缺陷 · 已排队自动处理" not in titles  # 关掉了就不发
            assert len((await client.get("/api/defects")).json()) == 1  # 缺陷本身还是导入了


class TestFreshDatabase:
    async def test_a_brand_new_database_has_no_lists_and_no_pins(self, tmp_path, repos):
        async with running(tmp_path, seed=False) as client:
            await put(client, projectDir=str(repos.clone))
            assert (await client.get("/api/lists")).json() == []
            assert client.runtime.engine.commands._repo.pin_ids() == []  # type: ignore[union-attr]

    async def test_pinning_and_processing_now_work_on_a_brand_new_database(self, tmp_path, repos):
        async with running(tmp_path, seed=False) as client:
            await put(client, projectDir=str(repos.clone), autoProcess=False)
            await client.post("/api/dev/feishu-new-defect")
            await client.post("/api/sync")
            defect_id = (await client.get("/api/defects")).json()[0]["id"]
            assert (await client.get(f"/api/defects/{defect_id}")).json()["state"] == "queued"  # 自动处理关着
            assert (await client.post(f"/api/defects/{defect_id}/pin")).status_code == 200
            assert (await client.get(f"/api/defects/{defect_id}")).json()["state"] == "analyzing"

    async def test_old_stored_settings_with_the_removed_switch_still_load(self, tmp_path):
        """升级前保存的设置里有已取消的「清单处理完成时通知」,读出来时要直接忽略。"""
        from fix_mate.store.db import open_database
        from fix_mate.store.repository import Repository

        conn = open_database(tmp_path / "data" / "fixmate.db")
        conn.execute(
            "INSERT INTO settings (key, data) VALUES ('app', ?)",
            ('{"notify_list_done": false, "notify_new_defect": false, "poll_seconds": 30}',),
        )
        saved = Repository(conn).get_app_settings()
        assert saved is not None and saved.poll_seconds == 30 and saved.notify_new_defect is False
        assert saved.auto_process is True and saved.auto_daily_limit == 0  # 新字段用默认值


class TestHotSettings:
    async def test_auto_process_settings_apply_without_rebuilding_the_engine(self, tmp_path, repos):
        async with running(tmp_path) as client:
            await put(client, projectDir=str(repos.clone))
            engine = client.runtime.engine
            await put(
                client,
                projectDir=str(repos.clone),
                autoProcess=False,
                autoDailyLimit=3,
                autoDailyBudget=5,
                askCreator=False,
                systemNotify=False,
            )
            assert client.runtime.engine is engine
            settings = (await client.get("/api/setup")).json()["settings"]
            assert (
                settings["autoProcess"] is False
                and settings["autoDailyLimit"] == 3
                and settings["autoDailyBudget"] == 5
            )

    async def test_negative_limits_are_rejected(self, tmp_path, repos):
        async with running(tmp_path) as client:
            limit = await put(client, projectDir=str(repos.clone), autoDailyLimit=-1)
            assert limit.status_code == 400 and "个数不能是负数" in limit.json()["message"]
            budget = await put(client, projectDir=str(repos.clone), autoDailyBudget=-0.5)
            assert budget.status_code == 400 and "花费不能是负数" in budget.json()["message"]

    async def test_the_setup_state_reports_todays_usage(self, tmp_path, repos):
        async with running(tmp_path) as client:
            state = (await put(client, projectDir=str(repos.clone))).json()
            assert state["autoToday"] == 0 and state["costToday"] == 0


async def state_of(client, defect_id):
    return (await client.get(f"/api/defects/{defect_id}")).json()["state"]


async def wait_state(client, defect_id, wanted, timeout=10.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while (state := await state_of(client, defect_id)) != wanted:
        assert asyncio.get_running_loop().time() < deadline, f"{defect_id} 一直是 {state},等不到 {wanted}"
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("multi_project", [False, True])
async def test_opening_auto_process_transfers_a_manual_run_to_the_head(tmp_path, repos, multi_project):
    """通过真实设置接口触发,避免测试只覆盖了直接调用 Scheduler 的情况。"""
    from tests.conftest import make_defect

    async with running(tmp_path, stub_speed=0.02, poll_seconds=1000) as client:
        config = (
            {"projects": [{"name": "TP1", "projectDir": str(repos.clone), "mainBranch": "main"}]}
            if multi_project
            else {"projectDir": str(repos.clone)}
        )
        prepared = await put(client, **config, autoProcess=False)
        assert prepared.status_code == 200
        settings = prepared.json()["settings"]
        rt = client.runtime
        rt._dev_feishu.inbox.extend(
            [
                make_defect("BUG-9001", project="TP1", priority="Critical"),
                make_defect("BUG-9002", project="TP1", priority="Major"),
            ]
        )
        assert (await client.post("/api/sync")).status_code == 200
        assert (await client.post("/api/defects/BUG-9002/start")).status_code == 200
        assert await state_of(client, "BUG-9002") == "analyzing"
        response = await client.put("/api/settings", json={"settings": {**settings, "autoProcess": True}})
        assert response.status_code == 200, response.text
        assert response.json()["reloaded"] is False
        assert await state_of(client, "BUG-9001") == "analyzing"
        assert await state_of(client, "BUG-9002") == "paused"
        assert (await client.post("/api/defects/BUG-9002/start")).status_code == 400


class TestQuotaWithTheRealEngine:
    """真实装配的引擎 + 假的 AI(每次调用 0.125 美元):费用从 AI 一路记到今天的额度,换天后继续。"""

    async def two_defects_with_a_tight_budget(self, client, repos):
        await put(client, projectDir=str(repos.clone), autoDailyBudget=0.2)
        a = (await client.post("/api/dev/new-defect")).json()["id"]
        b = (await client.post("/api/dev/new-defect")).json()["id"]
        await wait_state(client, a, "review")
        return a, b

    async def test_the_budget_holds_back_the_next_defect_and_the_setup_state_shows_real_numbers(self, tmp_path, repos):
        async with running(tmp_path, stub_speed=1000) as client:
            a, b = await self.two_defects_with_a_tight_budget(client, repos)
            assert await state_of(client, b) == "queued"  # 判断 + 修复 = 0.25,超过了今天的 0.2
            state = (await client.get("/api/setup")).json()
            assert state["autoToday"] == 1 and state["costToday"] == 0.25
            assert (await client.get(f"/api/defects/{a}")).json()["cost"] == 0.25

    async def test_the_dev_next_day_route_resets_the_day_and_the_queue_moves_on(self, tmp_path, repos):
        async with running(tmp_path, stub_speed=1000) as client:
            _, b = await self.two_defects_with_a_tight_budget(client, repos)
            assert (await client.post("/api/dev/next-day")).status_code == 200
            await wait_state(client, b, "review")
            state = (await client.get("/api/setup")).json()
            assert state["autoToday"] == 1 and state["costToday"] == 0.25  # 今天只有 b

    async def test_raising_the_budget_takes_effect_at_once_without_rebuilding_the_engine(self, tmp_path, repos):
        async with running(tmp_path, stub_speed=1000) as client:
            _, b = await self.two_defects_with_a_tight_budget(client, repos)
            engine = client.runtime.engine
            await put(client, projectDir=str(repos.clone), autoDailyBudget=5)
            assert client.runtime.engine is engine
            await wait_state(client, b, "review")

    async def test_turning_auto_process_on_takes_effect_at_once(self, tmp_path, repos):
        async with running(tmp_path, stub_speed=1000) as client:
            await put(client, projectDir=str(repos.clone), autoProcess=False)
            a = (await client.post("/api/dev/new-defect")).json()["id"]
            await asyncio.sleep(0.1)
            assert await state_of(client, a) == "queued"
            await put(client, projectDir=str(repos.clone), autoProcess=True)
            await wait_state(client, a, "review")

    async def test_next_day_needs_a_running_engine(self, tmp_path):
        async with running(tmp_path) as client:
            assert (await client.post("/api/dev/next-day")).status_code == 503

    async def test_next_day_does_not_exist_outside_dev_mode(self, tmp_path):
        async with running(tmp_path, dev=False) as client:
            assert (await client.post("/api/dev/next-day")).status_code in (404, 405)


class TestCheckpointsAreResetWithTheDatabase:
    async def test_an_upgraded_database_deletes_the_old_checkpoints_when_the_engine_starts(self, tmp_path, repos):
        """旧版本的检查点按缺陷编号存着进度;业务库清空重来后同编号的缺陷会被误当成「已有进度」,所以要一起清。"""
        import sqlite3

        data = tmp_path / "data"
        data.mkdir()
        old = sqlite3.connect(data / "fixmate.db")
        from fix_mate.store.db import MIGRATIONS

        for script in MIGRATIONS[:4]:  # 旧版本的库:只有前 4 个迁移
            old.executescript(script)
        old.execute("PRAGMA user_version = 4")
        old.execute("INSERT INTO meta (key, value) VALUES ('notification', '7')")
        old.close()
        stale = sqlite3.connect(data / "checkpoints.db")
        stale.execute("CREATE TABLE stale_progress (defect_id TEXT)")
        stale.commit()
        stale.close()

        async with running(tmp_path) as client:
            await put(client, projectDir=str(repos.clone))
            assert client.runtime.engine is not None
            fresh = sqlite3.connect(data / "checkpoints.db")
            tables = {r[0] for r in fresh.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            fresh.close()
            assert "stale_progress" not in tables and "checkpoints" in tables  # 旧的删了,重新建了新的检查点库
            assert (await client.get("/api/defects")).json() == []  # 业务数据也是清空的
            assert client.runtime._repo.take_checkpoint_reset() is False  # 标记已经用掉,下次启动不会再删


class TestHoldsWork:
    """换项目或主分支前,只有在专属仓库里有会丢的修改的缺陷才拦。"""

    def _defect(self, state, **kw):
        from fix_mate.domain.models import Defect

        return Defect(id="BUG-1", title="t", type="Bug", priority="Major", requirement="r", version="v", reporter="x",
                      created_at="2026-01-01T00:00:00Z", description="d", state=state, **kw)  # fmt: skip

    def test_review_and_analyzing_hold_work(self):
        from fix_mate.runtime import _holds_work

        assert _holds_work(self._defect("review")) and _holds_work(self._defect("analyzing"))

    def test_a_defect_that_only_asked_for_info_or_failed_early_holds_nothing(self):
        from fix_mate.runtime import _holds_work

        assert not _holds_work(self._defect("waiting_reply"))
        assert not _holds_work(self._defect("paused"))  # 判断阶段就停了:没有步骤、没有修复
        assert not _holds_work(self._defect("queued")) and not _holds_work(self._defect("accepted"))

    def test_a_defect_paused_halfway_holds_work(self):
        from fix_mate.runtime import _holds_work

        assert _holds_work(self._defect("paused", step=2))


class TestFeishuChangesInDev:
    """开发模式的假飞书:模拟「已不在、被改、重新打开」,走轮询的同一条路。演示数据里的缺陷不在假飞书里,不能因此被当成已经不在了。"""

    async def test_seeded_defects_are_not_treated_as_gone_and_the_controls_work(self, tmp_path, repos):
        async with running(tmp_path, seed=True, poll_seconds=60) as client:
            await put(client, projectDir=str(repos.clone), pollSeconds=60)
            before = {d["id"]: d["state"] for d in (await client.get("/api/defects")).json()}
            await client.post("/api/sync")
            assert {d["id"]: d["state"] for d in (await client.get("/api/defects")).json()} == before

            # 待审核的缺陷在飞书上被改了标题:同步、打上标记,方案和状态不动
            assert (
                await client.post("/api/dev/feishu-edit", json={"id": "BUG-2481", "title": "改过的标题"})
            ).json() == {"ok": True}
            await client.post("/api/sync")
            d = (await client.get("/api/defects/BUG-2481")).json()
            assert d["title"] == "改过的标题" and d["sourceChanged"] is True and d["state"] == "review"

            # 在飞书里被别人拿走:自动跳过
            r = await client.post("/api/dev/feishu-gone", json={"id": "BUG-2481", "reason": "已改派给 李四"})
            assert r.status_code == 200
            await client.post("/api/sync")
            d = (await client.get("/api/defects/BUG-2481")).json()
            assert (
                d["state"] == "passed"
                and d["outcome"]["category"] == "gone"
                and "已改派给 李四" in d["outcome"]["reason"]
            )

            # 重置清掉这些模拟
            await client.post("/api/dev/reset")
            assert runtime_feishu(client).gone == {} and runtime_feishu(client).edits == {}

    async def test_reopening_an_accepted_defect_requeues_it(self, tmp_path, repos):
        async with running(tmp_path, seed=True, poll_seconds=60) as client:
            await put(client, projectDir=str(repos.clone), pollSeconds=60, autoProcess=False)
            accepted = next(d for d in (await client.get("/api/defects")).json() if d["state"] == "accepted")
            assert (await client.post("/api/dev/feishu-reopen", json={"id": accepted["id"]})).json() == {"ok": True}
            await client.post("/api/sync")
            d = (await client.get(f"/api/defects/{accepted['id']}")).json()
            assert d["state"] == "queued" and "outcome" not in d

    async def test_the_controls_validate_their_target(self, tmp_path, repos):
        async with running(tmp_path, seed=True, poll_seconds=60) as client:
            await put(client, projectDir=str(repos.clone), pollSeconds=60)
            assert (await client.post("/api/dev/feishu-gone", json={"id": "NOPE"})).status_code == 404
            assert (
                await client.post("/api/dev/feishu-reopen", json={"id": "BUG-2481"})
            ).status_code == 400  # 不是已接受的
            assert (await client.post("/api/dev/feishu-reopen", json={})).status_code == 400


def runtime_feishu(client):
    return client.runtime._dev_feishu

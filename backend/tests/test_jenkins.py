"""真实 Jenkins 适配器的测试:用 httpx 自带的 MockTransport 假装 Jenkins,不联网。

覆盖打包的三段(触发、排队、构建)和每一种失败,因为失败的提示会直接显示给用户。
"""

import httpx
import pytest

from fix_mate.adapters.jenkins import JenkinsClient, JenkinsError, check_jenkins, job_path
from fix_mate.domain.settings import AppSettings, JenkinsProject

BASE = "https://ci.example.com"


def settings(*projects: JenkinsProject, **kw) -> AppSettings:
    return AppSettings(jenkins_url=BASE, jenkins_user="bot", jenkins_projects=list(projects), **kw)


ANDROID = JenkinsProject(key="android", job="android-ota", commit_param="COMMIT")
IOS = JenkinsProject(key="ios", job="mobile/ios ota", commit_param="GIT_COMMIT")


class FakeJenkinsServer:
    """记录收到的请求,按路径返回预设的响应。"""

    def __init__(self, routes: dict[str, httpx.Response | list[httpx.Response]]):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = f"{request.method} {request.url.path}"
        response = self.routes.get(key)
        if response is None:
            return httpx.Response(404)
        if isinstance(response, list):  # 每次请求依次返回下一个,最后一个重复
            return response.pop(0) if len(response) > 1 else response[0]
        return response

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests]


def make(server, *projects, token="secret", **kw) -> JenkinsClient:
    client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    return JenkinsClient(
        settings=lambda: settings(*(projects or (ANDROID,))),
        token=lambda: token,
        client=client,
        poll_interval=0,
        **kw,
    )


def success_routes(job="android-ota", version="3.8.0.2401"):
    base = f"/job/{job}"
    return {
        f"POST {base}/buildWithParameters": httpx.Response(201, headers={"Location": f"{BASE}/queue/item/7/"}),
        "GET /queue/item/7/api/json": httpx.Response(200, json={"executable": {"number": 12}}),
        f"GET {base}/12/api/json": httpx.Response(
            200, json={"building": False, "result": "SUCCESS", "displayName": version}
        ),
    }


class TestJobPath:
    def test_folders_and_special_characters(self):
        assert job_path("android-ota") == "/job/android-ota"
        assert job_path("mobile/ios ota") == "/job/mobile/job/ios%20ota"


class TestBuild:
    async def test_triggers_waits_and_returns_the_build_display_name(self):
        server = FakeJenkinsServer(success_routes())
        version = await make(server).build_ota("android", "abc1234")
        assert version == "3.8.0.2401"
        trigger = server.requests[0]
        assert trigger.content == b"COMMIT=abc1234"  # 提交号用配置的参数名传
        assert trigger.headers["authorization"].startswith("Basic ")

    async def test_each_project_uses_its_own_job_and_parameter(self):
        server = FakeJenkinsServer(success_routes("mobile/job/ios ota", "2.0.0.9"))
        version = await make(server, ANDROID, IOS).build_ota("ios", "def5678")
        assert version == "2.0.0.9"
        assert (
            server.requests[0].url.raw_path.decode().split("?")[0] == "/job/mobile/job/ios%20ota/buildWithParameters"
        )  # 空格被转义
        assert server.requests[0].content == b"GIT_COMMIT=def5678"

    async def test_waits_while_queued_and_while_building(self):
        routes = success_routes()
        routes["GET /queue/item/7/api/json"] = [
            httpx.Response(200, json={"why": "等待执行器"}),
            httpx.Response(200, json={"executable": {"number": 12}}),
        ]
        routes["GET /job/android-ota/12/api/json"] = [
            httpx.Response(200, json={"building": True}),
            httpx.Response(200, json={"building": False, "result": "SUCCESS", "displayName": "3.8.0.2402"}),
        ]
        assert await make(FakeJenkinsServer(routes)).build_ota("android", "abc") == "3.8.0.2402"

    async def test_a_proxy_rewritten_queue_host_is_ignored(self):
        routes = success_routes()
        routes["POST /job/android-ota/buildWithParameters"] = httpx.Response(
            201, headers={"Location": "http://internal-host:8080/queue/item/7/"}
        )
        assert await make(FakeJenkinsServer(routes)).build_ota("android", "abc") == "3.8.0.2401"


class TestWithoutLogin:
    """内网的 Jenkins 不需要登录:不填用户名和 Token 就不带认证,但 POST 要先取 CSRF crumb。"""

    def anonymous(self, server, project=ANDROID):
        client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        s = settings(project).model_copy(update={"jenkins_user": ""})
        return JenkinsClient(settings=lambda: s, token=lambda: None, client=client, poll_interval=0)

    async def test_builds_without_credentials_using_a_crumb(self):
        routes = success_routes() | {
            "GET /crumbIssuer/api/json": httpx.Response(200, json={"crumbRequestField": "Jenkins-Crumb", "crumb": "c1"})
        }
        server = FakeJenkinsServer(routes)
        assert await self.anonymous(server).build_ota("android", "abc1234") == "3.8.0.2401"
        assert all("authorization" not in r.headers for r in server.requests)
        trigger = next(r for r in server.requests if r.method == "POST")
        assert trigger.headers["Jenkins-Crumb"] == "c1"
        assert server.paths()[0] == "GET /crumbIssuer/api/json"  # crumb 在触发之前取

    async def test_a_jenkins_without_csrf_protection_needs_no_crumb(self):
        server = FakeJenkinsServer(success_routes())  # 没有 crumbIssuer 路由 -> 404
        assert await self.anonymous(server).build_ota("android", "abc") == "3.8.0.2401"
        assert "Jenkins-Crumb" not in server.requests[1].headers

    async def test_credentials_are_used_when_given_and_no_crumb_is_fetched(self):
        server = FakeJenkinsServer(success_routes())
        await make(server).build_ota("android", "abc")
        assert "GET /crumbIssuer/api/json" not in server.paths()


class TestNoCommitParameter:
    async def test_an_empty_parameter_name_sends_no_parameters(self):
        project = JenkinsProject(key="journey", job="Tripeaks1_OTA", commit_param="")
        server = FakeJenkinsServer(success_routes("Tripeaks1_OTA"))
        await make(server, project).build_ota("journey", "abc1234")
        assert server.requests[0].content == b""  # job 自己拉最新代码,参数用默认值
        assert server.requests[0].url.path == "/job/Tripeaks1_OTA/buildWithParameters"

    async def test_a_leading_hash_is_removed_from_the_display_name(self):
        server = FakeJenkinsServer(success_routes(version="#226407"))
        assert await make(server).build_ota("android", "abc") == "226407"  # 评论会自己加 #


class TestProjectResolution:
    async def test_a_defect_without_a_project_uses_the_only_configured_one(self):
        server = FakeJenkinsServer(success_routes())
        assert await make(server).build_ota(None, "abc") == "3.8.0.2401"

    async def test_a_defect_without_a_project_is_ambiguous_when_there_are_several(self):
        with pytest.raises(JenkinsError, match="没有标明属于哪个项目"):
            make(FakeJenkinsServer({}), ANDROID, IOS).check_project(None)

    async def test_an_unknown_project_says_what_to_configure(self):
        with pytest.raises(JenkinsError, match="项目「web」还没有配置"):
            make(FakeJenkinsServer({})).check_project("web")

    async def test_a_missing_address_is_reported_before_anything_is_sent(self):
        server = FakeJenkinsServer({})
        client = JenkinsClient(
            settings=lambda: settings(ANDROID).model_copy(update={"jenkins_url": ""}),
            token=lambda: "t",
            client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
        )
        with pytest.raises(JenkinsError, match="还没有配置完整"):
            await client.build_ota("android", "abc")
        assert server.requests == []

    @pytest.mark.parametrize(
        "url",
        ["https://bot:secret@ci.example.com", "https://ci.example.com?token=secret", "https://ci.example.com/#secret"],
    )
    def test_resolving_a_target_rejects_addresses_that_may_contain_credentials(self, url):
        client = JenkinsClient(
            settings=lambda: settings(ANDROID).model_copy(update={"jenkins_url": url}),
            token=lambda: pytest.fail("解析目标时不应读取认证"),
        )
        with pytest.raises(JenkinsError, match="地址不能包含") as failed:
            client.resolve_target("android")
        assert "secret" not in str(failed.value)

    @pytest.mark.parametrize("current_url", ["https://new.example.com", f"{BASE}/other", ""])
    async def test_snapshots_with_a_different_current_address_never_read_auth_or_send_requests(self, current_url):
        server = FakeJenkinsServer({})
        current = settings(ANDROID)
        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as http:
            client = JenkinsClient(
                settings=lambda: current, token=lambda: pytest.fail("地址不一致时不能读取认证"), client=http
            )
            target = client.resolve_target("android")
            current = current.model_copy(update={"jenkins_url": current_url})

            with pytest.raises(JenkinsError, match="恢复原 Jenkins 地址"):
                await client.check_target(target, verify_job=True)
            with pytest.raises(JenkinsError, match="恢复原 Jenkins 地址"):
                await client.check_target(target, verify_job=False)
            with pytest.raises(JenkinsError, match="恢复原 Jenkins 地址"):
                await client.build_target(target, "abc1234")
        assert server.requests == []

    @pytest.mark.parametrize("user,token", [("bot", None), ("", "t")])
    async def test_only_one_of_user_and_token_is_reported_before_anything_is_sent(self, user, token):
        server = FakeJenkinsServer({})
        client = JenkinsClient(
            settings=lambda: settings(ANDROID).model_copy(update={"jenkins_user": user}),
            token=lambda: token,
            client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
        )
        with pytest.raises(JenkinsError, match="要一起填写"):
            await client.build_ota("android", "abc")
        assert server.requests == []


class TestFailures:
    async def test_bad_credentials(self):
        routes = success_routes()
        routes["POST /job/android-ota/buildWithParameters"] = httpx.Response(401)
        with pytest.raises(JenkinsError, match="认证失败"):
            await make(FakeJenkinsServer(routes)).build_ota("android", "abc")

    async def test_unknown_job(self):
        with pytest.raises(JenkinsError, match="找不到 job「android-ota」"):
            await make(FakeJenkinsServer({})).build_ota("android", "abc")

    async def test_wrong_parameter_name(self):
        routes = success_routes()
        routes["POST /job/android-ota/buildWithParameters"] = httpx.Response(400)
        with pytest.raises(JenkinsError, match="没有名为 COMMIT 的参数"):
            await make(FakeJenkinsServer(routes)).build_ota("android", "abc")

    async def test_cancelled_in_the_queue(self):
        routes = success_routes()
        routes["GET /queue/item/7/api/json"] = httpx.Response(200, json={"cancelled": True})
        with pytest.raises(JenkinsError, match="队列里被取消"):
            await make(FakeJenkinsServer(routes)).build_ota("android", "abc")

    async def test_a_failed_build_points_to_the_log(self):
        routes = success_routes()
        routes["GET /job/android-ota/12/api/json"] = httpx.Response(200, json={"building": False, "result": "FAILURE"})
        with pytest.raises(JenkinsError, match=r"结果:FAILURE.*/job/android-ota/12"):
            await make(FakeJenkinsServer(routes)).build_ota("android", "abc")

    @pytest.mark.parametrize("mode", ["ota-push", "unrelated", "redirect", "too-large"])
    async def test_only_a_recognized_failure_in_this_build_is_exposed(self, mode):
        routes = success_routes()
        routes["GET /job/android-ota/12/api/json"] = httpx.Response(
            200, json={"building": False, "result": "FAILURE", "url": "https://other.example/log"}
        )
        push_log = (
            b"+ rake 'ota:enable[game,beta,12]'\n"
            b"+ rake ota:git_push\n"
            b"To https://bot:private@example.com/repo\n"
            b" ! [rejected] beta -> beta (fetch first)\n"
            b"Tasks: TOP => ota:git_push\nFinished: FAILURE\n"
        )
        routes["GET /job/android-ota/12/consoleText"] = {
            "ota-push": httpx.Response(200, content=b"file\n" * 20000 + push_log),
            "unrelated": httpx.Response(200, content=push_log.replace(b"+ rake ota:git_push", b"+ rake other")),
            "redirect": httpx.Response(302, headers={"Location": "https://other.example/log"}),
            "too-large": httpx.Response(200, content=b"file\n" * 500000 + push_log),
        }[mode]
        server = FakeJenkinsServer(routes)
        with pytest.raises(JenkinsError) as error:
            await make(server).build_ota("android", "abc")
        message = str(error.value)
        assert "OTA 可能已启用" in message and f"{BASE}/job/android-ota/12/console" in message
        assert ("回推 OTA 版本提交时被拒绝" in message) is (mode == "ota-push")
        assert ("fetch first" in message) is (mode == "ota-push")
        assert "private" not in message and "other.example" not in message
        assert all(r.url.host == "ci.example.com" for r in server.requests)
        assert server.paths().count("POST /job/android-ota/buildWithParameters") == 1

    async def test_a_successful_build_without_a_display_name_has_no_version(self):
        routes = success_routes()
        routes["GET /job/android-ota/12/api/json"] = httpx.Response(
            200, json={"building": False, "result": "SUCCESS", "displayName": " "}
        )
        with pytest.raises(JenkinsError, match="取不到版本号"):
            await make(FakeJenkinsServer(routes)).build_ota("android", "abc")

    async def test_timeouts_tell_the_user_to_check_jenkins(self):
        routes = success_routes()
        routes["GET /job/android-ota/12/api/json"] = httpx.Response(200, json={"building": True})
        with pytest.raises(JenkinsError, match=r"还没有结束.*到 Jenkins 确认"):
            await make(FakeJenkinsServer(routes), build_timeout=0).build_ota("android", "abc")

    async def test_a_brief_outage_while_polling_does_not_fail_the_build(self):
        routes = success_routes()
        routes["GET /job/android-ota/12/api/json"] = [
            httpx.Response(503),
            httpx.Response(503),
            httpx.Response(200, json={"building": False, "result": "SUCCESS", "displayName": "3.8.0.2403"}),
        ]
        assert await make(FakeJenkinsServer(routes)).build_ota("android", "abc") == "3.8.0.2403"

    async def test_a_long_outage_while_polling_fails(self):
        routes = success_routes()
        routes["GET /job/android-ota/12/api/json"] = httpx.Response(503)
        with pytest.raises(JenkinsError, match="HTTP 503"):
            await make(FakeJenkinsServer(routes)).build_ota("android", "abc")

    async def test_authentication_problems_while_polling_fail_immediately(self):
        routes = success_routes()
        routes["GET /job/android-ota/12/api/json"] = httpx.Response(403)
        server = FakeJenkinsServer(routes)
        with pytest.raises(JenkinsError, match="认证失败"):
            await make(server).build_ota("android", "abc")
        assert server.paths().count("GET /job/android-ota/12/api/json") == 1  # 没有重试

    async def test_an_unreachable_server(self):
        def refuse(request):
            raise httpx.ConnectError("refused")

        with pytest.raises(JenkinsError, match="连不上 Jenkins"):
            await make(refuse).build_ota("android", "abc")


class TestConnectivityCheck:
    async def check(self, server, s=None, token="secret"):
        client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        return await check_jenkins(s or settings(ANDROID), token, client)

    async def test_not_configured(self):
        assert (await check_jenkins(AppSettings(), None)).status == "not_connected"

    async def test_only_a_user_without_a_token_is_not_enough(self):
        result = await self.check(FakeJenkinsServer({}), token=None)
        assert result.status == "failed" and "要一起填写" in result.detail

    async def test_works_without_any_credentials(self):
        routes = {"GET /job/android-ota/api/json": httpx.Response(200, json={})}
        server = FakeJenkinsServer(routes)
        s = settings(ANDROID).model_copy(update={"jenkins_user": ""})
        assert (await self.check(server, s, token=None)).status == "ok"
        assert all("authorization" not in r.headers for r in server.requests)

    async def test_every_job_is_found(self):
        routes = {"GET /job/android-ota/api/json": httpx.Response(200, json={})}
        result = await self.check(FakeJenkinsServer(routes))
        assert result.status == "ok" and "1 个项目" in result.detail

    async def test_a_missing_job_names_the_project(self):
        result = await self.check(FakeJenkinsServer({}))
        assert result.status == "failed" and "android" in result.detail

    async def test_it_never_triggers_a_build(self):
        server = FakeJenkinsServer({"GET /job/android-ota/api/json": httpx.Response(200, json={})})
        await self.check(server)
        assert all(r.method == "GET" for r in server.requests)

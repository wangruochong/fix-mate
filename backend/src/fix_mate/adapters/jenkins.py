"""真实的 Jenkins:用参数化构建打 OTA 包。

一次打包分三段,每一段都有自己的超时,失败时的提示会原样显示给用户(界面上是「卡在第 5 步」):

    触发构建 ──▶ 在队列里等 ──▶ 构建中,等它结束 ──▶ 取构建的显示名作为版本号
    POST buildWithParameters   轮询队列项         轮询构建

不同项目的 job 不同,共用同一台 Jenkins。用户名和 Token 是可选的:内网的 Jenkins 可以不登录,两个都不填就不带认证。
设置在每次打包时重新读取,所以在界面里改 Jenkins 设置不需要重新装配引擎。

**打包会产生真实的包,所以不会自动重试**:任何一段出错都直接报错,由接受流程决定怎么让用户确认(见 accept_graph.py)。
"""

import asyncio
import logging
import time
from collections.abc import Callable
from urllib.parse import quote

import httpx

from fix_mate.domain.settings import AppSettings, CheckResult, JenkinsProject

log = logging.getLogger(__name__)

#: 单次请求的超时(秒)。构建本身要多久由 build_timeout 管,这里只是网络请求
REQUEST_TIMEOUT = 20.0
#: 轮询时连续失败多少次才放弃:Jenkins 重启或网络抖动时,不要因为一次失败就让用户重新确认打包
MAX_POLL_FAILURES = 5


class JenkinsError(Exception):
    """消息会直接展示给用户,要说清楚原因和怎么处理。"""


class JenkinsAuthError(JenkinsError):
    """账号或 Token 不对。重试没有意义,轮询时立刻放弃。"""


def _auth(settings: AppSettings, token: str | None) -> httpx.Auth | None:
    """用户名和 Token 都填了才带认证;都没填就不带(内网 Jenkins 不需要登录);只填了一个说明没填完。"""
    if settings.jenkins_user and token:
        return httpx.BasicAuth(settings.jenkins_user, token)
    if settings.jenkins_user or token:
        raise JenkinsError("Jenkins 的用户名和 API Token 要一起填写;不需要登录的话两个都留空。")
    return None


def job_path(job: str) -> str:
    """folder/job 变成 /job/folder/job/job。名字里的空格、中文等要转义。"""
    return "".join(f"/job/{quote(part, safe='')}" for part in job.split("/"))


class JenkinsClient:
    def __init__(
        self,
        *,
        settings: Callable[[], AppSettings],
        token: Callable[[], str | None],
        client: httpx.AsyncClient | None = None,
        poll_interval: float = 5.0,
        queue_timeout: float = 600.0,
        build_timeout: float = 3600.0,
    ):
        self._settings = settings
        self._token = token
        self._client = client or httpx.AsyncClient(timeout=REQUEST_TIMEOUT)
        self._poll_interval = poll_interval
        self._queue_timeout = queue_timeout
        self._build_timeout = build_timeout

    # ------------------------------------------------------------ 配置

    def check_project(self, project: str | None) -> None:
        self._resolve(project)

    def _resolve(self, project: str | None) -> tuple[str, httpx.Auth | None, JenkinsProject]:
        """找到这个项目用哪个 job。返回(地址、认证、项目配置)。配置不全就说清楚缺什么。"""
        s = self._settings()
        if not s.jenkins_url:
            raise JenkinsError("Jenkins 还没有配置完整。请在设置里填写 Jenkins 地址。")
        auth = _auth(s, self._token())
        base = s.jenkins_url.rstrip("/")
        if project is None:
            if len(s.jenkins_projects) != 1:
                raise JenkinsError(
                    "这个缺陷没有标明属于哪个项目,而 Jenkins 里配置了不止一个项目,无法确定用哪个 job 打包。"
                )
            return base, auth, s.jenkins_projects[0]
        for p in s.jenkins_projects:
            if p.key == project:
                return base, auth, p
        raise JenkinsError(f"项目「{project}」还没有配置 Jenkins 打包的 job。请先在设置里添加这个项目。")

    # ------------------------------------------------------------ 打包

    async def build_ota(self, project: str | None, commit: str) -> str:
        base, auth, config = self._resolve(project)
        job = f"{base}{job_path(config.job)}"

        queue_url = await self._trigger(base, job, auth, config, commit)
        log.info("已触发 Jenkins job %s,队列项 %s", config.job, queue_url)
        number = await self._wait_in_queue(base, queue_url, auth, config.job)
        log.info("Jenkins job %s 的构建 #%s 已开始", config.job, number)
        version = await self._wait_for_build(f"{job}/{number}", auth, config.job)
        log.info("Jenkins job %s 的构建 #%s 成功,版本 %s", config.job, number, version)
        return version

    async def _trigger(self, base: str, job: str, auth: httpx.Auth | None, config: JenkinsProject, commit: str) -> str:
        # 没有配置提交号参数时,job 自己拉最新代码,所有参数用 job 的默认值
        data = {config.commit_param: commit} if config.commit_param else None
        headers = await self._crumb(base, auth)
        response = await self._request("POST", f"{job}/buildWithParameters", auth, data=data, headers=headers)
        if response.status_code == 400 and config.commit_param:
            raise JenkinsError(
                f"Jenkins 拒绝了这次构建:job「{config.job}」可能没有名为 {config.commit_param} 的参数。"
                "请检查设置里的「提交号参数」。"
            )
        self._raise_for_status(response, config.job)
        location = response.headers.get("Location")
        if not location:
            raise JenkinsError("Jenkins 已接收请求,但没有返回队列地址,无法跟踪这次构建。")
        return location

    async def _crumb(self, base: str, auth: httpx.Auth | None) -> dict[str, str]:
        """不带认证时,Jenkins 的 POST 要先取 CSRF crumb(绑定会话,所以必须用同一个客户端,cookie 才会带上)。
        用 API Token 认证的请求不需要;Jenkins 没开 CSRF 保护(404)时也不需要。"""
        if auth is not None:
            return {}
        response = await self._request("GET", f"{base}/crumbIssuer/api/json", auth)
        if response.status_code == 404:
            return {}
        self._raise_for_status(response, "crumbIssuer")
        data = response.json()
        return {data["crumbRequestField"]: data["crumb"]}

    async def _wait_in_queue(self, base: str, queue_url: str, auth: httpx.Auth | None, job: str) -> int:
        """队列项变成构建后,会带上构建号。队列项被取消或超时都算失败。
        连着触发时 Jenkins 自己排队、合并(合并的触发拿到同一个队列项,所以是同一个构建),这里不用处理。"""
        # Location 里的主机可能是 Jenkins 自己认为的地址(反向代理后会不一样),只取 /queue/ 之后的部分,拼上设置里的地址
        if "/queue/" not in queue_url:
            raise JenkinsError(f"Jenkins 返回的队列地址无法识别:{queue_url}")
        url = f"{base}/queue/{queue_url.split('/queue/', 1)[1].strip('/')}/api/json"
        deadline = time.monotonic() + self._queue_timeout
        waited = f"在 Jenkins 队列里等了超过 {int(self._queue_timeout // 60)} 分钟"
        async for data in self._poll(url, auth, job, deadline, waited):
            if data.get("cancelled"):
                raise JenkinsError("这次构建在 Jenkins 的队列里被取消了。")
            executable = data.get("executable")
            if executable and executable.get("number"):
                return int(executable["number"])
        raise AssertionError("unreachable")  # pragma: no cover

    async def _wait_for_build(self, build_url: str, auth: httpx.Auth | None, job: str) -> str:
        deadline = time.monotonic() + self._build_timeout
        async for data in self._poll(
            f"{build_url}/api/json", auth, job, deadline, f"构建超过 {int(self._build_timeout // 60)} 分钟还没有结束"
        ):
            if data.get("building"):
                continue
            result = data.get("result")
            if result != "SUCCESS":
                raise JenkinsError(
                    f"Jenkins 构建没有成功(结果:{result or '未知'})。请到 Jenkins 查看构建日志:{build_url}"
                )
            # 显示名常带 # 前缀(#226407),版本号不要它:评论会自己加 #
            version = (data.get("displayName") or "").strip().removeprefix("#").strip()
            if not version:
                raise JenkinsError(f"Jenkins 构建成功了,但没有显示名,取不到版本号。请检查 job 的设置:{build_url}")
            return version
        raise AssertionError("unreachable")  # pragma: no cover

    # ------------------------------------------------------------ 请求

    async def _poll(self, url: str, auth: httpx.Auth | None, job: str, deadline: float, timeout_message: str):
        """反复取同一个地址,每次产出一份 JSON,直到调用方返回。超时或连续失败时抛出 JenkinsError。"""
        failures = 0
        while True:
            try:
                response = await self._request("GET", url, auth)
                self._raise_for_status(response, job)
                failures = 0
                yield response.json()
            except JenkinsAuthError:
                raise
            except JenkinsError:
                failures += 1
                if failures >= MAX_POLL_FAILURES:
                    raise
            if time.monotonic() >= deadline:
                raise JenkinsError(f"{timeout_message}。请到 Jenkins 确认这次打包的状态。")
            await asyncio.sleep(self._poll_interval)

    async def _request(self, method: str, url: str, auth: httpx.Auth | None, **kwargs) -> httpx.Response:
        try:
            return await self._client.request(method, url, auth=auth, **kwargs)
        except httpx.HTTPError as e:
            raise JenkinsError(f"连不上 Jenkins:{e.__class__.__name__}。请检查网络和 Jenkins 地址。") from e

    @staticmethod
    def _raise_for_status(response: httpx.Response, job: str) -> None:
        if response.status_code in (401, 403):
            raise JenkinsAuthError("Jenkins 认证失败。请检查用户名和 API Token,以及这个账号是否有构建权限。")
        if response.status_code == 404:
            raise JenkinsError(f"Jenkins 里找不到 job「{job}」。请检查设置里的 job 名称。")
        if response.status_code >= 400:
            raise JenkinsError(f"Jenkins 返回了错误(HTTP {response.status_code})。")


async def check_jenkins(
    settings: AppSettings, token: str | None, client: httpx.AsyncClient | None = None
) -> CheckResult:
    """设置页的连通性检查:能登录,并且每个项目的 job 都存在。只读,不会触发构建。"""
    if not settings.jenkins_url or not settings.jenkins_projects:
        return CheckResult(status="not_connected", detail="还没有配置。请填写 Jenkins 地址和至少一个项目。")
    try:
        auth = _auth(settings, token)
    except JenkinsError as e:
        return CheckResult(status="failed", detail=str(e))
    base = settings.jenkins_url.rstrip("/")
    owned = client is None
    client = client or httpx.AsyncClient(timeout=8.0)
    try:
        for project in settings.jenkins_projects:
            response = await client.get(f"{base}{job_path(project.job)}/api/json?tree=name", auth=auth)
            if response.status_code in (401, 403):
                return CheckResult(
                    status="failed", detail="Jenkins 认证失败。请检查用户名和 API Token,不需要登录的话两个都留空。"
                )
            if response.status_code == 404:
                return CheckResult(status="failed", detail=f"找不到项目「{project.key}」的 job「{project.job}」。")
            if response.status_code >= 400:
                return CheckResult(status="failed", detail=f"Jenkins 返回了错误(HTTP {response.status_code})。")
    except httpx.HTTPError as e:
        return CheckResult(status="failed", detail=f"连不上 Jenkins({e.__class__.__name__})。请检查地址和网络。")
    finally:
        if owned:
            await client.aclose()
    return CheckResult(status="ok", detail=f"已连接,{len(settings.jenkins_projects)} 个项目的 job 都能找到")

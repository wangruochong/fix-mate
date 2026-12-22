"""真实的 Jenkins:用参数化构建打 OTA 包。

一次打包分三段,每一段都有自己的超时,失败时的提示会原样显示给用户(界面上是「卡在第 5 步」):

    触发构建 ──▶ 在队列里等 ──▶ 构建中,等它结束 ──▶ 取构建的显示名作为版本号
    POST buildWithParameters   轮询队列项         轮询构建

不同项目的 job 不同,共用同一台 Jenkins。用户名和 Token 是可选的:内网的 Jenkins 可以不登录,两个都不填就不带认证。
开始接受时固定打包的地址、job 和提交号参数;预检和打包都从当前设置和钥匙串取认证,不把凭据存进进度。
当前地址变更后,先恢复原地址再继续,不会向不同地址发送当前凭据。

**打包会产生真实的包,所以不会自动重试**:任何一段出错都直接报错,由接受流程决定怎么让用户确认(见 accept_graph.py)。
"""

import asyncio
import logging
import re
import time
from collections.abc import Callable
from urllib.parse import quote

import httpx

from fix_mate.domain.models import JenkinsTarget
from fix_mate.domain.settings import AppSettings, CheckResult

log = logging.getLogger(__name__)

#: 单次请求的超时(秒)。构建本身要多久由 build_timeout 管,这里只是网络请求
REQUEST_TIMEOUT = 20.0
#: 轮询时连续失败多少次才放弃:Jenkins 重启或网络抖动时,不要因为一次失败就让用户重新确认打包
MAX_POLL_FAILURES = 5
_BUILD_LOG_TIMEOUT = 4.0
_BUILD_LOG_LIMIT = 2 * 1024 * 1024
_BUILD_LOG_TAIL = 64 * 1024
_OTA_GIT_PUSH_COMMAND = re.compile(r"^\+\s+rake\s+['\"]?ota:git_push['\"]?\s*$")
_OTA_GIT_PUSH_TASK = re.compile(r"^Tasks: TOP\s*=>\s*ota:git_push\s*$")
_NON_FAST_FORWARD = re.compile(r"^\s*!\s+\[rejected\][^\r\n]+\((fetch first|non-fast-forward)\)\s*$")
_BUILD_RESULTS = {"FAILURE", "UNSTABLE", "ABORTED", "NOT_BUILT"}


def _ota_push_failure(text: str) -> str:
    """仅报告同一个 rake 步骤中的明确拒绝,不搬运日志内容。"""
    in_push = False
    rejection = None
    for line in text.splitlines():
        if line.startswith("+ rake "):
            in_push = bool(_OTA_GIT_PUSH_COMMAND.fullmatch(line))
            rejection = None
        elif in_push and (match := _NON_FAST_FORWARD.fullmatch(line)):
            rejection = match[1]  # 只可能是两个固定的 Git 原因
        elif _OTA_GIT_PUSH_TASK.fullmatch(line) and rejection:
            return f"Jenkins 回推 OTA 版本提交时被拒绝:远端分支已有新提交({rejection})。"
    return ""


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


def normalize_jenkins_url(value: str) -> str:
    if not value:
        raise JenkinsError("Jenkins 还没有配置完整。请在设置里填写 Jenkins 地址。")
    base = value.strip().rstrip("/")
    try:
        parsed = httpx.URL(base)
        if parsed.scheme not in ("http", "https") or not parsed.host:
            raise ValueError
        # URL 本身也不应携带凭据,否则会随目标一起持久化。
        if parsed.userinfo or "?" in base or "#" in base:
            raise JenkinsError("Jenkins 地址不能包含账号、密码、查询参数或片段。请在设置里单独填写认证信息。")
    except (ValueError, httpx.InvalidURL):
        raise JenkinsError("Jenkins 地址不合法。请在设置里填写完整的 HTTP 或 HTTPS 地址。") from None
    return str(parsed).rstrip("/")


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
        settings = self._settings()
        self._resolve(settings, project)
        _auth(settings, self._token())

    def resolve_target(self, project: str | None) -> JenkinsTarget:
        """从当前配置解析打包目标,不读取认证。接受开始前把此目标存进进度。"""
        return self._resolve(self._settings(), project)

    @staticmethod
    def _resolve(settings: AppSettings, project: str | None) -> JenkinsTarget:
        base = normalize_jenkins_url(settings.jenkins_url)
        if project is None:
            if len(settings.jenkins_projects) != 1:
                raise JenkinsError(
                    "这个缺陷没有标明属于哪个项目,而 Jenkins 里配置了不止一个项目,无法确定用哪个 job 打包。"
                )
            config = settings.jenkins_projects[0]
        else:
            config = next((p for p in settings.jenkins_projects if p.key == project), None)
            if config is None:
                raise JenkinsError(f"项目「{project}」还没有配置 Jenkins 打包的 job。请先在设置里添加这个项目。")
        if not config.job:
            raise JenkinsError(f"项目「{config.key}」的 Jenkins job 未填写。请检查设置。")
        return JenkinsTarget(base_url=base, job=config.job, commit_param=config.commit_param)

    def _target_auth(self, target: JenkinsTarget) -> tuple[str, httpx.Auth | None]:
        base = normalize_jenkins_url(target.base_url)
        settings = self._settings()
        try:
            matches = normalize_jenkins_url(settings.jenkins_url) == base
        except JenkinsError:
            matches = False
        if not matches:
            raise JenkinsError("Jenkins 地址和这次接受记下的地址不一致。请在设置里恢复原 Jenkins 地址后再重试。")
        return base, _auth(settings, self._token())

    async def check_target(self, target: JenkinsTarget, *, verify_job: bool) -> None:
        """用当前认证检查已固定的目标。具名项目还要用 GET 确认 job 存在,不会触发构建。"""
        base, auth = self._target_auth(target)
        if not verify_job:
            return
        response = await self._request(
            "GET", f"{base}{job_path(target.job)}/api/json?tree=name", auth, follow_redirects=False
        )
        self._raise_for_status(response, target.job)
        if not response.is_success:
            raise JenkinsError(f"Jenkins job 检查没有成功(HTTP {response.status_code})。请检查地址和登录设置。")
        try:
            data = response.json()
        except ValueError:
            data = None
        # 有的代理会给登录页返回 HTTP 200,只看状态码不能确认找到了 job。
        if not isinstance(data, dict) or not data.get("name"):
            raise JenkinsError(f"Jenkins 未返回 job「{target.job}」的信息。请检查地址和登录设置。")

    # ------------------------------------------------------------ 打包

    async def build_ota(self, project: str | None, commit: str) -> str:
        settings = self._settings()
        target = self._resolve(settings, project)
        return await self._build(target.base_url, target, _auth(settings, self._token()), commit)

    async def build_target(self, target: JenkinsTarget, commit: str) -> str:
        """用进度里记下的目标和当前认证打包,不再按项目查 job。"""
        base, auth = self._target_auth(target)
        return await self._build(base, target, auth, commit)

    async def _build(self, base: str, target: JenkinsTarget, auth: httpx.Auth | None, commit: str) -> str:
        job = f"{base}{job_path(target.job)}"

        queue_url = await self._trigger(base, job, auth, target, commit)
        log.info("已触发 Jenkins job %s,队列项 %s", target.job, queue_url)
        number = await self._wait_in_queue(base, queue_url, auth, target.job)
        log.info("Jenkins job %s 的构建 #%s 已开始", target.job, number)
        version = await self._wait_for_build(f"{job}/{number}", auth, target.job)
        log.info("Jenkins job %s 的构建 #%s 成功,版本 %s", target.job, number, version)
        return version

    async def _trigger(self, base: str, job: str, auth: httpx.Auth | None, target: JenkinsTarget, commit: str) -> str:
        # 没有配置提交号参数时,job 自己拉最新代码,所有参数用 job 的默认值
        data = {target.commit_param: commit} if target.commit_param else None
        headers = await self._crumb(base, auth)
        response = await self._request("POST", f"{job}/buildWithParameters", auth, data=data, headers=headers)
        if response.status_code == 400 and target.commit_param:
            raise JenkinsError(
                f"Jenkins 拒绝了这次构建:job「{target.job}」可能没有名为 {target.commit_param} 的参数。"
                "请检查本次接受记下的「提交号参数」与 Jenkins job 的配置是否一致。"
            )
        self._raise_for_status(response, target.job)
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
            if isinstance(executable, dict) and "number" in executable:
                number = executable["number"]
                if type(number) is int and number > 0:
                    return number
                raise JenkinsError("Jenkins 返回的构建号无效,请到 Jenkins 确认这次打包的状态。")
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
                status = result if isinstance(result, str) and result in _BUILD_RESULTS else "未知"
                reason = await self._build_failure_reason(build_url, auth) if status == "FAILURE" else ""
                raise JenkinsError(
                    f"Jenkins 构建没有成功(结果:{status})。{reason}"
                    "OTA 可能已启用,请先核对发布状态,不要直接重打。"
                    f"构建日志:{build_url}/console"
                )
            # 显示名常带 # 前缀(#226407),版本号不要它:评论会自己加 #
            version = (data.get("displayName") or "").strip().removeprefix("#").strip()
            if not version:
                raise JenkinsError(f"Jenkins 构建成功了,但没有显示名,取不到版本号。请检查 job 的设置:{build_url}")
            return version
        raise AssertionError("unreachable")  # pragma: no cover

    async def _build_failure_reason(self, build_url: str, auth: httpx.Auth | None) -> str:
        # build_url 是原服务器 + 编码的 job + 已校验的构建号,不是服务器返回的 URL。
        # 只在失败后取同一次构建的日志;超出预算就降级为构建链接,不影响原错误。
        tail = bytearray()
        size = 0
        try:
            async with asyncio.timeout(_BUILD_LOG_TIMEOUT):
                async with self._client.stream(
                    "GET",
                    f"{build_url}/consoleText",
                    auth=auth,
                    follow_redirects=False,
                    headers={"Accept-Encoding": "identity"},
                ) as response:
                    encoding = response.headers.get("Content-Encoding", "identity")
                    if response.status_code != 200 or encoding != "identity":
                        return ""
                    async for chunk in response.aiter_bytes(chunk_size=16 * 1024):
                        size += len(chunk)
                        if size > _BUILD_LOG_LIMIT:
                            return ""
                        tail.extend(chunk)
                        del tail[:-_BUILD_LOG_TAIL]
        except (httpx.HTTPError, TimeoutError):
            return ""
        if size > len(tail):
            # 尾部缓冲的第一行可能从半行开始,不能用于识别步骤。
            _, _, tail = tail.partition(b"\n")
        return _ota_push_failure(tail.decode(errors="replace"))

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
        base = normalize_jenkins_url(settings.jenkins_url)
        auth = _auth(settings, token)
    except JenkinsError as e:
        return CheckResult(status="failed", detail=str(e))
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

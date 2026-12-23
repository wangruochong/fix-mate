"""首次设置和设置的管理:环境检查、保存设置。

用户只需要设置**项目根目录**和**主分支名**。专属工作仓库由 `services/workspace.py` 负责准备,
这里只负责:检查这台机器的环境(Git 身份、Claude Code 是否登录),保存设置,把两者的状态汇总成「能不能开始使用」。

检查都不花钱(检查 Claude 用 `claude auth status`,不调用 AI)。检查结果会缓存,
因为前端每次收到「数据变了」都会重新取一遍状态,不能每次都真的去运行命令;
只在启动时、保存设置后、用户点「重新检测」时才重新运行。
"""

import json
import re
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from fix_mate import __version__
from fix_mate.adapters.claude_cli import find_claude_cli
from fix_mate.adapters.feishu import FeishuProject
from fix_mate.adapters.jenkins import JenkinsError, check_jenkins, normalize_jenkins_url
from fix_mate.adapters.sandbox import ensure_sandbox
from fix_mate.adapters.secrets import JENKINS_TOKEN, SecretStore
from fix_mate.adapters.shell import CommandNotFound, CommandTimeout, run
from fix_mate.config import Settings
from fix_mate.domain.claude_catalog import reject_reason
from fix_mate.domain.settings import (
    AppSettings,
    CheckResult,
    Checks,
    ProjectWorkspaceState,
    SetupState,
    SyncStatus,
    WorkspaceState,
)
from fix_mate.services.errors import DomainError
from fix_mate.services.recorder import Recorder
from fix_mate.services.workspace import WorkspaceManager
from fix_mate.store.repository import Repository

_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _ok(detail: str) -> CheckResult:
    return CheckResult(status="ok", detail=detail)


def _failed(detail: str) -> CheckResult:
    return CheckResult(status="failed", detail=detail)


NOT_CONNECTED = CheckResult(status="not_connected", detail="尚未接入")


# ---------------------------------------------------------------- 单项检查


async def check_git(*, require_identity: bool = True) -> CheckResult:
    """git 已安装,并且(正常使用时)设置了 Git 身份——AI 的提交会用它。开发沙盒自带身份,不要求。"""
    try:
        version = await run(["git", "--version"])
    except CommandNotFound:
        return _failed("没有找到 git。请先安装 git。")
    if not version.ok:
        return _failed("git 无法运行。")
    name = (await run(["git", "config", "--get", "user.name"])).out.strip()
    email = (await run(["git", "config", "--get", "user.email"])).out.strip()
    if not require_identity:
        return _ok("开发模式的沙盒自带 Git 身份")
    if not name or not email:
        return _failed(
            "还没有设置 Git 身份。请在终端运行:"
            'git config --global user.name "你的名字" 和 git config --global user.email "你的邮箱"'
        )
    return _ok(f"{name} <{email}>")


def system_description() -> str:
    """运行环境,如 `macOS 15.7.3 arm64`:用户反馈问题时一起给出。打包的程序里是它是哪个芯片的版本。"""
    import platform

    mac = platform.mac_ver()[0]
    return f"macOS {mac} {platform.machine()}" if mac else f"{platform.system()} {platform.machine()}"


async def check_claude() -> CheckResult:
    cli = find_claude_cli()  # 和实际调用 AI 用的是同一个(SDK 自带的优先)
    if cli is None:
        return _failed("没有找到 Claude Code。请先安装它,并在终端运行 claude 完成登录。")
    login = f'"{cli}" auth login'
    try:
        result = await run([cli, "auth", "status"], timeout=15)
    except CommandTimeout:
        return _failed("检查 Claude Code 登录状态超时。")
    try:
        status = json.loads(result.out)
    except json.JSONDecodeError:
        return _failed(f"无法读取 Claude Code 的登录状态。请在终端运行 {login} 确认它能正常使用。")
    if not status.get("loggedIn"):
        return _failed(f"Claude Code 还没有登录。请在终端运行 {login} 完成登录。")
    return _ok("已登录")


# ---------------------------------------------------------------- 校验


def _validate_app_setting(value: str, label: str, *, check_exists: bool = True) -> None:
    """「用哪个应用打开审核目录」这类设置的校验(外部 diff 工具、代码编辑器共用,规则必须一样)。

    值会作为参数交给 `open -a`:以 - 开头会被当成选项;不可打印字符(换行、控制符)没有合法的应用名会用到。
    是路径时必须真的存在:选择器选到的一定存在,这里挡的是路径写进设置后应用被卸载、或者手改了设置。
    手填的应用名(不是路径)仍然放行,不破坏旧设置。
    """
    if not value:
        return
    if len(value) > 200 or value.startswith("-") or not value.isprintable():
        raise DomainError(f"{label}填写不合法:应用名不能以 - 开头,也不能含换行或控制字符")
    if check_exists and value.startswith(("/", "~")) and not Path(value).expanduser().is_dir():
        raise DomainError(f"找不到这个应用:{value}")


def _validate_claude_choices(s: AppSettings, previous: AppSettings | None) -> None:
    """模型和强度必须是列表里的、并且对这个阶段没被禁用。

    例外(祖父条款):值和上一次保存的一样就放过。用户以前手填过的模型、后来被禁用或下线的值,不能强行改掉,
    也不能让他保存别的设置时跟着报错;他换掉它之后,就再也选不回去了。
    """
    for stage, model, effort in (
        ("assess", s.claude_assess_model, s.claude_assess_effort),
        ("fix", s.claude_fix_model, s.claude_fix_effort),
    ):
        for kind, value in (("model", model), ("effort", effort)):
            before = getattr(previous, f"claude_{stage}_{kind}", None) if previous else None
            if before is not None and value == before:
                continue
            if (why := reject_reason(kind, value, stage)) is not None:  # type: ignore[arg-type]
                raise DomainError(why)


def validate_settings(s: AppSettings, *, check_app_paths: bool = True, previous: AppSettings | None = None) -> None:
    """check_app_paths:开发(演示)模式的假选择器返回的应用不一定装在这台机器上,那时不检查路径是否存在。
    previous:上一次保存的设置,用来放过没改动的旧值(见 `_validate_claude_choices`)。"""
    if not _BRANCH.fullmatch(s.main_branch):
        raise DomainError("主分支名不合法")
    names = [p.name for p in s.projects]
    if any(not p.name or not p.project_dir for p in s.projects):
        raise DomainError("每个项目都要填写项目名、项目目录和主分支名。")
    if len(set(names)) != len(names):
        raise DomainError("项目名不能重复。")
    for project in s.projects:
        if not _BRANCH.fullmatch(project.main_branch):
            raise DomainError(f"项目「{project.name}」的主分支名不合法。")
    if s.claude_assess_budget <= 0 or s.claude_fix_budget <= 0:
        raise DomainError("费用上限必须大于 0")
    if s.claude_timeout < 60:
        raise DomainError("超时时间不能少于 60 秒")
    _validate_claude_choices(s, previous)
    if s.poll_seconds < 1:
        raise DomainError("同步间隔不能少于 1 秒")
    if s.auto_daily_limit < 0:
        raise DomainError("每天最多自动处理的个数不能是负数(0 表示不限制)")
    if s.auto_daily_budget < 0:
        raise DomainError("每天最多花费不能是负数(0 表示不限制)")
    if s.jenkins_url and not s.jenkins_url.startswith(("http://", "https://")):
        raise DomainError("Jenkins 地址要以 http:// 或 https:// 开头")
    _validate_app_setting(s.diff_tool, "外部 diff 工具", check_exists=check_app_paths)
    _validate_app_setting(s.editor_app, "代码编辑器", check_exists=check_app_paths)
    keys = [p.key for p in s.jenkins_projects]
    if any(not p.key or not p.job for p in s.jenkins_projects):
        raise DomainError("每个 Jenkins 项目都要填写项目标识和 job 名称")
    if len(set(keys)) != len(keys):
        raise DomainError("Jenkins 项目的标识不能重复")


# ---------------------------------------------------------------- 服务


class SetupService:
    def __init__(
        self,
        repo: Repository,
        secrets: SecretStore,
        startup: Settings,
        workspace: WorkspaceManager,
        *,
        sync_status: Callable[[], SyncStatus],
        engine_running: Callable[[], bool],
        feishu: FeishuProject | None = None,
        recorder: Recorder | None = None,
        project_states: Callable[[], list[ProjectWorkspaceState]] = list,
    ):
        #: 事件日志。今天自动处理了几个、花了多少钱都从它算(引擎没运行时也要能显示)
        self._recorder = recorder
        self._repo = repo
        self._secrets = secrets
        self._startup = startup
        self._workspace = workspace
        self._project_states = project_states
        self._sync_status = sync_status
        self._engine_running = engine_running
        self._feishu = feishu or FeishuProject(space=lambda: self.settings().feishu_space)
        self._checks: Checks | None = None
        self._has_token: bool | None = None

    # ------------------------------------------------------------ 读

    def settings(self) -> AppSettings:
        """已保存的设置;还没保存过就是环境变量给出的默认值。"""
        return self._repo.get_app_settings() or self._startup.initial_app_settings()

    def project_dir(self) -> Path | None:
        """用户的项目根目录:设置里指定的;没有就在开发模式下用沙盒项目。"""
        configured = self.settings().project_dir
        if configured:
            return Path(configured).expanduser()
        if self.uses_sandbox():
            return ensure_sandbox(self._startup.data_dir / "sandbox")
        return None

    def uses_sandbox(self) -> bool:
        """现在用的是不是开发沙盒(没有配置项目根目录,开发模式,并且没有关掉沙盒)。"""
        return (
            not self.settings().project_dir
            and self._startup.dev
            and self._startup.sandbox
            and not self.settings().projects
        )

    def _token_key(self, settings: AppSettings) -> str | None:
        if not (self._startup.multi_project_only or settings.projects):
            return JENKINS_TOKEN
        try:
            url = normalize_jenkins_url(settings.jenkins_url)
        except JenkinsError:
            return None
        # 新版按服务器分别保存认证;切换地址不继承、不删除原服务器的凭据。
        return f"projects_jenkins_{sha256(url.encode()).hexdigest()}"

    def jenkins_token(self, settings: AppSettings | None = None) -> str | None:
        key = self._token_key(settings if settings is not None else self.settings())
        return self._secrets.get(key) if key else None

    def has_jenkins_token(self) -> bool:
        if self._has_token is None:
            key = self._token_key(self.settings())
            self._has_token = bool(key and self._secrets.has(key))
        return self._has_token

    async def checks(self) -> Checks:
        """缓存的检查结果;从没检查过就先检查一遍。"""
        return self._checks or await self.refresh()

    async def state(self) -> SetupState:
        checks = await self.checks()
        settings = self.settings()
        project = None if settings.projects else self.project_dir()
        workspaces = self._project_states()
        workspace = next((p.workspace for p in workspaces if p.workspace.status == "ready"), self._workspace.state())
        return SetupState(
            ready=self.is_ready(checks, settings, workspace),
            mode="dev" if self._startup.dev else "prod",
            checks=checks,
            workspace=workspace,
            workspaces=workspaces,
            settings=settings,
            has_jenkins_token=self.has_jenkins_token(),
            sync=self._sync_status(),
            repo_name=project.name if project else "",
            engine_running=self._engine_running(),
            feishu_url=(self._feishu.web_base() or "") if checks.feishu.ok else "",
            auto_today=self._recorder.auto_today() if self._recorder else 0,
            cost_today=round(self._recorder.cost_today(), 2) if self._recorder else 0,
            version=__version__,
            system=system_description(),
        )

    @staticmethod
    def is_ready(checks: Checks, settings: AppSettings, workspace: WorkspaceState) -> bool:
        """必要的都通过了:git、工作仓库已准备好,以及(用真 Claude 时)Claude Code。飞书和 Jenkins 暂不要求。"""
        return checks.git.ok and workspace.status == "ready" and (checks.claude.ok or settings.fixer == "fake")

    # ------------------------------------------------------------ 检查

    async def refresh(self) -> Checks:
        """重新运行全部环境检查,更新缓存。"""
        self._checks = Checks(
            git=await check_git(require_identity=not self.uses_sandbox()),
            claude=await check_claude(),
            feishu=await self._check_feishu(),
            jenkins=await self._check_jenkins(),
        )
        return self._checks

    async def _check_feishu(self) -> CheckResult:
        if self._startup.dev:  # 开发模式用假的飞书,不连真实的
            return NOT_CONNECTED
        return await self._feishu.check()

    async def _check_jenkins(self) -> CheckResult:
        if self._startup.dev:  # 开发模式用假的 Jenkins,不连真实的
            return NOT_CONNECTED
        settings = self.settings()
        return await check_jenkins(settings, self.jenkins_token(settings))

    async def check(self, name: str) -> CheckResult:
        """重新检查某一项,返回结果并更新缓存。"""
        current = await self.checks()
        match name:
            case "git":
                result = await check_git(require_identity=not self.uses_sandbox())
            case "claude":
                result = await check_claude()
            case "jenkins":
                result = await self._check_jenkins()
            case "feishu":
                result = await self._check_feishu()
            case _:
                raise DomainError("不支持检查这一项")
        self._checks = current.model_copy(update={name: result})
        return result

    # ------------------------------------------------------------ 写

    async def save(
        self,
        new: AppSettings,
        *,
        jenkins_token: str | None = None,
        clear_jenkins_token: bool = False,
        refresh: bool = True,
    ) -> AppSettings:
        """校验并保存设置。Jenkins Token 写入系统钥匙串(不进业务库)。保存后重新检查环境。"""
        new = new.model_copy(update={k: v.strip() for k, v in new.model_dump().items() if isinstance(v, str)})
        new.jenkins_projects = [
            p.model_copy(
                update={"key": p.key.strip(), "job": p.job.strip().strip("/"), "commit_param": p.commit_param.strip()}
            )
            for p in new.jenkins_projects
        ]
        validate_settings(new, check_app_paths=not self._startup.dev, previous=self.settings())
        key = self._token_key(new)
        if key is None and jenkins_token and not clear_jenkins_token:
            raise DomainError("先填写合法的 Jenkins 地址,再保存此地址的 Token。")
        if key is not None and clear_jenkins_token:
            self._secrets.delete(key)  # 仅响应用户明确清除请求
        elif key is not None and jenkins_token:
            self._secrets.set(key, jenkins_token)
        self._repo.save_app_settings(new)
        self._has_token = None
        if refresh:
            await self.refresh()
        return new

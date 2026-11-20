"""首次设置和设置的管理:环境检查、保存设置、克隆专用仓库。

检查只回答「这台机器现在能不能用」,都不花钱(检查 Claude 用 `claude auth status`,不调用 AI)。

联网的检查(比如 `git fetch`)比较慢,而前端每次收到「数据变了」都会重新取一遍状态,所以**检查结果会缓存**,
只在这些时候才重新运行:启动时、保存设置后、克隆后、用户点「重新检测」时。
"""

import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path

from fix_mate.adapters.sandbox import ensure_sandbox
from fix_mate.adapters.secrets import JENKINS_TOKEN, SecretStore
from fix_mate.adapters.shell import CommandNotFound, CommandTimeout, run
from fix_mate.config import Settings
from fix_mate.domain.settings import AppSettings, CheckResult, Checks, SetupState, SyncStatus
from fix_mate.services.errors import DomainError
from fix_mate.store.repository import Repository

#: 克隆最长等多久
CLONE_TIMEOUT_SECONDS = 900
#: 联网检查(git fetch)最长等多久
FETCH_TIMEOUT_SECONDS = 30

# 允许的远端地址:https、ssh、scp 风格(git@host:path)、本地绝对路径。不允许空白和以 - 开头,防止被当成命令参数
_REMOTE = re.compile(r"^(https://\S+|ssh://\S+|[\w.-]+@[\w.-]+:\S+|/\S*)$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _ok(detail: str) -> CheckResult:
    return CheckResult(status="ok", detail=detail)


def _failed(detail: str) -> CheckResult:
    return CheckResult(status="failed", detail=detail)


# ---------------------------------------------------------------- 单项检查


async def check_git(*, require_identity: bool = True) -> CheckResult:
    """git 已安装,并且(正常使用时)设置了 Git 身份——AI 的提交会用它。开发沙盒仓库自带身份,不要求。"""
    try:
        version = await run(["git", "--version"])
    except CommandNotFound:
        return _failed("没有找到 git。请先安装 git。")
    if not version.ok:
        return _failed("git 无法运行。")
    name = (await run(["git", "config", "--get", "user.name"])).out.strip()
    email = (await run(["git", "config", "--get", "user.email"])).out.strip()
    if not require_identity:
        return _ok("开发模式的沙盒仓库自带 Git 身份")
    if not name or not email:
        return _failed(
            "还没有设置 Git 身份。请在终端运行:"
            'git config --global user.name "你的名字" 和 git config --global user.email "你的邮箱"'
        )
    return _ok(f"{name} <{email}>")


async def check_claude() -> CheckResult:
    if shutil.which("claude") is None:
        return _failed("没有找到 Claude Code。请先安装它,并在终端运行 claude 完成登录。")
    try:
        result = await run(["claude", "auth", "status"], timeout=15)
    except CommandTimeout:
        return _failed("检查 Claude Code 登录状态超时。")
    try:
        status = json.loads(result.out)
    except json.JSONDecodeError:
        return _failed("无法读取 Claude Code 的登录状态。请在终端运行 claude 确认它能正常使用。")
    if not status.get("loggedIn"):
        return _failed("Claude Code 还没有登录。请在终端运行 claude 完成登录。")
    return _ok("已登录")


async def check_repo(path: Path | None, main_branch: str, *, note: str = "") -> CheckResult:
    """检查专用仓库克隆。每一步失败都说清楚怎么处理。"""
    if path is None:
        return _failed("还没有设置工作仓库。填写项目的远端地址并点「克隆」,或指定一个已有的专用克隆目录。")
    if not path.is_dir():
        return _failed(f"目录 {path} 不存在。")
    if not (await run(["git", "rev-parse", "--is-inside-work-tree"], cwd=path)).ok:
        return _failed(f"{path} 不是 git 仓库。")
    if not (await run(["git", "remote", "get-url", "origin"], cwd=path)).ok:
        return _failed("这个仓库没有名为 origin 的远端。")

    current = (await run(["git", "branch", "--show-current"], cwd=path)).out.strip()
    if current != main_branch:
        return _failed(
            f"当前在分支「{current or '(游离状态)'}」,专用克隆必须停在主分支「{main_branch}」。"
            f"请在该目录里运行 git checkout {main_branch}。"
        )
    if (await run(["git", "status", "--porcelain"], cwd=path)).out.strip():
        return _failed("工作区有未提交的修改。专用克隆必须保持干净,请清理后重试(不要在里面做日常开发)。")

    try:
        fetch = await run(["git", "fetch", "origin"], cwd=path, timeout=FETCH_TIMEOUT_SECONDS)
    except CommandTimeout:
        return _failed("从远端获取更新超时。请检查网络。")
    if not fetch.ok:
        return _failed(f"无法从远端获取更新:{fetch.err.strip()[:200]}。请检查网络和 Git 凭据(SSH 密钥或凭据助手)。")
    if not (await run(["git", "rev-parse", "--verify", f"origin/{main_branch}"], cwd=path)).ok:
        return _failed(f"远端没有分支「{main_branch}」。")
    return _ok(f"{path.name} · {main_branch} · 工作区干净{note}")


NOT_CONNECTED = CheckResult(status="not_connected", detail="尚未接入")


# ---------------------------------------------------------------- 校验


def validate_settings(s: AppSettings) -> None:
    if not _BRANCH.fullmatch(s.main_branch):
        raise DomainError("主分支名不合法")
    if s.claude_assess_budget <= 0 or s.claude_fix_budget <= 0:
        raise DomainError("费用上限必须大于 0")
    if s.claude_timeout < 60:
        raise DomainError("超时时间不能少于 60 秒")
    if s.poll_seconds < 1:
        raise DomainError("同步间隔不能少于 1 秒")
    if s.jenkins_url and not s.jenkins_url.startswith(("http://", "https://")):
        raise DomainError("Jenkins 地址要以 http:// 或 https:// 开头")


def validate_remote(remote: str) -> None:
    if not _REMOTE.fullmatch(remote) or remote.startswith("-"):
        raise DomainError("远端地址不合法。支持 https://…、ssh://…、git@主机:路径,或本机的绝对路径。")


# ---------------------------------------------------------------- 服务


class SetupService:
    def __init__(
        self,
        repo: Repository,
        secrets: SecretStore,
        startup: Settings,
        *,
        sync_status: Callable[[], SyncStatus],
        engine_running: Callable[[], bool],
    ):
        self._repo = repo
        self._secrets = secrets
        self._startup = startup
        self._sync_status = sync_status
        self._engine_running = engine_running
        self._checks: Checks | None = None
        self._has_token: bool | None = None

    # ------------------------------------------------------------ 读

    def settings(self) -> AppSettings:
        """已保存的设置;还没保存过就是环境变量给出的默认值。"""
        return self._repo.get_app_settings() or self._startup.initial_app_settings()

    def effective_repo_dir(self) -> Path | None:
        """真正使用的专用仓库目录:设置里指定的;没有就在开发模式下用沙盒仓库。"""
        configured = self.settings().repo_dir
        if configured:
            return Path(configured).expanduser()
        if self._startup.dev and self._startup.sandbox:
            return ensure_sandbox(self._startup.data_dir / "sandbox")
        return None

    def has_jenkins_token(self) -> bool:
        if self._has_token is None:
            self._has_token = self._secrets.has(JENKINS_TOKEN)
        return self._has_token

    async def checks(self) -> Checks:
        """缓存的检查结果;从没检查过就先检查一遍。"""
        return self._checks or await self.refresh()

    async def state(self) -> SetupState:
        checks = await self.checks()
        settings = self.settings()
        repo_dir = self.effective_repo_dir()
        return SetupState(
            ready=self.is_ready(checks, settings),
            mode="dev" if self._startup.dev else "prod",
            checks=checks,
            settings=settings,
            has_jenkins_token=self.has_jenkins_token(),
            sync=self._sync_status(),
            repo_name=repo_dir.name if repo_dir else "",
            engine_running=self._engine_running(),
        )

    @staticmethod
    def is_ready(checks: Checks, settings: AppSettings) -> bool:
        """必要的检查都通过了:git、专用仓库,以及(用真正的 Claude 时)Claude Code。飞书和 Jenkins 暂不要求。"""
        return checks.git.ok and checks.repo.ok and (checks.claude.ok or settings.fixer == "fake")

    # ------------------------------------------------------------ 检查

    async def refresh(self) -> Checks:
        """重新运行全部检查,更新缓存。"""
        settings = self.settings()
        repo_dir = self.effective_repo_dir()
        sandbox = not settings.repo_dir and repo_dir is not None
        self._checks = Checks(
            git=await check_git(require_identity=not sandbox),
            claude=await check_claude(),
            repo=await check_repo(repo_dir, settings.main_branch, note=" · 开发模式的沙盒仓库" if sandbox else ""),
            feishu=NOT_CONNECTED,
            jenkins=NOT_CONNECTED,
        )
        return self._checks

    async def check(self, name: str) -> CheckResult:
        """重新检查某一项,返回结果并更新缓存。"""
        current = await self.checks()
        settings = self.settings()
        match name:
            case "git":
                result = await check_git(require_identity=bool(settings.repo_dir) or not self._startup.dev)
            case "claude":
                result = await check_claude()
            case "repo":
                result = await check_repo(self.effective_repo_dir(), settings.main_branch)
            case _:
                raise DomainError("不支持检查这一项")
        self._checks = current.model_copy(update={name: result})
        return result

    # ------------------------------------------------------------ 写

    async def save(
        self, new: AppSettings, *, jenkins_token: str | None = None, clear_jenkins_token: bool = False
    ) -> AppSettings:
        """校验并保存设置。Jenkins Token 写入系统钥匙串(不进业务库)。保存后重新检查。"""
        new = new.model_copy(update={k: v.strip() for k, v in new.model_dump().items() if isinstance(v, str)})
        validate_settings(new)
        self._repo.save_app_settings(new)
        if clear_jenkins_token:
            self._secrets.delete(JENKINS_TOKEN)
            self._has_token = False
        elif jenkins_token:
            self._secrets.set(JENKINS_TOKEN, jenkins_token)
            self._has_token = True
        await self.refresh()
        return new

    async def clone(self, remote: str, branch: str) -> CheckResult:
        """把项目克隆成 FixMate 专用的仓库,成功后把它记为工作仓库。用的是用户自己的 Git 凭据。"""
        remote, branch = remote.strip(), branch.strip()
        validate_remote(remote)
        if not _BRANCH.fullmatch(branch):
            raise DomainError("主分支名不合法")
        target = self._startup.data_dir / "repo"
        if target.exists() and any(target.iterdir()):
            raise DomainError(
                f"{target} 已经有内容了。请先确认它是不是你要用的专用克隆(可以直接指定它),或手动清理后再克隆。"
            )
        target.parent.mkdir(parents=True, exist_ok=True)

        try:
            # `--` 把后面的内容都当作位置参数,防止远端地址被当成命令选项
            result = await run(
                ["git", "clone", "--branch", branch, "--", remote, str(target)], timeout=CLONE_TIMEOUT_SECONDS
            )
        except CommandTimeout as e:
            shutil.rmtree(target, ignore_errors=True)
            raise DomainError("克隆超时。仓库可能很大,请检查网络后重试。") from e
        if not result.ok:
            shutil.rmtree(target, ignore_errors=True)  # 不留下半个克隆
            raise DomainError(f"克隆失败:{result.err.strip()[:300]}。请检查地址、网络和 Git 凭据(SSH 密钥或凭据助手)。")

        updated = self.settings().model_copy(
            update={"repo_remote": remote, "repo_dir": str(target), "main_branch": branch}
        )
        self._repo.save_app_settings(updated)
        await self.refresh()
        return (await self.checks()).repo

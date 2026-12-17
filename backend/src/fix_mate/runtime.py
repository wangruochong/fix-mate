"""运行时:装配引擎,并且能在设置改变后重新装配。

后端启动时不一定能马上工作:第一次用时还没有配置项目,专属工作仓库要准备(可能要几分钟),
Claude Code 可能还没登录。所以服务本身(接口、事件流、
设置)始终在线,而**引擎**(调度器、AI 执行器、轮询器)是可选的:

    检查通过且工作仓库就绪 ──▶ 引擎运行中,可以处理缺陷
    否则              ──▶ 没有引擎,工作类的接口返回 503「请先完成首次设置」

用户在界面里保存设置后,如果影响引擎(仓库、改代码方式、同步间隔等),这里会**重新装配**:
让正在处理的缺陷安全地暂停并保存进度,停掉旧引擎,按新设置建一个新的,再让调度自动恢复。
"""

import asyncio
import contextlib
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass

from fix_mate.adapters.claude import ClaudeChoices, ClaudeCodeFixer
from fix_mate.adapters.code_checks import CoffeeChecker
from fix_mate.adapters.desktop_notify import DesktopNotifier
from fix_mate.adapters.fakes import DevFakes, FakeCodeFixer, FakeFeishu, FakeJenkins
from fix_mate.adapters.feishu import FeishuProject
from fix_mate.adapters.git import GitWorkspace, fixmate_author
from fix_mate.adapters.jenkins import JenkinsClient
from fix_mate.adapters.notifier_app import ensure_app
from fix_mate.adapters.review import ReviewOpener
from fix_mate.adapters.sandbox import SANDBOX_IDENTITY
from fix_mate.adapters.secrets import JENKINS_TOKEN, KeychainSecrets, MemorySecrets, SecretStore
from fix_mate.adapters.shell import run
from fix_mate.clock import Clock
from fix_mate.config import Settings
from fix_mate.domain.models import Defect
from fix_mate.domain.settings import AppSettings, SetupState, SyncStatus
from fix_mate.engine.accepter import GraphAccepter
from fix_mate.engine.checkpoints import open_checkpointer, reset_checkpoints
from fix_mate.engine.external import CodeFixer, NoteView
from fix_mate.engine.ports import Accepter, Runner
from fix_mate.engine.runner import GraphRunner
from fix_mate.engine.stub import StubExecutor
from fix_mate.seed import seed_creators
from fix_mate.services.asker import Asker
from fix_mate.services.attachments import AttachmentStore
from fix_mate.services.commands import Commands
from fix_mate.services.devtools import DevTools
from fix_mate.services.errors import DomainError
from fix_mate.services.events import EventBus
from fix_mate.services.notifier import Notifier
from fix_mate.services.poller import FeishuPoller
from fix_mate.services.preaccept import PreAccept
from fix_mate.services.presence import Presence
from fix_mate.services.recorder import Recorder
from fix_mate.services.scheduler import Scheduler
from fix_mate.services.setup import SetupService
from fix_mate.services.staleness import Staleness
from fix_mate.services.workspace import WorkspaceManager
from fix_mate.store.repository import Repository, RepositoryAcceptProgress, RepositorySessions

log = logging.getLogger(__name__)

#: 这些设置保存后不需要重新装配引擎:通知偏好、自动处理和 @ 创建人的开关(调度和提问时现读),
#: 每次打包时才读取的 Jenkins 设置(见 adapters/jenkins.py),以及每次调用 Claude 时才读取的模型和强度
#: (见 adapters/claude.py 的 `choices`:改了不用重新装配引擎,进行中的 AI 处理也不会被打断,下一次调用就用新的)
_NO_RELOAD_FIELDS = {
    "claude_assess_model",
    "claude_assess_effort",
    "claude_fix_model",
    "claude_fix_effort",
    "notify_new_defect",
    "system_notify",
    "auto_process",
    "auto_daily_limit",
    "auto_daily_budget",
    "ask_creator",
    "jenkins_url",
    "jenkins_user",
    "jenkins_projects",
    "diff_tool",
    "editor_app",
}
#: 这些设置保存后要让调度重新决策一次:额度调大、自动处理打开,留在队列里的缺陷应该马上开始
_SCHEDULING_FIELDS = {"auto_process", "auto_daily_limit", "auto_daily_budget"}
#: 这些缺陷状态说明旧仓库里还有进行中的工作(分支、临时提交),此时不能换仓库
_IN_FLIGHT_STATES = ("analyzing", "waiting_reply", "paused", "review")


def _holds_work(defect: Defect) -> bool:
    """这个缺陷在专属仓库里是不是有会丢的工作(改了一半的代码、待审核的修复)。
    只做完判断、在等补充信息或转给你的缺陷(没有步骤、没有修复)没有,换项目或主分支不会让它们丢东西。"""
    if defect.state not in _IN_FLIGHT_STATES:
        return False
    if defect.state in ("analyzing", "review"):
        return True
    return defect.step is not None or defect.fix is not None


class ServiceNotReady(DomainError):
    """引擎还没有运行:首次设置没有完成,或者正在应用新的设置。"""

    status_code = 503


@dataclass
class Overrides:
    """测试用:直接指定执行器,跳过首次设置的检查。"""

    runner: Runner | None = None
    accepter: Accepter | None = None
    secrets: SecretStore | None = None
    #: 测试用:指定桌面通知(通常是假的)。不指定时,开发模式和测试(直接指定了执行器)不发,其它模式用真实的
    desktop: DesktopNotifier | None = None


@dataclass
class Engine:
    """一次装配出来的引擎。重新装配时整体换掉。"""

    scheduler: Scheduler
    commands: Commands
    poller: FeishuPoller | None
    stack: AsyncExitStack
    #: 信息不足时 @ 创建人并等待。没有飞书可用(测试里直接指定了执行器)时为空
    asker: Asker | None = None
    #: 开发模式的调试操作
    dev: DevTools | None = None

    async def stop(self) -> None:
        if self.poller:
            await self.poller.stop()
        await self.commands.shutdown()
        await self.scheduler.stop()  # 让正在处理的缺陷保存进度
        await self.stack.aclose()


class Runtime:
    def __init__(
        self,
        startup: Settings,
        repo: Repository,
        bus: EventBus,
        clock: Clock,
        overrides: Overrides | None = None,
    ):
        self._startup = startup
        self._repo = repo
        self._bus = bus
        self._clock = clock
        #: 页面报告的现状(有没有人在看、浏览器能不能发通知);引擎重新装配时不丢
        self.presence = Presence(clock)
        #: 补充信息的图片文件。命令层存取,AI 引擎读路径
        self._attachments = AttachmentStore(startup.data_dir / "attachments")
        #: 事件日志的写入口。调度器和设置状态共用同一个,引擎重新装配也不丢
        self.recorder = Recorder(repo, clock)
        self._overrides = overrides or Overrides()
        self._reload_lock = asyncio.Lock()
        self._prepare_task: asyncio.Task | None = None
        self.workspace = WorkspaceManager(startup.data_dir, on_change=bus.changed)
        self.engine: Engine | None = None
        # 开发模式下的假飞书和假 Jenkins:重新装配时保持同一份,收件箱里的缺陷和注入的故障不丢
        self._dev_jenkins = FakeJenkins(delay=1.0 / startup.stub_speed)
        # 联调开关:真实模式下只把 Jenkins 换成假的,版本号 999001、999002…,一眼能看出不是真包
        self._fake_jenkins = FakeJenkins(delay=1.0 / startup.stub_speed, version="999{n:03d}", first=1)
        self._dev_feishu = FakeFeishu(clock=clock)
        self._dev_feishu.users.update(seed_creators())  # 演示数据里缺陷的创建人,假飞书要认识
        #: 当前引擎用的假改代码(开发模式调试用:让它出错)。真实 Claude 或模拟执行器时为空
        self._fake_fixer: FakeCodeFixer | None = None
        self.dev_fakes = DevFakes(self._dev_jenkins, self._dev_feishu, repo)
        self.feishu = self._new_feishu()

        self._secrets = self._overrides.secrets or (MemorySecrets() if startup.dev else KeychainSecrets())
        self.setup = SetupService(
            repo,
            self._secrets,
            startup,
            self.workspace,
            sync_status=self.sync_status,
            engine_running=lambda: self.engine is not None,
            feishu=self.feishu,
            recorder=self.recorder,
        )

    def _new_feishu(self) -> FeishuProject:
        # 项目名取自设置里的 Jenkins 项目:缺陷属于哪个项目,要和打包用哪个 job 对得上
        return FeishuProject(
            space=lambda: self.setup.settings().feishu_space,
            projects=lambda: [p.key for p in self.setup.settings().jenkins_projects],
            media_dir=self._startup.data_dir / "feishu-media",  # 飞书里的图片下载到这里,AI 只读
        )

    # ------------------------------------------------------------ 生命周期

    async def start(self) -> None:
        """启动服务。工作仓库在后台准备,准备好后自动启动引擎,不阻塞后端启动。"""
        if self._overrides.runner is not None:  # 测试直接指定了执行器,不需要准备工作仓库
            await self.reload()
        else:
            self._start_preparing()

    async def wait_prepared(self) -> None:
        """等后台准备(以及随后的引擎启动)结束。测试用。"""
        task = self._prepare_task
        if task is not None:
            await asyncio.shield(task)

    async def reload(self) -> None:
        """按最新的设置重新装配引擎。进行中的缺陷会先安全地暂停,装配好后由调度自动恢复。"""
        async with self._reload_lock:
            await self._stop_engine()
            if await self._ready():
                self.engine = await self._build_engine()

    async def stop(self) -> None:
        await self._cancel_preparing()
        async with self._reload_lock:
            await self._stop_engine()

    async def reprepare_workspace(self) -> SetupState:
        """重新准备工作仓库(失败后重试,或想重新整理时)。"""
        self._guard_in_flight("重新准备工作仓库")
        await self._cancel_preparing()
        async with self._reload_lock:
            await self._stop_engine()
        self._start_preparing()
        return await self.setup.state()

    async def _stop_engine(self) -> None:
        engine, self.engine = self.engine, None  # 先置空:重新装配期间进来的请求得到 503,而不是用到一半停掉的引擎
        if engine:
            await engine.stop()

    async def _ready(self) -> bool:
        if self._overrides.runner is not None:  # 测试直接指定了执行器,不需要首次设置
            return True
        checks = await self.setup.refresh()
        return SetupService.is_ready(checks, self.setup.settings(), self.workspace.state())

    # ------------------------------------------------------------ 准备工作仓库

    def _start_preparing(self) -> None:
        self._prepare_task = asyncio.create_task(self._prepare_and_start())

    async def _cancel_preparing(self) -> None:
        task, self._prepare_task = self._prepare_task, None
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _prepare_and_start(self) -> None:
        """准备专属工作仓库,成功后启动引擎。出错的原因都在工作仓库状态里,界面上看得到。"""
        try:
            settings = self.setup.settings()
            await self.workspace.prepare(
                self.setup.project_dir(),
                settings.main_branch,
                allow_reset=not self._repo.unfinished_accepts(),  # 有没做完的接受流程,不整理,免得丢掉还没推送的修复
                local_identity=SANDBOX_IDENTITY if self.setup.uses_sandbox() else None,
            )
            await self.setup.refresh()
            async with self._reload_lock:
                await self._stop_engine()
                if await self._ready():
                    self.engine = await self._build_engine()
            self._bus.changed()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("准备工作仓库或启动引擎失败")
            self._bus.changed()

    # ------------------------------------------------------------ 装配引擎

    def _desktop_notifier(self) -> DesktopNotifier | None:
        """没有页面连着时的系统通知。开发模式(演示数据)和测试里不发,免得弹出真实的通知。"""
        if self._overrides.desktop is not None:
            return self._overrides.desktop
        if self._startup.dev or self._overrides.runner is not None:
            return None
        return DesktopNotifier(
            f"http://127.0.0.1:{self._startup.port}", helper=lambda: ensure_app(self._startup.data_dir)
        )

    async def _build_engine(self) -> Engine:
        settings = self.setup.settings()
        notifier = Notifier(
            self._repo,
            self._bus,
            self._clock,
            preferences=self.setup.settings,
            desktop=self._desktop_notifier(),
            presence=self.presence,
        )
        stack = AsyncExitStack()
        stub = StubExecutor(speed=self._startup.stub_speed)  # 没有换成真实引擎的部分,用定时器模拟
        ov = self._overrides
        runner, accepter, feishu = ov.runner, ov.accepter, None
        workspace: GitWorkspace | None = None
        self._reviewer = None  # 真实引擎装配时才有:假的引擎没有真实的专属仓库可打开
        self._preaccept = None  # 同上:接受前阶段要真实的 git 和改代码的 AI
        self._fake_fixer = None

        if runner is None and self._startup.engine == "graph":
            try:
                runner, graph_accepter, feishu, workspace = await self._build_graph_engine(settings, stack)
            except BaseException:
                await stack.aclose()
                raise
            accepter = accepter or graph_accepter

        scheduler = Scheduler(
            self._repo,
            runner or stub,
            self._bus,
            notifier,
            self._clock,
            recorder=self.recorder,
            settings=self.setup.settings,
        )
        # 方案可能过期要读 git,只有真实的 git 工作区才有
        staleness = Staleness(self._repo, workspace, self._bus, self._clock, scheduler.lock) if workspace else None
        scheduler.staleness = staleness
        # 信息不足时 @ 创建人要用飞书。开发模式没有真实飞书时用假的,这样调试面板的「信息不足」「对方回复」也能用
        ask_feishu = feishu or (self._dev_feishu if self._startup.dev else None)
        asker = Asker(self._repo, scheduler, ask_feishu, notifier, self._bus, self._clock) if ask_feishu else None
        commands = Commands(
            self._repo,
            scheduler,
            accepter or stub,
            self._bus,
            notifier,
            self._clock,
            feishu,
            self._reviewer,
            asker,
            staleness,
            self._attachments,
            preaccept=self._preaccept,
        )
        await scheduler.start()
        await commands.recover_accepts()
        if staleness is not None:
            try:
                await staleness.refresh()  # 重启期间 main 可能动过(不取远端,定时醒来时会取)
            except Exception:
                log.exception("启动时重算方案是否过期失败")

        poller = None
        if feishu is not None:
            poller = FeishuPoller(
                feishu,
                commands,
                settings.poll_seconds,
                notifier=notifier,
                on_status_change=self._bus.changed,
                clock=self._clock,
                asker=asker,
            )
            poller.start()
        dev = None
        if self._startup.dev and asker is not None:
            dev = DevTools(self._repo, scheduler, asker, self._dev_feishu, self._clock, self._fake_fixer, workspace)
            await dev.materialize_demo_fixes()  # 演示数据里编造的修复提交,补成沙盒仓库里真实存在的
            commands.after_seed = dev.materialize_demo_fixes  # 重置演示数据后也要补
        return Engine(scheduler, commands, poller, stack, asker, dev)

    async def _build_graph_engine(
        self, settings: AppSettings, stack: AsyncExitStack
    ) -> tuple[GraphRunner, GraphAccepter, FakeFeishu | FeishuProject, GitWorkspace]:
        """装配真正的 AI 引擎:修复(git 工作区 + 改代码 + LangGraph 检查点)和接受(git + Jenkins + 飞书)。"""
        checkpoints = self._startup.data_dir / "checkpoints.db"
        if self._repo.take_checkpoint_reset():  # 业务库刚清空重来过:检查点里的旧进度对应的缺陷已经不存在了
            reset_checkpoints(checkpoints)
        saver = await stack.enter_async_context(open_checkpointer(checkpoints))
        paths = self.workspace.paths()
        if paths is None:
            raise RuntimeError("工作仓库还没有准备好")
        repo_dir = paths.repo
        # FixMate 产生的每个提交(修复分支上的、暂停时的临时提交、接受时放进主分支的)的作者:`用户名-fixmate`。
        # 开发沙盒用固定的身份,不取本机的 git 配置
        author = None if self.setup.uses_sandbox() else fixmate_author(await self._git_user_name())
        workspace = GitWorkspace(
            repo_dir,
            paths.worktrees,
            main_branch=settings.main_branch,
            author=author,
            review_dir=paths.review,
            assess_dir=paths.assess,
        )  # 修复和接受共用

        self._reviewer = ReviewOpener(workspace, self.setup.settings)  # 审核时跳转到外部 git 客户端

        def load_defect(defect_id: str) -> Defect:
            defect = self._repo.get_defect(defect_id)
            if defect is None:
                raise LookupError(f"缺陷不存在:{defect_id}")
            return defect

        # 开发模式用假的 Jenkins 和飞书;其它模式用真实的(设置每次使用时才读取)。
        # 联调开关 FIXMATE_FAKE_JENKINS=1 只替换 Jenkins:不打真包,其它仍是真实的
        if self._startup.dev:
            jenkins, feishu = self._dev_jenkins, self._dev_feishu
        else:
            if self._startup.fake_jenkins:
                log.warning("FIXMATE_FAKE_JENKINS 已开启:接受时不会触发真实的 Jenkins 打包,版本号是假的")
                jenkins = self._fake_jenkins
            else:
                jenkins = JenkinsClient(settings=self.setup.settings, token=lambda: self._secrets.get(JENKINS_TOKEN))
            feishu = self.feishu
        fixer = self._build_fixer(settings)
        self._fake_fixer = fixer if isinstance(fixer, FakeCodeFixer) else None
        checker = CoffeeChecker(self._startup.data_dir / "tools")  # 改完代码后的轻量检查(coffee 语法等)
        runner = GraphRunner(
            fixer=fixer,
            workspace=workspace,
            sessions=RepositorySessions(self._repo),
            checkpointer=saver,
            load_defect=load_defect,
            repo_dir=repo_dir,
            fetch_comments=feishu.fetch_comments,  # AI 处理缺陷时实时读取飞书上的评论
            note_views=self._note_views,  # 处理人的补充(文字和图片路径)也交给 AI
            source_media=lambda defect: feishu.fetch_media(defect.id),  # 飞书里的图片(下载到本机)和视频名
            checker=checker,
        )

        accepter = GraphAccepter(
            workspace=workspace,
            jenkins=jenkins,
            feishu=feishu,
            progress=RepositoryAcceptProgress(self._repo),
            # 演示模式把每一步拉长一点,才看得到步骤切换(演示速度 0.1 时约 1.2 秒);真实模式不停
            step_delay=0.12 / self._startup.stub_speed if self._startup.dev else 0.0,
        )
        # 接受前阶段:点接受后先拉最新 main,冲突转人工,有相关改动时让 AI 在最新代码上核对方案
        self._preaccept = PreAccept(
            repo=self._repo,
            workspace=workspace,
            fixer=fixer,
            sessions=RepositorySessions(self._repo),
            on_cost=lambda defect_id, usd: self._scheduler_add_cost(defect_id, usd),
            checker=checker,
        )
        return runner, accepter, feishu, workspace

    def _scheduler_add_cost(self, defect_id: str, usd: float) -> None:
        """接受前核对花的钱记到缺陷上。调度器在引擎装配完成后才有,调用时(接受时)一定已经有了。"""
        if self.engine is not None:
            self.engine.scheduler.add_cost(defect_id, usd)

    def _note_views(self, defect: Defect) -> list[NoteView]:
        """缺陷上的补充 → 交给 AI 的样子:图片换成本机文件的绝对路径(文件已被删掉的不带)。"""
        return [
            NoteView(text=n.text, image_paths=tuple(self._attachments.paths(defect.id, n.id)), at=n.created_at)
            for n in defect.notes
        ]

    @staticmethod
    async def _git_user_name() -> str:
        result = await run(["git", "config", "--get", "user.name"])
        return result.out.strip() if result.ok else ""

    def _claude_choices(self) -> ClaudeChoices:
        """每次调用 Claude 时现读设置里选的模型和强度。"""
        s = self.setup.settings()
        return ClaudeChoices(
            assess_model=s.claude_assess_model or None,
            assess_effort=s.claude_assess_effort or None,
            fix_model=s.claude_fix_model or None,
            fix_effort=s.claude_fix_effort or None,
        )

    def _build_fixer(self, settings: AppSettings) -> CodeFixer:
        if settings.fixer == "fake":
            return FakeCodeFixer(speed=self._startup.stub_speed)
        return ClaudeCodeFixer(
            choices=self._claude_choices,
            assess_budget_usd=settings.claude_assess_budget,
            fix_budget_usd=settings.claude_fix_budget,
            timeout_seconds=settings.claude_timeout,
        )

    # ------------------------------------------------------------ 给接口用的入口

    def commands(self) -> Commands:
        if self.engine is None:
            raise ServiceNotReady("请先完成首次设置(或者设置正在应用中,请稍后重试)。")
        return self.engine.commands

    @property
    def is_dev(self) -> bool:
        return self._startup.dev

    def dev_tools(self) -> DevTools:
        """开发调试操作(仅开发模式)。"""
        self.commands()  # 引擎没有运行就是 503
        assert self.engine is not None
        if self.engine.dev is None:
            raise DomainError("当前模式不支持这个调试操作")
        return self.engine.dev

    def sync_status(self) -> SyncStatus:
        if self.engine and self.engine.poller:
            return self.engine.poller.status()
        return SyncStatus(connected=False)

    async def state(self) -> SetupState:
        return await self.setup.state()

    async def save_settings(
        self, new: AppSettings, *, jenkins_token: str | None = None, clear_jenkins_token: bool = False
    ) -> SetupState:
        old = self.setup.settings()
        project_changed = (old.project_dir, old.main_branch) != (new.project_dir.strip(), new.main_branch.strip())
        reloaded = False
        if project_changed:
            self._guard_repository_change()
        saved = await self.setup.save(new, jenkins_token=jenkins_token, clear_jenkins_token=clear_jenkins_token)
        changed = {k for k, v in saved.model_dump().items() if v != old.model_dump()[k]}
        if project_changed:
            await self._cancel_preparing()
            async with self._reload_lock:
                await self._stop_engine()  # 旧项目的引擎先停掉,新项目准备好后再启动
            self._start_preparing()
        else:
            needs_reload = (self.engine is None and self.workspace.state().status == "ready") or (
                self.engine is not None and bool(changed - _NO_RELOAD_FIELDS)
            )
            if needs_reload:
                await self.reload()
                reloaded = True
            elif self.engine is not None and changed & _SCHEDULING_FIELDS:
                await self.engine.commands.reconcile()
        state = await self.setup.state()
        state.reloaded = reloaded  # 前端据此提示「AI 已用新设置重新准备」,不用自己重复一份哪些设置会重装的清单
        return state

    async def sync_now(self) -> int:
        if self.engine is None or self.engine.poller is None:
            raise DomainError("飞书还没有接入,没有可同步的内容。")
        return await self.engine.poller.sync_now()

    async def next_day(self) -> None:
        """开发模式:把时钟拨到明天,然后让调度重新决策(今天的额度清零,因额度用完留在队列里的缺陷继续处理)。"""
        advance = getattr(self._clock, "advance_days", None)
        if advance is None:
            raise DomainError("当前时钟不能拨动")
        advance(1)
        await self.commands().reconcile()
        self._bus.changed()

    def _guard_repository_change(self) -> None:
        """换项目时,旧工作仓库里进行中的缺陷(分支、临时提交)会失联,所以有进行中的工作就不允许换。"""
        self._guard_in_flight("更换项目")

    def _guard_in_flight(self, action: str) -> None:
        if self.engine is None:
            return  # 引擎没有在运行过(比如首次设置),没有什么会失联
        busy = [d for d in self._repo.all_defects() if _holds_work(d)]
        if busy:
            raise DomainError(
                f"还有 {len(busy)} 个缺陷在专属仓库里有进行中的修改({'、'.join(d.id for d in busy[:5])}"
                f"{' 等' if len(busy) > 5 else ''}:处理中、待审核,或暂停在半路)。"
                f"请先处理完它们再{action},否则它们在工作仓库里的修改会找不到。"
            )

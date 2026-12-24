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
from collections.abc import Callable
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass
from uuid import uuid4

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
from fix_mate.adapters.secrets import KeychainSecrets, MemorySecrets, SecretStore
from fix_mate.adapters.shell import run
from fix_mate.clock import Clock
from fix_mate.config import Settings
from fix_mate.domain.models import Defect, WorkTarget
from fix_mate.domain.settings import AppSettings, GitProject, SetupState, SyncStatus, WorkspaceState
from fix_mate.engine.accepter import GraphAccepter
from fix_mate.engine.checkpoints import open_checkpointer, reset_checkpoints
from fix_mate.engine.external import CodeFixer, NoteView
from fix_mate.engine.ports import Accepter, Runner
from fix_mate.engine.runner import GraphRunner
from fix_mate.engine.stub import StubExecutor
from fix_mate.seed import seed_creators
from fix_mate.services.asker import Asker
from fix_mate.services.attachments import AttachmentStore
from fix_mate.services.closed_archive import ClosedArchive
from fix_mate.services.commands import Commands
from fix_mate.services.description_images import DescriptionImages
from fix_mate.services.devtools import DevTools
from fix_mate.services.errors import DomainError
from fix_mate.services.events import EventBus
from fix_mate.services.notifier import Notifier
from fix_mate.services.poller import FeishuPoller
from fix_mate.services.preaccept import PreAccept
from fix_mate.services.presence import Presence
from fix_mate.services.projects import ProjectRunner, ProjectRuntime, Projects
from fix_mate.services.recorder import Recorder
from fix_mate.services.scheduler import Scheduler
from fix_mate.services.setup import SetupService
from fix_mate.services.staleness import Staleness
from fix_mate.services.workspace import WorkspaceError, WorkspaceManager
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
    project_factory: Callable[[GitProject, WorkspaceManager], ProjectRuntime] | None = None

    closed_archive: ClosedArchive | None = None

    async def stop(self) -> None:
        if self.closed_archive:
            await self.closed_archive.stop()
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
        self._project_tasks: dict[str, asyncio.Task] = {}
        self._config_lock = asyncio.Lock()
        self.projects = Projects(repo, lambda: self.setup.settings(), startup.data_dir, bus.changed)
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
        self.description_images = DescriptionImages(None if startup.dev else self.feishu)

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
            project_states=self.projects.states,
        )

    def _new_feishu(self) -> FeishuProject:
        return FeishuProject(
            space=lambda: self.setup.settings().feishu_space,
            projects=self._known_projects,
            media_dir=self._startup.data_dir / "feishu-media",  # 飞书里的图片下载到这里,AI 只读
        )

    def _known_projects(self) -> list[str]:
        s = self.setup.settings()
        return [p.name for p in s.projects] if self._uses_projects(s) else [p.key for p in s.jenkins_projects]

    def _uses_projects(self, settings: AppSettings) -> bool:
        return self._startup.multi_project_only or bool(settings.projects)

    # ------------------------------------------------------------ 生命周期

    async def start(self) -> None:
        """启动服务。工作仓库在后台准备,准备好后自动启动引擎,不阻塞后端启动。"""
        if self._overrides.runner is not None:  # 测试直接指定了执行器,不需要准备工作仓库
            await self.reload()
        else:
            settings = self.setup.settings()
            if self._uses_projects(settings):
                self._start_projects(settings.projects)
            else:
                self._start_preparing()

    async def wait_prepared(self) -> None:
        """等后台准备(以及随后的引擎启动)结束。测试用。"""
        task = self._prepare_task
        if task is not None:
            await asyncio.shield(task)
        if self._project_tasks:
            await asyncio.gather(*(asyncio.shield(t) for t in self._project_tasks.values()))

    async def reload(self) -> None:
        """按最新的设置重新装配引擎。进行中的缺陷会先安全地暂停,装配好后由调度自动恢复。"""
        async with self._reload_lock:
            await self._stop_engine()
            if await self._ready():
                self.engine = await self._build_engine()

    async def stop(self) -> None:
        tasks = list(self._project_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._cancel_preparing()
        async with self._reload_lock:
            await self._stop_engine()

    async def reprepare_workspace(self, project_id: str | None = None) -> SetupState:
        """重新准备工作仓库(失败后重试,或想重新整理时)。"""
        if self._uses_projects(self.setup.settings()):
            async with self._config_lock:
                project = next((p for p in self.setup.settings().projects if p.id == project_id), None)
                if project is None:
                    raise DomainError("请选择需要重新准备的项目。")
                assert project.id is not None
                if project.id not in self._project_tasks:
                    scheduler = self.engine.scheduler if self.engine else None
                    async with scheduler.lock if scheduler else nullcontext():
                        manager = self.projects.manager(project.id)
                        if manager and manager.state().status == "ready":
                            self._guard_project_change({project.id})
                        # 失败的工作区可以原地重试;_prepare_project 会按绑定查找原副本且不整理。
                        self.projects.drop(project.id)
                        self._start_projects([project])
            return await self.setup.state()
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
        settings = self.setup.settings()
        workspace = self.workspace.state()
        if self._uses_projects(settings):
            workspace = next(
                (p.workspace for p in self.projects.states() if p.workspace.status == "ready"),
                WorkspaceState(status="uninitialized", detail="没有就绪的项目"),
            )
        return SetupService.is_ready(checks, settings, workspace)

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

    def _start_projects(self, projects: list[GitProject]) -> None:
        for project in projects:
            assert project.id is not None
            manager = self.projects.preparing(project.id)
            self._project_tasks[project.id] = asyncio.create_task(self._prepare_project(project, manager))

    async def _prepare_project(self, project: GitProject, manager: WorkspaceManager) -> None:
        project_id = project.id
        assert project_id is not None
        refs = self._project_bindings(project_id)

        def check_target(remote: str) -> None:
            target = self.projects.target(project, remote)
            if any(t != target for _, t in refs):
                raise WorkspaceError("这个项目的远端或分支和未完成工作的目标不同。请恢复原配置,不会覆盖原工作区。")
            self.projects.claim(project, remote)

        try:
            state = await manager.prepare(
                project.project_dir,
                project.main_branch,
                allow_reset=False,
                require_existing=bool(refs),
                check_target=check_target,
                local_identity=SANDBOX_IDENTITY if self._startup.dev else None,
            )
            if state.status == "ready":
                async with self._reload_lock:
                    if self.engine is None:
                        if await self._ready():
                            self.engine = await self._build_engine()
                    elif self.engine.project_factory is not None and project_id not in self.projects.runtimes:
                        async with self.engine.scheduler.lock:
                            self.projects.runtimes[project_id] = self.engine.project_factory(project, manager)
                            await self.engine.scheduler.reconcile()
            elif self.engine is not None:
                await self.engine.commands.reconcile()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("准备项目 %s 的工作仓库失败", project.name)
            manager.failed("无法准备项目工作仓库,请查看日志后重试。")
        finally:
            self._project_tasks.pop(project_id, None)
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
        multi = self._uses_projects(settings)
        project_factory = None

        if runner is None and self._startup.engine == "graph":
            try:
                if multi:
                    project_factory, feishu = await self._project_engine_factory(settings, stack)
                    self.projects.runtimes.clear()
                    for p in settings.projects:
                        manager = self.projects.manager(p.id) if p.id else None
                        if manager and manager.paths() is not None:
                            assert p.id is not None
                            self.projects.runtimes[p.id] = project_factory(p, manager)
                    runner, graph_accepter = ProjectRunner(self.projects), stub
                else:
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
        if project_factory:
            scheduler.projects = self.projects
            staleness = Staleness(
                self._repo,
                lambda defect_id: self.projects.for_defect(defect_id).workspace,
                self._bus,
                self._clock,
                scheduler.lock,
            )
        else:
            staleness = Staleness(self._repo, workspace, self._bus, self._clock, scheduler.lock) if workspace else None
        scheduler.staleness = staleness
        # 信息不足时 @ 创建人要用飞书。开发模式没有真实飞书时用假的,这样调试面板的「信息不足」「对方回复」也能用
        ask_feishu = feishu or (self._dev_feishu if self._startup.dev else None)
        asker = Asker(self._repo, scheduler, ask_feishu, notifier, self._bus, self._clock) if ask_feishu else None

        async def preserve_rejected(defect_id: str, completion_id: int) -> None:
            target = self._repo.get_work_target(defect_id)
            git = self.projects.bound(target).workspace if target is not None else workspace
            if git is not None:
                await git.preserve_rejected_branch(defect_id, completion_id)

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
            projects=scheduler.projects,
            require_jenkins_job=not (self._startup.dev or self._startup.fake_jenkins),
            archive_space=lambda: self.setup.settings().feishu_space,
            preserve_rejected=preserve_rejected,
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
        archive = None
        if feishu is not None and multi:  # 多项目数据目录禁止有记录后切换飞书空间
            archive = ClosedArchive(
                self._repo, scheduler, feishu, self._bus, self._clock,
                lambda: self.setup.settings().feishu_space, commands.is_accepting,
                self._startup.data_dir / "feishu-media", preview_busy=self.description_images.busy,
                forget_preview=self.description_images.forget,
            )  # fmt: skip
            archive.start()
        return Engine(scheduler, commands, poller, stack, asker, dev, project_factory, archive)

    async def _build_graph_engine(
        self, settings: AppSettings, stack: AsyncExitStack
    ) -> tuple[Runner, Accepter, FakeFeishu | FeishuProject, GitWorkspace]:
        """装配真正的 AI 引擎:修复(git 工作区 + 改代码 + LangGraph 检查点)和接受(git + Jenkins + 飞书)。"""
        factory, feishu = await self._project_engine_factory(settings, stack)
        entry = factory(None, self.workspace)
        self._reviewer, self._preaccept = entry.reviewer, entry.preaccept
        return entry.runner, entry.accepter, feishu, entry.workspace

    async def _project_engine_factory(self, settings: AppSettings, stack: AsyncExitStack):
        """同一引擎共用检查点、集成和 AI 客户端;每个项目单独装配 Git 操作。"""
        checkpoints = self._startup.data_dir / "checkpoints.db"
        if self._repo.take_checkpoint_reset():
            reset_checkpoints(checkpoints)
        saver = await stack.enter_async_context(open_checkpointer(checkpoints))
        # FixMate 产生的每个提交(修复分支上的、暂停时的临时提交、接受时放进主分支的)的作者:`用户名-fixmate`。
        # 开发沙盒用固定的身份,不取本机的 git 配置
        author = None if self.setup.uses_sandbox() else fixmate_author(await self._git_user_name())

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
                jenkins = JenkinsClient(settings=self.setup.settings, token=self.setup.jenkins_token)
            feishu = self.feishu
        fixer = self._build_fixer(settings)
        self._fake_fixer = fixer if isinstance(fixer, FakeCodeFixer) else None
        checker = CoffeeChecker(self._startup.data_dir / "tools")  # 改完代码后的轻量检查(coffee 语法等)

        def build(project: GitProject | None, manager: WorkspaceManager) -> ProjectRuntime:
            paths = manager.paths()
            if paths is None:
                raise RuntimeError("工作仓库还没有准备好")
            branch = project.main_branch if project else settings.main_branch
            target = self.projects.target(project, manager.remote_key or "") if project else None
            workspace = GitWorkspace(
                paths.repo, paths.worktrees, main_branch=branch, author=author,
                review_dir=paths.review, assess_dir=paths.assess,
                expected_remote=target.remote_key if target else None,
            )  # fmt: skip

            async def before_push(defect_id: str) -> None:
                assert target is not None
                if self._repo.get_work_target(defect_id) != target:
                    raise DomainError("原发布工作区已经不可用,不会推送。")
                latest = await feishu.fetch_one(defect_id)
                if latest is None or latest.project != target.project_name:
                    raise DomainError("飞书缺陷已不在原项目待处理中,不会推送到原分支。")
                record = self._repo.get_accept_record(defect_id)
                if record.picked_commit is None:
                    raise DomainError("没有记下本次合入的提交,不会推送。")
                await workspace.verify_picked_commit(record.picked_commit)

            runner = GraphRunner(
                fixer=fixer, workspace=workspace, sessions=RepositorySessions(self._repo), checkpointer=saver,
                load_defect=load_defect, repo_dir=paths.repo, fetch_comments=feishu.fetch_comments,
                note_views=self._note_views, source_media=lambda defect: feishu.fetch_media(defect.id), checker=checker,
            )  # fmt: skip
            accepter = GraphAccepter(
                workspace=workspace, jenkins=jenkins, feishu=feishu, progress=RepositoryAcceptProgress(self._repo),
                strict_target=project is not None and isinstance(jenkins, JenkinsClient),
                before_push=before_push if project else None,
                step_delay=0.12 / self._startup.stub_speed if self._startup.dev else 0.0,
            )  # fmt: skip
            preaccept = PreAccept(
                repo=self._repo, workspace=workspace, fixer=fixer, sessions=RepositorySessions(self._repo),
                on_cost=self._scheduler_add_cost, checker=checker, keep_main=project is not None,
            )  # fmt: skip
            return ProjectRuntime(
                target, workspace, runner, accepter, ReviewOpener(workspace, self.setup.settings), preaccept
            )

        return build, feishu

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
            sessions=RepositorySessions(self._repo),
            assess_budget_usd=settings.claude_assess_budget,
            fix_budget_usd=settings.claude_fix_budget,
            timeout_seconds=settings.claude_timeout,
        )

    # ------------------------------------------------------------ 给接口用的入口

    def commands(self) -> Commands:
        if self.engine is None:
            raise ServiceNotReady("请先完成首次设置(或者设置正在应用中,请稍后重试)。")
        return self.engine.commands

    def request_closed_archive_scan(self) -> None:
        if self.engine and self.engine.closed_archive:
            self.engine.closed_archive.request_scan()

    def description_image_space(self, defect_id: str) -> str | None:
        target = self._repo.get_work_target(defect_id)
        return target.feishu_space if target is not None else None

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
        async with self._config_lock:
            if self._uses_projects(self.setup.settings()) or new.projects:
                return await self._save_project_settings(new, jenkins_token, clear_jenkins_token)
            return await self._save_legacy_settings(new, jenkins_token, clear_jenkins_token)

    async def _save_legacy_settings(
        self, new: AppSettings, jenkins_token: str | None, clear_jenkins_token: bool
    ) -> SetupState:
        old = self.setup.settings()
        project_changed = (old.project_dir, old.main_branch) != (new.project_dir.strip(), new.main_branch.strip())
        reloaded = False
        if project_changed:
            self._guard_repository_change()
        engine = self.engine
        async with engine.scheduler.lock if engine else nullcontext():
            saved = await self.setup.save(
                new, jenkins_token=jenkins_token, clear_jenkins_token=clear_jenkins_token, refresh=False
            )
            changed = {k for k, v in saved.model_dump().items() if v != old.model_dump()[k]}
            if engine and not project_changed and not (changed - _NO_RELOAD_FIELDS):
                await self._apply_scheduling_settings(engine.scheduler, old, saved, changed)
        await self.setup.refresh()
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
        state = await self.setup.state()
        state.reloaded = reloaded  # 前端据此提示「AI 已用新设置重新准备」,不用自己重复一份哪些设置会重装的清单
        return state

    async def _save_project_settings(
        self, new: AppSettings, jenkins_token: str | None, clear_jenkins_token: bool
    ) -> SetupState:
        old = self.setup.settings()
        switch = not self._uses_projects(old)
        old_projects = {p.id: p for p in old.projects if p.id}
        projects = []
        ids: set[str] = set()
        for p in new.projects:
            if p.id and (p.id not in old_projects or p.id in ids):
                raise DomainError("项目标识已变更,请刷新后再保存。")
            project_id = p.id or uuid4().hex
            ids.add(project_id)
            projects.append(
                GitProject(
                    id=project_id,
                    name=p.name.strip(),
                    project_dir=p.project_dir.strip(),
                    main_branch=p.main_branch.strip(),
                )
            )
        new = new.model_copy(update={"projects": projects, "project_dir": "", "main_branch": "main"})
        mapping = {p.id: p for p in projects}
        changed_ids = {i for i in old_projects if old_projects[i] != mapping.get(i)}
        prepare = [p for p in projects if p.id not in old_projects or p.id in changed_ids]
        async with self._reload_lock:
            scheduler = self.engine.scheduler if self.engine else None
            async with scheduler.lock if scheduler else nullcontext():
                if switch and (self._repo.all_defects() or self._repo.unfinished_accepts()):
                    raise DomainError("已有单仓库演示记录,请用新的演示数据目录配置多项目。")
                self._guard_project_change(changed_ids, replacements=mapping)
                if new.feishu_space.strip() != old.feishu_space and (
                    self._repo.all_defects() or self._repo.unfinished_accepts() or self._project_tasks
                ):
                    raise DomainError("已有缺陷记录,不能更换飞书空间。请使用独立的数据目录。")
                if (
                    self.engine
                    and self.engine.commands.has_active_accepts()
                    and (
                        any(
                            getattr(new, k) != getattr(old, k)
                            for k in (
                                "fixer",
                                "claude_assess_budget",
                                "claude_fix_budget",
                                "claude_timeout",
                                "poll_seconds",
                            )
                        )
                        or jenkins_token
                        or clear_jenkins_token
                        or any(
                            getattr(old, k) != getattr(new, k)
                            for k in ("jenkins_url", "jenkins_user", "jenkins_projects")
                        )
                    )
                ):
                    raise DomainError("还有缺陷正在接受,请等发布完成后再修改会影响引擎或 Jenkins 的配置。")
                saved = await self.setup.save(
                    new, jenkins_token=jenkins_token, clear_jenkins_token=clear_jenkins_token, refresh=False
                )
                for i in changed_ids:
                    self.projects.drop(i)
                self._start_projects(prepare)
                changed = {k for k, v in saved.model_dump().items() if v != old.model_dump()[k]}
                reload_engine = switch or not projects or bool(changed - _NO_RELOAD_FIELDS - {"projects"})
                if scheduler and not reload_engine:
                    await self._apply_scheduling_settings(scheduler, old, saved, changed)
        if switch:
            await self._cancel_preparing()
        await self.setup.refresh()
        any_ready = any(p.workspace.status == "ready" for p in self.projects.states())
        if reload_engine or (self.engine is None and any_ready):
            await self.reload()
        self._bus.changed()
        state = await self.setup.state()
        state.reloaded = reload_engine
        return state

    @staticmethod
    async def _apply_scheduling_settings(
        scheduler: Scheduler, old: AppSettings, saved: AppSettings, changed: set[str]
    ) -> None:
        """持调度锁,使开关变更和队列交接不可分开。"""
        if not old.auto_process and saved.auto_process:
            await scheduler.auto_processing_enabled()
        elif changed & _SCHEDULING_FIELDS:
            await scheduler.reconcile()

    def _project_bindings(self, project_id: str) -> list[tuple[str, WorkTarget]]:
        unfinished = self._repo.unfinished_accepts()
        bindings = {}
        for d in self._repo.all_defects():
            target = self._repo.get_work_target(d.id)
            if target and target.project_id == project_id and d.state != "accepted":
                bindings[d.id] = target
        for defect_id, record in unfinished.items():
            if record.work_target and record.work_target.project_id == project_id:
                bindings[defect_id] = record.work_target
        return list(bindings.items())

    def _guard_project_change(
        self, project_ids: set[str], *, replacements: dict[str | None, GitProject] | None = None
    ) -> None:
        for project_id in project_ids:
            if project_id in self._project_tasks:
                raise DomainError("这个项目正在准备,请稍后再改。")
            refs = self._project_bindings(project_id)
            new = replacements.get(project_id) if replacements else None
            old = next((p for p in self.setup.settings().projects if p.id == project_id), None)
            manager = self.projects.manager(project_id)
            # 源克隆搬家后可以重新选择同一远端的目录;在就绪工作区不动运行中的目标。
            if (
                new
                and old
                and manager
                and manager.state().status == "failed"
                and all(t.project_name == new.name and t.branch == new.main_branch for _, t in refs)
            ):
                continue  # 新目录的 origin 仍需与每条绑定校验,否则准备失败
            if busy := [i for i, _ in refs]:
                raise DomainError(f"项目有未结束的处理或发布({busy[0]}),请先处理完,不会更换其工作仓库。")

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

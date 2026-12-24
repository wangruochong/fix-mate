"""项目归属和实际工作目标是两回事。这里只负责绑定和路由,不另起调度队列。"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fix_mate.adapters.git import GitWorkspace
from fix_mate.adapters.review import ReviewOpener
from fix_mate.domain.models import Defect, WorkTarget
from fix_mate.domain.settings import AppSettings, GitProject, ProjectWorkspaceState, WorkspaceState
from fix_mate.engine.ports import Accepter, Runner, RunObserver, RunRef
from fix_mate.services.errors import DomainError
from fix_mate.services.preaccept import PreAccept
from fix_mate.services.workspace import WorkspaceError, WorkspaceManager
from fix_mate.store.repository import Repository


@dataclass
class ProjectRuntime:
    target: WorkTarget | None
    workspace: GitWorkspace
    runner: Runner
    accepter: Accepter
    reviewer: ReviewOpener
    preaccept: PreAccept


class Projects:
    def __init__(
        self, repo: Repository, settings: Callable[[], AppSettings], data_dir: Path, changed: Callable[[], None]
    ):
        self.repo = repo
        self.settings = settings
        self._data_dir = data_dir
        self._changed = changed
        self._managers: dict[str, WorkspaceManager] = {}
        self._claims: dict[str, tuple[str, str]] = {}  # 项目 ID -> (远端身份, 分支)
        self.runtimes: dict[str, ProjectRuntime] = {}

    def states(self) -> list[ProjectWorkspaceState]:
        return [
            ProjectWorkspaceState(
                id=p.id, name=p.name, main_branch=p.main_branch,
                workspace=self._managers[p.id].state() if p.id in self._managers else
                WorkspaceState(status="uninitialized", detail="还没有准备工作仓库。"),
            )
            for p in self.settings().projects if p.id is not None
        ]  # fmt: skip

    def by_name(self, name: str | None) -> GitProject | None:
        return next((p for p in self.settings().projects if p.name == name), None)

    def drop(self, project_id: str) -> None:
        self._managers.pop(project_id, None)
        self._claims.pop(project_id, None)
        self.runtimes.pop(project_id, None)

    def preparing(self, project_id: str) -> WorkspaceManager:
        manager = self._managers.get(project_id)
        if manager is None:
            manager = self._managers[project_id] = WorkspaceManager(
                self._data_dir, project_id=project_id, on_change=self._changed
            )
        manager.preparing()
        return manager

    def manager(self, project_id: str) -> WorkspaceManager | None:
        return self._managers.get(project_id)

    def claim(self, project: GitProject, remote_key: str) -> None:
        assert project.id is not None
        identity = (remote_key, project.main_branch)
        stable_targets = [self.repo.get_work_target(d.id) for d in self.repo.all_defects() if d.state != "accepted"]
        stable_targets.extend(record.work_target for record in self.repo.unfinished_accepts().values())
        if any(t and t.project_id != project.id and (t.remote_key, t.branch) == identity for t in stable_targets):
            raise WorkspaceError("此远端和主分支已有其它项目绑定的工作,不能重复配置。")
        if identity in (v for k, v in self._claims.items() if k != project.id):
            raise WorkspaceError("已有其它项目使用同一个 Git 远端和主分支。")
        self._claims[project.id] = identity

    def target(self, project: GitProject, remote_key: str) -> WorkTarget:
        assert project.id is not None
        return WorkTarget(
            project_id=project.id, project_name=project.name, branch=project.main_branch,
            remote_key=remote_key, feishu_space=self.settings().feishu_space,
        )  # fmt: skip

    def bound(self, target: WorkTarget) -> ProjectRuntime:
        runtime = self.runtimes.get(target.project_id)
        if runtime is None or runtime.target != target:
            raise DomainError(f"项目「{target.project_name}」原先使用的工作仓库还未就绪,不会换到别的仓库。")
        return runtime

    def issue(self, defect: Defect, *, check_assignment: bool = True) -> str | None:
        target = self.repo.get_work_target(defect.id)
        if check_assignment and target and target.project_name != defect.project:
            return f"飞书所属项目已变更,旧方案基于「{target.project_name}」。请按新项目重新处理。"
        if target:
            try:
                self.bound(target)
            except DomainError as e:
                return e.message
            return None
        if defect.state == "review":
            return "这份方案没有绑定项目工作仓库,请重新处理。"
        return self._unbound_issue(defect)

    def _unbound_issue(self, defect: Defect) -> str | None:
        if defect.skip_reason and not defect.project:
            return defect.skip_reason
        p = self.by_name(defect.project)
        if not p or not p.id:
            return f"缺陷所属项目「{defect.project or '未填写'}」没有匹配的项目设置。"
        if p.id not in self.runtimes:
            manager = self._managers.get(p.id)
            suffix = manager.state().detail if manager else "工作仓库还未准备好"
            return f"项目「{p.name}」暂时无法处理:{suffix}"
        return None

    def preparing_for(self, defect: Defect) -> bool:
        target = self.repo.get_work_target(defect.id)
        p = self.by_name(defect.project)
        project_id = target.project_id if target else p.id if p else None
        manager = self._managers.get(project_id) if project_id else None
        return manager is not None and (
            manager.state().status == "initializing"
            or (manager.state().status == "ready" and project_id not in self.runtimes)
        )

    def bind_for_run(self, defect: Defect) -> None:
        target = self.repo.get_work_target(defect.id)
        if target:
            self.bound(target)
            return
        p = self.by_name(defect.project)
        assert p is not None and p.id is not None
        target = self.runtimes[p.id].target
        assert target is not None
        self.repo.save_work_target(defect.id, target)

    def for_defect(self, defect_id: str) -> ProjectRuntime:
        target = self.repo.get_work_target(defect_id)
        if not target:
            raise DomainError("这个方案没有绑定项目工作仓库,请重新处理。")
        return self.bound(target)

    def publication_target(self, defect: Defect) -> tuple[WorkTarget, str | None]:
        job_target = self.repo.get_accept_record(defect.id).jenkins_target
        target = self.for_defect(defect.id).target
        assert target is not None
        job = (
            job_target.job
            if job_target
            else next((p.job for p in self.settings().jenkins_projects if p.key == target.project_name), None)
        )
        return target, job

    def check_other_release(self, target: WorkTarget, defect_id: str) -> None:
        for other_id, record in self.repo.unfinished_accepts().items():
            if (
                other_id != defect_id
                and record.work_target == target
                and record.done < 4
                and (record.done >= 2 or (record.running is not None and record.running >= 1))
            ):
                raise DomainError(f"项目「{target.project_name}」还有 {other_id} 的推送未完成,请先处理那次接受。")


class ProjectRunner:
    """转发给已绑定的执行器。运行期间暂停一定发到原 runner,不重新读飞书归属。"""

    def __init__(self, projects: Projects):
        self._projects = projects
        self._current: tuple[RunRef, Runner] | None = None

    def start(self, run: RunRef, defect: Defect, resume: bool, observer: RunObserver) -> None:
        runner = self._projects.for_defect(defect.id).runner
        self._current = (run, runner)
        runner.start(run, defect, resume, observer)

    async def pause(self, run: RunRef) -> None:
        current = self._current
        if current and current[0] == run:
            await current[1].pause(run)

    async def discard(self, defect_id: str, *, safe: bool = False) -> None:
        if self._projects.repo.get_work_target(defect_id):
            runner = self._projects.for_defect(defect_id).runner
            if safe:
                await runner.discard(defect_id, safe=True)
            else:
                await runner.discard(defect_id)
            self._projects.repo.delete_work_target(defect_id)

    async def reset(self, defect_id: str) -> bool:
        if not self._projects.repo.get_work_target(defect_id):
            return False
        return await self._projects.for_defect(defect_id).runner.reset(defect_id)

    async def shutdown(self) -> None:
        for project in self._projects.runtimes.values():
            await project.runner.shutdown()

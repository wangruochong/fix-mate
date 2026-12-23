"""接受流程的执行器:驱动接受图,把进度汇报出去,失败时说清楚卡在哪一步。"""

import asyncio
from collections.abc import Awaitable, Callable

from fix_mate.adapters.git import ConflictError, commit_message
from fix_mate.domain.models import AcceptRecord, Defect, JenkinsTarget
from fix_mate.engine.accept_graph import (
    ACCEPT_STEPS,
    NODE_NAMES,
    AcceptNeedsCheck,
    AcceptNodes,
    JenkinsWithTargets,
    PushAction,
    build_accept_graph,
)
from fix_mate.engine.external import AcceptProgressStore, Feishu, Jenkins, Workspace
from fix_mate.engine.ports import PRECHECK_STEP, AcceptFailed, AcceptProgress, AcceptResult, AcceptReviewRequired

_STEP_OF_NODE = {name: index for index, name in enumerate(NODE_NAMES)}
_BUILD_STEP = _STEP_OF_NODE["build_ota"]


class GraphAccepter:
    def __init__(
        self,
        *,
        workspace: Workspace,
        jenkins: Jenkins,
        feishu: Feishu,
        progress: AcceptProgressStore,
        unavailable: Callable[[], str | None] | None = None,
        step_delay: float = 0.0,
        strict_target: bool = False,
        before_push: Callable[[str], Awaitable[None]] | None = None,
    ):
        #: 每完成一步后停一会儿。只有演示模式用:除了打包,其它步骤都是瞬间完成,界面上看不到步骤切换
        self._step_delay = step_delay
        self._workspace = workspace
        self._before_push = before_push
        self._jenkins = jenkins
        self._feishu = feishu
        self._progress = progress
        self._unavailable = unavailable
        self._strict_target = strict_target
        self._graph = build_accept_graph(
            AcceptNodes(workspace=workspace, jenkins=jenkins, feishu=feishu, progress=progress, before_push=before_push)
        )

    async def accept(
        self,
        defect: Defect,
        on_progress: AcceptProgress,
        prefix: str = "",
        *,
        expected_job: str | None = None,
        push_action: PushAction | None = None,
    ) -> AcceptResult:
        """执行接受流程。失败时抛出 AcceptFailed(卡在第几步、原因),缺陷保持待审核,再调用一次会从断点继续。"""
        assert defect.fix is not None
        record = self._progress.get(defect.id)
        on_progress(record.done, record.ota)  # 重试时从已经完成的步骤开始显示

        step = record.done
        started = record.done != 0 or record.running is not None
        if step <= _BUILD_STEP:  # 打包完成后只剩飞书写入,不再依赖 Jenkins
            try:
                target = await self._check_jenkins(record, defect.project, started=started, expected_job=expected_job)
                await self._feishu.check_writable(defect.id)
                if record.jenkins_target is None and (not started or target is not None):
                    if not started:
                        record.prefix = prefix
                    # 只在预检通过后落盘;从这里起到触发打包都使用同一目标,不会随设置变化。
                    record.jenkins_target = target
                    self._progress.save(defect.id, record)
            except Exception as e:
                raise AcceptFailed(step if started else PRECHECK_STEP, str(e)) from e

        graph = (
            self._graph
            if push_action is None
            else build_accept_graph(
                AcceptNodes(
                    workspace=self._workspace,
                    jenkins=self._jenkins,
                    feishu=self._feishu,
                    progress=self._progress,
                    push_action=push_action,
                )
            )
        )
        try:
            async for event in graph.astream(
                {
                    "defect_id": defect.id,
                    "fix_commit": defect.fix.commit,
                    "message": commit_message(defect.id, defect.title, record.prefix),
                    "project": defect.project,
                },
                stream_mode="tasks",
            ):
                if "input" in event:  # 一个步骤开始
                    step = _STEP_OF_NODE[event["name"]]
                elif not event.get("error"):  # 一个步骤完成
                    record = self._progress.get(defect.id)
                    on_progress(record.done, record.ota)
                    if self._step_delay and record.done < len(NODE_NAMES):
                        await asyncio.sleep(self._step_delay)
        except AcceptReviewRequired:
            raise
        except AcceptNeedsCheck as e:
            message = str(e)
            previous = defect.accept_error
            if previous and previous.kind is None and previous.step == step:
                if previous.message.startswith(message):
                    message = previous.message
                else:
                    message = f"{message}\n上次失败原因:{previous.message}"
            raise AcceptFailed(step, message) from e
        except Exception as e:
            raise AcceptFailed(step, f"{ACCEPT_STEPS[step]}失败:{e}", conflict=isinstance(e, ConflictError)) from e

        record = self._progress.get(defect.id)
        assert record.ota and record.pushed_commit
        return AcceptResult(ota=record.ota, commit=record.pushed_commit)

    async def validate_push(self, defect_id: str) -> None:
        if self._before_push is not None:
            await self._before_push(defect_id)

    async def _check_jenkins(
        self, record: AcceptRecord, project: str | None, *, started: bool, expected_job: str | None
    ) -> JenkinsTarget | None:
        target = record.jenkins_target
        if target is None and self._strict_target:
            if started:
                raise RuntimeError(
                    "旧的接受进度没有记录 Jenkins 打包目标。为避免在错误的项目打包,请先人工核对这次发布。"
                )
            if not project:
                raise RuntimeError("这个缺陷没有明确的项目,不能选择 Jenkins 打包 job。请先修正项目归属。")

        if not isinstance(self._jenkins, JenkinsWithTargets):
            if target is not None or self._strict_target or expected_job is not None:
                raise RuntimeError("当前 Jenkins 执行器不能使用已确认的打包目标。")
            self._jenkins.check_project(project)
            return None

        if target is None:
            target = self._jenkins.resolve_target(project)
            if expected_job is not None and target.job != expected_job:
                raise RuntimeError("Jenkins 打包 job 已变更。请查看当前设置,重新确认后再接受。")
        await self._jenkins.check_target(target, verify_job=self._strict_target)
        return target

    def unavailable_reason(self) -> str | None:
        return self._unavailable() if self._unavailable else None

    async def forget(self, defect_id: str) -> None:
        """接受成功、状态已保存之后,清掉这个缺陷的接受进度。"""
        self._progress.delete(defect_id)

    def unfinished(self) -> dict[str, int]:
        """上次没做完的接受(程序中途退出):缺陷 -> 卡在第几步。"""
        return {
            defect_id: record.running if record.running is not None else record.done
            for defect_id, record in self._progress.unfinished().items()
        }

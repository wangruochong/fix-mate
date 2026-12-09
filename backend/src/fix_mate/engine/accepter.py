"""接受流程的执行器:驱动接受图,把进度汇报出去,失败时说清楚卡在哪一步。"""

from collections.abc import Callable

from fix_mate.adapters.git import commit_message
from fix_mate.domain.models import Defect, OtaState
from fix_mate.engine.accept_graph import ACCEPT_STEPS, NODE_NAMES, AcceptNeedsCheck, AcceptNodes, build_accept_graph
from fix_mate.engine.external import AcceptProgressStore, Feishu, Jenkins, Workspace
from fix_mate.engine.ports import AcceptFailed, AcceptProgress, AcceptResult
from fix_mate.services.ota_lane import OtaLane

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
    ):
        self._jenkins = jenkins
        self._feishu = feishu
        self._progress = progress
        self._unavailable = unavailable
        #: 多个缺陷同时接受时,打 OTA 包要排队(同一个 job 最多 1 个在打 + 1 个在等)
        self._lane = OtaLane(jenkins, workspace.head_commit)
        self._graph = build_accept_graph(
            AcceptNodes(workspace=workspace, lane=self._lane, feishu=feishu, progress=progress)
        )

    async def close(self) -> None:
        """程序退出时停掉 OTA 通道。"""
        await self._lane.close()

    async def accept(self, defect: Defect, on_progress: AcceptProgress, prefix: str = "") -> AcceptResult:
        """执行接受流程。失败时抛出 AcceptFailed(卡在第几步、原因),缺陷保持待审核,再调用一次会从断点继续。"""
        assert defect.fix is not None
        record = self._progress.get(defect.id)
        if record.done == 0 and record.running is None:  # 第一次:记下前缀。重试时沿用记下的,不用这次传的
            record.prefix = prefix
            self._progress.save(defect.id, record)
        on_progress(record.done, record.ota)  # 重试时从已经完成的步骤开始显示

        step = record.done
        if step <= _BUILD_STEP:  # 还没打过包:先确认打得了包、回写得了飞书。push 不可撤销,不能 push 完才发现不行
            try:
                self._jenkins.check_project(defect.project)
                await self._feishu.check_writable(defect.id)
            except Exception as e:
                raise AcceptFailed(step, str(e)) from e

        def on_ota_state(state: OtaState) -> None:
            # 排队和并入时还不知道版本号;步骤数保持 4(前 4 步已完成),界面显示「在等」
            on_progress(_BUILD_STEP, None, state)

        try:
            async for event in self._graph.astream(
                {
                    "defect_id": defect.id,
                    "fix_commit": defect.fix.commit,
                    "message": commit_message(defect.id, defect.title, record.prefix),
                    "project": defect.project,
                    "on_ota_state": on_ota_state,
                },
                stream_mode="tasks",
            ):
                if "input" in event:  # 一个步骤开始
                    step = _STEP_OF_NODE[event["name"]]
                elif not event.get("error"):  # 一个步骤完成
                    record = self._progress.get(defect.id)
                    on_progress(record.done, record.ota)
        except AcceptNeedsCheck as e:
            raise AcceptFailed(step, str(e)) from e
        except Exception as e:
            raise AcceptFailed(step, f"{ACCEPT_STEPS[step]}失败:{e}") from e

        record = self._progress.get(defect.id)
        assert record.ota and record.pushed_commit
        return AcceptResult(ota=record.ota, commit=record.pushed_commit)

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

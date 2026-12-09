"""OTA 打包的排队:每个 Jenkins 项目(job)一条通道,同一时间**最多 1 个在打 + 1 个在等**。

- 没有在打:马上开始打;
- 在打、没有在等的:创建一个等待的包,前一个打完后自动开始;
- 在打、已经有在等的:并入那个等待的包,没有新动作。

等待的包开始的那一刻才取 main 的最新提交(`head_commit`),所以排队期间合入的缺陷都在这个包里。
真实 Jenkins 的版本号打完才知道,所以等待和并入时没有版本号,只能告诉调用方「在等」。

一个包失败了,这个包的所有等待者都失败(各自走接受失败的流程,用户可以重试,重试再次进入通道);
后面等待的包仍然会为它自己的等待者开始。
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from fix_mate.domain.models import OtaState
from fix_mate.engine.external import Jenkins

log = logging.getLogger(__name__)

#: 状态变化的通知:building 正在打、waiting 排队等待、merged 并入了排队中的包。等待的包开始时会再通知一次 building
OnState = Callable[[OtaState], None]


@dataclass(eq=False)
class _Build:
    #: 打完后的版本号;失败时是异常
    result: asyncio.Future[str] = field(default_factory=lambda: asyncio.get_running_loop().create_future())
    #: 轮到它开始时要通知的等待者
    on_start: list[OnState] = field(default_factory=list)

    def __post_init__(self) -> None:
        # 等待者都被取消时没有人读结果:先标记「已读」,免得 asyncio 报「异常从未被读取」
        self.result.add_done_callback(lambda f: f.cancelled() or f.exception())


@dataclass(eq=False)
class _Lane:
    project: str | None
    building: _Build | None = None
    waiting: _Build | None = None
    driver: asyncio.Task | None = None


class OtaLane:
    def __init__(self, jenkins: Jenkins, head_commit: Callable[[], Awaitable[str]]):
        self._jenkins = jenkins
        self._head_commit = head_commit
        self._lanes: dict[str, _Lane] = {}

    async def build(self, project: str | None, on_state: OnState) -> str:
        """请求一次 OTA 包,返回版本号。失败时抛出打包的异常。等待者被取消不会影响别人,也不会取消正在打的包。"""
        lane = self._lanes.setdefault(project or "", _Lane(project))
        if lane.building is None:
            job = lane.building = _Build()
            lane.driver = asyncio.create_task(self._drive(lane))
            state: OtaState = "building"
        elif lane.waiting is None:
            job = lane.waiting = _Build()
            job.on_start.append(on_state)
            state = "waiting"
        else:
            job = lane.waiting
            job.on_start.append(on_state)
            state = "merged"
        on_state(state)
        return await asyncio.shield(job.result)

    async def close(self) -> None:
        """程序退出时停掉所有通道,没打完的包让等待者失败(不会卡住)。"""
        drivers = [lane.driver for lane in self._lanes.values() if lane.driver]
        for driver in drivers:
            driver.cancel()
        for driver in drivers:
            with contextlib.suppress(asyncio.CancelledError):
                await driver

    async def _drive(self, lane: _Lane) -> None:
        """依次打这条通道里的包,直到没有了。每个包的结果只通知它自己的等待者。"""
        try:
            while lane.building is not None:
                job = lane.building
                try:
                    commit = await self._head_commit()  # 开始的这一刻才取最新的提交
                    version = await self._jenkins.build_ota(lane.project, commit)
                except Exception as e:
                    job.result.set_exception(e)
                else:
                    job.result.set_result(version)
                lane.building, lane.waiting = lane.waiting, None
                for notify in lane.building.on_start if lane.building else ():
                    try:
                        notify("building")
                    except Exception:
                        log.exception("通知 OTA 开始失败")
        finally:
            # 被取消(退出)或意外出错:没打完的包都失败,通道清空。下次请求重新开始
            for job in (lane.building, lane.waiting):
                if job is not None and not job.result.done():
                    job.result.set_exception(RuntimeError("OTA 打包被中断了"))
            lane.building = lane.waiting = None
            lane.driver = None

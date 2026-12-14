"""定时从飞书拉取分配给用户的缺陷。

新缺陷默认不在任何清单里,并通知用户归类。已经存在的缺陷,处理状态以本地为准;飞书上的变化(内容被改、被拿走、
被重新打开)按 `services/feishu_sync.py` 的规则处理。
拉取失败(网络、授权过期)会越来越慢地重试,不会刷屏,也不会让服务崩溃:
连续失败时只在**第一次**失败时通知一次,恢复后再失败才会再通知。
最近一次同步的时间和错误可以随时查询(`status()`),界面上会显示。
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from fix_mate.domain.settings import SyncStatus
from fix_mate.engine.external import Feishu
from fix_mate.services.asker import Asker
from fix_mate.services.commands import Commands
from fix_mate.services.errors import DomainError
from fix_mate.services.notifier import Notifier

CANCELLED_BY_SHUTDOWN = "context canceled"

log = logging.getLogger(__name__)

#: 失败后重试间隔的上限
MAX_BACKOFF_SECONDS = 15 * 60


class FeishuPoller:
    def __init__(
        self,
        feishu: Feishu,
        commands: Commands,
        interval: float,
        *,
        notifier: Notifier | None = None,
        on_status_change: Callable[[], None] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        asker: Asker | None = None,
    ):
        #: 每次轮询顺带检查等待补充的缺陷有没有人回复(见 services/asker.py)
        self._asker = asker
        self._feishu = feishu
        self._commands = commands
        self._interval = interval
        self._notifier = notifier
        self._on_status_change = on_status_change or (lambda: None)
        self._clock = clock
        self._task: asyncio.Task | None = None
        self._last_sync_at: datetime | None = None
        self._last_error: str | None = None

    def status(self) -> SyncStatus:
        return SyncStatus(connected=True, last_sync_at=self._last_sync_at, last_error=self._last_error)

    async def poll_once(self) -> int:
        """拉取一次,返回新增了几条缺陷。失败会抛出异常,并记下错误。

        不管有没有新缺陷、拉取成不成功,都顺带检查等待补充的缺陷:对方回复和读缺陷列表是两回事,
        列表读不出来(或缺陷已经不在列表里)不该耽误发现回复。
        """
        try:
            added = await self._commands.sync_from_feishu(await self._feishu.fetch_assigned())
        except Exception as e:
            self._record_failure(str(e) or type(e).__name__)
            await self._check_waiting()
            raise
        if added:
            log.info("从飞书同步到 %d 条新缺陷", added)
        self._last_sync_at, self._last_error = self._clock(), None
        self._on_status_change()
        await self._check_waiting()
        return added

    async def _check_waiting(self) -> None:
        if self._asker is None:
            return
        try:
            await self._asker.check_waiting()
        except Exception:  # 检查回复出错不能让同步失败或轮询任务死掉,下一轮再试
            log.exception("检查等待补充的缺陷失败")

    async def sync_now(self) -> int:
        """用户点「立即同步」。失败时给出明确的提示。"""
        try:
            return await self.poll_once()
        except Exception as e:
            raise DomainError(f"从飞书同步失败:{e}") from e

    def _record_failure(self, message: str) -> None:
        first_in_a_row = self._last_error is None
        self._last_error = message
        # 连续失败只通知第一次。meegle 被「取消」不是飞书出了问题:关闭 FixMate(Ctrl+C)时信号会连同子进程一起发出去,
        # 正在拉取的 meegle 被掐断,这时通知用户同步失败是假警报
        if first_in_a_row and self._notifier and CANCELLED_BY_SHUTDOWN not in message:
            self._notifier.notify("从飞书同步缺陷失败", message, "warn")
        self._on_status_change()

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        failures = 0
        while True:
            try:
                await self.poll_once()
                failures = 0
            except Exception:  # 失败已经记录;这里只退避,不能让轮询任务死掉(取消不会被这里捕获)
                failures += 1
                log.warning("从飞书拉取缺陷失败(第 %d 次),稍后重试", failures, exc_info=True)
            await asyncio.sleep(min(self._interval * 2**failures, MAX_BACKOFF_SECONDS) if failures else self._interval)

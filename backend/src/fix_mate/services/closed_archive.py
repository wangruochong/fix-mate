"""只为飞书明确关闭、且本轮处理超过十天的缺陷归档,后台回收可重建资源。"""

import asyncio
import logging
import re
import shutil
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

from fix_mate.domain.models import Defect, Rejected
from fix_mate.engine.external import Feishu
from fix_mate.services.events import EventBus
from fix_mate.services.scheduler import Scheduler
from fix_mate.store.repository import Repository

log = logging.getLogger(__name__)
RETENTION = timedelta(days=10)
_BATCH = 8
_INTERVAL = 300


class ClosedArchive:
    def __init__(
        self, repo: Repository, scheduler: Scheduler, feishu: Feishu, bus: EventBus,
        clock: Callable[[], datetime], space: Callable[[], str], accepting: Callable[[str], bool], cache: Path,
        *, preview_busy: Callable[[str], bool] = lambda _: False,
        forget_preview: Callable[[str], None] = lambda _: None,
    ):  # fmt: skip
        self._repo = repo
        self._scheduler = scheduler
        self._fetch_status = getattr(feishu, "fetch_archive_status", feishu.fetch_status)
        self._bus = bus
        self._clock = clock
        self._space = space
        self._accepting = accepting
        self._cache = cache
        self._preview_busy = preview_busy
        self._forget_preview = forget_preview
        self._scan_after = ""
        self._clean_after = 0
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def request_scan(self) -> None:
        self._wake.set()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            start = loop.time()
            self._wake.clear()
            try:
                await self.run_once()
            except Exception:
                log.exception("复核关闭归档失败,稍后重试")
            # 合并页面刷新信号,即便反复打开页面也不会一直查询飞书。
            await asyncio.sleep(max(0, 30 - (loop.time() - start)))
            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), _INTERVAL)

    async def run_once(self) -> None:
        space = self._space().strip()
        if not space:
            return
        # 优先续跑持久化的任务,避免积压的飞书扫描一直推迟回收。
        await self._clean_pending(space)
        candidates = self._repo.archive_candidates(self._clock() - RETENTION, self._scan_after, _BATCH)
        self._scan_after = candidates[-1][0] if len(candidates) == _BATCH else ""
        for defect_id, completion_id in candidates:
            if not self._eligible(defect_id, completion_id, space) or not await self._closed(defect_id):
                continue
            async with self._scheduler.lock:
                defect = self._eligible(defect_id, completion_id, space)
                if defect is not None:
                    # 一条写入同时让列表隐藏并让清理任务持久化。
                    self._repo.archive_defect(defect, completion_id, space)
                    self._forget_preview(defect_id)
                    self._bus.changed()
                    self._wake.set()

    async def _clean_pending(self, space: str) -> None:
        pending = self._repo.pending_archives(self._clean_after, _BATCH)
        self._clean_after = pending[-1][1] if len(pending) == _BATCH else 0
        for defect_id, completion_id in pending:
            try:
                await self._clean(defect_id, completion_id, space)
            except Exception:
                log.exception("归档资源清理失败,保留任务待重试: %s", defect_id)

    async def _closed(self, defect_id: str) -> bool:
        try:
            status = await self._fetch_status(defect_id)
        except Exception:
            log.warning("无法确认 %s 的飞书关闭状态,不归档或清理", defect_id)
            return False
        return status.closed and not status.active and status.mine

    def _eligible(self, defect_id: str, completion_id: int, space: str, *, pending: bool = False) -> Defect | None:
        if not re.fullmatch(r"BUG-[0-9]+", defect_id) or self._space().strip() != space:
            return None
        archive = self._repo.active_archive(defect_id)
        if archive != ((completion_id, space, True) if pending else None):
            return None
        target = self._repo.get_work_target(defect_id)
        if target is not None and target.feishu_space != space:
            return None
        if self._accepting(defect_id) or self._repo.has_accept_record(defect_id):
            return None
        defect = self._repo.get_defect(defect_id)
        if defect is None or defect.state not in ("accepted", "rejected", "passed") or defect.outcome is None:
            return None
        event = self._repo.current_completion(defect_id)
        if (
            event is None
            or event.id != completion_id
            or event.at >= self._clock() - RETENTION
            or event.data.get("outcome") != defect.state
            or defect.outcome.kind != defect.state
        ):
            return None
        return defect

    async def _clean(self, defect_id: str, completion_id: int, space: str) -> None:
        if (
            not self._eligible(defect_id, completion_id, space, pending=True)
            or self._preview_busy(defect_id)
            or not await self._closed(defect_id)
        ):
            return
        async with self._scheduler.lock:
            defect = self._eligible(defect_id, completion_id, space, pending=True)
            if defect is None or self._preview_busy(defect_id):
                return
            # 保留明确要求保留的修改,重开时再单独备份并脱离旧分支。
            if not (isinstance(defect.outcome, Rejected) and defect.outcome.keep_changes):
                await self._scheduler.discard_progress(defect_id, safe=True)
                self._repo.delete_fix_base(defect_id)
            self._forget_preview(defect_id)
            removal = asyncio.create_task(asyncio.to_thread(self._remove_cache, defect_id))
            try:
                await asyncio.shield(removal)
            except asyncio.CancelledError:
                await removal  # 停机不能丢下仍在删除的线程,避免重开后删到新缓存
                raise
            with self._repo.transaction():
                self._repo.save_defect(defect.model_copy(update={"fix": None, "source_media": None}))
                self._repo.finish_archive_cleanup(completion_id)

    def _remove_cache(self, defect_id: str) -> None:
        folder = self._cache / defect_id
        if self._cache.is_symlink() or folder.is_symlink():
            raise OSError("飞书截图缓存目录是符号链接,不会清理")
        if folder.exists():
            shutil.rmtree(folder)

"""方案可能过期:按 git 现算,而不是只在生成方案的那一刻算一次。

一个方案记着它基于 main 的哪个提交(基线),以及它改了哪些文件。基线之后 main 上只要有提交改过这些文件
(不论是 FixMate 接受的缺陷,还是用户或同事自己推的),方案基于的代码就变了,标上「需要复核」并说明是哪个提交、哪个文件。
行范围不知道,`FixConflict.range` 留空。

什么时候重算:方案刚就绪、每次接受成功之后(main 动了)、用户复核之后(基线换成新的 main)、引擎启动时、
以及调度器定时醒来时(至多每 5 分钟一次,同时取一次远端的最新提交,这样用户自己推的提交也能发现)。
不自动复核:只提示,复核由用户点。重算是幂等的:结果没变就不写库、不通知前端。

读 git 的部分不持有调度器的锁(取远端可能要几秒),写回缺陷时才加锁并再确认一遍它还是同一个方案。
"""

import asyncio
import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol

from fix_mate.clock import Clock
from fix_mate.domain.models import Defect, Fix, FixConflict
from fix_mate.services.events import EventBus
from fix_mate.store.repository import Repository

log = logging.getLogger(__name__)

#: 定时重算(含取远端)的最短间隔
REFRESH_INTERVAL = timedelta(minutes=5)
#: 一个方案最多列出几条关联提示。热点文件可能被几十个提交改过,全列出来没有意义
MAX_CONFLICTS = 10

#: 接受时的提交信息是 `[前缀][缺陷编号]标题` 或 `[缺陷编号]标题`,从中读出是哪个缺陷
_DEFECT_IN_SUBJECT = re.compile(r"^(?:\[[^\]]*\])??\[([A-Za-z]+-\d+)\]")


class StaleGit(Protocol):
    async def fetch_main(self) -> None: ...

    async def main_tip(self) -> str: ...

    async def commits_touching(self, base: str, files: list[str]) -> list[tuple[str, str, str]]: ...


def defect_of_subject(subject: str) -> str | None:
    match = _DEFECT_IN_SUBJECT.match(subject)
    return match.group(1) if match else None


class Staleness:
    def __init__(
        self,
        repo: Repository,
        git: StaleGit | Callable[[str], StaleGit],
        bus: EventBus,
        clock: Clock,
        lock: asyncio.Lock,
    ):
        """lock 是调度器的锁:所有修改缺陷的操作都要持有它。"""
        self._repo = repo
        self._git_for = git if callable(git) else lambda _id: git
        self._bus = bus
        self._clock = clock
        self._lock = lock
        self._last_refresh: datetime | None = None

    # ---------------------------------------------------------------- 单个方案

    async def conflicts(self, defect_id: str, base: str, fix: Fix) -> list[FixConflict]:
        """基线之后 main 上改过这个方案所改文件的提交。缺陷自己的提交不算(接受推送了、后面打包失败时它还是待审核)。"""
        hits = await self._git_for(defect_id).commits_touching(base, [f.name for f in fix.files])
        found = []
        for short, subject, file in hits:
            owner = defect_of_subject(subject)
            if owner != defect_id:
                found.append(FixConflict(with_=owner or short, file=file, range=""))
        return found[:MAX_CONFLICTS]

    def apply(self, defect: Defect, base: str, conflicts: list[FixConflict]) -> bool:
        """把结果写到缺陷上(不保存),返回有没有变化。"""
        assert defect.fix is not None
        stale = bool(conflicts)
        changed = defect.fix.conflicts != conflicts or bool(defect.needs_recheck) != stale
        defect.fix.conflicts = conflicts
        defect.needs_recheck = stale
        return changed

    async def on_ready(self, defect: Defect, base: str) -> None:
        """方案刚就绪:记下基线并判断一次(通常不过期,但生成期间 main 可能已经动了)。调用者持有锁并负责保存。"""
        assert defect.fix is not None
        self._repo.save_fix_base(defect.id, base)
        try:
            conflicts = await self.conflicts(defect.id, base, defect.fix)
        except Exception:
            log.warning("判断 %s 的方案是否过期失败", defect.id, exc_info=True)
            conflicts = []
        self.apply(defect, base, conflicts)

    async def latest_base(self, defect_id: str = "") -> str | None:
        """复核之后方案的新基线:取一次远端,返回 main 最新的提交。取不到返回 None(基线保持原样)。"""
        try:
            git = self._git_for(defect_id)
            await git.fetch_main()
            return await git.main_tip()
        except Exception:
            log.warning("取 main 最新提交失败", exc_info=True)
            return None

    # ---------------------------------------------------------------- 全部待审核的方案

    def _targets(self) -> list[tuple[str, str, Fix]]:
        """有基线的待审核方案(没有基线的是旧数据,无从判断)。复核中的不动:复核结束时会重新定基线。"""
        return [
            (d.id, base, d.fix)
            for d in self._repo.all_defects()
            if d.state == "review" and d.fix is not None and (base := self._repo.get_fix_base(d.id))
        ]

    async def refresh(self, *, fetch: bool = False, project_id: str | None = None) -> None:
        """重算所有待审核方案。fetch 为真时先取远端最新(用户自己推的提交要取了才看得到)。"""
        targets = self._targets()
        if not targets:
            return
        fetched: set[int] = set()
        results = []
        for defect_id, base, fix in targets:
            try:
                target = self._repo.get_work_target(defect_id)
                if project_id is not None and (target is None or target.project_id != project_id):
                    continue
                git = self._git_for(defect_id)
                if fetch and id(git) not in fetched:
                    fetched.add(id(git))
                    try:
                        await git.fetch_main()
                    except Exception:
                        log.warning("取远端主分支失败,按已有的提交判断", exc_info=True)
                conflicts = await self.conflicts(defect_id, base, fix)
                results.append((defect_id, base, fix.commit, target, conflicts))
            except Exception:
                log.warning("判断 %s 的方案是否过期失败", defect_id, exc_info=True)
        changed = False
        async with self._lock:
            for defect_id, base, commit, target, conflicts in results:
                fresh = self._repo.get_defect(defect_id)
                # 读 git 期间它可能已经被接受、复核、重新处理:不是同一个方案了就丢掉这次结果
                if (
                    fresh is None
                    or fresh.state != "review"
                    or fresh.fix is None
                    or fresh.fix.commit != commit
                    or self._repo.get_work_target(defect_id) != target
                    or self._repo.get_fix_base(defect_id) != base
                ):
                    continue
                if self.apply(fresh, base, conflicts):
                    self._repo.save_defect(fresh)
                    changed = True
        if changed:
            self._bus.changed()

    async def tick(self) -> None:
        """调度器定时醒来时调用:有待审核方案,且距上次重算超过 5 分钟,才取远端并重算。"""
        now = self._clock()
        if self._last_refresh is not None and now - self._last_refresh < REFRESH_INTERVAL:
            return
        if not self._targets():
            return
        self._last_refresh = now
        await self.refresh(fetch=True)

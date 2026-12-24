"""飞书上发生的变化:缺陷还在 FixMate 里的时候,有人在飞书上改了它、把它拿走了,或者重新打开了它。

每次轮询拿到的「我的待处理」是完整的一份列表(拉取失败就根本不会走到这里),和本地已有的缺陷对一对,有三种情况
(规则的完整说明见设计文档「飞书侧的变化」):

    1. 本地没做完的缺陷,**不在**列表里了(被改派、被关闭、被别人解决)
         ──▶ 用 fetch_status 单独确认;确实不在了才自动跳过(类别 gone),停掉 AI,保留补充信息
    2. 列表里的缺陷,飞书上的内容变了(标题、描述、优先级、类型、需求、版本、项目)
         ──▶ 本地同步这些字段;已有结论或正在处理的,标上 `source_changed` 并安静地提示一下。
             **从不自动重新处理**:要不要重来由用户点「重新处理」决定
    3. 已接受的缺陷又出现在列表里(被重新打开)
         ──▶ 用 fetch_status 确认后自动开新的一轮,和重新处理类似,但旧的分支、会话、接受进度都不要了
             (接受之后代码已经变了)

**为什么要 fetch_status 确认**:「列表里没有」和「列表里有」都可能是暂时的假象。刚接受完、我们自己把缺陷标成已解决,
飞书的查询可能还短暂地返回它(不能当成被重新打开);列表读漏了一条(不能当成被拿走)。所以动手前单独读这一条的
状态,读不到(出错)就当作不知道、这一轮什么都不做。读飞书不持锁(命令行最多等 60 秒,不能让所有操作陪着等),
读完再持锁、重新读库、重新检查条件后才改数据。

没做完的缺陷里,只对「列表里没有」的那几条才读飞书,正常情况下一次都不读。
"""

import logging
from collections.abc import Awaitable, Callable

from fix_mate.domain import events_log as ev
from fix_mate.domain.models import Defect, Passed, Rejected
from fix_mate.engine.external import Feishu, FeishuStatus
from fix_mate.services.events import EventBus
from fix_mate.services.notifier import Notifier
from fix_mate.services.scheduler import Scheduler
from fix_mate.store.repository import Repository

log = logging.getLogger(__name__)

#: 来自飞书的字段:和飞书不一样就以飞书为准(见 `Commands.reprocess`,它重读时覆盖的也是这几个)
FEISHU_FIELDS = ("title", "description", "priority", "type", "requirement", "version", "project")
#: 这几个字段变了,AI 的结论就可能过时,要提示用户;优先级、版本、项目变了只是静默同步
CONTENT_FIELDS = ("title", "description", "requirement", "type")
_FIELD_LABEL = {"title": "标题", "description": "描述", "requirement": "关联需求", "type": "类型"}

#: 「列表里没有了」时会被自动跳过的状态:所有没处理完的,加上待审核。已跳过、已拒绝、已接受的不动
_GONE_STATES = frozenset({"queued", "analyzing", "paused", "waiting_reply", "review"})


class FeishuSync:
    def __init__(
        self,
        repo: Repository,
        scheduler: Scheduler,
        feishu: Feishu,
        notifier: Notifier,
        bus: EventBus,
        accepting: Callable[[], set[str]],
        *,
        space: Callable[[], str] = lambda: "",
        preserve_rejected: Callable[[str, int], Awaitable[None]] | None = None,
    ):
        self._repo = repo
        self._scheduler = scheduler
        self._feishu = feishu
        self._notifier = notifier
        self._bus = bus
        #: 正在接受中的缺陷(命令层管着):接受流程在 push、打包、回写飞书,期间飞书上的状态会变,一概不碰
        self._accepting = accepting
        self._space = space
        self._preserve_rejected = preserve_rejected

    async def apply(self, incoming: list[Defect]) -> None:
        """把这一轮完整的「我的待处理」和本地对一遍。新缺陷不在这里处理(见 `Commands.import_defects`)。"""
        listed = {d.id: d for d in incoming}
        busy = set(self._accepting())
        local = self._repo.visible_defects()
        space = self._space().strip()
        archived = {i: a for i in listed if (a := self._repo.active_archive(i)) is not None and a[1] == space}
        reopened = [d.id for d in local if d.state == "accepted" and d.id in listed]
        reopened.extend(archived)
        missing = [d.id for d in local if d.state in _GONE_STATES and d.id not in listed and d.id not in busy]
        statuses = {
            i: s for i in [*reopened, *missing] if (s := await self._status(i, archived=i in archived)) is not None
        }

        async with self._scheduler.lock:
            changed = False
            for defect_id, latest in listed.items():
                defect = self._repo.get_defect(defect_id)
                if defect is None or defect_id in self._accepting():
                    continue
                archive = self._repo.active_archive(defect_id)
                if archive is not None:
                    status = statuses.get(defect_id)
                    if (
                        defect_id in archived
                        and archive[:2] == archived[defect_id][:2]
                        and self._space().strip() == space
                        and status is not None
                        and status.active
                        and status.mine
                        and not status.closed
                    ):
                        try:
                            changed |= await self._reopen(defect, latest, archived_completion=archive[0])
                        except Exception:
                            log.exception("已归档缺陷 %s 暂不能恢复,下次同步再试", defect_id)
                elif defect.state == "accepted":
                    status = statuses.get(defect_id)
                    if defect_id in reopened and status is not None and status.active:
                        changed |= await self._reopen(defect, latest)
                else:
                    changed |= self._sync_fields(defect, latest)
            for defect_id in missing:
                status = statuses.get(defect_id)
                if status is not None and not status.active:
                    changed |= await self._skip_gone(defect_id, status, listed)
            if changed:
                await self._scheduler.reconcile()

    async def _status(self, defect_id: str, *, archived: bool = False) -> FeishuStatus | None:
        try:
            status = self._feishu.fetch_status
            if archived:
                status = getattr(self._feishu, "fetch_archive_status", status)
            return await status(defect_id)
        except Exception as e:  # 读不到就当作不知道:这一轮什么都不做,下一轮再看
            log.warning("读取 %s 在飞书上的状态失败,这一轮不处理它:%s", defect_id, e)
            return None

    # ---------------------------------------------------------------- 内容被改了(持锁)

    def _sync_fields(self, defect: Defect, latest: Defect) -> bool:
        """飞书上的内容和本地不一样:同步来自飞书的字段,别的(状态、结果、补充…)一概不动。返回有没有改。"""
        diff = [f for f in FEISHU_FIELDS if getattr(defect, f) != getattr(latest, f)]
        if not diff and defect.skip_reason == latest.skip_reason:
            return False
        for f in diff:
            setattr(defect, f, getattr(latest, f))
        defect.skip_reason = latest.skip_reason  # 项目、需求变了,「缺少所属项目」之类的判断也跟着变
        content = [f for f in diff if f in CONTENT_FIELDS]
        if content and defect.state not in ("queued", "accepted"):
            # 排队中的还没处理,下次处理自带最新内容;已有结论或正在处理的,结论可能过时了,提示用户自己决定
            defect.source_changed = True
            self._notifier.notify(
                f"飞书上更新了 {defect.id} 的内容",
                f"改了{'、'.join(_FIELD_LABEL[f] for f in content)}。需要的话点「重新处理」",
                "warn",
                defect.id,
                quiet=True,
            )
        self._repo.save_defect(defect)
        return True

    # ---------------------------------------------------------------- 已接受的被重新打开(持锁)

    async def _reopen(self, defect: Defect, latest: Defect, *, archived_completion: int | None = None) -> bool:
        """已接受的缺陷被重新打开:自动开新的一轮。保留补充信息、费用、到达时间;分支、会话、检查点、
        接受进度、方案基线都不要了(接受之后代码已经变了),结果和方案清掉,按新的内容重新排队。"""
        if defect.id in self._accepting():  # 这几步之间它不可能在接受,保险
            return False
        if archived_completion is not None:
            if self._repo.has_accept_record(defect.id):
                return False
            if isinstance(defect.outcome, Rejected) and defect.outcome.keep_changes:
                if self._preserve_rejected is None:
                    return False
                await self._preserve_rejected(defect.id, archived_completion)
            await self._scheduler.discard_progress(defect.id, safe=True)
        else:
            await self._scheduler.discard_progress(defect.id)
        update: dict = {
            "state": "queued",
            "outcome": None,
            "step": None,
            "pause": None,
            "rebased": None,
            "fix": None,
            "needs_recheck": None,
            "accept_error": None,
            "wait": None,
            "source_changed": None,
            "skip_reason": latest.skip_reason,
            **{f: getattr(latest, f) for f in FEISHU_FIELDS},
        }
        with self._repo.transaction():
            self._repo.save_defect(defect.model_copy(update=update))
            self._repo.delete_accept_record(defect.id)
            self._repo.delete_fix_base(defect.id)
            if archived_completion is not None:
                self._repo.restore_archive(archived_completion)
                self._scheduler.recorder.record(
                    defect.id, ev.REOPENED, archived=True, type=latest.type, version=latest.version
                )
            else:
                self._scheduler.recorder.reopened(defect.id)
        log.info("已接受的 %s 在飞书上被重新打开,已重新排队", defect.id)
        self._notifier.notify(f"已接受的 {defect.id} 被重新打开", "已重新排队", "new", defect.id)
        return True

    # ---------------------------------------------------------------- 不在待处理里了(持锁)

    async def _skip_gone(self, defect_id: str, status: FeishuStatus, listed: dict[str, Defect]) -> bool:
        """缺陷已不在你的待处理里:停掉 AI,丢弃进度(补充信息保留),自动跳过并说明原因。返回有没有改。"""
        defect = self._repo.get_defect(defect_id)
        if defect is None or defect.state not in _GONE_STATES or defect_id in listed or defect_id in self._accepting():
            return False  # 等确认的期间状态变了(用户处理了它、接受开始了)
        if self._accept_started(defect_id):
            # 接受做到一半失败过(可能已经 push 了):修复已经在 main 里,不能当成没做过而丢掉分支。留给用户看
            log.warning("%s 已不在飞书待处理里,但接受流程做过一部分,不自动跳过", defect_id)
            return False
        if defect.state == "analyzing":
            await self._scheduler.pause_now(defect, "preempted")  # 先让执行器停下
            defect = self._repo.get_defect(defect_id)  # 暂停时它可能恰好处理完了,以最新的为准
            if defect is None or defect.state not in _GONE_STATES:
                return True  # 恰好有了结果(比如 AI 判断不可修复已自动跳过):不再重复处理
        await self._scheduler.discard_progress(defect_id)
        reason = status.reason()
        defect.state = "passed"
        for f in ("step", "pause", "rebased", "fix", "needs_recheck", "accept_error"):
            setattr(defect, f, None)
        defect.source_changed = None
        defect.outcome = Passed(
            auto=True,
            category="gone",
            reason=f"飞书里这条缺陷已不在你的待处理里:{reason}。已自动跳过。如果它回到你手上,可以点「重新处理」。",
        )
        with self._repo.transaction():
            self._repo.save_defect(defect)
            self._repo.delete_fix_base(defect_id)
        self._scheduler.record_resolved(defect)  # 事件、去掉置顶和强制处理
        log.info("%s 已不在飞书待处理里,自动跳过:%s", defect_id, reason)
        self._notifier.notify(f"{defect_id} 已不在你的待处理里,已自动跳过", reason, "skip", defect_id)
        return True

    def _accept_started(self, defect_id: str) -> bool:
        record = self._repo.get_accept_record(defect_id)
        return record.done > 0 or record.running is not None

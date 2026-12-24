"""用户的所有操作。每个方法对应一个接口(见 web/README.md 的接口表)。

写法统一:
    async with self._scheduler.lock:   # 同一时间只允许一个修改
        改数据 → 存库
        await self._scheduler.reconcile()   # 数据变了,重新决定该处理谁
        发提示

业务规则(状态怎么流转)在 domain/ 和 scheduler.py;这里只负责校验、修改数据、给用户反馈。

处理顺序只由「置顶列表 + 到达顺序」决定。清单只是分组:改清单不影响调度,所以清单类操作不需要 reconcile。
"""

import asyncio
import contextlib
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from fix_mate.adapters.review import ReviewOpener
from fix_mate.clock import Clock
from fix_mate.dev_data import FAKE_CREATORS
from fix_mate.domain.models import (
    USER_PASS_CATEGORY_LABEL,
    Accepted,
    AcceptError,
    AcceptingInfo,
    AcceptProgressEvent,
    AppNotification,
    Defect,
    DefectList,
    DefectNote,
    FeishuComment,
    ListRecord,
    NoteImage,
    PassCategory,
    Passed,
    PushReplay,
    RejectCategory,
    Rejected,
)
from fix_mate.domain.schedule import queue_order
from fix_mate.domain.stats import Stats
from fix_mate.engine.accepter import GraphAccepter
from fix_mate.engine.external import Feishu
from fix_mate.engine.ports import PRECHECK_STEP, Accepter, AcceptFailed, AcceptReviewRequired
from fix_mate.seed import apply_seed
from fix_mate.services.asker import Asker
from fix_mate.services.attachments import AttachmentStore, validate_note
from fix_mate.services.errors import DomainError, InvalidInput, NotFound
from fix_mate.services.events import EventBus
from fix_mate.services.feishu_sync import FeishuSync
from fix_mate.services.notifier import Notifier
from fix_mate.services.preaccept import PreAccept, conflict_message
from fix_mate.services.projects import ProjectRuntime, Projects
from fix_mate.services.push_recovery import PushRecovery
from fix_mate.services.scheduler import Scheduler
from fix_mate.services.staleness import Staleness
from fix_mate.services.stats import RANGE_DAYS, compute_stats, fold_events
from fix_mate.store.repository import Repository

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def comment_text(content: str) -> str:
    """评论给人看的样子:去掉 @ 的元数据(HTML 注释);图片换成「[图片]」:飞书的图片地址要登录态,浏览器里直接打不开。"""
    return _IMAGE.sub("[图片]", _HTML_COMMENT.sub("", content)).strip()


#: 接受七步里,完成这么多步就已经推送到 main 了(0 同步、1 放进 main、2 删临时分支、3 推送)
PUSHED_STEPS = 4

log = logging.getLogger(__name__)

#: 开发调试用:模拟从飞书收到的新缺陷
_NEW_DEFECT_POOL = [
    ("启动页偶现白屏超过 3 秒", "Bug", "Critical", "账号体系改版", "v3.8.0"),
    ("订单列表筛选后分页错乱", "Bug", "Major", "支付链路优化 · 海外多币种结算与风控联动改造(二期)", "v3.8.0"),
    ("希望增加更多主题配色", "建议", "Minor", "设置页重构", "v3.8.0"),
]


class Commands:
    def __init__(
        self,
        repo: Repository,
        scheduler: Scheduler,
        accepter: Accepter,
        bus: EventBus,
        notifier: Notifier,
        clock: Clock,
        feishu: Feishu | None = None,
        reviewer: ReviewOpener | None = None,
        asker: Asker | None = None,
        staleness: Staleness | None = None,
        attachments: AttachmentStore | None = None,
        preaccept: PreAccept | None = None,
        projects: Projects | None = None,
        require_jenkins_job: bool = False,
        archive_space: Callable[[], str] = lambda: "",
        preserve_rejected: Callable[[str, int], Awaitable[None]] | None = None,
    ):
        #: 接受前阶段(拉最新 main、冲突转人工、AI 在最新代码上核对)。没有(早期演示、部分测试)就直接开始七步
        self._preaccept = preaccept
        self._projects = projects
        self._require_jenkins_job = require_jenkins_job
        self._publishing: dict[str, str] = {}
        self._closing = False
        #: 接受前阶段正在做的事,界面显示用(不存库)
        self._accept_notes: dict[str, str] = {}
        #: 补充信息的图片文件。没有(部分测试)时不能添加补充
        self._attachments = attachments
        #: 方案可能过期的重算。没有(早期演示、测试)时不重算
        self._staleness = staleness
        #: 信息不足时 @ 创建人并等待。没有(没接飞书)时「继续处理」「催一下」不可用
        self._asker = asker
        #: 审核时跳转到外部 git 客户端。没有(早期演示、开发模式)时「去审核」会说明当前不支持
        self._reviewer = reviewer
        self._repo = repo
        #: 重新处理时用来重读缺陷的最新内容。没有接飞书(早期演示)时为空,重新处理就只重置本地状态
        self._feishu = feishu
        self._scheduler = scheduler
        self._accepter = accepter
        self._bus = bus
        self._notifier = notifier
        self._clock = clock
        self._accepting: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        #: 重置演示数据、灌入新数据之后(开始处理之前)要做的事,开发模式用来补上演示缺陷的真实修复提交
        self.after_seed: Callable[[], Awaitable[object]] | None = None
        #: 飞书上的变化(被改了、被拿走、被重新打开)。没接飞书时没有,同步就只导入新缺陷
        self._sync = (
            FeishuSync(
                repo,
                scheduler,
                feishu,
                notifier,
                bus,
                lambda: self._accepting,
                space=archive_space,
                preserve_rejected=preserve_rejected,
            )
            if feishu is not None
            else None
        )

    # ---------------------------------------------------------------- 查询

    def defects(self) -> list[Defect]:
        """没处理完的缺陷按处理顺序排在前面(正在处理的、置顶的、其余按到达顺序),已处理的在后面。"""
        defects = self._repo.visible_defects()
        pins = self._repo.pin_ids()
        queue = queue_order({d.id: d for d in defects}, pins)
        queued = {d.id for d in queue}
        ordered = [*queue, *(d for d in defects if d.id not in queued)]
        return [self._decorate(d, pins) for d in ordered]

    def defect(self, defect_id: str) -> Defect:
        return self._decorate(self._get_defect(defect_id), self._repo.pin_ids())

    def lists(self) -> list[DefectList]:
        archived = self._repo.archived_ids()
        return [
            DefectList(
                id=r.id, name=r.name, created_at=r.created_at, defect_ids=[i for i in r.defect_ids if i not in archived]
            )
            for r in self._repo.all_lists()
        ]

    def notifications(self) -> list[AppNotification]:
        return self._repo.notifications()

    def stats(self, range: str, version: str | None = None) -> Stats:
        """统计页的数据:事件日志折叠成每个缺陷一条记录再汇总。「现在」和一周从周一开始的时区都取自时钟。"""
        if range != "all" and range not in RANGE_DAYS:
            raise InvalidInput("统计范围只能是 7d、30d、90d 或 all")
        now = round(self._clock.now().timestamp() * 1000)
        return compute_stats(
            fold_events(self._repo.all_events()),
            range=range,
            version=version or None,
            now=now,
            tz=self._clock.tz,  # type: ignore[arg-type]
        )

    async def shutdown(self) -> None:
        self._closing = True
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # ---------------------------------------------------------------- 置顶和处理顺序

    async def pin_defect(self, defect_id: str) -> None:
        """置顶:追加到置顶列表末尾,马上开始处理(正在处理的非置顶缺陷会让位,进度保存,稍后自动恢复)。"""
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            if not defect.is_undone:
                raise DomainError("已处理完的缺陷不需要置顶")
            self._repo.add_pin(defect_id)
            await self._scheduler.reconcile()
            self._notifier.notify(f"已置顶 {defect_id}", "会排在其它置顶缺陷之后处理", "ok", quiet=True)

    async def unpin_defect(self, defect_id: str) -> None:
        async with self._scheduler.lock:
            self._get_defect(defect_id)
            self._repo.remove_pin(defect_id)
            await self._scheduler.reconcile()
            self._notifier.notify(f"已取消置顶 {defect_id}", "回到按到达顺序处理", "skip", quiet=True)

    async def pin_list(self, list_id: str) -> dict[str, int]:
        """置顶一个清单:对里面没处理完、还没置顶的缺陷各置顶一次,按清单里的顺序追加到置顶列表末尾。

        清单没有置顶状态:之后加进清单的缺陷不会自动置顶,已经置顶的缺陷位置不变。返回新置顶了几个。
        """
        async with self._scheduler.lock:
            record = self._get_list(list_id)
            pinned = set(self._repo.pin_ids())
            todo = [d for d in self._pinnable_in(record) if d.id not in pinned]
            with self._repo.transaction():
                for d in todo:
                    self._repo.add_pin(d.id)
            await self._scheduler.reconcile()
            self._notifier.notify(
                f"已置顶 {len(todo)} 个缺陷" if todo else "没有需要置顶的缺陷",
                f"「{record.name}」",
                "ok" if todo else "skip",
                quiet=True,
            )
            return {"count": len(todo)}

    async def unpin_list(self, list_id: str) -> dict[str, int]:
        """取消置顶一个清单:对里面的缺陷各取消一次(不管当初是不是通过这个清单置顶的)。返回取消了几个。"""
        async with self._scheduler.lock:
            record = self._get_list(list_id)
            ids = {d.id for d in self._pinnable_in(record)}
            hit = [i for i in self._repo.pin_ids() if i in ids]
            self._repo.remove_pins(hit)
            await self._scheduler.reconcile()
            self._notifier.notify(
                f"已取消 {len(hit)} 个缺陷的置顶" if hit else "里面没有置顶的缺陷",
                f"「{record.name}」",
                "skip",
                quiet=True,
            )
            return {"count": len(hit)}

    async def start_manually(self, defect_id: str) -> None:
        """只在自动关闭时安排一条已排队的缺陷。不丢进度,不插队。"""
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            if self._scheduler.auto_process_on():
                raise DomainError("自动处理已开启,轮到这个缺陷时会自动开始。")
            if defect.state != "queued":
                raise DomainError("只有排队中的缺陷可以手动开始处理。")
            self._repo.add_manual_start(defect_id)
            await self._scheduler.reconcile()

    async def process_now(self, defect_id: str) -> None:
        """立即处理:暂停正在处理的缺陷(保存进度,稍后自动恢复),把这个缺陷放到置顶列表最前面并马上开始。

        和「置顶」的区别:置顶追加到末尾、不打断置顶的缺陷;立即处理插到最前、打断一切。
        """
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            if defect.state == "waiting_reply":
                raise DomainError("正在等对方补充信息,不能立即处理。可以点「继续处理」用现有信息判断")
            if defect.state not in ("queued", "paused", "analyzing"):
                raise DomainError("这个缺陷不需要处理")
            self._repo.add_pin_front(defect_id)
            current = next((d for d in self._repo.all_defects() if d.state == "analyzing" and d.id != defect_id), None)
            if current:
                await self._scheduler.pause_now(current, "preempted", yielded=True)
            if defect.state == "paused" and defect.pause and defect.pause.cause == "user":
                self._requeue(defect)  # 转给用户的缺陷,用户点了立即处理就是要它现在做
            elif defect.state == "paused":
                self._repo.add_forced(defect_id)  # 让位的:自动处理关着时也要接着做
            await self._scheduler.reconcile()
            if current:
                self._notifier.notify(
                    f"立即处理 {defect_id}",
                    f"{current.id} 已暂停并保存进度,{self._scheduler.resume_hint()}",
                    "warn",
                    defect_id,
                )
            else:
                self._notifier.notify(f"立即处理 {defect_id}", "已放到置顶列表最前面", "ok", defect_id, quiet=True)

    async def resume(self, defect_id: str) -> None:
        """转给你的缺陷(出错、信息不足),你处理后点「继续」:重新排队,不受自动处理开关和每日额度限制。
        给别的缺陷让位的缺陷在自动处理关着时也点「继续处理」:强制接着做(排在处理顺序里,不打断正在处理的)。"""
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            if defect.state == "paused" and defect.pause is not None and defect.pause.cause == "preempted":
                if defect.pause.yielded and not self._scheduler.auto_process_on():  # 开着时它会自己恢复,什么都不用做
                    self._repo.add_forced(defect_id)
                    await self._scheduler.reconcile()
                return
            if defect.state != "paused" or defect.pause is None or defect.pause.cause != "user":
                return
            self._requeue(defect)
            self._scheduler.recorder.resumed(defect_id)
            await self._scheduler.reconcile()

    async def continue_waiting(self, defect_id: str) -> None:
        """不等了:等待补充的缺陷用现有的信息重新判断,不受额度限制。"""
        async with self._scheduler.lock:
            await self._need_asker().continue_waiting(defect_id)

    async def nudge(self, defect_id: str) -> None:
        """催一下:在评论区再 @ 创建人一次(算一次 @,24 小时内只能一次)。"""
        async with self._scheduler.lock:
            await self._need_asker().nudge(defect_id)

    def _need_asker(self) -> Asker:
        if self._asker is None:
            raise DomainError("飞书还没有接入,没有等待补充的缺陷。")
        return self._asker

    def _requeue(self, defect: Defect) -> None:
        """转给用户的缺陷重新排队:去掉暂停信息、保留已有进度(开始时接着做),强制处理(不受额度限制)。"""
        defect.pause = None
        defect.state = "queued"
        self._repo.save_defect(defect)
        self._repo.add_forced(defect.id)

    async def reconcile(self) -> None:
        """重新决策一次。设置里的额度或开关改了、时钟变了之后调用,让新的额度马上生效。"""
        async with self._scheduler.lock:
            await self._scheduler.reconcile()

    # ---------------------------------------------------------------- 补充信息

    async def add_note(self, defect_id: str, text: str, images: list[bytes]) -> DefectNote:
        """给缺陷加一条补充(文字和/或图片)。除已接受外的状态都可以。

        只有正在处理的缺陷会受影响:打断这一轮、带着补充接着做;其它状态只记录。
        """
        log.info("用户给 %s 添加补充信息(文字 %d 字,图片 %d 张)", defect_id, len(text), len(images))
        store = self._need_attachments()
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            self._check_notes_editable(defect)
            validate_note(text, images, len(defect.notes))
            note_id = uuid.uuid4().hex[:12]
            names = store.save(defect_id, note_id, images)
            note = DefectNote(
                id=note_id, text=text.strip(), images=[NoteImage(name=n) for n in names], created_at=self._clock()
            )
            defect.notes.append(note)
            try:
                self._repo.save_defect(defect)
            except BaseException:
                store.delete_note(defect_id, note_id)  # 没存成,图片不留孤儿文件
                raise
            if defect.state == "analyzing":
                # 正在处理:补充已经存好,立刻返回。打断这一轮(最多要等 AI 停下 30 秒)放到后台做,不让用户干等
                self._spawn(self._interrupt_for_note(defect_id))
            self._bus.changed()  # 其它状态只记录:排队中的下次处理自带,待审核、已跳过、已拒绝的点「重新处理」才生效
            return note

    async def _interrupt_for_note(self, defect_id: str) -> None:
        """打断正在处理的缺陷并马上接着做,让刚加的补充带进去(保留已有的结论、会话和修改)。"""
        try:
            async with self._scheduler.lock:
                defect = self._repo.get_defect(defect_id)
                if defect is None or defect.state != "analyzing":  # 等锁期间已经处理完或被别的操作改了,补充只记录
                    return
                await self._scheduler.interrupt_and_continue(defect)
                await self._scheduler.reconcile()
        except Exception:
            log.exception("为 %s 的补充信息打断处理失败", defect_id)

    async def delete_note(self, defect_id: str, note_id: str) -> None:
        """删除一条补充和它的图片。补充不能编辑,写错了删掉重加。"""
        store = self._need_attachments()
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            self._check_notes_editable(defect)
            if not any(n.id == note_id for n in defect.notes):
                raise NotFound("这条补充不存在")
            defect.notes = [n for n in defect.notes if n.id != note_id]
            self._repo.save_defect(defect)
            store.delete_note(defect_id, note_id)
            self._bus.changed()

    def note_image_path(self, defect_id: str, note_id: str, name: str) -> Path:
        """补充里一张图片的文件路径。缺陷、补充或图片不存在都是 404。"""
        defect = self._get_defect(defect_id)
        note = next((n for n in defect.notes if n.id == note_id), None)
        if note is None or name not in {i.name for i in note.images}:
            raise NotFound("图片不存在")
        return self._need_attachments().path_for(defect_id, note_id, name)

    def _need_attachments(self) -> AttachmentStore:
        if self._attachments is None:
            raise DomainError("补充信息暂时不可用")
        return self._attachments

    @staticmethod
    def _check_notes_editable(defect: Defect) -> None:
        if defect.state == "accepted":
            raise DomainError("已接受的缺陷不能再添加或删除补充信息")

    # ---------------------------------------------------------------- 清单(只是分组)

    async def create_list(self, name: str, defect_ids: list[str]) -> str:
        name = self._valid_name(name)
        async with self._scheduler.lock:
            ids = [r.id for r in self._repo.all_lists()]
            number = max((int(m.group(1)) for i in ids if (m := re.fullmatch(r"L-(\d+)", i))), default=0) + 1
            record = ListRecord(
                id=f"L-{number:04d}", name=name, created_at=self._clock(), defect_ids=list(dict.fromkeys(defect_ids))
            )
            self._repo.save_list(record)
            self._bus.changed()
            self._notifier.notify(f"已创建清单「{name}」", f"{len(record.defect_ids)} 个缺陷", "ok", quiet=True)
            return record.id

    async def update_list(self, list_id: str, name: str, defect_ids: list[str]) -> None:
        name = self._valid_name(name)
        async with self._scheduler.lock:
            record = self._get_list(list_id)
            record.name = name
            archived = self._repo.archived_ids()
            visible_ids = list(dict.fromkeys(i for i in defect_ids if i not in archived))
            # 归档项不会出现在编辑表单里,保存时继续保留其清单关系。
            record.defect_ids = [*visible_ids, *(i for i in record.defect_ids if i in archived)]
            self._repo.save_list(record)
            self._bus.changed()
            self._notifier.notify(f"已保存「{name}」", f"{len(visible_ids)} 个缺陷", "ok", quiet=True)

    async def delete_list(self, list_id: str) -> None:
        """删除清单。里面缺陷的置顶、处理都不受影响。"""
        async with self._scheduler.lock:
            record = self._get_list(list_id)
            self._repo.delete_list(list_id)
            self._bus.changed()
            self._notifier.notify(f"已删除清单「{record.name}」", "清单里的缺陷仍然在,会照常处理", "skip", quiet=True)

    async def add_to_list(self, list_id: str, defect_id: str) -> None:
        async with self._scheduler.lock:
            record = self._get_list(list_id)
            self._get_defect(defect_id)
            if defect_id not in record.defect_ids:
                record.defect_ids.append(defect_id)
            self._repo.save_list(record)
            self._bus.changed()
            self._notifier.notify(f"已添加到「{record.name}」", defect_id, "ok", quiet=True)

    async def remove_from_list(self, list_id: str, defect_id: str) -> None:
        async with self._scheduler.lock:
            record = self._get_list(list_id)
            record.defect_ids = [i for i in record.defect_ids if i != defect_id]
            self._repo.save_list(record)
            self._bus.changed()
            self._notifier.notify(f"已从「{record.name}」中删除", defect_id, "skip", quiet=True)

    # ---------------------------------------------------------------- 审核

    async def reject(
        self, defect_id: str, keep_changes: bool, category: RejectCategory, reason: str | None = None
    ) -> None:
        log.info("用户拒绝 %s(类别 %s,保留修改:%s)", defect_id, category, keep_changes)
        async with self._scheduler.lock:
            defect = self._get_review_defect(defect_id)
            self._check_not_accepting(defect_id)
            await self._undo_unpushed_accept(defect_id)
            defect.state = "rejected"
            defect.outcome = Rejected(
                category=category, keep_changes=keep_changes, reason=(reason or "").strip() or None
            )
            self._repo.save_defect(defect)
            self._scheduler.record_resolved(defect)
            if not keep_changes:  # 丢弃:删掉它的分支和检查点。保留修改的做法见设计文档第 6 节(待实现)
                await self._scheduler.discard_progress(defect_id)
            await self._scheduler.reconcile()
            self._notifier.notify(
                f"已拒绝 {defect_id}", "AI 修改已保留到工作区" if keep_changes else "AI 修改已丢弃", "skip"
            )

    async def pass_(self, defect_id: str, category: PassCategory, reason: str | None = None) -> None:
        label = USER_PASS_CATEGORY_LABEL.get(category)
        if label is None:  # 自动跳过专用的类别(ai_unfixable 等)不能由用户提交
            raise DomainError("请选择跳过的原因类别")
        reason = (reason or "").strip() or label  # 没写原因就用类别的显示名,和前端的假后端一致
        log.info("用户跳过 %s(类别 %s)", defect_id, category)
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            handed_to_user = defect.state == "paused" and defect.pause is not None and defect.pause.cause == "user"
            if not handed_to_user:  # 转给用户的缺陷(出错、信息不足)也可以直接跳过,不用等到待审核
                defect = self._get_review_defect(defect_id)
                self._check_not_accepting(defect_id)
                await self._undo_unpushed_accept(defect_id)
            defect.pause = None
            defect.state = "passed"
            defect.outcome = Passed(auto=False, category=category, reason=reason)
            self._repo.save_defect(defect)
            self._scheduler.record_resolved(defect)
            await self._scheduler.reconcile()
            self._notifier.notify(f"已跳过 {defect_id}", reason, "skip")

    async def reprocess(self, defect_id: str) -> None:
        """重新处理:补充了信息、或者觉得 AI 判断错了,保留之前的探索,只丢弃已得出的结论,结合最新信息再评估一遍。

        除「已接受」外所有状态都可以(已接受的已经 push 并打了包,不能重来)。做这些事:
          1. 从飞书重读这一条缺陷的最新内容,只覆盖来自飞书的字段(标题、描述、优先级、类型、需求、版本、项目)。
             处理状态、所在清单、补充信息属于 FixMate,不动。飞书里它已不在待处理里就拒绝,保持原状。
          2. 正在处理的先停下。丢弃结论:方案、结果、等待、暂停信息、检查点、接受进度、方案基线。
          3. **保留**信息:AI 会话(判断的、修复的)、修复分支和里面的修改、费用、补充、到达时间、置顶。
             修复分支已经不在了(拒绝时丢弃了),修复会话对应的修改也没了,留着会误导 AI,所以一并丢弃。
          4. 状态改回排队中,按既定规则排队(不加强制标记,受自动处理的额度限制)。重新开始时 `step` 为空,
             图从判断开始:判断接着上次的判断会话,建工作目录沿用已有的分支,改代码接着修复会话。
        """
        log.info("用户对 %s 重新处理", defect_id)
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            if defect.state == "accepted":
                raise DomainError("已接受的缺陷不能重新处理")
            self._check_not_accepting(defect_id)
            latest = await self._latest_from_feishu(defect_id)  # 先读飞书:读不到就拒绝,此时还什么都没动
            if defect.state == "analyzing":
                await self._scheduler.pause_now(defect, "preempted")  # 进度保存好(改了一半的修改存成临时提交)
            defect = self._get_defect(defect_id)  # 暂停期间它可能恰好处理完了,以最新的为准
            await self._undo_unpushed_accept(defect_id)
            target = self._repo.get_work_target(defect_id)
            assignment = latest.project if latest is not None else defect.project
            if self._projects and target and assignment != target.project_name:
                await self._scheduler.discard_progress(defect_id)
                branch_kept = False
            else:
                branch_kept = await self._scheduler.reset_progress(defect_id)
            update: dict = {
                "state": "queued",
                "outcome": None,
                "step": None,
                "pause": None,
                "rebased": None,
                "fix": None,
                "needs_recheck": None,
                "accept_error": None,
                "wait": None,  # 重新处理是新的一轮:@ 次数从头算
                "source_changed": None,  # 已经按飞书上最新的内容重来,不再是过时的
            }
            if latest is not None:
                update |= {
                    k: getattr(latest, k)
                    for k in ("title", "description", "priority", "type", "requirement", "version", "project")
                }
                update["skip_reason"] = latest.skip_reason
            with self._repo.transaction():
                self._repo.save_defect(defect.model_copy(update=update))
                self._repo.delete_accept_record(defect_id)
                self._repo.delete_fix_base(defect_id)
                self._repo.remove_manual_start(defect_id)
                if not branch_kept:
                    self._repo.delete_session_id(defect_id)
            self._scheduler.recorder.reprocessed(defect_id)
            self._repo.add_forced(defect_id)  # 用户主动点的:不受自动处理总开关和每日额度限制(排队顺序仍照常规则)
            await self._scheduler.reconcile()
            self._notifier.notify(f"已重新处理 {defect_id}", "保留了之前的探索,已按最新信息重新排队", "ok", defect_id)

    async def _latest_from_feishu(self, defect_id: str) -> Defect | None:
        """飞书上的最新内容。没接飞书就返回 None(只重置本地);飞书里找不到它就拒绝。"""
        if self._feishu is None:
            return None
        try:
            latest = await self._feishu.fetch_one(defect_id)
        except Exception as e:  # 读不到最新内容时不能悄悄用旧内容重来:那样 AI 会再次基于同样的信息跳过
            raise DomainError(f"读取飞书上的最新内容失败:{e}") from e
        if latest is None:
            raise DomainError("飞书里这条缺陷已经不在你的待处理里了(可能被改派、关闭或终止),不能重新处理。")
        return latest

    async def open_review(self, defect_id: str, kind: Literal["diff", "editor"] = "diff") -> None:
        """去审核(diff):让审核目录停在修复提交上,用设置里的外部 git 客户端打开。
        在编辑器中打开(editor):同一个审核目录,用设置里的代码编辑器打开,看整个项目。只对待审核的缺陷。"""
        async with self._scheduler.lock:
            self._get_review_defect(defect_id)
            if defect_id in self._accepting:
                raise DomainError("这个缺陷正在接受并发布,临时分支可能已经删除,不能再打开审核")
            project = self._projects.for_defect(defect_id) if self._projects else None
            reviewer = project.reviewer if project else self._reviewer
            if reviewer is None:
                raise DomainError("当前模式不支持跳转到外部工具")
            if kind == "editor":
                await reviewer.open_in_editor(defect_id)
            else:
                await reviewer.open(defect_id)

    def is_accepting(self, defect_id: str) -> bool:
        return defect_id in self._accepting

    def has_active_accepts(self) -> bool:
        return bool(self._accepting)

    async def accept(
        self, defect_id: str, prefix: str = "", *, target_project: str | None = None,
        target_branch: str | None = None, target_job: str | None = None, fix_commit: str | None = None,
    ) -> None:  # fmt: skip
        """接受方案,在后台执行;多项目模式只接受与确认框一致的那份方案和目标。"""
        async with self._scheduler.lock:
            defect = self._get_review_defect(defect_id)
            if defect_id in self._accepting:
                return
            if defect.accept_error is not None and defect.accept_error.kind == "conflict":
                raise DomainError("这个缺陷有没解决的冲突:请在工作目录解决后点「我已解决冲突」;或点「重新处理」。")
            if self._closing:
                raise DomainError("引擎正在停止,请稍后再试。")
            project = self._projects.for_defect(defect_id) if self._projects else None
            record = self._repo.get_accept_record(defect_id)
            job = None
            if project:
                assert self._projects is not None and defect.fix is not None
                target, job = self._projects.publication_target(defect)
                started = not self._is_fresh_accept(defect_id)
                if started and (record.work_target != target or record.fix_commit != defect.fix.commit):
                    raise DomainError("与已有发布记录的工作区或修复提交不一致,不能重新发布。")
                if not started and (issue := self._projects.issue(defect)):
                    raise DomainError(issue)
                if not started and (target_project, target_branch, target_job or None, fix_commit) != (
                    target.project_name,
                    target.branch,
                    job,
                    defect.fix.commit,
                ):
                    raise DomainError("审核时的方案或发布目标已变更,请刷新详情后重新确认。")
                if not started and self._require_jenkins_job and not job:
                    raise DomainError(f"项目「{target.project_name}」还没有匹配的 Jenkins 任务。")
                if record.done < PUSHED_STEPS:
                    self._check_publish_slot(project, defect_id)
                    self._publishing[target.project_id] = defect_id
            accepter = project.accepter if project else self._accepter
            if reason := accepter.unavailable_reason():
                self._release_publish_slot(project, defect_id)
                raise DomainError(reason)
            self._accepting.add(defect_id)
        self._bus.changed()
        self._spawn(self._run_accept(defect, prefix, project, job))

    def _check_publish_slot(self, project: ProjectRuntime, defect_id: str) -> None:
        assert project.target is not None and self._projects is not None
        owner = self._publishing.get(project.target.project_id)
        if owner and owner != defect_id:
            raise DomainError(f"同一项目的 {owner} 正在合入或推送,请稍后再试。")
        self._projects.check_other_release(project.target, defect_id)

    def _release_publish_slot(self, project: ProjectRuntime | None, defect_id: str) -> None:
        if project and project.target and self._publishing.get(project.target.project_id) == defect_id:
            del self._publishing[project.target.project_id]

    async def _run_accept(
        self, defect: Defect, prefix: str = "", project: ProjectRuntime | None = None, job: str | None = None
    ) -> None:
        try:
            async with self._scheduler.lock:
                fresh = self._get_defect(defect.id)
                if fresh.accept_error:
                    fresh.accept_error = None
                    self._repo.save_defect(fresh)
                    self._bus.changed()
            log.info("开始接受 %s", defect.id)
            if project and self._is_fresh_accept(defect.id) and self._feishu is not None:
                assert project.target is not None
                latest = await self._latest_from_feishu(defect.id)
                if latest is None or latest.project != project.target.project_name:
                    raise DomainError("飞书所属项目已变更,不会合入旧方案。请按新项目重新处理。")
            preaccept = project.preaccept if project else self._preaccept
            if preaccept is not None and self._is_fresh_accept(defect.id):
                updated = await self._run_preaccept(defect, preaccept)
                if updated is None:
                    return
                defect = updated
            if project:
                assert project.target is not None and defect.fix is not None
                defect.project = project.target.project_name
                record = self._repo.get_accept_record(defect.id)
                record.work_target = project.target
                record.fix_commit = defect.fix.commit
                self._repo.save_accept_record(defect.id, record)
            await self._run_steps(defect, prefix, project, job)
        except Exception as e:
            log.exception("接受 %s 意外中断", defect.id)
            await self._record_accept_failure(defect.id, PRECHECK_STEP, str(e))
        finally:
            self._release_publish_slot(project, defect.id)

    def _is_fresh_accept(self, defect_id: str) -> bool:
        """七步还没有开始过。开始过(重试、已经推送)就不能再跑接受前阶段:它会换掉已经推送的提交。"""
        record = self._repo.get_accept_record(defect_id)
        return record.done == 0 and record.running is None

    def _set_note(self, defect_id: str, text: str | None, *, step: int = 0) -> None:
        if text is None:
            self._accept_notes.pop(defect_id, None)
        else:
            self._accept_notes[defect_id] = text
            self._bus.publish(AcceptProgressEvent(defect_id=defect_id, step=step, note=text))
        self._bus.changed()

    async def _run_preaccept(self, defect: Defect, preaccept: PreAccept) -> Defect | None:
        """接受前阶段。返回换成了新方案的缺陷(继续七步);冲突、方案被调整、出错返回 None(已经记下原因)。"""
        try:
            result = await preaccept.run(defect, lambda text: self._set_note(defect.id, text))
        except Exception as e:  # git、AI 出的任何错都要告诉用户,不能让后台任务悄悄死掉。重试会再跑一遍
            log.exception("接受 %s 前核对最新代码失败", defect.id)
            self._set_note(defect.id, None)
            await self._record_accept_failure(defect.id, PRECHECK_STEP, f"接受前取最新代码、核对方案时出错:{e}")
            return None
        self._set_note(defect.id, None)
        if result.kind == "conflict":
            log.info("接受 %s:和最新 main 冲突(%s)", defect.id, "、".join(result.files))
            await self._record_accept_failure(
                defect.id, PRECHECK_STEP, result.message, kind="conflict", files=result.files
            )
            return None
        async with self._scheduler.lock:
            fresh = self._get_defect(defect.id)
            if result.fix is not None:
                fresh.fix = result.fix
                fresh.needs_recheck = False  # 已经基于最新代码核对过
                if result.base:
                    self._repo.save_fix_base(defect.id, result.base)
                self._repo.save_defect(fresh)
        if result.kind == "proceed" and result.base and self._projects:
            record = self._repo.get_accept_record(defect.id)
            # 记录实际检查过的 tip;后面切换主分支与这里检查的版本可能不同。
            record.reviewed_base = result.base
            self._repo.save_accept_record(defect.id, record)
        if result.kind == "adjusted":
            log.info("接受 %s:方案已根据最新代码调整,等用户重新确认", defect.id)
            await self._record_accept_failure(defect.id, PRECHECK_STEP, result.message, kind="adjusted")
            return None
        return self._get_defect(defect.id)

    async def _run_steps(self, defect: Defect, prefix: str, project: ProjectRuntime | None, job: str | None) -> None:
        def progress(step: int, ota: str | None) -> None:
            if step >= PUSHED_STEPS:
                self._accept_notes.pop(defect.id, None)
                self._release_publish_slot(project, defect.id)  # Jenkins 等待不占 Git 发布位置
            self._bus.publish(AcceptProgressEvent(defect_id=defect.id, step=step, ota=ota))

        accepter = project.accepter if project else self._accepter
        preaccept = project.preaccept if project else self._preaccept
        try:
            if project and isinstance(accepter, GraphAccepter):
                recovery = PushRecovery(
                    self._repo, project, defect,
                    note=lambda text: self._set_note(defect.id, text, step=3),
                    validate=lambda: accepter.validate_push(defect.id),
                    handoff=lambda replay: self._return_push_to_review(defect.id, replay),
                )  # fmt: skip
                result = await accepter.accept(
                    defect, progress, prefix, expected_job=job if self._require_jenkins_job else None,
                    push_action=recovery.push,
                )  # fmt: skip
            else:
                result = await accepter.accept(defect, progress, prefix)
        except AcceptReviewRequired:
            self._set_note(defect.id, None)
            return
        except AcceptFailed as e:
            self._set_note(defect.id, None)
            log.warning("接受 %s 在第 %d 步失败:%s", defect.id, e.step + 1, e.message)
            if (
                e.conflict
                and (project is None or e.step == 1)
                and preaccept is not None
                and await self._conflict_after_steps(defect, preaccept)
            ):
                return
            await self._record_accept_failure(defect.id, e.step, e.message)
            return
        except Exception as e:  # 别的执行器抛出的未知错误也要汇报给用户,不能让后台任务悄悄死掉
            log.exception("接受 %s 失败", defect.id)
            await self._record_accept_failure(defect.id, 0, str(e))
            return

        log.info("接受 %s 完成:OTA %s,提交 %s", defect.id, result.ota, result.commit[:10])
        async with self._scheduler.lock:
            fresh = self._get_defect(defect.id)
            fresh.state = "accepted"
            fresh.needs_recheck = None
            fresh.accept_error = None
            fresh.outcome = Accepted(ota=result.ota, commit=result.commit)
            self._repo.save_defect(fresh)
            self._scheduler.record_resolved(fresh)
            self._accepting.discard(defect.id)
            await accepter.forget(defect.id)  # 状态已保存,接受进度可以清掉了
            try:
                await self._scheduler.discard_progress(defect.id)  # 修复阶段留下的检查点也不再需要
            except Exception:
                log.exception("已接受 %s,清理修复进度失败", defect.id)
            self._bus.publish(AcceptProgressEvent(defect_id=defect.id, step=7, ota=result.ota))
            await self._scheduler.reconcile()
            self._notifier.notify(
                f"已接受 {defect.id}", f"OTA {result.ota} 已打包,飞书已评论 #{result.ota}", "ok", defect.id
            )
        await self._refresh_staleness(project)  # 只重算这条目标分支上的关联方案

    async def _return_push_to_review(self, defect_id: str, replay: PushReplay) -> None:
        """Git 现场已经准备好且没有推送,原发布进度不再可续跑。"""
        assert replay.handoff is not None
        async with self._scheduler.lock:
            defect = self._get_defect(defect_id)
            with self._repo.transaction():
                if replay.fix is not None:
                    defect.fix = replay.fix
                    defect.needs_recheck = False
                    self._repo.save_fix_base(defect_id, replay.tip)
                defect.accept_error = replay.handoff
                self._repo.save_defect(defect)
                self._repo.delete_accept_record(defect_id)
            self._accepting.discard(defect_id)
            self._accept_notes.pop(defect_id, None)
            self._bus.publish(
                AcceptProgressEvent(defect_id=defect_id, step=3, error=replay.handoff.message, kind=replay.handoff.kind)
            )
            self._notifier.notify(f"{defect_id} 需要你确认", replay.handoff.message, "warn", defect_id)
            self._bus.changed()

    async def _conflict_after_steps(self, defect: Defect, preaccept: PreAccept) -> bool:
        """七步里把修复放进 main 时冲突了(快速通道里 git 偶发的):重试没有用,改走冲突现场。成功返回 True。"""
        try:
            files = await preaccept.conflict_site(defect)
        except Exception:
            log.exception("准备 %s 的冲突现场失败", defect.id)
            return False
        self._repo.delete_accept_record(defect.id)  # 没有任何一步真正生效(放进 main 没成功,本地 main 已对齐回远端)
        await self._record_accept_failure(
            defect.id, PRECHECK_STEP, conflict_message(files), kind="conflict", files=files
        )
        return True

    async def conflict_resolved(self, defect_id: str) -> None:
        """用户在冲突现场解决了冲突(做完 `git rebase --continue`):校验、更新方案,回到待审核请他重新确认。后台执行。"""
        async with self._scheduler.lock:
            defect = self._get_review_defect(defect_id)
            project = self._projects.for_defect(defect_id) if self._projects else None
            preaccept = project.preaccept if project else self._preaccept
            if preaccept is None:
                raise DomainError("当前模式不支持这个操作")
            if defect.accept_error is None or defect.accept_error.kind != "conflict":
                raise DomainError("这个缺陷没有待解决的冲突")
            if defect_id in self._accepting:
                return
            self._accepting.add(defect_id)
        self._bus.changed()
        self._spawn(self._run_resolved(defect, preaccept))

    async def _run_resolved(self, defect: Defect, preaccept: PreAccept) -> None:
        assert defect.accept_error is not None
        files = list(defect.accept_error.files)
        try:
            result = await preaccept.conflict_resolved(defect, lambda text: self._set_note(defect.id, text))
        except Exception as e:  # 校验没通过(变基没结束、有未提交的改动、语法错误……):原因让用户看懂,他改好后可以再点
            self._set_note(defect.id, None)
            log.warning("%s 解决冲突后的校验没通过:%s", defect.id, e)
            await self._record_accept_failure(defect.id, PRECHECK_STEP, str(e), kind="conflict", files=files)
            return
        self._set_note(defect.id, None)
        log.info("%s 的冲突已解决,方案已更新,等用户重新确认", defect.id)
        async with self._scheduler.lock:
            fresh = self._get_defect(defect.id)
            fresh.fix = result.fix
            fresh.needs_recheck = False
            if result.base:
                self._repo.save_fix_base(defect.id, result.base)
            self._repo.save_defect(fresh)
        await self._record_accept_failure(defect.id, PRECHECK_STEP, result.message, kind="adjusted")

    async def _refresh_staleness(self, project: ProjectRuntime | None = None) -> None:
        if self._staleness is None:
            return
        try:
            await self._staleness.refresh(project_id=project.target.project_id if project and project.target else None)
        except Exception:  # 只是提示,不能因此让接受的后台任务报错
            log.exception("重算方案是否过期失败")

    async def _record_accept_failure(
        self, defect_id: str, step: int, message: str, *, kind: Literal["conflict", "adjusted"] | None = None,
        files: list[str] | None = None,
    ) -> None:  # fmt: skip
        """接受失败:缺陷仍是待审核,记下卡在哪一步和原因,用户再点接受会从这一步继续。
        kind 不为空时不是普通失败:冲突(现场在审核目录)或方案被 AI 调整了(请重新确认)。"""
        async with self._scheduler.lock:
            fresh = self._get_defect(defect_id)
            fresh.accept_error = AcceptError(step=step, message=message, kind=kind, files=files or [])
            self._repo.save_defect(fresh)
            self._accepting.discard(defect_id)
            self._bus.publish(AcceptProgressEvent(defect_id=defect_id, step=step, error=message, kind=kind))
            self._notifier.notify(f"接受 {defect_id} 失败", message, "warn", defect_id)
            self._bus.changed()

    async def recover_accepts(self) -> None:
        """启动时调用:上次程序退出时还在接受中的缺陷,标出卡在哪一步,让用户确认后重试。"""
        async with self._scheduler.lock:
            unfinished = (
                self._accepter.unfinished()
                if not self._projects
                else {
                    defect_id: min(record.running if record.running is not None else record.done, 6)
                    for defect_id, record in self._repo.unfinished_accepts().items()
                    if record.done or record.running is not None
                }
            )
            for defect_id, step in unfinished.items():
                defect = self._repo.get_defect(defect_id)
                if defect is None or defect.state != "review":
                    if not self._projects:
                        await self._accepter.forget(defect_id)
                    elif defect and defect.state == "accepted":
                        self._repo.delete_accept_record(defect_id)
                    # 无法核实归属时留存,不把可能已推送的记录当作可清理。
                    continue
                if defect.accept_error is not None:
                    continue  # 这次失败已经有具体原因,不是一次无回执的中断
                defect.accept_error = AcceptError(
                    step=step,
                    message="上次接受到这一步时程序中断了,无法确认这一步是否已经生效。请先检查,再点「重试接受」。",
                )
                self._repo.save_defect(defect)
                self._notifier.notify(f"接受 {defect_id} 上次没有做完", defect.accept_error.message, "warn", defect_id)

    # ---------------------------------------------------------------- 通知

    async def mark_notifications_read(self) -> None:
        async with self._scheduler.lock:
            self._repo.mark_notifications_read()
            self._bus.changed()

    # ---------------------------------------------------------------- 开发调试(仅 dev 模式)

    async def simulate_new_defect(self) -> Defect:
        """模拟从飞书收到一个新缺陷。"""
        async with self._scheduler.lock:
            n = self._repo.next_counter("simulated_defect")
            title, type_, priority, requirement, version = _NEW_DEFECT_POOL[(n - 1) % len(_NEW_DEFECT_POOL)]
            creator_key, creator_name = list(FAKE_CREATORS.items())[(n - 1) % len(FAKE_CREATORS)]
            defect = Defect(
                id=f"{'SUG' if type_ == '建议' else 'BUG'}-{2490 + n}",
                title=title,
                type=type_,  # type: ignore[arg-type]
                priority=priority,  # type: ignore[arg-type]
                requirement=requirement,
                version=version,
                reporter="飞书同学",
                created_at=self._clock(),
                description=f"(模拟的新缺陷){title}。",
                state="queued",
                creator_key=creator_key,
                creator_name=creator_name,
            )
            self._repo.save_defect(defect)
            self._scheduler.recorder.arrived(defect)
            self._notify_arrived(defect.id, f"{defect.id} · {defect.priority} · {defect.title}")
            await self._scheduler.reconcile()
            return defect

    async def sync_from_feishu(self, incoming: list[Defect]) -> int:
        """轮询拿到了完整的「我的待处理」:新缺陷导入,已有缺陷的变化(被改了、被拿走、被重新打开)按
        `services/feishu_sync.py` 的规则处理。返回新增了几条缺陷。只有拉取成功(列表完整)时才调用。"""
        added = await self.import_defects(incoming)
        if self._sync is not None:
            await self._sync.apply(incoming)
        return added

    async def import_defects(self, incoming: list[Defect]) -> int:
        """导入从飞书拉取到的缺陷。已存在的不覆盖(处理状态以本地为准),返回新增的数量。"""
        async with self._scheduler.lock:
            known = self._repo.known_defect_ids()
            new = [d for d in incoming if d.id not in known]
            if not new:
                return 0
            with self._repo.transaction():
                for d in new:
                    self._repo.save_defect(d)
                    self._scheduler.recorder.arrived(d)
            if len(new) == 1:
                d = new[0]
                self._notify_arrived(d.id, f"{d.id} · {d.priority} · {d.title}")
            else:  # 第一次同步可能一下子来很多,合并成一条,不刷屏
                self._notify_arrived(None, f"共 {len(new)} 条")
            await self._scheduler.reconcile()
            return len(new)

    def _notify_arrived(self, defect_id: str | None, body: str) -> None:
        if self._scheduler.settings().auto_process:
            self._notifier.notify(
                "收到新缺陷 · 已排队自动处理", body, "new", defect_id, category="new_defect", system="new_defect"
            )
        else:
            self._notifier.notify(
                "收到新缺陷 · 自动处理已关闭",
                f"{body} · 置顶,或点「开始处理」才会处理",
                "warn",
                defect_id,
                category="new_defect",
                system="new_defect",
            )

    async def add_defects(self, defects: list[Defect]) -> None:
        async with self._scheduler.lock:
            with self._repo.transaction():
                for d in defects:
                    self._repo.save_defect(d)
            await self._scheduler.reconcile()

    async def reset(self) -> None:
        """清空并重新灌入演示数据。"""
        async with self._scheduler.lock:
            await self._scheduler.halt()
            for old in self._repo.all_defects():
                await self._scheduler.discard_progress(old.id)  # 旧的分支和检查点不能带到新的演示数据里
            with self._repo.transaction():
                self._repo.clear_all()
                apply_seed(self._repo, self._clock.now())
            if self.after_seed is not None:
                await self.after_seed()  # 必须在开始处理之前:否则 AI 先开始了,重置要等这一步做完才返回
            self._scheduler.recover_interrupted()  # 演示数据里有「处理中」的缺陷,要让它真正跑起来
            await self._scheduler.reconcile()

    # ---------------------------------------------------------------- 内部

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _decorate(self, defect: Defect, pins: list[str]) -> Defect:
        """读取时补上算出来、不存库的字段:是否置顶、是否正在接受中(和做到第几步)。"""
        defect.pinned = True if defect.is_undone and defect.id in pins else None
        if defect.id in self._accepting:
            record = self._repo.get_accept_record(defect.id)
            defect.accepting = AcceptingInfo(step=record.done, ota=record.ota, note=self._accept_notes.get(defect.id))
        else:
            defect.accepting = None
        if self._projects:
            record = self._repo.get_accept_record(defect.id)
            target = record.work_target or self._repo.get_work_target(defect.id)
            defect.release_locked = self._project_release_locked(defect.id)
            if target:
                defect.target_project, defect.target_branch = target.project_name, target.branch
                defect.target_job = (
                    record.jenkins_target.job
                    if record.jenkins_target
                    else next(
                        (p.job for p in self._projects.settings().jenkins_projects if p.key == target.project_name),
                        None,
                    )
                )
            if defect.is_undone or defect.state == "review":
                defect.project_issue = self._projects.issue(defect, check_assignment=self._is_fresh_accept(defect.id))
                if (
                    defect.state == "review"
                    and not defect.project_issue
                    and self._require_jenkins_job
                    and self._is_fresh_accept(defect.id)
                    and not defect.target_job
                ):
                    defect.project_issue = "还没有配置和项目名一致的 Jenkins 任务。"
        return defect

    def _pinnable_in(self, record: ListRecord) -> list[Defect]:
        """清单里没处理完、能置顶的缺陷(排队中、处理中、等待补充、已暂停),按清单里的顺序。"""
        by_id = {d.id: d for d in self._repo.all_defects()}
        return [by_id[i] for i in record.defect_ids if i in by_id and by_id[i].is_undone]

    async def comments(self, defect_id: str) -> list[FeishuComment]:
        """缺陷在飞书评论区里的全部评论,实时读取(不存库,始终是最新的)。读不到就说明原因。"""
        self._get_defect(defect_id)
        if self._feishu is None:
            raise DomainError("还没有接入飞书,看不到评论")
        try:
            thread = await self._feishu.fetch_thread(defect_id)
        except Exception as e:
            raise DomainError(f"读取飞书评论失败:{e}") from e
        return [
            FeishuComment(author=c.author_name, at=c.created_at, text=comment_text(c.content), own=c.is_own)
            for c in thread
            if comment_text(c.content)
        ]

    def _project_release_locked(self, defect_id: str) -> bool:
        record = self._repo.get_accept_record(defect_id)
        return bool(record.done >= 2 or record.pushed_commit or (record.running is not None and record.running >= 1))

    def _check_not_accepting(self, defect_id: str) -> None:
        """拒绝、跳过、重新处理之前:正在接受的不行;接受失败但已经推送到 main 的也不行(代码已经在 main 里了,
        只能重试接受完成剩下的打包和回写)。"""
        if defect_id in self._accepting:
            raise DomainError("这个缺陷正在接受并发布,完成前不能跳过、拒绝或重新处理")
        record = self._repo.get_accept_record(defect_id)
        if self._projects and self._project_release_locked(defect_id):
            raise DomainError("这次接受已开始合入或推送,为保留现场不能丢弃或重新处理,请先重试接受。")
        if record.done >= PUSHED_STEPS or record.pushed_commit:
            raise DomainError("修复已经推送到 main,不能再拒绝、跳过或重新处理;请重试接受,完成剩下的步骤")

    async def _undo_unpushed_accept(self, defect_id: str) -> None:
        """接受失败在推送之前(修复可能已经放进专属仓库的本地 main、还没推送):把本地 main 对齐回远端、清掉接受进度。
        不清的话,本地 main 上留着这个修复,下一个缺陷接受时会被一起推出去。"""
        record = self._repo.get_accept_record(defect_id)
        if self._projects:  # 已经可能合入时保留现场;这里只清理尚未影响主分支的记录
            if self._project_release_locked(defect_id):
                raise DomainError("发布已有进度,不能清理这次记录。")
            self._repo.delete_accept_record(defect_id)
            return
        if record.done == 0 and record.running is None:
            return
        if record.done >= 1 and self._preaccept is not None:  # 第 1 步(放进 main)完成过:本地 main 上可能有它
            try:
                await self._preaccept.reset_main()
            except Exception:  # 清不掉也不能挡住用户的操作:记日志,下一次接受前阶段的同步会再对齐
                log.exception("把本地 main 对齐回远端失败(%s)", defect_id)
        self._repo.delete_accept_record(defect_id)

    def _get_defect(self, defect_id: str) -> Defect:
        defect = self._repo.get_defect(defect_id)
        if defect is None or self._repo.active_archive(defect_id) is not None:
            raise NotFound("缺陷不存在")
        return defect

    def _get_review_defect(self, defect_id: str) -> Defect:
        defect = self._get_defect(defect_id)
        if defect.state != "review" or defect.fix is None:
            raise DomainError("只有待审核的缺陷才能这样操作")
        return defect

    def _get_list(self, list_id: str) -> ListRecord:
        record = next((r for r in self._repo.all_lists() if r.id == list_id), None)
        if record is None:
            raise NotFound("清单不存在")
        return record

    @staticmethod
    def _valid_name(name: str) -> str:
        name = name.strip()
        if not name:
            raise DomainError("请先给清单起个名字")
        return name

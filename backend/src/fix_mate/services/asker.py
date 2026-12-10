"""信息不足时 @ 创建人并等待补充。

AI 判断描述太不清楚时,不跳过也不瞎改,而是在飞书评论区 @ 创建人问几个具体的问题,然后等他回复:

    AI 判断信息不足 ──▶ ask ──▶ waiting_reply(不占 AI,不在处理顺序里)
                                    │ 轮询发现对方回复(check_waiting)
                                    ├──▶ 重新排队、强制处理(不受额度限制),重新判断,评论区已经带着回复
                                    │       └─ 还是不够:再问一轮;问满 3 次:回复过就转给你,没回复过才自动跳过
                                    └ 等满 3 天没人回复 ──▶ 自动跳过(timeout)

规则(和前端假后端 `web/src/mock/engine.ts` 一致):
- 一个缺陷最多向创建人提问 3 次(`question_count`,数 `wait.thread` 里 AI 的提问,
  不含 `nudge=True` 的催一下);催一下不占次数,只受 24 小时一次的限制;
- 催一下 24 小时内只能一次;最多等 3 天;
- 创建人就是你自己、设置里关了「@ 创建人」、或者不知道创建人是谁:不 @,转给你处理(暂停,原因 needs_info)。

等待状态全部存在缺陷自己的 `wait` 里,重启后接着等。并发约定同调度器:修改缺陷要持有 `scheduler.lock`。
带「(持锁)」的方法由调用者持有锁;`check_waiting` 自己管锁,并且**不在持锁时访问飞书**(命令行最多等 60 秒,
不能让所有操作陪着等)。
"""

import logging
import re
from datetime import timedelta

from fix_mate.clock import Clock
from fix_mate.domain.models import Defect, Passed, Repro, WaitInfo, WaitMessage
from fix_mate.domain.questions import GENERIC_QUESTION, sanitize_questions
from fix_mate.engine.external import Feishu, ThreadComment
from fix_mate.services.errors import DomainError, NotFound
from fix_mate.services.events import EventBus
from fix_mate.services.notifier import Notifier
from fix_mate.services.scheduler import Scheduler
from fix_mate.store.repository import Repository

log = logging.getLogger(__name__)

#: 一个缺陷最多向创建人提问几次(每次提问都是一轮)。催一下不占次数,只受「24 小时一次」限制
MAX_QUESTIONS = 3
MAX_ROUNDS = MAX_QUESTIONS
WAIT_DAYS = 3
#: 催一下的最小间隔
NUDGE_GAP = timedelta(hours=24)

AI_NAME = "FixMate"
NUDGE_TEXT = "还在等你补充,方便的话看一下上面的问题。"

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def mention_count(defect: Defect) -> int:
    """AI 已经在这个缺陷的评论区 @ 过几次(提问 + 催一下),从对话记录里数出来。只用于统计。"""
    return sum(1 for m in defect.wait.thread if m.who == "ai") if defect.wait else 0


def question_count(defect: Defect) -> int:
    """AI 已经向创建人提问过几次(不含催一下)。到 MAX_QUESTIONS 就不再问了。"""
    return sum(1 for m in defect.wait.thread if m.who == "ai" and not m.nudge) if defect.wait else 0


def has_replies(defect: Defect) -> bool:
    return bool(defect.wait and any(m.who == "human" for m in defect.wait.thread))


def ask_text(questions: list[str]) -> str:
    """评论正文:编号列出问题(评论是 markdown,一行一个才会渲染成列表)。"""
    return "信息还不够,请补充:\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))


class Asker:
    def __init__(
        self,
        repo: Repository,
        scheduler: Scheduler,
        feishu: Feishu,
        notifier: Notifier,
        bus: EventBus,
        clock: Clock,
    ):
        self._repo = repo
        self._scheduler = scheduler
        self._feishu = feishu
        self._notifier = notifier
        self._bus = bus
        self._clock = clock
        self._recorder = scheduler.recorder
        scheduler.asker = self

    # ---------------------------------------------------------------- AI 判断信息不足(持锁)

    async def on_needs_info(self, defect: Defect, questions: list[str], repro: Repro | None = None) -> None:
        """AI 判断信息不足,刚结束这次处理(执行器里没有任务了)。(持锁)

        已经问满 3 次:对方回复过(积极配合,只是 AI 还觉得不够)→ 转给你;一次都没回复 → 自动跳过。
        不该或不能 @(创建人是自己、关了开关、不知道创建人、发评论失败)→ 转给你;
        否则 @ 创建人提问并进入等待。
        """
        defect.step = None
        self._recorder.assessed(defect.id, None)  # 信息不足时没有「能不能修」的结论
        questions = sanitize_questions(questions) or [GENERIC_QUESTION]  # 清洗过一次,这里再保险
        if question_count(defect) >= MAX_QUESTIONS:
            name = defect.wait.asked_name if defect.wait else (defect.creator_name or "创建人")
            if has_replies(defect):  # 对方一直在回复,不能当成没人理而直接跳过:交给你来补充或判断
                self._hand_off(defect, questions, f"已向 {name} 提问 {MAX_QUESTIONS} 次,对方也回复了,但信息仍然不够")
                return
            self._auto_skip(
                defect,
                "ask_exhausted",
                f"已提问 {MAX_QUESTIONS} 次,信息仍然不足,自动跳过。可以直接联系 {name} 后再手动重新处理。",
                f"已提问 {MAX_QUESTIONS} 次仍然信息不足",
            )
            return
        why = await self._why_not_ask(defect)
        if why is not None:
            self._hand_off(defect, questions, why)
            return
        name = defect.creator_name or "创建人"
        text = ask_text(questions)
        try:
            await self._feishu.comment_mentioning(defect.id, text, defect.creator_key or "")
        except Exception as e:  # 评论发不出去(登录过期、网络),不能让缺陷卡在等一个没人看到的提问
            log.warning("在 %s 的评论区 @ 创建人失败:%s", defect.id, e)
            self._hand_off(defect, questions, f"在飞书评论区 @ {name} 失败:{e}")
            return

        now = self._clock.now()
        old = defect.wait
        defect.wait = WaitInfo(
            asked_name=name,
            round=old.round + 1 if old else 1,
            max_rounds=MAX_ROUNDS,
            asked_at=now,
            deadline_at=now + timedelta(days=WAIT_DAYS),
            last_checked_at=now,
            questions=questions,
            thread=[*(old.thread if old else []), WaitMessage(who="ai", name=AI_NAME, at=now, text=text)],
        )
        defect.pause = None
        defect.state = "waiting_reply"
        self._repo.save_defect(defect)
        self._recorder.asked(defect.id, mention_count(defect))
        log.info("%s 信息不足,已 @ %s 提问(第 %d 轮)", defect.id, name, defect.wait.round)
        if defect.wait.round == 1:
            self._notifier.notify(f"已 @ {name} 请补充信息", f"{defect.id} · {defect.title}", "ask", defect.id)
        else:
            self._notifier.notify(
                f"已再次 @ {name} · 第 {defect.wait.round} 轮", f"{defect.id} 还需要补充信息", "ask", defect.id
            )

    async def _why_not_ask(self, defect: Defect) -> str | None:
        """不该或不能 @ 创建人的原因(给用户看的);可以 @ 就是 None。"""
        if not self._scheduler.settings().ask_creator:
            return "「信息不足时 @ 创建人」已关闭"
        if not defect.creator_key:
            return "没有查到这个缺陷的创建人"
        try:
            me = await self._feishu.current_user_key()
        except Exception as e:  # 不确定创建人是不是自己,就不冒险 @ 出去
            log.warning("读取当前飞书用户失败:%s", e)
            return f"没能确认创建人是不是你自己({e})"
        if defect.creator_key == me:
            return "创建人就是你自己,没有 @ 别人"
        return None

    def _hand_off(self, defect: Defect, questions: list[str], why: str) -> None:
        # 为什么没有 @ 创建人也写进说明里:通知一闪就没了,用户在详情里要能看到原因
        note = f"信息不足,需要你自己补充或确认后再继续(没有 @ 创建人:{why})。AI 想问的:" + " ".join(
            f"{i}. {q}" for i, q in enumerate(questions, 1)
        )
        self._scheduler.hand_off(defect, "needs_info", note)
        self._notifier.notify(f"{defect.id} 信息不足,请你来补充", why, "warn", defect.id, system="needs_you")

    # ---------------------------------------------------------------- 用户的操作(持锁)

    def _waiting(self, defect_id: str) -> Defect:
        defect = self._repo.get_defect(defect_id)
        if defect is None:
            raise NotFound("缺陷不存在")
        if defect.state != "waiting_reply" or defect.wait is None:
            raise DomainError(f"{defect_id} 不在等待补充")
        return defect

    async def continue_waiting(self, defect_id: str) -> None:
        """不等了:用现有的信息重新判断。重新排队并强制处理(不受额度限制)。(持锁)"""
        defect = self._waiting(defect_id)
        self._requeue(defect)
        self._recorder.resumed(defect_id)
        await self._scheduler.reconcile()
        self._notifier.notify(f"不等了,继续处理 {defect_id}", "会用现有的信息重新判断", "new", defect_id, quiet=True)

    async def nudge(self, defect_id: str) -> None:
        """催一下:再 @ 一次,不增加轮次,但算一次 @;24 小时内只能催一次。(持锁)"""
        defect = self._waiting(defect_id)
        wait = defect.wait
        assert wait is not None
        if not defect.creator_key:
            raise DomainError("不知道创建人是谁,没法再 @ 他")
        now = self._clock.now()
        if self._recorder.last_nudge(defect_id, now - NUDGE_GAP) is not None:
            raise DomainError("24 小时内只能催一次")
        try:
            await self._feishu.comment_mentioning(defect_id, NUDGE_TEXT, defect.creator_key)
        except Exception as e:
            raise DomainError(f"在飞书评论区 @ {wait.asked_name} 失败:{e}") from e
        wait.thread.append(
            WaitMessage(who="ai", name=AI_NAME, at=now, text=f"@{wait.asked_name} {NUDGE_TEXT}", nudge=True)
        )
        self._repo.save_defect(defect)
        self._recorder.asked(defect_id, mention_count(defect), nudge=True)
        self._notifier.notify(f"已再 @ {wait.asked_name} 催一下", defect_id, "ask", defect_id, quiet=True)
        self._bus.changed()

    def _requeue(self, defect: Defect) -> None:
        """从等待回到排队:重新判断,强制处理(对方回复了、用户说不等了,都不该再被额度挡住)。"""
        defect.state = "queued"
        defect.step = 0
        defect.pause = None
        self._repo.save_defect(defect)
        self._repo.add_forced(defect.id)

    def _auto_skip(self, defect: Defect, category: str, reason: str, body: str) -> None:
        defect.state = "passed"
        defect.step = None
        defect.pause = None
        defect.outcome = Passed(auto=True, category=category, reason=reason)  # type: ignore[arg-type]
        self._repo.save_defect(defect)
        self._scheduler.record_resolved(defect)
        self._notifier.notify(f"AI 已跳过 {defect.id}", body, "skip", defect.id)
        self._bus.changed()

    # ---------------------------------------------------------------- 轮询:对方回复了吗

    async def check_waiting(self) -> None:
        """检查所有等待补充的缺陷:对方回复了就继续处理,等满 3 天还没有就自动跳过。

        先(不持锁)读各缺陷的评论区,再持锁一次性处理。某个缺陷读评论失败只影响它自己:记日志、继续等,
        也不按超时处理(没读到不等于没人回复)。缺陷已经不在飞书的待处理列表里也照样检查:靠的是评论区,不是列表。
        """
        waiting = [d.id for d in self._repo.all_defects() if d.state == "waiting_reply" and d.wait]
        if not waiting:
            return
        threads: dict[str, list[ThreadComment]] = {}
        for defect_id in waiting:
            try:
                threads[defect_id] = await self._feishu.fetch_thread(defect_id)
            except Exception as e:
                log.warning("读取 %s 的评论区失败,继续等:%s", defect_id, e)
        async with self._scheduler.lock:
            requeued = False
            for defect_id, thread in threads.items():
                defect = self._repo.get_defect(defect_id)
                if defect is None or defect.state != "waiting_reply" or defect.wait is None:
                    continue  # 读评论期间用户已经处理了它
                requeued |= self._apply_thread(defect, thread)
            if requeued:  # 没有回复时不打扰前端:只有状态变了(回复、超时跳过)才需要刷新
                await self._scheduler.reconcile()

    def _apply_thread(self, defect: Defect, thread: list[ThreadComment]) -> bool:
        """把评论区的新评论记进对话。有回复返回 True(缺陷已重新排队)。"""
        wait = defect.wait
        assert wait is not None
        now = self._clock.now()
        fresh = self._new_replies(wait, thread)
        wait.last_checked_at = now
        if fresh:
            for c in fresh:
                wait.thread.append(
                    WaitMessage(
                        who="human",
                        name=c.author_name or wait.asked_name,
                        at=c.created_at or now,
                        text=_plain(c.content),
                    )
                )
            wait.thread.sort(key=lambda m: m.at)
            self._requeue(defect)
            self._recorder.replied(defect.id)
            self._notifier.notify(
                f"{wait.asked_name} 已回复,继续处理 {defect.id}", defect.title, "new", defect.id, system="replied"
            )
            return True
        if now >= wait.deadline_at:
            self._auto_skip(
                defect,
                "timeout",
                f"等了 {WAIT_DAYS} 天没有回复,自动跳过。可以联系创建人后再手动重新处理。",
                f"等了 {WAIT_DAYS} 天没人回复",
            )
            return False
        self._repo.save_defect(defect)
        return False

    @staticmethod
    def _new_replies(wait: WaitInfo, thread: list[ThreadComment]) -> list[ThreadComment]:
        """上一次 AI 说话之后、别人(不是 FixMate)写的评论。

        按时间比:评论时间只到秒,所以拿 AI 说话的时间(取整到秒)比,**晚于**它的才算回复。
        评论没有时间(解析不了)时退化成「对话里还没有这段文字」,免得同一条回复被记两次。
        """
        last_ai = max((m.at for m in wait.thread if m.who == "ai"), default=wait.asked_at).replace(microsecond=0)
        seen = {_plain(m.text) for m in wait.thread if m.who == "human"}
        fresh = []
        for c in thread:
            if c.is_own or not _plain(c.content):
                continue
            if (c.created_at is not None and c.created_at > last_ai) or (
                c.created_at is None and _plain(c.content) not in seen
            ):
                fresh.append(c)
        return fresh


def _plain(text: str) -> str:
    """评论文字去掉 HTML 注释(@ 的元数据),展示和比较都用它。"""
    return _HTML_COMMENT.sub("", text).strip()

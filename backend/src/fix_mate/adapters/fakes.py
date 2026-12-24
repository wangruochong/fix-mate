"""假的外部系统:开发和测试时用,不花钱、不碰网络、行为可预测。

- FakeCodeFixer:在工作目录里写一个小文件来模拟「改代码」,支持中途打断和接着改。
- FakeFeishu / FakeJenkins:只在内存里记录被调用了什么,并能按需注入失败。
"""

import asyncio
import base64
import contextlib
import re
import shutil
import tempfile
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from fix_mate.dev_data import FAKE_CREATORS, make_incoming_defect
from fix_mate.domain.models import Defect, DefectComment, Repro
from fix_mate.engine.external import (
    Assessment,
    AssessmentHandoff,
    CodeFixerError,
    FeishuStatus,
    FixReport,
    MediaImage,
    NoteView,
    SourceMedia,
    ThreadComment,
)
from fix_mate.services.errors import DomainError, NotFound
from fix_mate.store.repository import Repository

#: FixMate 自己发的评论的开头。真实的飞书适配器里也有同一个常量(adapters/feishu.py),这里不引用它,免得假实现依赖真实实现
_OWN_MARK = "【FixMate】"
#: 对方回复了、但信息仍然不足的演示文字:假的改代码看到评论区最新一条是它,就再次判断为信息不足(见 FakeCodeFixer.assess)
INSUFFICIENT_REPLY = "我也不太清楚具体情况,先写这些。"
#: 对方回复了、信息够了的演示文字
ENOUGH_REPLY = "补充了:复现步骤和机型都在描述里更新了,请看。"

#: 假的「改代码」分几段完成。每段之间会检查是否被打断。
_FIX_PARTS = 3
#: 假的 AI 每次调用(判断、修复,包括被打断的那次)花的钱(美元),固定值让开发和测试里的数字可预测
FAKE_CALL_COST = 0.125


class FakeCodeFixer:
    """可预测、可编排的假 AI。判断结论:

    - 类型是「建议」→ unfixable;
    - 被 `request_needs_info(id)` 要求过(只生效一次),或评论区里最新一条不是 FixMate 的评论正好是
      `INSUFFICIENT_REPLY`(对方回复了但还是没说清楚)→ needs_info;
    - 其余 → fixable。
    `fail_next(id)` 让这个缺陷的下一次调用(判断或改代码的下一段)失败一次,用来演示出错转给用户。
    """

    def __init__(self, *, delay: float = 0.3, speed: float = 1.0, cost: float = FAKE_CALL_COST):
        self._delay = delay / speed
        self._cost = cost
        #: 和真实的 Claude 一样,返回的是会话的累计费用:同一个会话每调用一次就在原来的基础上加一次
        self._totals: dict[str, float] = {}
        self._needs_info: set[str] = set()
        self._failing: set[str] = set()
        #: 接受前核对时会调整方案的缺陷(只生效一次),演示「方案被调整,请重新接受」
        self._adjusting: set[str] = set()

    def adjust_on_recheck(self, defect_id: str) -> None:
        """接受前在最新代码上核对这个缺陷的方案时,调整一次方案(只生效一次)。"""
        self._adjusting.add(defect_id)

    def request_needs_info(self, defect_id: str) -> None:
        """下一次判断这个缺陷时,结论是信息不足(只生效一次)。"""
        self._needs_info.add(defect_id)

    def fail_next(self, defect_id: str) -> None:
        """这个缺陷的下一次 AI 调用失败一次。"""
        self._failing.add(defect_id)

    def _charge(self, session_id: str) -> float:
        """这次调用之后,这个会话的累计费用(和真实 Claude 返回的 total_cost_usd 一样是累计的)。"""
        total = self._totals.get(session_id, 0.0) + self._cost
        self._totals[session_id] = total
        return total

    def _raise_if_failing(self, defect_id: str) -> None:
        if defect_id in self._failing:
            self._failing.discard(defect_id)
            raise CodeFixerError("模拟的故障:AI 处理失败", cost=self._cost)

    async def assess(
        self,
        defect: Defect,
        repo_dir: Path,
        comments: Sequence[DefectComment] = (),
        notes: Sequence[NoteView] = (),
        *,
        media: SourceMedia | None = None,
        interrupt: asyncio.Event | None = None,
        session_id: str | None = None,
        on_session: Callable[[str], None] | None = None,
        materials_complete: bool = True,
    ) -> Assessment:
        self._raise_if_failing(defect.id)
        session_id = session_id or f"fake-assess-{uuid.uuid4().hex[:8]}"
        if on_session:  # 和真实的 AI 一样:开始就有会话号,接着判断时沿用上次的
            on_session(session_id)
        if interrupt is None:
            await asyncio.sleep(self._delay)
        elif await self._interrupted(interrupt):
            return Assessment("unfixable", 0, "", self._charge(session_id), interrupted=True)
        self._raise_if_failing(defect.id)
        repro = _fake_repro(defect)
        if defect.type == "建议":  # 建议类没有确定的代码修改目标
            return Assessment(
                "unfixable", 70, "这是一条产品体验类建议,没有确定的代码修改目标。", self._charge(session_id)
            )
        latest = max(comments, key=lambda c: c.created_at).content.strip() if comments else None
        if defect.id in self._needs_info or latest == INSUFFICIENT_REPLY:
            self._needs_info.discard(defect.id)
            return Assessment(
                "needs_info",
                40,
                "描述里没有说明复现的平台和条件,暂时没法定位。",
                self._charge(session_id),
                questions=("是在 Android 还是 iOS 上出现的?什么机型和系统版本?", "能稳定复现吗?具体的操作步骤是什么?"),
                repro=Repro(status="unclear", steps=[], note="描述里没有给出触发条件,从代码里也找不到唯一的触发路径。"),
            )
        return Assessment("fixable", 90, "问题描述明确,可通过修改代码解决。", self._charge(session_id), repro=repro)

    async def fix(
        self,
        defect: Defect,
        workdir: Path,
        *,
        session_id: str | None,
        on_session: Callable[[str], None],
        interrupt: asyncio.Event,
        comments: Sequence[DefectComment] = (),
        notes: Sequence[NoteView] = (),
        media: SourceMedia | None = None,
        assessment: str = "",
        problems: str = "",
        recheck: str = "",
        handoff: AssessmentHandoff | None = None,
        materials_complete: bool = True,
    ) -> FixReport:
        session_id = session_id or f"fake-{uuid.uuid4().hex[:8]}"
        on_session(session_id)
        if recheck:  # 接受前在最新代码上核对:默认方案没问题,不改文件;被要求调整时多写一行
            self._raise_if_failing(defect.id)
            if defect.id in self._adjusting:
                self._adjusting.discard(defect.id)
                demo = workdir / "fixmate-demo"
                demo.mkdir(exist_ok=True)
                with (demo / f"{defect.id}-adjusted.md").open("a") as f:
                    f.write(f"{defect.id} 按最新代码调整了一处\n")
                conclusion = ["最新代码里调用方改了,已相应调整方案。"]
            else:
                conclusion = ["已在最新代码上核对,方案没有问题。"]
            return FixReport(
                summary=[[f"修改了 fixmate-demo/{defect.id}.md"], ["补充必要的说明"]],
                conclusion=conclusion,
                session_id=session_id,
                cost=self._charge(session_id),
            )
        # 文件名带上会话号:接着上次的会话改,改的是同一个文件;全新处理一次,就是一个新文件,一定有改动
        target = workdir / "fixmate-demo" / f"{defect.id}-{session_id[-6:]}.md"
        target.parent.mkdir(exist_ok=True)
        # 接着上次改:文件里已经有几行,就说明做完了几段
        done = len(target.read_text().splitlines()) if target.exists() else 0
        for part in range(done, _FIX_PARTS):
            self._raise_if_failing(defect.id)
            with target.open("a") as f:
                f.write(f"{defect.id} 的修复,第 {part + 1} 段\n")
            last = part == _FIX_PARTS - 1
            if not last and await self._interrupted(interrupt):  # 每做完一段,检查一次是否被要求停下
                return FixReport(
                    summary=[], conclusion=[], session_id=session_id, interrupted=True, cost=self._charge(session_id)
                )
        self._raise_if_failing(defect.id)  # 最后一段做完之后才要求失败的,也不能被漏掉
        return FixReport(
            summary=[[f"修改了 fixmate-demo/{defect.id}.md"], ["补充必要的说明"]],
            conclusion=["已分析根因并完成修复,详见 diff。"],
            session_id=session_id,
            cost=self._charge(session_id),
        )

    async def _interrupted(self, interrupt: asyncio.Event) -> bool:
        """等一小段时间(模拟 AI 工作);期间被打断就立刻返回 True。"""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(interrupt.wait(), timeout=self._delay)
        return interrupt.is_set()


def _fake_repro(defect: Defect) -> Repro:
    """和前端假后端的 generateFix 一致:偶现、偶发的问题推断不出稳定的复现路径。"""
    if re.search("偶现|偶发", defect.title):
        return Repro(
            status="unclear", steps=[], note="这是偶现问题,描述里没有给出触发条件,从代码里也找不到唯一的触发路径。"
        )
    return Repro(
        status="inferred",
        steps=[
            f"打开「{defect.requirement}」相关页面",
            f"按描述操作:{defect.title}",
            "观察:代码走到了有问题的分支(见修复方案里的改动位置)",
        ],
    )


#: 1×1 的透明 PNG:假飞书的「图片」。是真的图片文件,文件头合格
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def _feishu_time(at: datetime) -> str:
    """飞书评论时间的文字格式(和真实的 `comment list` 一致,按文字排序就是按时间排序)。"""
    return at.strftime("%Y-%m-%d %H:%M:%S")


class FakeFeishu:
    #: 假飞书里「我」(当前登录用户)的 userkey
    ME = "u-me"

    def __init__(
        self,
        inbox: list[Defect] | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        me: str = ME,
        media_dir: Path | None = None,
    ):
        #: 分配给用户的缺陷。测试和开发里往这里加,就等于「飞书上来了新缺陷」
        self.inbox: list[Defect] = list(inbox or [])
        self.clock = clock or (lambda: datetime.now(UTC))
        #: 当前登录用户的 userkey。创建人是它就是「创建人是你自己」
        self.me = me
        #: userkey -> 姓名。给假缺陷的创建人用
        self.users: dict[str, str] = {me: "演示用户", **FAKE_CREATORS}
        self.resolved: list[str] = []
        self.comments: list[tuple[str, str]] = []
        #: 发过的 @ 评论:(缺陷, 正文, 被 @ 的 userkey)
        self.mentions: list[tuple[str, str, str]] = []
        #: 缺陷 -> 评论区里的评论(别人注入的回复 + FixMate 自己发的),按发生的先后
        self._thread: dict[str, list[ThreadComment]] = {}
        #: 缺陷 -> 它在飞书上的评论。测试和开发里往这里加,就等于「QA 在飞书上补充了信息」
        self.comments_on: dict[str, list[DefectComment]] = {}
        #: 方法名 -> 要抛出的异常,用来模拟飞书出故障
        self.failures: dict[str, Exception] = {}
        #: 缺陷 -> 它为什么已经不在「我的待处理」里(已被别人解决、改派等,文字原样给用户看)。这些缺陷不再出现在
        #: `fetch_assigned` 里,`fetch_status` 报告它不是待处理。没有记录的缺陷默认「还在我的待处理里」
        self.gone: dict[str, str] = {}
        #: 缺陷 -> 在飞书上被改过的字段(标题、描述、优先级等),叠加在 `fetch_assigned` 返回的内容上
        self.edits: dict[str, dict] = {}
        #: 不在收件箱、但飞书上「在我的待处理里」的缺陷(演示数据里的缺陷被改过或重新打开时放进来)
        self.listed: dict[str, Defect] = {}
        #: 接受之后被重新打开的缺陷:不再算「已解决」
        self._reopened: set[str] = set()
        #: 缺陷 -> (图片张数, 视频个数):飞书里这个缺陷有多少图片和视频。没有记录就是什么都没有
        self.media_on: dict[str, tuple[int, int]] = {}
        #: 假图片写在这里(第一次用到时才建临时目录)。和真实的缓存一样一个缺陷一个子目录
        self._media_dir = media_dir

    def _is_resolved(self, defect_id: str) -> bool:
        """已经被 FixMate 解决(mark_resolved)、还没被重新打开:飞书上它的状态是 RESOLVED,不在待处理里。"""
        return defect_id in self.resolved and defect_id not in self._reopened

    def _visible(self) -> list[Defect]:
        """「我的待处理」此刻的内容:收件箱和后放进来的缺陷,去掉已解决的、已不在的,再叠加飞书上的改动。"""
        found = {d.id: d for d in [*self.listed.values(), *self.inbox]}
        return [
            d.model_copy(update=self.edits.get(d.id, {}), deep=True)
            for d in found.values()
            if d.id not in self.gone and not self._is_resolved(d.id)
        ]

    def _maybe_fail(self, method: str) -> None:
        if method in self.failures:
            raise self.failures[method]

    async def check_writable(self, defect_id: str) -> None:
        self._maybe_fail("check_writable")

    async def fetch_assigned(self) -> list[Defect]:
        self._maybe_fail("fetch_assigned")
        return self._visible()

    async def fetch_one(self, defect_id: str) -> Defect | None:
        self._maybe_fail("fetch_one")
        return next((d for d in self._visible() if d.id == defect_id), None)

    async def fetch_status(self, defect_id: str) -> FeishuStatus:
        """默认「还在我的待处理里」(演示数据里的缺陷不在收件箱,也不能被当成已经不在了)。"""
        self._maybe_fail("fetch_status")
        if defect_id in self.gone:
            return FeishuStatus(
                active=False, status="RESOLVED", assignees=("张三",), mine=False, note=self.gone[defect_id]
            )
        if self._is_resolved(defect_id):
            return FeishuStatus(active=False, status="RESOLVED", assignees=(self.users[self.me],), mine=True)
        return FeishuStatus(active=True, status="OPEN", assignees=(self.users[self.me],), mine=True)

    async def fetch_comments(self, defect_id: str) -> list[DefectComment]:
        """给 AI 看的评论:预设的评论 + 别人注入的回复,不含 FixMate 自己发的(和真实的飞书适配器一致)。"""
        self._maybe_fail("fetch_comments")
        replies = [
            DefectComment(
                author=c.author_name,
                created_at=_feishu_time(c.created_at) if c.created_at else "",
                content=c.content,
            )
            for c in self._thread.get(defect_id, [])
            if not c.is_own
        ]
        return sorted([*self.comments_on.get(defect_id, []), *replies], key=lambda c: c.created_at)

    async def fetch_media(self, defect_id: str) -> SourceMedia:
        """按 `media_on` 里记的张数返回:图片是真的 1×1 PNG 文件,视频只有名字。"""
        self._maybe_fail("fetch_media")
        images, videos = self.media_on.get(defect_id, (0, 0))
        if self._media_dir is None:
            self._media_dir = Path(tempfile.mkdtemp(prefix="fixmate-fake-media-"))
        folder = self._media_dir / defect_id
        found = []
        for n in range(1, images + 1):
            path = folder / f"fake-{n}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(TINY_PNG)
            found.append(MediaImage(f"描述图 {n}", path))
        return SourceMedia(tuple(found), tuple(f"演示视频{n}.mp4" for n in range(1, videos + 1)))

    async def mark_resolved(self, defect_id: str) -> None:
        self._maybe_fail("mark_resolved")
        self.resolved.append(defect_id)
        self._reopened.discard(defect_id)

    async def comment(self, defect_id: str, text: str) -> None:
        self._maybe_fail("comment")
        self.comments.append((defect_id, text))
        self._post(defect_id, f"{_OWN_MARK}\n\n{text}")

    async def current_user_key(self) -> str:
        self._maybe_fail("current_user_key")
        return self.me

    async def comment_mentioning(self, defect_id: str, text: str, user_key: str) -> str:
        self._maybe_fail("comment_mentioning")
        self.mentions.append((defect_id, text, user_key))
        name = self.users.get(user_key, user_key)
        return self._post(defect_id, f"{_OWN_MARK}\n@{name} {text}").id

    async def fetch_thread(self, defect_id: str) -> list[ThreadComment]:
        self._maybe_fail("fetch_thread")
        return sorted(self._thread.get(defect_id, []), key=lambda c: c.created_at or datetime.min.replace(tzinfo=UTC))

    def list_defect(self, defect: Defect) -> None:
        """让一个不在收件箱里的缺陷(演示数据里的)也出现在「我的待处理」里,内容取自它现在存的样子。"""
        if all(d.id != defect.id for d in self.inbox):
            self.listed.setdefault(defect.id, defect.model_copy(deep=True))

    def reopen(self, defect: Defect) -> None:
        """假装一个已接受(已解决)的缺陷在飞书上被重新打开了:回到我的待处理里。"""
        self.list_defect(defect)
        self._reopened.add(defect.id)
        self.gone.pop(defect.id, None)

    def forget_changes(self) -> None:
        """清掉飞书上的各种变化(已不在、被改、重新打开、被 FixMate 解决过),回到「什么都没发生」。
        演示数据重置后又会灌入同样编号的缺陷,它们在飞书上必须是还没解决的。"""
        self.resolved.clear()
        self.gone.clear()
        self.edits.clear()
        self.listed.clear()
        self._reopened.clear()
        self.media_on.clear()
        if self._media_dir is not None:
            shutil.rmtree(self._media_dir, ignore_errors=True)

    def forget_comments(self) -> None:
        self._thread.clear()
        self.comments.clear()
        self.mentions.clear()

    def add_reply(
        self, defect_id: str, author_key: str, author_name: str, text: str, at: datetime | None = None
    ) -> None:
        """假装有人在缺陷下评论了(用来演示和测试「对方回复了」)。at 默认是现在。"""
        self._append(defect_id, author_key, author_name, text, at or self.clock(), is_own=False)

    def _post(self, defect_id: str, content: str) -> ThreadComment:
        return self._append(defect_id, self.me, self.users[self.me], content, self.clock(), is_own=True)

    def _append(
        self, defect_id: str, author_key: str, author_name: str, content: str, at: datetime, *, is_own: bool
    ) -> ThreadComment:
        thread = self._thread.setdefault(defect_id, [])
        comment = ThreadComment(f"c-{defect_id}-{len(thread) + 1}", author_key, author_name, at, content, is_own)
        thread.append(comment)
        return comment


class FakeJenkins:
    def __init__(self, *, delay: float = 0.0, version: str = "3.8.0.{n}", first: int = 2401):
        self._delay = delay
        self.default_delay = delay
        #: 版本号的格式,{n} 是版本序号,第一次打包是 first。联调时用一眼能看出是假的号(如 999{n:03d},从 1 起)
        self._version = version
        self._first = first
        self.builds: list[str] = []
        #: 每次打包用的项目,和 builds 一一对应
        self.projects: list[str | None] = []
        self.failures: dict[str, Exception] = {}

    def check_project(self, project: str | None) -> None:
        pass

    async def build_ota(self, project: str | None, commit: str) -> str:
        if "build_ota" in self.failures:
            raise self.failures["build_ota"]
        await asyncio.sleep(self._delay)
        self.builds.append(commit)
        self.projects.append(project)
        return self._version.format(n=self._first + len(self.builds) - 1)


class DevFakes:
    """开发模式下手动制造接受流程的故障,用来体验和测试失败后的界面。"""

    def __init__(self, jenkins: FakeJenkins, feishu: FakeFeishu, repo: Repository | None = None):
        self._jenkins = jenkins
        self._feishu = feishu
        #: 读缺陷现在存的样子:演示数据里的缺陷不在假飞书里,要改它、重新打开它,得先把它放进假飞书
        self._repo = repo
        self._incoming = 0
        #: 下一次「选择应用」要返回的结果(路径,是否已知);None 表示用默认的假应用。一直有效直到重置
        self.pick_result: tuple[str | None, bool] | None = None

    def pick_app(self, kind: str) -> tuple[str | None, bool]:
        """开发模式的「选择应用」:不弹系统窗口,返回设定的结果,没设定就返回一个固定的已知应用。"""
        if self.pick_result is not None:
            return self.pick_result
        return ("/Applications/Visual Studio Code.app" if kind == "editor" else "/Applications/Fork.app", True)

    def feishu_new_defect(self) -> Defect:
        """假装飞书上来了一条分配给你的新缺陷:放进假飞书的收件箱,等轮询器去拉取。"""
        self._incoming += 1
        defect = make_incoming_defect(self._incoming)
        self._feishu.inbox.append(defect)
        return defect

    def _stored(self, defect_id: str) -> Defect:
        defect = self._repo.get_defect(defect_id) if self._repo else None
        if defect is None:
            raise NotFound("缺陷不存在")
        return defect

    def feishu_gone(self, defect_id: str, reason: str | None = None) -> None:
        """假装这条缺陷在飞书里已不在你的待处理里(被别人解决、改派等):从假飞书的列表里去掉,状态查询也说它不是待处理。"""
        self._stored(defect_id)
        self._feishu.gone[defect_id] = (reason or "").strip() or "已被 张三 解决(状态 RESOLVED)"

    def feishu_edit(
        self, defect_id: str, *, title: str | None = None, description: str | None = None, priority: str | None = None
    ) -> None:
        """假装有人在飞书上改了这条缺陷的标题、描述或优先级。"""
        stored = self._stored(defect_id)
        changes = {k: v for k, v in {"title": title, "description": description, "priority": priority}.items() if v}
        self._feishu.list_defect(stored)
        self._feishu.edits.setdefault(defect_id, {}).update(changes)

    def feishu_comment(self, defect_id: str, author: str, text: str) -> None:
        """假装有人在飞书这条缺陷下评论了。"""
        self._stored(defect_id)
        self._feishu.add_reply(defect_id, f"u-{author}", author, text)

    def feishu_media(self, defect_id: str, images: int, videos: int) -> None:
        """假装这条缺陷在飞书里有这么多图片和视频(AI 下次处理它时读到)。都是 0 就是没有。"""
        self._feishu.media_on[defect_id] = (images, videos)

    def feishu_reopen(self, defect_id: str) -> None:
        """假装一个已接受的缺陷在飞书上被重新打开了(回到你的待处理里)。"""
        stored = self._stored(defect_id)
        if stored.state != "accepted":
            raise DomainError("只有已接受的缺陷才会被重新打开")
        self._feishu.reopen(stored)

    def forget_feishu_changes(self) -> None:
        """重置演示数据时:假飞书里模拟的变化也清掉。"""
        self._feishu.forget_changes()

    def forget_comments(self) -> None:
        """重置演示数据时:假飞书里记着的评论(FixMate 发的、别人回复的)一并清掉,免得对不上新的演示数据。"""
        self._feishu.forget_comments()

    def set_jenkins_delay(self, seconds: float | None) -> None:
        """让假 Jenkins 打包要多久(秒),用来看「接受中」的界面;None 恢复默认。"""
        self._jenkins._delay = self._jenkins.default_delay if seconds is None else seconds

    def fail_step(self, step: int | None) -> None:
        """让接受流程的第 step 步(0 起,只支持 4、5、6)失败;传 None 恢复正常。"""
        self._jenkins.failures.clear()
        self._feishu.failures.clear()
        if step is None:
            return
        error = RuntimeError("模拟的故障:服务暂时不可用")
        match step:
            case 4:
                self._jenkins.failures["build_ota"] = error
            case 5:
                self._feishu.failures["mark_resolved"] = error
            case 6:
                self._feishu.failures["comment"] = error
            case _:
                raise ValueError("只支持让第 5、6、7 步(下标 4、5、6)失败")

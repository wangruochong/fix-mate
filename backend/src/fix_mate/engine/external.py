"""引擎依赖的外部系统。

AI 引擎里的图只通过这里的接口和外界打交道:要改代码找 `CodeFixer`,要动 git 找 `Workspace`,
要读写飞书找 `Feishu`,要打包找 `Jenkins`。好处是:
- 图里没有任何 IO 细节,逐行读图就是读业务流程;
- 测试时换成假实现,不花钱、不碰网络、结果可预测;
- 以后补真实的飞书或 Jenkins,不需要改图。
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol, TypedDict

from fix_mate.domain.models import (
    AcceptRecord,
    Defect,
    DefectComment,
    FixFile,
    Repro,
    RichText,
    SourceMediaInfo,
)

# ---------------------------------------------------------------- 改代码(Claude Code)


Verdict = Literal["fixable", "needs_info", "unfixable"]


@dataclass(frozen=True)
class NoteView:
    """交给 AI 的一条补充信息:处理人自己写的文字和图片。图片是本机文件的绝对路径,AI 用 Read 工具查看。"""

    text: str
    image_paths: tuple[Path, ...]
    at: datetime


@dataclass(frozen=True)
class MediaImage:
    """飞书缺陷里的一张图片:已下载到本机缓存的文件。label 说明它出自哪里(描述图 N / 附件文件名)。"""

    label: str
    path: Path


@dataclass(frozen=True)
class SourceMedia:
    """飞书缺陷里的图片和视频(描述里内嵌的、「多个附件」字段里的),交给 AI 参考。

    图片已下载到本机,AI 用 Read 查看;视频和其它附件只记名字(AI 看不了视频,也不读压缩包之类)。
    """

    images: tuple[MediaImage, ...] = ()
    videos: tuple[str, ...] = ()
    others: tuple[str, ...] = ()
    #: 下载失败(或下载下来不是合格图片)的张数
    failed: int = 0
    #: 超出每个缺陷的图片数量上限、没有读取的张数
    skipped: int = 0
    #: 来源读取不完整时,不能把没拿到的图片当作已删除
    incomplete: bool = False

    @property
    def empty(self) -> bool:
        return not (self.images or self.videos or self.others or self.failed or self.skipped)

    def info(self) -> SourceMediaInfo:
        """存到缺陷上、给界面显示的摘要。"""
        return SourceMediaInfo(
            images=len(self.images),
            videos=list(self.videos),
            others=list(self.others),
            failed=self.failed,
            skipped=self.skipped,
        )


def assess_session_key(defect_id: str) -> str:
    """判断阶段的 AI 会话在 `SessionStore` 里的键。修复阶段的会话键就是缺陷编号本身,两者互不干扰。"""
    return f"assess:{defect_id}"


class CodeClue(TypedDict):
    path: str
    symbol: str
    evidence: str


class ImageFact(TypedDict):
    image_id: str
    observation: str


class AssessmentHandoff(TypedDict):
    locations: list[CodeClue]
    image_facts: list[ImageFact]


@dataclass(frozen=True)
class Assessment:
    """AI 对「这个缺陷能不能靠改代码解决」的判断。

    三种结论:fixable 能修;needs_info 描述太不清楚,没法判断也没法修,要问创建人(questions 是要问的);
    unfixable 不是改代码能解决的。
    """

    verdict: Verdict
    confidence: int
    reason: str
    #: 这次判断花的钱(美元)。拿不到就是 0
    cost: float = 0.0
    #: needs_info 时要问创建人的问题(已清洗,见 domain/questions.py)
    questions: tuple[str, ...] = ()
    #: AI 读代码推断出的复现路径(没有实际运行)。没给就是 None
    repro: Repro | None = None
    #: 为真表示被打断了,上面的结论字段没有意义;会话号已保存,恢复时接着判断
    interrupted: bool = False
    handoff: AssessmentHandoff | None = None

    @property
    def fixable(self) -> bool:
        return self.verdict == "fixable"


@dataclass(frozen=True)
class FixReport:
    """AI 改完代码后给出的说明。改动本身在工作目录里,不在这里。"""

    summary: list[RichText]
    conclusion: RichText
    #: AI 会话的 id,暂停后用它接着对话
    session_id: str | None = None
    #: 为真表示被打断了,代码改到一半,说明还不完整
    interrupted: bool = False
    #: 这次调用花的钱(美元),被打断的也算。拿不到就是 0
    cost: float = 0.0


class CodeFixerError(Exception):
    """改代码的一次调用失败了。失败的调用也可能已经花了钱,带在 `cost` 里,调用方照样要记账。"""

    def __init__(self, message: str, cost: float = 0.0, *, transient: bool = False):
        super().__init__(message)
        self.cost = cost
        #: 像是 AI 进程被意外掐断(比如程序被 Ctrl+C 或重启时子进程一起被终止),不是 AI 真的没做成:
        #: 调度器会先自动重试,不马上转给用户
        self.transient = transient


@dataclass(frozen=True)
class CheckItem:
    """一项自动检查的结果。status:ok 通过、warn 有提示不拦截、fail 有错误、skipped 没能检查。"""

    name: str
    status: str
    detail: str = ""


class CodeChecker(Protocol):
    async def check(self, workdir: Path, base_commit: str) -> list[CheckItem]:
        """检查工作目录里相对 base_commit 改动的文件(轻量:语法、项目自带的检查,不是构建和测试)。
        没有相关改动就返回空列表。不抛出:检查本身出问题时返回一项 skipped。"""


class CodeFixer(Protocol):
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
        """只读地看代码,判断缺陷能不能靠改代码解决。不修改任何文件。

        comments 是飞书缺陷下的评论(实时读取的),里面常有补充的重现步骤和团队的最新结论,要一并参考。
        notes 是处理人自己补充的信息(文字和图片),比描述更可信。
        media 是飞书缺陷里的图片(已下载到本机,用 Read 查看)和视频、其它附件的名字;没有就是 None。
        session_id 不为空表示接着上次判断的对话继续(有新补充、新评论,代码也可能更新了);
        拿到会话号时立刻调用 on_session。interrupt 被设置时要尽快停下并返回 interrupted=True。
        """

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
        """在 workdir 里修改代码。comments、notes、media 同 assess。assessment 是判断阶段对这个缺陷的分析(理由),
        problems 不为空表示这是**修检查发现的问题**:接着上次的会话,只修这些问题,不要动别的。
        recheck 不为空表示这是**接受前在最新代码上核对方案**:它是完整的指令(方案摘要、main 上的相关提交、要核对什么),
        有上次的会话就接着它,没有就连同缺陷信息一起交给新会话;仍然正确就不要改文件,需要调整才改。
        修复是另一个会话,不给的话它得重新摸索,两个阶段还可能给出不同的方案。

        session_id 不为空表示接着上次的对话继续;拿到新会话的 id 时要立刻调用 on_session,
        这样即使中途被打断也不会丢。interrupt 被设置时,要尽快停下并返回 interrupted=True。
        """


# ---------------------------------------------------------------- git


@dataclass(frozen=True)
class PreparedBranch:
    """为一个缺陷准备好的工作目录和分支。"""

    path: Path
    branch: str
    #: 分支基于哪个 main 提交
    base_commit: str
    #: 恢复时是否已把分支同步到最新 main
    rebased: bool


@dataclass(frozen=True)
class FinishedBranch:
    """AI 改完后整理好的分支:只有一个提交。改动内容用 `Workspace.diff` 另行读取。"""

    commit: str
    base_commit: str


class Workspace(Protocol):
    """FixMate 专用的仓库克隆。所有分支、目录、接受操作都只发生在这里,不碰用户日常的工作区。"""

    # ---- 修复阶段:每个缺陷一个分支和一个临时工作目录
    async def prepare(self, defect_id: str) -> PreparedBranch:
        """创建工作目录和分支;分支已存在(暂停后恢复)就从它重建目录,并同步最新 main。"""

    async def checkout_for_assess(self) -> Path:
        """取远端最新,让判断用的只读目录停在主分支的最新提交上,返回这个目录。"""

    async def save_progress(self, defect_id: str) -> None:
        """暂停前调用:把未提交的修改存成临时提交,删除工作目录,分支保留。"""

    async def finish(self, defect_id: str, message: str, *, drop_empty_tests: bool = False) -> FinishedBranch:
        """压成单个提交,删除工作目录。生成新方案时可排除新增的空测试脚本。"""

    async def diff(self, base_commit: str, commit: str) -> list[FixFile]:
        """两个提交之间的改动内容。只读,不需要工作目录。"""

    async def discard(self, defect_id: str, *, safe: bool = False) -> None:
        """丢弃一个缺陷的分支和目录(没有则忽略)。"""

    async def has_branch(self, defect_id: str) -> bool:
        """这个缺陷的修复分支还在吗。"""

    # ---- 接受阶段:在专用克隆的主工作区里,把分支上的提交放进 main
    async def checkout_for_review(self, defect_id: str) -> Path:
        """把主工作区切到这个缺陷的修复分支,供用户用外部 git 客户端查看,返回仓库路径。
        之后接受、丢弃、恢复暂停都会先自己切回主分支。分支不存在时抛出 GitError。"""

    async def sync_main(self) -> None:
        """切到 main,并与远端对齐。"""

    async def cherry_pick(self, commit: str, message: str | None = None) -> str:
        """把提交放进 main,返回 main 当前的提交号。冲突时撤销并抛出 ConflictError。

        message 有值时,放进 main 的提交用这条信息(并以 FixMate 的名义作为作者),原提交不动;没有就沿用原提交。
        可以安全地重复调用:main 里已经有这个修复了就什么都不做。
        """

    async def push_main(self, commit: str, message: str | None = None) -> str:
        """推送 main。commit 是**原来的修复提交**(不是 main 上新生成的那个)。message 同 cherry_pick。

        被拒绝时(远端有新提交)重新对齐后,再把这个修复放一次并重试一次;绝不强推。返回最终提交号。
        """

    async def delete_branch(self, defect_id: str) -> None:
        """接受完成后删除该缺陷的临时分支。分支已不存在时忽略。"""

    # ---- 接受前阶段:拉最新 main,判断相关性,冲突时准备现场
    async def fetch_main(self) -> None:
        """取远端主分支的最新提交(只更新 origin/main)。"""

    async def main_tip(self) -> str:
        """origin/main(最近一次取到的)的提交。"""

    async def parent(self, commit: str) -> str:
        """一个提交的父提交(修复是压成一个提交的,父提交就是基线)。"""

    async def commits_touching(
        self, base: str, files: list[str], *, tip: str | None = None
    ) -> list[tuple[str, str, str]]:
        """基线之后 origin/main 上改过这些文件的提交:(短提交号, 标题, 文件名)。"""

    async def symbol_overlap(
        self, base: str, identifiers: list[str], *, tip: str | None = None
    ) -> list[tuple[str, str]]:
        """基线之后 origin/main 上,改动里出现了这些标识符的提交:(短提交号, 标题)。"""

    async def patch_id(self, commit: str) -> str:
        """提交的改动指纹:只看增删的行。变基后提交号变了,但改动没变指纹就不变。"""

    async def prepare_conflict(self, defect_id: str) -> list[str]:
        """把冲突现场放在这个缺陷自己的工作目录里(变基停在冲突上,不撤销),返回冲突的文件。"""

    async def reset_main(self) -> None:
        """把本地 main 对齐到远端(丢掉没推送的提交)。"""

    async def check_resolved(self, defect_id: str) -> tuple[Path, str]:
        """用户说冲突解决了:校验现场,返回(工作目录, 最新 main 的提交)。没通过抛出带原因的 GitError。"""


class SessionStore(Protocol):
    """记住每个缺陷的 AI 会话号。键:修复阶段是缺陷编号,判断阶段见 `assess_session_key`。
    放在业务库里,而不是图的检查点里:

    改代码的节点被打断时,它还没有「完成」,图的状态不会保存,但会话号必须保住,恢复时才能接着对话。
    """

    def get(self, key: str) -> str | None: ...

    def save(self, key: str, session_id: str) -> None: ...

    def delete(self, key: str) -> None: ...


class AcceptProgressStore(Protocol):
    """接受流程的进度存储。放在业务库里,重启后以它为准。"""

    def get(self, defect_id: str) -> AcceptRecord: ...

    def save(self, defect_id: str, record: AcceptRecord) -> None: ...

    def delete(self, defect_id: str) -> None: ...

    def unfinished(self) -> dict[str, AcceptRecord]: ...


# ---------------------------------------------------------------- 飞书和 Jenkins


@dataclass(frozen=True)
class ThreadComment:
    """缺陷评论区里的一条评论,带 id、作者和时间。和 `DefectComment`(只有文字,给 AI 看)分开:
    这个是给 FixMate 自己判断「对方有没有回复」用的,不交给 AI。"""

    id: str
    author_key: str
    author_name: str
    #: 评论时间。飞书没给或解析不了就是 None,调用方要能退化处理
    created_at: datetime | None
    content: str
    #: 是不是 FixMate 自己发的(以【FixMate】开头)
    is_own: bool


@dataclass(frozen=True)
class FeishuStatus:
    """一个缺陷此刻在飞书上的状态,用来确认它是不是真的不在「我的待处理」里了(列表里没有它,不一定是被改派或解决)。"""

    #: 状态在待处理的几种之内,并且经办人里有我:此刻它就在我的待处理里
    active: bool
    #: 状态的显示名(OPEN、RESOLVED、CLOSED 等)
    status: str
    #: 经办人的姓名(可能为空:没有经办人)
    assignees: tuple[str, ...] = ()
    #: 当前用户是不是经办人之一
    mine: bool = True
    #: 直接指定原因的文字(假飞书里手动模拟时用);没有就按状态和经办人推出来
    note: str | None = None

    key: str = ""

    @property
    def closed(self) -> bool:
        return self.key.upper() == "CLOSED" or self.status.upper() in {"CLOSED", "已关闭"}

    def reason(self) -> str:
        """给用户看的原因:它为什么不在我的待处理里。"""
        if self.note:
            return self.note
        who = "、".join(self.assignees)
        if self.status == "RESOLVED":
            return f"已被 {who} 解决(状态 RESOLVED)" if who and not self.mine else "已被解决(状态 RESOLVED)"
        if self.closed:
            return "已关闭"
        if not self.mine:  # 状态还是待处理,但经办人里已经没有我
            return f"已改派给 {who}" if who else "已不再分配给你"
        return f"状态已变为 {self.status}" if self.status else "状态已不是待处理"


class Feishu(Protocol):
    async def check_writable(self, defect_id: str) -> None:
        """确认接受之后能回写这个缺陷(已登录、找得到它、能流转到已解决),不行就抛出说明原因的异常。只读。
        接受流程在 push 之前先调用:push 不可撤销,不能 push 完才发现回写不了。"""

    async def fetch_assigned(self) -> list[Defect]:
        """拉取分配给当前用户的、还没有解决的缺陷。"""

    async def fetch_one(self, defect_id: str) -> Defect | None:
        """重新读取这一条缺陷的最新内容。飞书里它已经不在「待处理」里时返回 None。"""

    async def fetch_status(self, defect_id: str) -> FeishuStatus:
        """这一条缺陷此刻的状态和经办人。用来确认「列表里没有它」是不是真的:被别人解决、关闭或改派。
        读取失败时抛出异常,调用方当作「不知道」,什么都不做。"""

    async def fetch_comments(self, defect_id: str) -> list[DefectComment]:
        """缺陷下的评论,按时间从早到晚。AI 处理缺陷时实时读取,不存起来。读取失败时抛出说明原因的异常。"""

    async def fetch_media(self, defect_id: str) -> SourceMedia:
        """飞书缺陷里的图片(描述内嵌的、「多个附件」里的)和视频:图片下载到本机缓存(已下载的复用),
        视频和其它附件只记名字。单张图片下载失败只计数、不抛出;整体读不到(没登录、网络)时抛出说明原因的异常,
        调用方照常处理缺陷、只在判断说明里提示。不是从飞书导入的缺陷返回空。"""

    async def mark_resolved(self, defect_id: str) -> None:
        """把缺陷标记为已解决。"""

    async def comment(self, defect_id: str, text: str) -> None:
        """在缺陷下发表评论。"""

    async def current_user_key(self) -> str:
        """当前登录用户的 userkey。创建人就是自己时不 @(自己 @ 自己没有意义)。"""

    async def comment_mentioning(self, defect_id: str, text: str, user_key: str) -> str:
        """发一条 @ 了这个人的评论(首行是【FixMate】署名),返回评论 id,拿不到就是空字符串。

        @ 的写法和 userkey 到飞书用户的对应见 adapters/feishu.py,**未经真实飞书验证**。
        """

    async def fetch_thread(self, defect_id: str) -> list[ThreadComment]:
        """评论区的全部评论(含 FixMate 自己的),按时间从早到晚。用来发现对方的回复。读取失败时抛出异常。"""


class Jenkins(Protocol):
    def check_project(self, project: str | None) -> None:
        """确认这个项目能找到打包的 job,找不到就抛出说明原因的异常。不联网。接受流程开始前先调用,
        免得 push 之后才发现打不了包。"""

    async def build_ota(self, project: str | None, commit: str) -> str:
        """用这个项目的 job 触发 OTA 打包并等它完成,返回版本号。"""

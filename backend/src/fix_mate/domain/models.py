"""领域模型,同时也是对外接口的数据结构。

和前端 `web/src/types/` 一一对应:字段名在 JSON 里是 camelCase(靠别名),Python 里是 snake_case。
对外序列化时统一**去掉值为 None 的字段**,对应 TypeScript 里的可选字段(不存在,而不是 null)。
`tests/test_contract.py` 会检查这里的字段和前端类型没有跑偏。
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    """所有对外模型的基类:JSON 用 camelCase,代码里两种写法都能构造。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    def to_json(self) -> dict:
        """转成可直接 JSON 序列化的字典:camelCase,且去掉 None 字段。"""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


# ---------------------------------------------------------------- 缺陷

DefectState = Literal[
    "queued",  # 排队中
    "analyzing",  # AI 处理中
    "waiting_reply",  # 等待补充:已在飞书评论区 @ 创建人,等他回复(不占 AI 执行者)
    "paused",  # 已暂停
    "review",  # 待审核
    "accepted",  # 已接受(终态)
    "rejected",  # 已拒绝(终态)
    "passed",  # 已跳过(终态)
]
DefectType = Literal["Bug", "建议", "测试需求", "历史遗留问题"]
Priority = Literal["Blocker", "Critical", "Major", "Minor"]

#: AI 视角下「未处理完」的状态
UNDONE_STATES: frozenset[str] = frozenset({"queued", "analyzing", "waiting_reply", "paused"})


class CodeSegment(ApiModel):
    code: str


class BoldSegment(ApiModel):
    bold: str


#: 行内富文本片段:普通文字、代码、加粗。前端用结构化数据渲染,不使用 HTML。
RichSegment = str | CodeSegment | BoldSegment
RichText = list[RichSegment]


class DiffLine(ApiModel):
    kind: Literal["hunk", "ctx", "add", "del"]
    text: str


class FixFile(ApiModel):
    name: str
    additions: int
    deletions: int
    lines: list[DiffLine]


class FixConflict(ApiModel):
    """与另一个缺陷修改了同一文件。"""

    # `with` 是 Python 关键字,字段改名,JSON 里仍叫 with
    with_: str = Field(alias="with")
    file: str
    range: str


class Repro(ApiModel):
    """复现路径。**AI 读代码推断出来的,没有实际运行**(FixMate 里的 Claude 没有命令行,不能构建、测试或运行应用)。

    inferred:推断出了复现步骤;unclear:没能推断出来,note 写原因。
    """

    status: Literal["inferred", "unclear"]
    steps: list[str]
    note: str | None = None


CheckStatus = Literal["ok", "warn", "fail", "skipped"]


class CheckResult(ApiModel):
    """修复生成后自动做的一项代码检查的结果(语法能不能编译、项目自带的检查)。不是构建和测试。"""

    name: str
    #: ok 通过;warn 有提示但不拦截;fail 有错误(AI 已经被要求修过一次,还在就留给用户看);skipped 没能检查(工具没装好等)
    status: CheckStatus
    detail: str = ""


class Fix(ApiModel):
    """AI 生成的修复方案。"""

    confidence: int
    #: 复现路径(推断)。没有表示旧数据或 AI 没给
    repro: Repro | None = None
    branch: str
    commit: str
    judge: str
    summary: list[RichText]
    conclusion: RichText
    files: list[FixFile]
    conflicts: list[FixConflict]
    #: 生成后的自动检查结果。旧数据没有,按空处理(界面不显示)
    checks: list[CheckResult] = []
    #: 接受前 AI 在最新代码上核对后调整了方案:这里是调整说明(AI 的结论)。没有调整就是空
    adjusted: str | None = None


class DefectComment(ApiModel):
    """飞书缺陷下的一条评论。只在 AI 处理缺陷的当下实时读取、交给它参考,**不存进缺陷、数据库,也不进前端类型**:
    要的就是最新的,存了就会过期。"""

    #: 作者的姓名(查不到时是「某位同事」)。飞书里是 userkey,不会交给 AI
    author: str
    #: 评论时间,飞书给的原样文字(如 2026-08-03 15:28:05)
    created_at: str
    content: str
    #: 评论里带了附件或图片。第一版不下载,只在交给 AI 时标明「含附件,未读取」
    has_attachment: bool = False


PauseCause = Literal[
    "user",  # 转给用户:系统处理不了(原因见 PauseInfo.reason),不会自动重试,要用户处理后点「继续」
    "preempted",  # 给置顶或「立即处理」的缺陷让位,保存进度,会自动恢复
]

#: 转给用户的原因:error 处理出错;needs_info 信息不足(创建人是用户自己、关了「@ 创建人」、或问了没等到回复);
#: not_code AI 判断这不是改代码能解决的问题,要用户确认(同意就跳过,觉得判错了就补充信息重新处理);
#: blocked 导入时就发现处理不了(比如缺少所属项目)。
#: **转给用户一定要写明原因**(PauseInfo.note,AI 的意见或系统的说明),用户在详情里要能看到为什么
PauseReason = Literal["error", "needs_info", "not_code", "blocked"]


class PauseInfo(ApiModel):
    cause: PauseCause
    #: 转给用户的原因(只在 cause 为 user 时有意义)
    reason: PauseReason | None = None
    at: datetime
    #: 已有的中间结果
    note: str | None = None
    #: 暂停前 AI 判断出的置信度(已完成判断时才有)
    confidence: int | None = None
    #: 是给别的缺陷让位(置顶、立即处理、Blocker)才暂停的。只有这种在「自动处理」关着时不会自动恢复;
    #: 重启、设置变更、AI 进程被掐断造成的中断不算,它们始终自动恢复。旧数据没有这个字段,按否处理
    yielded: bool | None = None


class WaitMessage(ApiModel):
    """等待补充时的一条对话:AI 的提问,或对方的回复。"""

    who: Literal["ai", "human"]
    #: 说话的人:AI 是「FixMate」,对方是姓名
    name: str
    at: datetime
    text: str
    #: 这条是「催一下」,不是提问(催一下不占提问次数)
    nudge: bool = False


class WaitInfo(ApiModel):
    """等待补充的信息。AI 判断信息不足时,在评论区 @ 创建人请他补充,并监听回复;可能要来回多轮。"""

    #: 被 @ 的人(缺陷的创建人)
    asked_name: str
    #: 第几轮,从 1 开始
    round: int
    #: 最多问几轮,超过就转为已跳过
    max_rounds: int
    asked_at: datetime
    #: 等到什么时候还没回复就转为已跳过
    deadline_at: datetime
    last_checked_at: datetime
    #: 这一轮 AI 问的具体问题
    questions: list[str]
    #: 整个对话,按时间从早到晚
    thread: list[WaitMessage]


RejectCategory = Literal["wrong_fix", "misread", "too_broad", "side_effect", "style", "other"]
#: 跳过的原因类别。前六个是用户跳过时选的;后四个是系统自动跳过时用的:
#: ai_unfixable AI 判断不是改代码能解决的;timeout 等了 3 天没人回复;
#: ask_exhausted 问满 3 次仍不足且对方一直没回复(回复过的转给用户);
#: gone 飞书里这条缺陷已不在你的待处理里(被改派、关闭或被别人解决)
PassCategory = Literal[
    "unclear_requirement",
    "cannot_reproduce",
    "not_code",
    "duplicate_or_fixed",
    "later",
    "other",
    "ai_unfixable",
    "ask_exhausted",
    "timeout",
    "gone",
]


#: 用户跳过时能选的原因类别(PassCategory 的前六个),和显示名。后四个只由系统自动跳过时使用,不接受用户提交
UserPassCategory = Literal[
    "unclear_requirement", "cannot_reproduce", "not_code", "duplicate_or_fixed", "later", "other"
]
USER_PASS_CATEGORY_LABEL: dict[str, str] = {
    "unclear_requirement": "需求不明确",
    "cannot_reproduce": "无法复现",
    "not_code": "不是代码问题",
    "duplicate_or_fixed": "重复缺陷或已修复",
    "later": "稍后处理",
    "other": "其它",
}


class Accepted(ApiModel):
    kind: Literal["accepted"] = "accepted"
    ota: str
    commit: str


class Rejected(ApiModel):
    kind: Literal["rejected"] = "rejected"
    category: RejectCategory
    keep_changes: bool
    reason: str | None = None


class Passed(ApiModel):
    kind: Literal["passed"] = "passed"
    auto: bool
    category: PassCategory
    reason: str


#: 终态缺陷的处理结果
Outcome = Annotated[Accepted | Rejected | Passed, Field(discriminator="kind")]


class AcceptError(ApiModel):
    """接受流程卡在了哪一步。缺陷仍是「待审核」,用户再点接受会从这一步继续,已完成的步骤不会重做。"""

    #: 失败的步骤,从 0 开始(共 7 步);-1 表示接受前的检查没通过(还没做任何改动)
    step: int
    message: str
    #: 不是「失败」而是接受前阶段的两种结果:conflict 和 main 上的最新代码冲突,冲突现场在审核目录,要用户解决;
    #: adjusted AI 在最新代码上核对后调整了方案,请用户重新确认再接受。空表示普通的失败
    kind: Literal["conflict", "adjusted"] | None = None
    #: kind 为 conflict 时,冲突的文件
    files: list[str] = []


class NoteImage(ApiModel):
    #: 文件名,由系统生成:`<补充编号>-<序号>.<扩展名>`
    name: str


class DefectNote(ApiModel):
    """处理人给缺陷补充的信息(文字加图片),只存在本地,不发飞书。"""

    id: str
    text: str
    images: list[NoteImage] = []
    created_at: datetime
    #: 已被某次 AI 运行带入
    used: bool = False


class SourceMediaInfo(ApiModel):
    """飞书缺陷里的图片和视频,AI 处理时读了多少(只是摘要,给界面显示一行说明;图片文件本身在本机缓存里)。"""

    #: 交给 AI 看的图片张数
    images: int = 0
    #: 视频的文件名(AI 无法查看,只提示)
    videos: list[str] = []
    #: 其它附件的文件名(zip、日志等,没有读取)
    others: list[str] = []
    #: 下载失败的图片张数
    failed: int = 0
    #: 超出数量上限、没有读取的图片张数
    skipped: int = 0


class FeishuComment(ApiModel):
    """缺陷在飞书评论区里的一条评论,给详情页看(审核时参考,不用再打开飞书)。每次打开时实时读取,不存库。"""

    author: str
    at: datetime | None = None
    #: 评论文字:去掉了 @ 的元数据,图片换成「[图片]」(飞书的图片地址浏览器打不开)
    text: str
    #: 是 FixMate 自己发的(AI 的提问、催一下、版本号评论)
    own: bool = False


class AcceptingInfo(ApiModel):
    """这个缺陷正在接受中(后台在做七步流程)。读取时按内存里的接受状态算出来,不存;页面刷新后靠它还原「接受中」的标识。"""

    #: 已经完成的步骤数(0 到 7)
    step: int
    #: 打完包之后才有的 OTA 版本号
    ota: str | None = None
    #: 接受前阶段正在做的事(「正在取最新代码」「AI 在最新代码上核对方案」)。进入 7 步之后为空
    note: str | None = None


class WorkTarget(BaseModel):
    """一轮处理实际使用的专属仓库身份;不是可随飞书同步更新的项目字段。"""

    project_id: str
    project_name: str
    branch: str
    remote_key: str
    feishu_space: str


class Defect(ApiModel):
    id: str
    title: str
    type: DefectType
    priority: Priority
    requirement: str
    version: str
    reporter: str
    created_at: datetime
    description: str
    state: DefectState
    #: 缺陷属于哪个项目,决定接受后用 Jenkins 上的哪个 job 打包。没有时,只配置了一个项目就用那一个
    project: str | None = None
    target_project: str | None = None  # 给界面看的绑定目标及阻断原因
    target_branch: str | None = None
    target_job: str | None = None
    project_issue: str | None = None
    release_locked: bool | None = None
    #: 导入时就发现无法处理的原因(比如缺少所属项目)。有值的缺陷轮到它时不会交给 AI,直接跳过并写明原因
    skip_reason: str | None = None
    #: analyzing / paused 时所处的步骤,从 0 开始
    step: int | None = None
    pause: PauseInfo | None = None
    #: 是否在置顶列表里(只有没处理完的缺陷才有)。读取时由 Commands 按置顶列表填,**不存库**
    pinned: bool | None = None
    #: 正在接受中(只在接受流程运行期间有,读取时算出来,不存)
    accepting: AcceptingInfo | None = None
    #: waiting_reply 时的等待信息
    wait: WaitInfo | None = None
    #: 到目前为止花在 Claude 上的费用(美元),判断和修复累计
    cost: float | None = None
    #: 缺陷的创建人(飞书里「报告人」常常是空的,创建人才有值)
    creator_name: str | None = None
    #: 创建人在飞书里的 userkey,@ 他时用。不对 AI 展示
    creator_key: str | None = None
    #: 被插队打断后恢复时,已把临时分支同步到最新 main
    rebased: bool | None = None
    fix: Fix | None = None
    #: 待审核时,main 上基线之后有提交改过方案改的文件(只是提示:接受时会自动在最新代码上核对)
    needs_recheck: bool | None = None
    #: 待审核时,上一次接受失败的原因
    accept_error: AcceptError | None = None
    #: accepted / rejected / passed 时的处理结果
    outcome: Outcome | None = None
    #: 处理人补充的信息,按添加先后。旧数据里没有这个字段,读出来是空
    notes: list[DefectNote] = []
    #: 缺陷在飞书上被改过内容(标题、描述、类型、需求),而这里已经有结论或正在处理,结论可能过时了。
    #: 只是提示,不会自动重新处理;点「重新处理」会重读最新内容并清掉它。旧数据里没有,读出来是 None
    source_changed: bool | None = None
    #: AI 最近一次处理时读到的飞书图片和视频的摘要。没处理过、飞书里没有图片和视频、旧数据里没有,都是 None
    source_media: SourceMediaInfo | None = None

    @property
    def is_undone(self) -> bool:
        return self.state in UNDONE_STATES


class JenkinsTarget(BaseModel):
    base_url: str
    job: str
    commit_param: str = ""


class PushReplay(BaseModel):
    """第 4 步在固定远端提交上重新生成的候选。推送或交回审核前必须落盘。"""

    tip: str
    candidate: str | None = None
    fix: Fix | None = None
    handoff: AcceptError | None = None


class AcceptRecord(BaseModel):
    """接受流程的进度,只存在业务库里(不对外)。接受流程做到哪了,以它为准。

    接受包含 push 和打包这类不可撤销的动作,所以每一步都要在做之前记下「开始了」,做完记下「完成了」。
    """

    #: 已经完成的步骤数(0 到 7)
    done: int = 0
    #: 已经开始、但还没记录完成的步骤。它不为空说明上次在这一步中断了(失败或崩溃),不知道有没有生效
    running: int | None = None
    #: 用户已经确认过「上次中断的这一步可以重做」
    acknowledged: bool = False
    #: 用户在接受时填的提交信息前缀。存在这里,失败后重试时沿用第一次填的,不会出现两个不同信息的提交
    prefix: str = ""
    #: 把修复放进 main 后,main 上新的提交号
    picked_commit: str | None = None
    #: 接受前已经检查过的远端版本。旧记录从方案基线补算。
    reviewed_base: str | None = None
    push_replay: PushReplay | None = None
    #: 实际尝试推送的 SHA,在网络调用前落盘。
    push_sha: str | None = None
    work_target: WorkTarget | None = None
    fix_commit: str | None = None
    jenkins_target: JenkinsTarget | None = None
    #: 推送之后 main 的提交号
    pushed_commit: str | None = None
    ota: str | None = None


# ---------------------------------------------------------------- 清单


class ListRecord(BaseModel):
    """清单:可选的分组,用来筛选缺陷和整体置顶。它不决定缺陷要不要处理、什么时候处理:
    处理顺序只由「置顶列表 + 到达顺序」决定,见设计文档第 3 节。"""

    id: str
    name: str
    created_at: datetime
    defect_ids: list[str] = []


class DefectList(ApiModel):
    id: str
    name: str
    created_at: datetime
    #: 缺陷在清单中的顺序
    defect_ids: list[str]


# ---------------------------------------------------------------- 通知与事件

NotificationKind = Literal["new", "ok", "skip", "done", "warn", "ask"]

#: 需要用户注意、值得发系统通知(macOS 通知中心)的事件类别。没有这个类别的提示只在应用里显示
SystemNotifyKind = Literal["ready", "needs_you", "replied", "new_defect"]


class AppNotification(ApiModel):
    id: str
    title: str
    body: str
    kind: NotificationKind
    defect_id: str | None = None
    unread: bool
    created_at: datetime


class ChangedEvent(ApiModel):
    """数据变了,前端重新获取。"""

    type: Literal["changed"] = "changed"


class ToastEvent(ApiModel):
    type: Literal["toast"] = "toast"
    title: str
    body: str
    kind: NotificationKind
    defect_id: str | None = None
    quiet: bool
    system: SystemNotifyKind | None = None


class AcceptProgressEvent(ApiModel):
    """接受流程的进度。step 为已完成的步骤数(0 到 7)。"""

    type: Literal["accept-progress"] = "accept-progress"
    defect_id: str
    step: int
    ota: str | None = None
    #: 流程在 step 这一步失败,值是原因
    error: str | None = None
    kind: Literal["conflict", "adjusted"] | None = None
    #: 接受前或推送前正在做的事。
    note: str | None = None


ServerEvent = ChangedEvent | ToastEvent | AcceptProgressEvent

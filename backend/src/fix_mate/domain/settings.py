"""界面里可以修改的设置。存在业务库里,界面保存后以它为准。

和 `config.Settings` 的区别:`config.Settings` 是**启动参数**(端口、数据目录、是否开发模式),只能用环境变量改,
改了要重启;这里是**使用中的设置**(仓库、Jenkins、通知偏好),在界面里改,保存后立即生效。
环境变量只提供这里的初始默认值。

密钥(比如 Jenkins 的 API Token)不在这里,它们放在系统钥匙串里,只写不读(见 adapters/secrets.py)。
"""

from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from fix_mate.domain.claude_catalog import DEFAULT_EFFORT, DEFAULT_MODEL, ClaudeOptions, catalog
from fix_mate.domain.models import ApiModel


class JenkinsProject(ApiModel):
    """一个项目在 Jenkins 上打 OTA 的方式。不同项目的 job 不同,但共用同一台 Jenkins 和同一个账号。"""

    #: 项目标识:缺陷的 project 取这个值
    key: str
    #: 打 OTA 的 job;放在文件夹里时写 folder/job
    job: str
    #: 触发构建时,提交号用哪个构建参数传。留空表示不传:job 自己拉最新代码,参数用 job 的默认值
    commit_param: str = ""


class GitProject(ApiModel):
    """项目名只作归属标识;用户仓库和实际目标分支分别配置。"""

    id: str | None = None  # 保存时由后端分配,不从项目名或路径推导
    name: str
    project_dir: str
    main_branch: str


class AppSettings(ApiModel):
    projects: list[GitProject] = Field(default_factory=list)
    #: 用户的项目根目录(里面有 .git 的那一层)。FixMate 只在准备时读取它,
    #: 之后所有工作都在系统自己准备的专属仓库里进行,见 services/workspace.py
    project_dir: str = ""
    #: 主分支名:AI 的修复基于它的最新代码,接受时放回它
    main_branch: str = "main"

    #: 改代码用谁:claude 是真正的 Claude Code(会花钱);fake 是假的,只用于开发
    fixer: Literal["claude", "fake"] = "claude"
    #: 判断、改代码各自用的模型和强度(从 `domain/claude_catalog.py` 的列表里选,没有「默认」这一项)
    claude_assess_model: str = DEFAULT_MODEL
    claude_assess_effort: str = DEFAULT_EFFORT
    claude_fix_model: str = DEFAULT_MODEL
    claude_fix_effort: str = DEFAULT_EFFORT
    #: 判断、改代码各自的费用上限(美元),以及整体超时(秒)
    claude_assess_budget: float = 0.5
    claude_fix_budget: float = 3.0
    claude_timeout: int = 1200

    #: 从飞书拉取新缺陷的间隔(秒)
    poll_seconds: int = 60
    #: 缺陷所在的飞书项目空间(名称或 key)。只处理这一个空间
    feishu_space: str = "TP项目管理"

    jenkins_url: str = ""
    #: 用户名和 Token(在钥匙串里)都是可选的,内网 Jenkins 不需要登录时留空
    jenkins_user: str = ""
    jenkins_projects: list[JenkinsProject] = Field(default_factory=list)

    #: 审核时用来打开修复分支的外部 git 客户端:macOS 应用名(如 Fork)或 .app 路径。留空表示没有设置
    diff_tool: str = ""
    #: 审核时想看整个项目(不只是 diff)用的代码编辑器,如 VS Code。格式同 diff_tool,留空表示没有设置
    editor_app: str = ""

    #: 新缺陷到达后自动排队处理(只修到待审核,接受仍由用户确认)。会自动调用 Claude 产生费用
    auto_process: bool = True
    #: 每天最多自动开始处理多少个新缺陷,用完后留在队列里,第二天继续。0 表示不限制
    auto_daily_limit: int = 0
    #: 每天最多花费多少钱(美元),到了上限和个数用完一样。0 表示不限制。置顶和手动继续的不受限制
    auto_daily_budget: float = 20
    #: AI 判断信息不足时,在飞书评论区 @ 创建人请他补充并等待回复;关闭后转给用户手动处理
    ask_creator: bool = True
    notify_new_defect: bool = True
    #: 系统通知(macOS 通知中心):方案就绪、转给你、对方已回复、收到新缺陷。窗口在前台时不弹
    system_notify: bool = True

    @model_validator(mode="before")
    @classmethod
    def _migrate_single_job(cls, data):
        """读旧设置:丢掉已取消的字段;旧版本只有一个 jenkins_job,转成一个名为 default 的项目,别丢了用户填过的值。"""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        # 旧版本有「清单处理完成时通知」,清单已不再参与调度,这个开关随之取消:读旧设置时直接忽略
        data.pop("notify_list_done", None)
        data.pop("notifyListDone", None)
        # 旧版本只有一个自由填写的「模型」,判断和改代码共用:读旧设置时同时填给两个阶段,别丢了用户填过的值
        legacy_model = data.pop("claude_model", None) or data.pop("claudeModel", None)
        data.pop("claudeModel", None)
        if legacy_model:
            for key in ("claude_assess_model", "claude_fix_model"):
                camel = "".join(w.capitalize() if i else w for i, w in enumerate(key.split("_")))
                if not data.get(key) and not data.get(camel):
                    data[key] = legacy_model
        # 以前「空 = 用 Claude Code 的默认」:现在没有「默认」这一项,空值读成明确的默认值(模型 Sonnet 5.5、强度高)
        for key, default in (
            ("claude_assess_model", DEFAULT_MODEL),
            ("claude_fix_model", DEFAULT_MODEL),
            ("claude_assess_effort", DEFAULT_EFFORT),
            ("claude_fix_effort", DEFAULT_EFFORT),
        ):
            camel = "".join(w.capitalize() if i else w for i, w in enumerate(key.split("_")))
            for name in (key, camel):
                if name in data and not data[name]:
                    data[name] = default
        legacy = data.pop("jenkins_job", None) or data.pop("jenkinsJob", None)
        if legacy and not (data.get("jenkins_projects") or data.get("jenkinsProjects")):
            data["jenkins_projects"] = [{"key": "default", "job": legacy}]
        return data


# ---------------------------------------------------------------- 首次设置的状态

CheckStatus = Literal[
    "ok",  # 通过
    "failed",  # 没通过,需要用户处理
    "not_connected",  # 还没有接入或还没有配置
]


class CheckResult(ApiModel):
    status: CheckStatus
    #: 一句话说明,没通过时要说清楚怎么处理
    detail: str

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class Checks(ApiModel):
    git: CheckResult
    claude: CheckResult
    feishu: CheckResult
    jenkins: CheckResult


class SyncStatus(ApiModel):
    """从飞书同步缺陷的状态。"""

    #: 飞书是否已接入。没有接入时不会同步
    connected: bool
    last_sync_at: datetime | None = None
    last_error: str | None = None


# ---------------------------------------------------------------- 工作仓库

WorkspaceStatus = Literal[
    "uninitialized",  # 还没有设置项目根目录
    "initializing",  # 正在准备(复制、取最新、整理),可能要几分钟
    "ready",  # 专属仓库已就绪:在主分支、最新、干净
    "failed",  # 准备失败,detail 里有原因,可以重新准备
]


class WorkspaceState(ApiModel):
    """FixMate 专用的工作仓库的状态。引擎要等它「已就绪」才能启动。"""

    status: WorkspaceStatus
    #: 一句话说明。失败时说清楚原因和怎么处理
    detail: str
    #: 专属仓库所在目录(系统决定,只读显示)。还没有确定时为空
    repo_path: str = ""
    #: 每个缺陷的临时工作目录存放在哪里(系统决定,只读显示)
    worktrees_path: str = ""
    #: 已就绪但值得留意的事,比如主分支最后一次提交很久以前(很可能填错了分支)。没有就是空
    warning: str = ""


class ProjectWorkspaceState(ApiModel):
    id: str
    name: str
    main_branch: str
    workspace: WorkspaceState


class SetupState(ApiModel):
    workspaces: list[ProjectWorkspaceState] = Field(default_factory=list)
    #: 必要的检查都通过了,可以开始使用
    ready: bool
    mode: Literal["dev", "prod"]
    checks: Checks
    #: 专属工作仓库的状态,以及它们的位置(系统决定,只读)
    workspace: WorkspaceState
    settings: AppSettings
    #: Jenkins 的 Token 是否已保存到钥匙串。Token 本身永远不会返回
    has_jenkins_token: bool
    sync: SyncStatus
    #: 仓库的名字(用于界面显示,比如缺陷页顶部),没有仓库时为空
    repo_name: str
    #: 飞书项目空间的网址前缀,如 https://project.feishu.cn/tp000。界面用它拼出「在飞书中打开」的链接。
    #: 还没连上飞书(没登录、开发模式用假飞书)时为空,此时界面不显示这个按钮,而不是跳到一个 404 页
    feishu_url: str = ""
    #: 引擎已经在运行
    engine_running: bool
    #: 今天已自动开始处理的缺陷数(和 settings.auto_daily_limit 一起显示额度)
    auto_today: int = 0
    #: 今天花在 Claude 上的费用(美元),所有缺陷合计
    cost_today: float = 0
    #: 设置里能选的 Claude 模型和强度,以及限制(见 domain/claude_catalog.py)。界面用它画下拉列表,不再硬编码
    claude_options: ClaudeOptions = Field(default_factory=catalog)
    #: FixMate 的版本号和运行环境(如 `macOS 15.7.3 arm64`)。界面显示它们,用户反馈问题时能说清楚用的是哪一版
    version: str = ""
    system: str = ""
    #: 这次保存让引擎重新装配了(进行中的缺陷先安全暂停再自动恢复)。只在保存设置的返回里有意义
    reloaded: bool = False

"""界面里可以修改的设置。存在业务库里,界面保存后以它为准。

和 `config.Settings` 的区别:`config.Settings` 是**启动参数**(端口、数据目录、是否开发模式),只能用环境变量改,
改了要重启;这里是**使用中的设置**(仓库、Jenkins、通知偏好),在界面里改,保存后立即生效。
环境变量只提供这里的初始默认值。

密钥(比如 Jenkins 的 API Token)不在这里,它们放在系统钥匙串里,只写不读(见 adapters/secrets.py)。
"""

from datetime import datetime
from typing import Literal

from fix_mate.domain.models import ApiModel


class AppSettings(ApiModel):
    #: 项目的远端地址,用来克隆 FixMate 专用的仓库
    repo_remote: str = ""
    #: FixMate 专用的仓库克隆所在目录。所有分支、工作目录、接受操作都只发生在这里
    repo_dir: str = ""
    main_branch: str = "main"

    #: 改代码用谁:claude 是真正的 Claude Code(会花钱);fake 是假的,只用于开发
    fixer: Literal["claude", "fake"] = "claude"
    #: 为空表示用 Claude Code 的默认模型
    claude_model: str = ""
    #: 判断、改代码各自的费用上限(美元),以及整体超时(秒)
    claude_assess_budget: float = 0.5
    claude_fix_budget: float = 3.0
    claude_timeout: int = 1200

    #: 从飞书拉取新缺陷的间隔(秒)
    poll_seconds: int = 60

    jenkins_url: str = ""
    jenkins_job: str = ""
    jenkins_user: str = ""

    notify_new_defect: bool = True
    notify_list_done: bool = True


# ---------------------------------------------------------------- 首次设置的状态

CheckStatus = Literal[
    "ok",  # 通过
    "failed",  # 没通过,需要用户处理
    "not_connected",  # 还没有接入(飞书、Jenkins 目前只有这个状态)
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
    repo: CheckResult
    feishu: CheckResult
    jenkins: CheckResult


class SyncStatus(ApiModel):
    """从飞书同步缺陷的状态。"""

    #: 飞书是否已接入。没有接入时不会同步
    connected: bool
    last_sync_at: datetime | None = None
    last_error: str | None = None


class SetupState(ApiModel):
    #: 必要的检查都通过了,可以开始使用
    ready: bool
    mode: Literal["dev", "prod"]
    checks: Checks
    settings: AppSettings
    #: Jenkins 的 Token 是否已保存到钥匙串。Token 本身永远不会返回
    has_jenkins_token: bool
    sync: SyncStatus
    #: 仓库的名字(用于界面显示,比如缺陷页顶部),没有仓库时为空
    repo_name: str
    #: 引擎已经在运行
    engine_running: bool

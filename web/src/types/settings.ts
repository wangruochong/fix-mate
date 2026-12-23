/** 一个项目在 Jenkins 上打 OTA 的方式。不同项目的 job 不同,共用同一台 Jenkins 和账号。 */
export interface JenkinsProject {
  /** 项目标识:缺陷的 project 取这个值 */
  key: string
  /** 打 OTA 的 job;放在文件夹里时写 folder/job */
  job: string
  /** 触发构建时,提交号用哪个构建参数传。为空表示不传,由 job 自己拉最新代码 */
  commitParam: string
}

/** 一个项目的 Git 配置。同一个仓库的不同主分支可以各配一个项目。 */
export interface GitProject {
  /** 后端分配,新增项目时不传。 */
  id?: string
  /** 与飞书缺陷的项目名称匹配。 */
  name: string
  /** 日常开发用的项目根目录,FixMate 只读取它,支持 ~。 */
  projectDir: string
  mainBranch: string
}

/** 界面里可以修改的设置。密钥(如 Jenkins Token)不在这里,它们存在系统钥匙串里,只写不读。 */
export interface AppSettings {
  projects: GitProject[]
  /** 单仓库字段仅用于开发演示和旧版兼容。 */
  projectDir: string
  mainBranch: string
  /** 改代码用谁:claude 是真正的 Claude Code(会花钱);fake 是假的,只用于开发 */
  fixer: 'claude' | 'fake'
  /** 判断、改代码各自用的模型和强度。值取自 `SetupState.claudeOptions` 里的 id;空表示用 Claude Code 的默认 */
  claudeAssessModel: string
  claudeAssessEffort: string
  claudeFixModel: string
  claudeFixEffort: string
  /** 判断、改代码各自的费用上限(美元) */
  claudeAssessBudget: number
  claudeFixBudget: number
  /** 整体超时(秒) */
  claudeTimeout: number
  /** 从飞书拉取新缺陷的间隔(秒) */
  pollSeconds: number
  /** 缺陷所在的飞书项目空间(名称或 key),只处理这一个空间 */
  feishuSpace: string
  jenkinsUrl: string
  jenkinsUser: string
  jenkinsProjects: JenkinsProject[]
  /** 审核时用来打开修复分支的外部 git 客户端:macOS 应用名(如 Fork)或 .app 路径。留空表示没有设置 */
  diffTool: string
  /** 审核时想看整个项目(不只是 diff)用的代码编辑器,如 VS Code。格式同 diffTool,留空表示没有设置 */
  editorApp: string
  /** 新缺陷到达后自动排队处理(只修到待审核,接受仍由用户确认)。会自动调用 Claude 产生费用 */
  autoProcess: boolean
  /** 每天最多自动开始处理多少个新缺陷,用完后留在队列里,第二天继续。0 表示不限制(默认,发版周一天可能来几十个,以花费上限为主) */
  autoDailyLimit: number
  /** 每天最多花费多少钱(美元);到了上限和个数用完一样,新缺陷留在队列里第二天继续。0 表示不限制。置顶和手动继续的不受限制 */
  autoDailyBudget: number
  /** AI 判断信息不足时,在飞书评论区 @ 创建人请他补充并等待回复;关闭后转给用户手动处理 */
  askCreator: boolean
  notifyNewDefect: boolean
  /** 系统通知(macOS 通知中心):方案就绪、转给你、对方已回复、收到新缺陷(后者还要看上面的开关)。窗口在前台时不弹 */
  systemNotify: boolean
}

/** 检查的结果:ok 通过;failed 没通过,需要处理;not_connected 还没有接入或还没有配置 */
export type CheckStatus = 'ok' | 'failed' | 'not_connected'

export interface CheckResult {
  status: CheckStatus
  /** 一句话说明;没通过时会说清楚怎么处理 */
  detail: string
}

export interface Checks {
  git: CheckResult
  claude: CheckResult
  feishu: CheckResult
  jenkins: CheckResult
}

/** 工作仓库的准备状态:uninitialized 还没设置项目;initializing 准备中;ready 已就绪;failed 失败(原因在 detail,可重新准备) */
export type WorkspaceStatus = 'uninitialized' | 'initializing' | 'ready' | 'failed'

/** FixMate 专属工作仓库的状态。路径由系统决定,界面只读显示 */
export interface WorkspaceState {
  status: WorkspaceStatus
  detail: string
  repoPath: string
  worktreesPath: string
  /** 已就绪但值得留意的事(比如主分支很久没提交,可能填错了分支)。没有就是空字符串 */
  warning: string
}

export interface ProjectWorkspaceState {
  id: string
  name: string
  mainBranch: string
  workspace: WorkspaceState
}

/** 从飞书同步缺陷的状态 */
export interface SyncStatus {
  /** 飞书是否已接入;没有接入时不会同步 */
  connected: boolean
  lastSyncAt?: string
  lastError?: string
}

/** 首次设置和设置页需要的全部状态 */
/** 下拉列表里的一项。forbidden:哪些阶段不能选它(键 assess 判断、fix 改代码),值是原因 */
export interface ClaudeChoice {
  id: string
  label: string
  description: string
  forbidden: Record<string, string>
}

/** 设置里能选的 Claude 模型和强度,以及限制。由后端给出,界面不硬编码 */
export interface ClaudeOptions {
  models: ClaudeChoice[]
  efforts: ClaudeChoice[]
}

export interface SetupState {
  /** 必要的检查都通过了,可以开始使用 */
  ready: boolean
  mode: 'dev' | 'prod'
  checks: Checks
  workspaces: ProjectWorkspaceState[]
  /** 开发演示的单仓库。 */
  workspace: WorkspaceState
  settings: AppSettings
  claudeOptions: ClaudeOptions
  /** Jenkins 的 Token 是否已保存到钥匙串。Token 本身永远不会返回 */
  hasJenkinsToken: boolean
  sync: SyncStatus
  /** 项目的名字(项目根目录的文件夹名),没有设置项目时为空 */
  repoName: string
  /** 引擎已经在运行 */
  engineRunning: boolean
  /** 飞书项目空间的网址前缀,如 https://project.feishu.cn/tp000。没连上飞书时为空,此时不显示「在飞书中打开」 */
  feishuUrl: string
  /** 今天已自动开始处理的缺陷数(和 settings.autoDailyLimit 一起显示额度) */
  autoToday: number
  /** 今天花在 Claude 上的费用(美元),所有缺陷合计 */
  costToday: number
  /** FixMate 的版本号和运行环境(如 macOS 15.7.3 arm64),界面显示,用户反馈问题时一起给出 */
  version: string
  system: string
  /** 这次保存让引擎重新装配了(只在保存设置的返回里有意义),界面据此提示一句 */
  reloaded: boolean
}

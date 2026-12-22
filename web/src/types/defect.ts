/** 缺陷状态,共八种,见设计文档第 5 节。 */
export type DefectState =
  | 'queued' // 排队中
  | 'analyzing' // AI 处理中
  | 'waiting_reply' // 等待补充:AI 觉得信息不够,已在飞书评论区 @ 创建人,等他回复(不占 AI 执行者)
  | 'paused' // 已暂停
  | 'review' // 待审核
  | 'accepted' // 已接受(终态)
  | 'rejected' // 已拒绝(终态)
  | 'passed' // 已跳过(终态)

export type DefectType = 'Bug' | '建议' | '测试需求' | '历史遗留问题'

export type Priority = 'Blocker' | 'Critical' | 'Major' | 'Minor'

/** 行内富文本片段,替代原型里直接写进数据的 HTML。 */
export type RichSegment = string | { code: string } | { bold: string }
export type RichText = RichSegment[]

export type DiffLineKind = 'hunk' | 'ctx' | 'add' | 'del'

export interface DiffLine {
  kind: DiffLineKind
  text: string
}

export interface FixFile {
  name: string
  additions: number
  deletions: number
  lines: DiffLine[]
}

/** 方案基线之后,main 上的提交修改了同一文件。with 是缺陷编号(提交信息里有就用它),否则是提交短哈希;range 未知时为空。 */
export interface FixConflict {
  with: string
  file: string
  range: string
}

/**
 * 复现路径。**AI 读代码推断出来的,没有实际运行**(FixMate 里的 Claude 没有命令行,不能构建、测试或运行应用),
 * 所以界面一律标注「推断,未实际运行」。inferred:推断出了复现步骤;unclear:没能推断出来,note 写原因。
 */
export interface Repro {
  status: 'inferred' | 'unclear'
  steps: string[]
  note?: string
}

/** AI 生成的修复方案。 */
/** 修复生成后自动做的一项检查。ok 通过;warn 有提示不拦截;fail 有错误(AI 已修过一次还在);skipped 没能检查 */
export interface CheckResult {
  name: string
  status: 'ok' | 'warn' | 'fail' | 'skipped'
  detail: string
}

export interface Fix {
  confidence: number
  /** 复现路径(推断)。没有这个字段表示旧数据或 AI 没给 */
  repro?: Repro
  branch: string
  commit: string
  judge: string
  summary: RichText[]
  conclusion: RichText
  files: FixFile[]
  conflicts: FixConflict[]
  /** 生成后的自动检查结果。为空(没有改 coffee 文件、旧数据)时界面不显示 */
  checks: CheckResult[]
  /** 接受前 AI 在最新代码上核对后调整了方案:调整说明。没有调整就没有这个字段 */
  adjusted?: string
}

/**
 * 暂停原因。没有「用户手动暂停」。
 * - preempted:给置顶或「立即处理」的缺陷让位,系统自己做的,保存进度,自动恢复;
 * - user:转给你,系统处理不了(原因见 PauseInfo.reason),不会自动重试也不会自动恢复,要你处理后点「继续」。
 */
export type PauseCause = 'user' | 'preempted'

/** 转给你的原因:error 处理出错(同步 main 冲突、没产生任何修改等);needs_info 信息不足(创建人是你自己、关了「@ 创建人」、或问了没等到回复);not_code AI 判断不是改代码能解决的,要你确认;blocked 导入时就发现处理不了(缺少所属项目等)。每一种都带写明原因的 note。 */
export type PauseReason = 'error' | 'needs_info' | 'not_code' | 'blocked'

export interface PauseInfo {
  cause: PauseCause
  /** 转给你的原因(只在 cause 为 user 时有意义)。没有这个字段的旧数据按处理出错显示 */
  reason?: PauseReason
  at: string
  /** 已有的中间结果 */
  note?: string
  /** 暂停前 AI 判断出的置信度(已完成判断时才有) */
  confidence?: number
  /** 是给别的缺陷让位才暂停的。只有这种在「自动处理缺陷」关着时不会自动恢复,要你点「继续处理」或「立即处理」 */
  yielded?: boolean
}

/** 飞书评论区里的一条评论。详情页展开时实时读取,不存库 */
export interface FeishuComment {
  author: string
  at?: string
  /** 去掉了 @ 的元数据;图片换成「[图片]」 */
  text: string
  /** FixMate 自己发的(AI 的提问、催一下、版本号评论) */
  own: boolean
}

/** 等待补充时的一条对话:AI 的提问,或对方的回复。多轮对话按时间排列。 */
export interface WaitMessage {
  who: 'ai' | 'human'
  /** 说话的人:AI 是「FixMate」,对方是姓名 */
  name: string
  at: string
  text: string
  /** 这条是「催一下」,不是提问(催一下不占提问次数) */
  nudge: boolean
}

/** 等待补充的信息。AI 判断信息不足时,在评论区 @ 创建人请他补充,并监听回复;可能要来回多轮。 */
export interface WaitInfo {
  /** 被 @ 的人(缺陷的创建人;飞书里「报告人」角色常常是空的) */
  askedName: string
  /** 第几轮,从 1 开始 */
  round: number
  /** 最多问几轮,超过就转为已跳过 */
  maxRounds: number
  /** 这一轮提问的时间 */
  askedAt: string
  /** 等到什么时候还没回复就转为已跳过 */
  deadlineAt: string
  lastCheckedAt: string
  /** 这一轮 AI 问的具体问题 */
  questions: string[]
  /** 整个对话,按时间从早到晚 */
  thread: WaitMessage[]
}

/** 拒绝方案的原因类别(单选、必选)。统计页按它汇总:每一类对应不同的改进方向。 */
export type RejectCategory = 'wrong_fix' | 'misread' | 'too_broad' | 'side_effect' | 'style' | 'other'

/**
 * 跳过的原因类别。用户跳过时选前六个之一(单选、必选);后四个是系统自动跳过时用的:
 * ai_unfixable AI 判断不是改代码能解决的;ask_exhausted 问满 3 次仍不足且对方一直没回复(对方回复过的会转给你,不会自动跳过);timeout 等了 3 天没人回复;
 * gone 飞书里这条缺陷已不在你的待处理里(被改派、关闭或被别人解决)。
 */
export type PassCategory =
  | 'unclear_requirement'
  | 'cannot_reproduce'
  | 'not_code'
  | 'duplicate_or_fixed'
  | 'later'
  | 'other'
  | 'ai_unfixable'
  | 'ask_exhausted'
  | 'timeout'
  | 'gone'

export type Outcome =
  | { kind: 'accepted'; ota: string; commit: string }
  | { kind: 'rejected'; category: RejectCategory; keepChanges: boolean; reason?: string }
  | { kind: 'passed'; auto: boolean; category: PassCategory; reason: string }

/** 正在接受中:已经完成的步骤数(0 到 7),以及打完包之后才有的 OTA 版本号 */
export interface AcceptingInfo {
  step: number
  ota?: string
  /** 接受前阶段正在做的事(取最新代码、AI 核对方案……),进入七步之后没有 */
  note?: string
}

/** 接受流程卡在了哪一步。缺陷仍是待审核,用户再点接受会从这一步继续,已完成的步骤不会重做。 */
export interface AcceptError {
  /** 失败的步骤,从 0 开始(共 7 步);-1 表示接受前的检查没通过(还没做任何改动) */
  step: number
  message: string
  /** 接受前阶段的两种结果(不是普通失败):conflict 和 main 上的最新代码冲突,现场在这个缺陷自己的工作目录里(变基停在冲突上);adjusted AI 在最新代码上调整了方案,请重新确认 */
  kind?: 'conflict' | 'adjusted'
  /** kind 为 conflict 时,冲突的文件 */
  files: string[]
}

export interface NoteImage {
  /** 文件名,由后端生成 */
  name: string
}

/** 处理人补充的信息(文字加图片),只存在本地,不发飞书。 */
export interface DefectNote {
  id: string
  text: string
  images: NoteImage[]
  createdAt: string
  /** 已被某次 AI 运行带入 */
  used: boolean
}

/** 飞书缺陷里的图片和视频,AI 处理时读了多少(只是摘要,图片文件在本机缓存里)。 */
export interface SourceMediaInfo {
  /** 交给 AI 看的图片张数 */
  images: number
  /** 视频的文件名(AI 无法查看) */
  videos: string[]
  /** 其它附件的文件名(没有读取) */
  others: string[]
  /** 下载失败的图片张数 */
  failed: number
  /** 超出数量上限、没有读取的图片张数 */
  skipped: number
}

export interface Defect {
  id: string
  title: string
  type: DefectType
  priority: Priority
  requirement: string
  version: string
  reporter: string
  createdAt: string
  description: string
  state: DefectState
  /** 飞书缺陷上的项目名称。 */
  project?: string
  /** 后端为这个缺陷绑定的 Git 项目名称、主分支和 Jenkins job。 */
  targetProject?: string
  targetBranch?: string
  targetJob?: string
  /** 后端提供的项目配置或路由问题,可直接展示。 */
  projectIssue?: string
  /** 发布已开始合入或推送,只能继续接受,不能跳过、拒绝或重新处理。 */
  releaseLocked?: boolean
  /** 导入时就发现无法处理的原因(如缺少所属项目)。有值时轮到它会直接跳过并写明原因 */
  skipReason?: string
  /** analyzing / paused 时所处的步骤,从 0 开始 */
  step?: number
  pause?: PauseInfo
  /**
   * 是否在置顶列表里(只有没处理完的缺陷才有)。清单没有置顶状态,置顶清单只是对里面的缺陷各置顶一次。
   * 缺陷列表里没处理完的缺陷已按处理顺序排好:正在处理的在最前,其次是置顶的(按置顶先后),最后按到达顺序。
   */
  pinned?: boolean
  /** 正在接受中(后台在做七步流程)。只在接受流程运行期间有;刷新页面后靠它还原「接受中」的标识 */
  accepting?: AcceptingInfo
  /** waiting_reply 时的等待信息 */
  wait?: WaitInfo
  /** 这个缺陷到目前为止花在 Claude 上的费用(美元),判断和修复累计。后端取自 Claude 返回的 total_cost_usd */
  cost?: number
  /** 缺陷的创建人(飞书里「报告人」常常是空的,创建人才有值) */
  creatorName?: string
  /** 创建人在飞书里的 userkey,@ 他时用(界面不显示) */
  creatorKey?: string
  /** 被插队打断后恢复时,已把临时分支同步到最新 main */
  rebased?: boolean
  fix?: Fix
  /** 待审核时,main 上基线之后有提交改过方案改的文件。只是提示:接受时会自动在最新代码上核对 */
  needsRecheck?: boolean
  /** 待审核时,上一次接受失败的原因 */
  acceptError?: AcceptError
  /** accepted / rejected / passed 时的处理结果 */
  outcome?: Outcome
  /** 处理人补充的信息,按添加先后 */
  notes: DefectNote[]
  /** 飞书上改过标题、描述、类型或需求,而这里已有结论或正在处理,结论可能过时了(只是提示,点「重新处理」才会重读并清掉) */
  sourceChanged?: boolean
  /** AI 最近一次处理时读到的飞书图片和视频的摘要 */
  sourceMedia?: SourceMediaInfo
}

/** AI 视角下「未处理完」的状态。 */
export const UNDONE_STATES: readonly DefectState[] = ['queued', 'analyzing', 'waiting_reply', 'paused']

export const isUndone = (d: Pick<Defect, 'state'>) => UNDONE_STATES.includes(d.state)

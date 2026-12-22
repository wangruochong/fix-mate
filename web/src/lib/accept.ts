import type { Defect, RichText } from '@/types/defect'

/** 接受后系统自动完成的 7 个步骤,与设计文档第 6 节一致。 */
export const acceptSteps = (branch: string, mainBranch = 'main'): RichText[] => [
  mainBranch ? ['切换到主分支 ', { code: mainBranch }] : ['切换到目标主分支'],
  ['cherry-pick ', { code: branch }, ' 上的提交'],
  ['删除本地临时分支'],
  mainBranch ? ['push 到 ', { code: `origin/${mainBranch}` }] : ['push 到远端主分支'],
  ['调用 Jenkins 打 OTA 包'],
  ['在飞书将缺陷标记为「已解决」'],
  ['在飞书评论中备注版本号 ', { code: '#{ota_version}' }],
]

/**
 * 进行到第 step 步时,第 index 步显示的文字:第 5、7 步完成后带上 OTA 版本号。
 */
export function acceptStepText(branch: string, index: number, step: number, ota?: string, mainBranch?: string): RichText {
  if (index === 4) {
    if (step > 4 && ota) return ['OTA 已完成,版本号 ', { code: ota }]
    return ['Jenkins 打 OTA 包(预计约 1 分钟)']
  }
  if (index === 6 && step > 6 && ota) return ['已评论 ', { code: `#${ota}` }]
  return acceptSteps(branch, mainBranch)[index]
}

/** 发布前让用户确认的目标和提交;直接用后端字段,不用飞书项目名或全局默认值代替。 */
export function releaseTarget(d: Pick<Defect, 'targetProject' | 'targetBranch' | 'targetJob' | 'fix'>) {
  return {
    targetProject: d.targetProject || undefined,
    targetBranch: d.targetBranch || undefined,
    targetJob: d.targetJob || undefined,
    fixCommit: d.fix?.commit || undefined,
  }
}

/** 以发布记录为准;旧数据用已完成 push 的步骤兼容。 */
export const isReleaseLocked = (d: Pick<Defect, 'releaseLocked' | 'acceptError'>) =>
  d.releaseLocked ?? (!!d.acceptError && !d.acceptError.kind && d.acceptError.step >= 4)

/** 提交信息前缀:压成一行、去掉方括号(方括号由系统加),与后端 `commit_message` 一致。 */
export const cleanPrefix = (prefix: string) => prefix.replace(/[[\]]/g, ' ').split(/\s+/).filter(Boolean).join(' ')

/** 放进主分支的提交信息:`[前缀][缺陷编号]标题`,没有前缀就是 `[缺陷编号]标题`。与后端一致。 */
export function commitMessage(defectId: string, title: string, prefix = ''): string {
  const p = cleanPrefix(prefix)
  const t = title.split(/\s+/).filter(Boolean).join(' ')
  return p ? `[${p}][${defectId}]${t}` : `[${defectId}]${t}`
}

const PREFIX_KEY = 'fixmate.commitPrefix'

/** 上一次填的提交信息前缀,作为这次的默认值。localStorage 不可用(隐私模式等)时当作没有。 */
export function lastPrefix(): string {
  try {
    return localStorage.getItem(PREFIX_KEY) ?? ''
  } catch {
    return ''
  }
}

export function rememberPrefix(prefix: string) {
  try {
    localStorage.setItem(PREFIX_KEY, cleanPrefix(prefix))
  } catch {
    /* 记不住就算了,不影响接受 */
  }
}

/** 接受流程每一步的名字,用在失败提示里,与后端 `ACCEPT_STEPS` 一致。 */
export const ACCEPT_STEP_NAMES = [
  '切换到主分支',
  '把修复放进主分支',
  '删除临时分支',
  '推送到远端',
  '打 OTA 包',
  '在飞书标记为已解决',
  '在飞书评论版本号',
] as const

/** 列表行徽章上用的短名字,和 ACCEPT_STEP_NAMES 一一对应(徽章很窄,放不下完整的名字)。 */
export const ACCEPT_STEP_SHORT = ['切主分支', '合并修复', '删临时分支', '推送远端', '打 OTA 包', '飞书解决', '飞书评论'] as const

/** 徽章上的进度文字:「推送远端 4/7」。步骤超出范围时(后端多了步骤)只显示序号,不出错。 */
export function acceptBadgeText(step: number): string {
  const name = ACCEPT_STEP_SHORT[step]
  return `${name ? `${name} ` : ''}${step + 1}/${ACCEPT_STEP_SHORT.length}`
}

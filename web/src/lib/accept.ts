import type { RichText } from '@/types/defect'
import type { OtaState } from '@/types/events'

/** 接受后系统自动完成的 7 个步骤,与设计文档第 6 节一致。 */
export const acceptSteps = (branch: string): RichText[] => [
  ['切换到主分支 ', { code: 'main' }],
  ['cherry-pick ', { code: branch }, ' 上的提交'],
  ['删除本地临时分支'],
  ['push 到 ', { code: 'origin/main' }],
  ['调用 Jenkins 打 OTA 包'],
  ['在飞书将缺陷标记为「已解决」'],
  ['在飞书评论中备注版本号 ', { code: '#{ota_version}' }],
]

/**
 * 进行到第 step 步时,第 index 步显示的文字:第 5、7 步完成后带上 OTA 版本号;
 * 第 5 步(打 OTA 包)正在进行时按 otaState 区分:正在打、排队等待、并入等待中的包。
 */
export function acceptStepText(branch: string, index: number, step: number, ota?: string, otaState?: OtaState): RichText {
  if (index === 4) {
    if (step > 4 && ota) return ['OTA 已完成,版本号 ', { code: ota }]
    if (otaState === 'waiting') return ['前面有一个 OTA 在打,已排队等待下一个', ...(ota ? [' (版本 ', { code: `#${ota}` }, ')'] : [])]
    if (otaState === 'merged') return ['已并入排队中的 OTA,', ...(ota ? ['版本 ', { code: `#${ota}` }, ' '] : []), '会包含这个缺陷']
    return ['Jenkins 打 OTA 包(预计约 1 分钟)']
  }
  if (index === 6 && step > 6 && ota) return ['已评论 ', { code: `#${ota}` }]
  return acceptSteps(branch)[index]
}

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

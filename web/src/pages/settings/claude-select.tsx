import { fieldClass } from './parts'
import type { ClaudeChoice } from '@/types/settings'

const selectClass = `${fieldClass} rounded-md border border-input`

const STAGE_NAME = { assess: '判断', fix: '改代码' } as const

/**
 * Claude 模型 / 强度的下拉列表。列表和限制都来自后端(`SetupState.claudeOptions`),界面不硬编码:
 * 对当前阶段被禁用的项灰着显示并写明原因,用户看得见为什么不能选,而不是悄悄少一项。
 * 当前值不在列表里(以前手填过的模型、后来下线或被禁用的)时多显示一项「当前:xxx」并保持选中:
 * 不能因为列表变了就把用户填过的值弄丢;换成别的之后就选不回去了。
 */
export function ClaudeSelect({
  value,
  choices,
  stage,
  label,
  onChange,
}: {
  value: string
  choices: ClaudeChoice[]
  stage: 'assess' | 'fix'
  label: string
  onChange: (value: string) => void
}) {
  const known = choices.some((c) => c.id === value)
  return (
    <select className={selectClass} aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      {!known && <option value={value}>当前:{value}(不在列表中)</option>}
      {choices.map((c) => {
        const why = c.forbidden[stage]
        return (
          <option key={c.id} value={c.id} disabled={why !== undefined && c.id !== value} title={c.description}>
            {c.label}
            {why !== undefined ? `(${STAGE_NAME[stage]}不可选:${why})` : ''}
          </option>
        )
      })}
    </select>
  )
}

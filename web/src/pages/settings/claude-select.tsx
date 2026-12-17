import type { AppSettings, ClaudeChoice, ClaudeOptions } from '@/types/settings'
import { fieldClass, LabeledField } from './parts'

const selectClass = `${fieldClass} rounded-md border border-input`

/**
 * Claude 模型 / 强度的下拉列表。列表和限制都来自后端(`SetupState.claudeOptions`),界面不硬编码:
 * 不允许选的项照样列出来(用户看得见有哪些),只是灰着不能选,不写原因(原因太长,界面上不需要)。
 * 当前值不在列表里(以前手填过的模型、后来下线或被禁用的)时多显示一项「当前:xxx」并保持选中:
 * 不能因为列表变了就把用户填过的值弄丢;换成别的之后就选不回去了。
 */
function ClaudeSelect({
  value,
  choices,
  label,
  onChange,
}: {
  value: string
  choices: ClaudeChoice[]
  label: string
  onChange: (value: string) => void
}) {
  const known = choices.some((c) => c.id === value)
  return (
    <select className={selectClass} aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      {!known && <option value={value}>当前:{value}(不在列表中)</option>}
      {choices.map((c) => {
        const closed = Object.keys(c.forbidden).length > 0 // 判断或改代码任何一边不允许,就不可选
        return (
          <option key={c.id} value={c.id} disabled={closed && c.id !== value} title={c.description}>
            {c.label}
          </option>
        )
      })}
    </select>
  )
}

/**
 * 模型和强度的选择:一个模型、一个强度,判断和改代码共用(设置里仍是四个字段,改一个就一起改,
 * 以后真需要分开时只改界面,不用改设置的结构)。判断和改代码以前分开设过、值不一样时,显示改代码的值,改一次就一起改。
 */
export function ClaudeChoices({
  settings,
  options,
  onChange,
}: {
  settings: AppSettings
  options: ClaudeOptions
  onChange: (patch: Partial<AppSettings>) => void
}) {
  return (
    <>
      <LabeledField label="模型">
        <ClaudeSelect
          label="模型"
          choices={options.models}
          value={settings.claudeFixModel}
          onChange={(v) => onChange({ claudeAssessModel: v, claudeFixModel: v })}
        />
      </LabeledField>
      <LabeledField label="强度">
        <ClaudeSelect
          label="强度"
          choices={options.efforts}
          value={settings.claudeFixEffort}
          onChange={(v) => onChange({ claudeAssessEffort: v, claudeFixEffort: v })}
        />
      </LabeledField>
    </>
  )
}

import { useState } from 'react'
import type { AppSettings, ClaudeOptions, ClaudeChoice } from '@/types/settings'
import { fieldClass, LabeledField } from './parts'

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
  stage: 'assess' | 'fix' | 'both'
  label: string
  onChange: (value: string) => void
}) {
  const known = choices.some((c) => c.id === value)
  return (
    <select className={selectClass} aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      {!known && <option value={value}>当前:{value}(不在列表中)</option>}
      {choices.map((c) => {
        // both:判断和改代码合在一起选,任何一边不允许就不可选
        const why = stage === 'both' ? (c.forbidden.fix ?? c.forbidden.assess) : c.forbidden[stage]
        const prefix = stage === 'both' ? '' : STAGE_NAME[stage]
        return (
          <option key={c.id} value={c.id} disabled={why !== undefined && c.id !== value} title={c.description}>
            {c.label}
            {why !== undefined ? `(${prefix}不可选:${why})` : ''}
          </option>
        )
      })}
    </select>
  )
}

/**
 * 模型和强度的选择区。**默认合在一起选**(一个模型、一个强度,判断和改代码都用它),绝大多数人不需要分开;
 * 展开「判断和改代码分别设置」才看到四个下拉。判断和改代码已经不一样时(以前分开设过)自动展开,
 * 并且不提供「合并」(合并会覆盖掉其中一边的值)。字段始终是四个,以后开放更多模型时不用再改设置。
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
  const s = settings
  const differs = s.claudeAssessModel !== s.claudeFixModel || s.claudeAssessEffort !== s.claudeFixEffort
  const [expanded, setExpanded] = useState(differs)
  const split = expanded || differs
  return (
    <>
      {split ? (
        <>
          <LabeledField label="判断用的模型">
            <ClaudeSelect label="判断用的模型" stage="assess" choices={options.models} value={s.claudeAssessModel} onChange={(v) => onChange({ claudeAssessModel: v })} />
          </LabeledField>
          <LabeledField label="判断的强度">
            <ClaudeSelect label="判断的强度" stage="assess" choices={options.efforts} value={s.claudeAssessEffort} onChange={(v) => onChange({ claudeAssessEffort: v })} />
          </LabeledField>
          <LabeledField label="改代码用的模型">
            <ClaudeSelect label="改代码用的模型" stage="fix" choices={options.models} value={s.claudeFixModel} onChange={(v) => onChange({ claudeFixModel: v })} />
          </LabeledField>
          <LabeledField label="改代码的强度">
            <ClaudeSelect label="改代码的强度" stage="fix" choices={options.efforts} value={s.claudeFixEffort} onChange={(v) => onChange({ claudeFixEffort: v })} />
          </LabeledField>
        </>
      ) : (
        <>
          <LabeledField label="模型">
            <ClaudeSelect label="模型" stage="both" choices={options.models} value={s.claudeFixModel} onChange={(v) => onChange({ claudeAssessModel: v, claudeFixModel: v })} />
          </LabeledField>
          <LabeledField label="强度">
            <ClaudeSelect label="强度" stage="both" choices={options.efforts} value={s.claudeFixEffort} onChange={(v) => onChange({ claudeAssessEffort: v, claudeFixEffort: v })} />
          </LabeledField>
        </>
      )}
      <div className="col-span-2 text-xs text-muted-foreground">
        {split ? (
          differs ? (
            '判断和改代码现在的设置不一样,所以分开显示。'
          ) : (
            <button type="button" className="underline-offset-2 hover:underline" onClick={() => setExpanded(false)}>
              合并成一组
            </button>
          )
        ) : (
          <button type="button" className="underline-offset-2 hover:underline" onClick={() => setExpanded(true)}>
            判断和改代码分别设置
          </button>
        )}
      </div>
    </>
  )
}

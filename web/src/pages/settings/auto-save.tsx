import { Check } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { notify } from '@/lib/toast'
import { cn } from 'cn'
import { actions } from '@/api/actions'
import { Spinner } from '@/components/common/feedback'
import { Input } from '@/components/ui/input'
import type { AppSettings, SetupState } from '@/types/settings'

/**
 * 保存一项或几项设置,保存后如果这次改动让 AI 引擎重新装配了,提示一句。
 * 返回保存后的状态;失败时抛出。quiet 时失败不弹提示(输入框自己就地显示原因,不重复)。
 */
export function useSaveSetting(setup: SetupState, defaults: { quiet?: boolean } = {}) {
  return async (patch: Partial<AppSettings>, opts: { jenkinsToken?: string; clearJenkinsToken?: boolean } = {}) => {
    const state = await actions.saveSettings({ ...setup.settings, ...patch }, { ...defaults, ...opts })
    if (state.reloaded) notify.success('已保存', 'AI 已用新设置重新准备,进行中的缺陷已安全暂停并恢复')
    return state
  }
}

type Status = 'idle' | 'saving' | 'saved' | 'error'

/**
 * 自动保存的输入框:离开输入框(失焦)或按回车时保存,值没变就不发请求。
 *
 * 为什么不是每敲一个字就保存:地址写到一半(`http:/`)会被后端校验拒绝,
 * 影响 AI 引擎的设置(同步间隔、费用上限)也会在用户还没改完时就重新装配引擎。
 * 失败时输入框标红并显示原因,**用户输入的值保持不变**,方便接着改;成功时旁边短暂显示一个对勾。
 */
export function AutoSaveInput({
  value,
  onSave,
  className,
  clearOnSave = false,
  ...props
}: {
  value: string
  /** 保存。失败请抛出异常,原因会显示在输入框下面 */
  onSave: (next: string) => Promise<void>
  className?: string
  /** 保存成功后清空输入框(用于 Token 这类只写不读的值) */
  clearOnSave?: boolean
} & Omit<React.ComponentProps<'input'>, 'value' | 'onChange' | 'onBlur' | 'onKeyDown' | 'className'>) {
  const [text, setText] = useState(value)
  // 用户改过但还没保存。此时外部的值变了(页面刚加载完数据、别处也保存了)不能覆盖用户正在输入的内容
  const [dirty, setDirty] = useState(false)
  const [status, setStatus] = useState<Status>('idle')
  const [error, setError] = useState('')
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  const busy = useRef(false)

  // 外部的值变了(别处保存、数据刚加载完)且用户没有未保存的输入时,跟着更新
  useEffect(() => {
    if (!dirty) setText(value)
  }, [value, dirty])
  useEffect(() => () => clearTimeout(timer.current), [])

  const commit = async () => {
    if (busy.current || !dirty) return
    if (text === value) {
      setDirty(false) // 改回了原来的值:没有要保存的
      return
    }
    busy.current = true
    setStatus('saving')
    setError('')
    try {
      await onSave(text)
      setDirty(false)
      if (clearOnSave) setText('')
      setStatus('saved')
      clearTimeout(timer.current)
      timer.current = setTimeout(() => setStatus('idle'), 1500)
    } catch (e) {
      setStatus('error')
      setError(e instanceof Error ? e.message : '保存失败')
    } finally {
      busy.current = false
    }
  }

  return (
    <div className="flex flex-col gap-1">
      <div className="relative">
        <Input
          {...props}
          className={cn(className, status === 'saved' && 'pr-8')}
          value={text}
          aria-invalid={status === 'error' || undefined}
          onChange={(e) => {
            setText(e.target.value)
            setDirty(true)
            if (status === 'error') setStatus('idle')
          }}
          onBlur={() => void commit()}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur() // 回车就是「我改完了」,走和失焦同一条路
          }}
        />
        {status === 'saving' && <Spinner className="absolute top-1/2 right-2.5 size-3.5 -translate-y-1/2" />}
        {status === 'saved' && (
          <Check aria-label="已保存" className="absolute top-1/2 right-2.5 size-4 -translate-y-1/2 text-success" />
        )}
      </div>
      {status === 'error' && <span className="text-xs text-danger">{error}</span>}
    </div>
  )
}

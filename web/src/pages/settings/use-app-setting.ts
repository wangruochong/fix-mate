import { useState } from 'react'
import { actions } from '@/api/actions'
import type { AppKind } from '@/api/client'
import type { AppSettings } from '@/types/settings'

/**
 * 「用哪个应用」类设置(外部 diff 工具、代码编辑器)的选择流程:
 * 调起系统的选择窗口 → 已知的工具直接保存,不认识的先问一句(确认才保存)→ 取消什么都不变。
 *
 * 选择窗口由后端调起,因为浏览器拿不到本机文件的路径。选完立即保存,没有草稿。
 */
export function useAppSetting(
  kind: AppKind,
  field: Extract<keyof AppSettings, 'diffTool' | 'editorApp'>,
  save: (patch: Partial<AppSettings>) => Promise<unknown>,
) {
  const [picking, setPicking] = useState(false)
  const [pending, setPending] = useState<string | null>(null)

  const apply = async (path: string) => {
    try {
      await save({ [field]: path })
    } catch {
      // 失败原因已经由 actions 弹出提示
    }
  }
  const pick = async () => {
    setPicking(true)
    try {
      const { path, known } = await actions.pickApp(kind)
      if (!path) return
      if (known) await apply(path)
      else setPending(path) // 不认识的应用:问一句,确认了才保存
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setPicking(false)
    }
  }
  return {
    picking,
    pending,
    pick,
    apply,
    confirm: () => {
      const path = pending
      setPending(null)
      if (path) void apply(path)
    },
    cancel: () => setPending(null),
  }
}

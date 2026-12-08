import { useEffect } from 'react'
import { reviewActionFor, reviewPosition } from '@/lib/review-keys'
import { useUi } from '@/store/ui'
import type { Defect } from '@/types/defect'

/** 按下快捷键相当于点界面上带 data-shortcut 的那个按钮:状态、禁用、引导提示都和手点完全一致。 */
const press = (name: string) => document.querySelector<HTMLElement>(`[data-shortcut="${name}"]`)?.click()

/**
 * 待审核详情里的快捷键(J/K 切换、A/R/S 打开确认框、O/E 打开外部应用、C 复核、? 帮助)。
 * 只在详情打开、当前缺陷是待审核、没有对话框、不是在输入框里打字时生效。
 */
export function useReviewShortcuts(defect: Defect | undefined, defects: Pick<Defect, 'id' | 'state'>[], toggleHelp: () => void) {
  const dialogOpen = useUi((s) => s.dialog !== null)
  const openDetail = useUi((s) => s.openDetail)
  const id = defect?.state === 'review' ? defect.id : undefined

  useEffect(() => {
    if (!id) return
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable
      const action = reviewActionFor(e, { typing, dialogOpen })
      if (!action) return
      e.preventDefault()
      const pos = reviewPosition(defects, id)
      switch (action) {
        case 'next':
          if (pos?.next) openDetail(pos.next)
          break
        case 'prev':
          if (pos?.prev) openDetail(pos.prev)
          break
        case 'help':
          toggleHelp()
          break
        default:
          press(action)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [id, defects, dialogOpen, openDetail, toggleHelp])
}

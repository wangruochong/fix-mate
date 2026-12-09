import { create } from 'zustand'
import type { DefectPatch } from '@/lib/optimistic'

interface OptimisticState {
  /** 正在等后端回应的动作,预期会让缺陷变成什么样 */
  patches: Record<string, DefectPatch>
  /** 先按预期结果显示。返回撤销函数:请求结束(数据已刷新)或失败时调用 */
  apply: (id: string, patch: DefectPatch) => () => void
}

export const useOptimistic = create<OptimisticState>((set, get) => ({
  patches: {},
  apply: (id, patch) => {
    set((s) => ({ patches: { ...s.patches, [id]: { ...s.patches[id], ...patch } } }))
    return () => {
      if (!get().patches[id]) return
      set((s) => {
        const { [id]: _, ...rest } = s.patches
        return { patches: rest }
      })
    }
  },
}))

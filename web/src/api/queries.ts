import { queryOptions, useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'
import { applyPatches } from '@/lib/optimistic'
import { useOptimistic } from '@/store/optimistic'
import type { Defect } from '@/types/defect'
import type { AppNotification } from '@/types/events'
import type { DefectList } from '@/types/list'
import type { SetupState } from '@/types/settings'
import type { Stats, StatsRange } from '@/types/stats'
import { ApiError, api } from './client'

export const defectsQuery = queryOptions({
  queryKey: ['defects'],
  queryFn: () => api<Defect[]>('/defects'),
})

export const listsQuery = queryOptions({
  queryKey: ['lists'],
  queryFn: () => api<DefectList[]>('/lists'),
})

export const notificationsQuery = queryOptions({
  queryKey: ['notifications'],
  queryFn: () => api<AppNotification[]>('/notifications'),
})

export const setupQuery = queryOptions({
  queryKey: ['setup'],
  queryFn: () => api<SetupState>('/setup'),
})

/** 统计页的数据:按时间范围和规划版本由后端汇总好返回。 */
export const statsQuery = (range: StatsRange, version?: string) =>
  queryOptions({
    queryKey: ['stats', range, version ?? ''],
    queryFn: () => api<Stats>(`/stats?range=${range}${version ? `&version=${encodeURIComponent(version)}` : ''}`),
  })
export const useStats = (range: StatsRange, version?: string) => useQuery(statsQuery(range, version))

export const useDefects = () => useQuery(defectsQuery)
export const useSetup = () => useQuery(setupQuery)
export const useLists = () => useQuery(listsQuery)
export const useNotifications = () => useQuery(notificationsQuery)

/** 缺陷和清单一起取,页面里几乎总是两者都要。 */
/**
 * 引擎正在按新设置重新装配时,缺陷和清单接口会短暂返回 503。这不是出错:界面应该保持原来的画面,
 * 等重装完成后自动刷新(后端会发事件)。否则用户在设置页改一个值,整个页面就闪成「连接不上服务」,
 * 正在输入的内容和保存成功的反馈都丢了。
 */
export const isStarting = (e: unknown) => e instanceof ApiError && e.status === 503

export function useAppData() {
  const defects = useQuery(defectsQuery)
  const lists = useQuery(listsQuery)
  // 动作刚发出、后端还没回应时,先按预期结果显示(乐观更新),见 store/optimistic.ts
  const patches = useOptimistic((s) => s.patches)
  const shown = useMemo(() => applyPatches(defects.data ?? [], patches), [defects.data, patches])
  const defectMap = useMemo(() => new Map(shown.map((d) => [d.id, d])), [shown])
  const starting = isStarting(defects.error) || isStarting(lists.error)
  return {
    defects: shown,
    lists: lists.data ?? [],
    defectMap,
    isPending: defects.isPending || lists.isPending,
    // 重装中的 503 不算错误;已经有数据时保持原来的画面,真的连不上才显示错误页
    isError: !starting && (defects.isError || lists.isError),
    error: defects.error ?? lists.error,
    starting,
  }
}

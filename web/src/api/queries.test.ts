import { describe, expect, it, vi } from 'vitest'
import type { SetupState } from '@/types/settings'
import { actions } from './actions'
import { queryClient } from './queryClient'
import { ApiError } from './client'
import { isStarting, setupQuery } from './queries'

describe('引擎重新装配期间的 503', () => {
  it('503 是「正在应用新设置」,不是出错', () => {
    expect(isStarting(new ApiError(503, '请先完成首次设置(或者设置正在应用中,请稍后重试)。'))).toBe(true)
  })
  it('别的错误仍然是错误,真的连不上服务时要显示错误页', () => {
    expect(isStarting(new ApiError(500, '内部错误'))).toBe(false)
    expect(isStarting(new ApiError(404, '缺陷不存在'))).toBe(false)
    expect(isStarting(new TypeError('Failed to fetch'))).toBe(false)
    expect(isStarting(null)).toBe(false)
  })
})

describe('设置写整份配置时合并正在排队的改动', () => {
  it('另一个字段同时保存,不会覆盖刚新增的项目或其后台分配的 ID', async () => {
    let state = { settings: { projects: [], notifyNewDefect: true } } as unknown as SetupState
    queryClient.setQueryData(setupQuery.queryKey, state)
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const { settings } = JSON.parse(String(init?.body)) as { settings: SetupState['settings'] }
      state = { ...state, settings: { ...settings, projects: settings.projects.map((p) => ({ ...p, id: p.id ?? 'opaque' })) } }
      return new Response(JSON.stringify(state))
    })
    vi.stubGlobal('fetch', fetchMock)
    try {
      const project = { name: 'TP4', projectDir: '~/app', mainBranch: 'release' }
      await Promise.all([
        actions.saveSettings((saved) => ({ projects: [...saved.projects, project] })),
        actions.saveSettings({ notifyNewDefect: false }),
      ])
      expect(fetchMock).toHaveBeenCalledTimes(2)
      expect(state.settings.notifyNewDefect).toBe(false)
      expect(state.settings.projects).toEqual([{ ...project, id: 'opaque' }])
    } finally {
      vi.unstubAllGlobals()
      queryClient.clear()
    }
  })
})

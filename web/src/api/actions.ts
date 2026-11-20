import { toast } from 'sonner'
import type { AppSettings, CheckResult, SetupState } from '@/types/settings'
import { api } from './client'
import { queryClient } from './queryClient'

/** 发出请求并刷新数据;失败时弹出错误提示。 */
async function call<T = unknown>(path: string, method: 'POST' | 'PUT' | 'PATCH' | 'DELETE' = 'POST', body?: unknown) {
  try {
    const res = await api<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) })
    void queryClient.invalidateQueries()
    return res
  } catch (e) {
    toast.error(e instanceof Error ? e.message : '操作失败')
    throw e
  }
}

export interface ListInput {
  name: string
  defectIds: string[]
}

/** 所有会改变后端状态的操作。业务规则都在后端,这里只负责发请求。 */
export const actions = {
  startList: (id: string) => call(`/lists/${id}/start`),
  pauseList: (id: string) => call(`/lists/${id}/pause`),
  prioritizeList: (id: string) => call(`/lists/${id}/prioritize`),
  createList: (input: ListInput) => call<{ id: string }>('/lists', 'POST', input),
  updateList: (id: string, input: ListInput) => call(`/lists/${id}`, 'PATCH', input),
  deleteList: (id: string) => call(`/lists/${id}`, 'DELETE'),
  addToList: (listId: string, defectId: string) => call(`/lists/${listId}/defects`, 'POST', { defectId }),
  removeFromList: (listId: string, defectId: string) => call(`/lists/${listId}/defects/${defectId}`, 'DELETE'),

  pauseDefect: (id: string) => call(`/defects/${id}/pause`),
  resumeDefect: (id: string) => call(`/defects/${id}/resume`),
  setUrgent: (id: string, position: 'front' | 'back') => call(`/defects/${id}/urgent`, 'POST', { position }),
  recheck: (id: string) => call(`/defects/${id}/recheck`),
  accept: (id: string) => call(`/defects/${id}/accept`),
  reject: (id: string, input: { keepChanges: boolean; reason?: string }) => call(`/defects/${id}/reject`, 'POST', input),
  pass: (id: string, reason: string) => call(`/defects/${id}/pass`, 'POST', { reason }),

  markNotificationsRead: () => call('/notifications/read'),

  /** 保存设置。jenkinsToken 为空表示不改;它会写进系统钥匙串,不会出现在任何返回里 */
  saveSettings: (settings: AppSettings, opts: { jenkinsToken?: string; clearJenkinsToken?: boolean } = {}) =>
    call<SetupState>('/settings', 'PUT', { settings, ...opts }),
  /** 克隆 FixMate 专用的仓库。大仓库可能要几分钟 */
  cloneRepo: (remote: string, branch: string) => call<SetupState>('/setup/clone', 'POST', { remote, branch }),
  runCheck: (name: 'git' | 'claude' | 'repo') => call<CheckResult>('/setup/check', 'POST', { name }),
  syncNow: () => call<{ added: number }>('/sync'),

  /** 开发调试,只在假接口下可用 */
  dev: {
    newDefect: () => call('/dev/new-defect'),
    bulk: (count: number) => call('/dev/bulk', 'POST', { count }),
    reset: () => call('/dev/reset'),
  },
}

import { REPROCESS_PATCH, type DefectPatch } from '@/lib/optimistic'
import { notify } from '@/lib/toast'
import { useOptimistic } from '@/store/optimistic'
import type { AppKind } from './client'
import type { PassCategory, RejectCategory } from '@/types/defect'
import type { AppSettings, CheckResult, SetupState } from '@/types/settings'
import { api, upload } from './client'
import { queryClient } from './queryClient'
import { setupQuery } from './queries'

/**
 * 发出请求并刷新数据;失败时弹出错误提示(quiet 时不弹,由调用方自己就地显示原因)。
 * optimistic:点击后界面立刻按预期结果显示,不等后端回应;请求成功后等数据刷新完再撤销覆盖(不会闪回旧状态),失败则立刻撤销。
 */
async function call<T = unknown>(
  path: string,
  method: 'POST' | 'PUT' | 'PATCH' | 'DELETE' = 'POST',
  body?: unknown,
  quiet = false,
  optimistic?: { id: string; patch: DefectPatch },
) {
  const revert = optimistic ? useOptimistic.getState().apply(optimistic.id, optimistic.patch) : undefined
  try {
    const res = await api<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) })
    if (revert) await queryClient.invalidateQueries()
    else void queryClient.invalidateQueries()
    return res
  } catch (e) {
    if (!quiet) notify.error(e instanceof Error ? e.message : '操作失败')
    throw e
  } finally {
    revert?.()
  }
}

export interface ListInput {
  name: string
  defectIds: string[]
}

export interface AcceptInput {
  prefix: string
  targetProject?: string
  targetBranch?: string
  targetJob?: string
  fixCommit?: string
}

type SettingsSaveOptions = { jenkinsToken?: string; clearJenkinsToken?: boolean; quiet?: boolean }
type SettingsPatch = Partial<AppSettings> | ((saved: AppSettings) => Partial<AppSettings>)

// 多个设置项可能同时保存(例如失焦和点击「保存并准备」)。接口写整份设置,所以排队合并上一笔的结果,
// 避免用旧的项目列表覆盖刚保存的项目,或复活刚删除的项目。
let settingsSaved = Promise.resolve()
function saveSettings(patch: SettingsPatch, { quiet, ...opts }: SettingsSaveOptions) {
  const save = settingsSaved.then(async () => {
    try {
      const { settings } = queryClient.getQueryData(setupQuery.queryKey) ?? await queryClient.fetchQuery(setupQuery)
      const changes = typeof patch === 'function' ? patch(settings) : patch
      const state = await api<SetupState>('/settings', { method: 'PUT', body: JSON.stringify({ settings: { ...settings, ...changes }, ...opts }) })
      // 别让保存开始前的状态请求在稍后返回,覆盖服务端刚分配的项目 id。
      await queryClient.cancelQueries({ queryKey: setupQuery.queryKey })
      queryClient.setQueryData(setupQuery.queryKey, state)
      void queryClient.invalidateQueries()
      return state
    } catch (e) {
      if (!quiet) notify.error(e instanceof Error ? e.message : '操作失败')
      throw e
    }
  })
  settingsSaved = save.then(() => {}, () => {})
  return save
}

/** 所有会改变后端状态的操作。业务规则都在后端,这里只负责发请求。 */
export const actions = {
  /** 置顶/取消置顶一个清单:清单里没处理完的缺陷都排到置顶区 */
  pinList: (id: string) => call(`/lists/${id}/pin`),
  unpinList: (id: string) => call(`/lists/${id}/pin`, 'DELETE'),
  createList: (input: ListInput) => call<{ id: string }>('/lists', 'POST', input),
  updateList: (id: string, input: ListInput) => call(`/lists/${id}`, 'PATCH', input),
  deleteList: (id: string) => call(`/lists/${id}`, 'DELETE'),
  addToList: (listId: string, defectId: string) => call(`/lists/${listId}/defects`, 'POST', { defectId }),
  removeFromList: (listId: string, defectId: string) => call(`/lists/${listId}/defects/${defectId}`, 'DELETE'),

  resumeDefect: (id: string) => call(`/defects/${id}/resume`, 'POST', undefined, false, { id, patch: { state: 'queued', pause: undefined } }),
  /** 立即处理:暂停正在处理的缺陷,把这个缺陷放到置顶列表最前面并马上开始 */
  processNow: (id: string) => call(`/defects/${id}/process-now`),
  /** 自动关闭时安排排队缺陷开始,不插队、不丢进度。 */
  startManually: (id: string) => call(`/defects/${id}/start`),
  /** 置顶/取消置顶一个缺陷:置顶的缺陷追加到置顶列表末尾,优先处理 */
  pinDefect: (id: string) => call(`/defects/${id}/pin`, 'POST', undefined, false, { id, patch: { pinned: true } }),
  unpinDefect: (id: string) => call(`/defects/${id}/pin`, 'DELETE', undefined, false, { id, patch: { pinned: false } }),
  accept: (id: string, input: AcceptInput) => call(`/defects/${id}/accept`, 'POST', input),
  /** 接受时和 main 冲突:用户在冲突现场解决并 git rebase --continue 之后点这个,FixMate 校验、更新方案,回到待审核请他重新确认 */
  conflictResolved: (id: string) => call(`/defects/${id}/conflict-resolved`),
  reject: (id: string, input: { keepChanges: boolean; category: RejectCategory; reason?: string }) => call(`/defects/${id}/reject`, 'POST', input, false, {
      id,
      patch: { state: 'rejected', pause: undefined, outcome: { kind: 'rejected', category: input.category, keepChanges: input.keepChanges, reason: input.reason } },
    }),
  pass: (id: string, input: { category: PassCategory; reason?: string }) => call(`/defects/${id}/pass`, 'POST', input, false, {
      id,
      patch: { state: 'passed', pause: undefined, outcome: { kind: 'passed', auto: false, category: input.category, reason: input.reason ?? '' } },
    }),
  /** 重新处理:保留 AI 会话、分支、费用和补充,只丢弃已有结论,回到待处理队列 */
  reprocess: (id: string) => call(`/defects/${id}/reprocess`, 'POST', undefined, false, { id, patch: REPROCESS_PATCH }),
  /** 添加补充信息(文字加图片)。错误由添加框就地显示,所以不弹提示 */
  addNote: async (defectId: string, text: string, files: File[]) => {
    const form = new FormData()
    form.append('text', text)
    for (const f of files) form.append('images', f)
    const res = await upload(`/defects/${defectId}/notes`, form)
    void queryClient.invalidateQueries()
    return res
  },
  deleteNote: (defectId: string, noteId: string) => call(`/defects/${defectId}/notes/${noteId}`, 'DELETE'),
  /** 等待补充时:不等了,用现有信息重新判断 */
  continueWaiting: (id: string) => call(`/defects/${id}/continue`, 'POST'),
  /** 等待补充时:再 @ 一次催一下(24 小时内限一次,不增加轮次) */
  nudge: (id: string) => call(`/defects/${id}/nudge`, 'POST'),
  openReview: (id: string) => call(`/defects/${id}/open-review`, 'POST'),
  /** 在代码编辑器中打开审核目录(完整项目)。和 openReview 用的是同一个审核目录 */
  openEditor: (id: string) => call(`/defects/${id}/open-editor`, 'POST'),
  /** 弹出系统的选择窗口让用户选一个应用;取消时 path 为 null。known 表示是不是已知适合审核改动的工具(不是的话要问用户一句)。浏览器拿不到本机路径,所以由后端调起 */
  pickApp: (kind: AppKind = 'diff') => call<{ path: string | null; known: boolean }>('/setup/pick-app', 'POST', { kind }),

  /** 选择本地 Git 项目目录,只返回路径,不保存设置。 */
  pickProjectDir: () => api<{ path: string | null }>('/setup/pick-project-dir', { method: 'POST' }),

  markNotificationsRead: () => call('/notifications/read'),

  /** 保存设置。jenkinsToken 为空表示不改;它会写进系统钥匙串,不会出现在任何返回里 */
  saveSettings: (patch: SettingsPatch, opts: SettingsSaveOptions = {}) => saveSettings(patch, opts),
  /** 重新准备指定项目的专属工作仓库;开发演示不传项目 id。 */
  prepareWorkspace: ({ projectId, quiet }: { projectId?: string; quiet?: boolean } = {}) =>
    call<SetupState>('/setup/workspace/prepare', 'POST', projectId ? { projectId } : undefined, quiet),
  runCheck: (name: 'git' | 'claude') => call<CheckResult>('/setup/check', 'POST', { name }),
  syncNow: () => call<{ added: number }>('/sync'),

  /** 开发调试,只在演示模式(开发模式的后端)下可用 */
  dev: {
    newDefect: () => call('/dev/new-defect'),
    bulk: (count: number) => call('/dev/bulk', 'POST', { count }),
    reset: () => call('/dev/reset'),
    fail: () => call('/dev/fail', 'POST', {}),
    needsInfo: () => call('/dev/needs-info', 'POST', {}),
    notCode: () => call('/dev/not-code', 'POST', {}),
    mainMoves: (kind: 'conflict' | 'related' | 'unrelated', id?: string) => call('/dev/main-moves', 'POST', { kind, id }),
    adjustOnRecheck: () => call('/dev/adjust-on-recheck', 'POST', {}),
    reply: (enough: boolean) => call('/dev/reply', 'POST', { enough }),
    timeout: () => call('/dev/timeout', 'POST', {}),
    nextDay: () => call('/dev/next-day'),
  },
}

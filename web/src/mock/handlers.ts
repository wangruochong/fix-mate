import { delay, http, HttpResponse, sse } from 'msw'
import { fakeDefects } from './bulk'
import { engine } from './engine'
import * as setup from './setup'
import type { PassCategory, RejectCategory } from '@/types/defect'
import type { StatsRange } from '@/types/stats'
import type { AppSettings } from '@/types/settings'

/** 模拟网络延迟,让加载状态也能被看到。 */
const LATENCY = 120

/** 假的应用选择器的结果。默认是已知的 Fork;端到端测试通过 window.__mockPick 改它,模拟选了不认识的应用 */
const mockPick = (): { path: string | null; known: boolean } =>
  (globalThis as { __mockPick?: { path: string | null; known: boolean } }).__mockPick ?? {
    path: '/Applications/Fork.app',
    known: true,
  }
const ok = () => HttpResponse.json({ ok: true })
const PLACEHOLDER_ICON = Uint8Array.from(atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='), (c) => c.charCodeAt(0))
const notFound = (message: string) => HttpResponse.json({ message }, { status: 404 })

/** 先延迟,再执行,把引擎抛出的错误转成 400。 */
async function run(fn: () => unknown) {
  await delay(LATENCY)
  try {
    const result = fn()
    return result === undefined ? ok() : HttpResponse.json(result)
  } catch (e) {
    return HttpResponse.json({ message: e instanceof Error ? e.message : '操作失败' }, { status: 400 })
  }
}

export const handlers = [
  /* 首次设置和设置 */
  http.get('*/api/setup', async () => {
    await delay(LATENCY)
    return HttpResponse.json(setup.setupState())
  }),
  http.put('*/api/settings', async ({ request }) => {
    const body = (await request.json()) as { settings: AppSettings; jenkinsToken?: string; clearJenkinsToken?: boolean }
    return run(() => setup.saveSettings(body.settings, body))
  }),
  http.post('*/api/setup/check', async ({ request }) => {
    const { name } = (await request.json()) as { name: 'git' | 'claude' }
    return run(() => setup.setupState().checks[name])
  }),
  http.post('*/api/setup/workspace/prepare', () => run(() => setup.setupState())),
  http.post('*/api/sync', () => run(() => ({ added: 0 }))),

  /* 查询 */
  http.get('*/api/defects', async () => {
    await delay(LATENCY)
    return HttpResponse.json(engine.getDefects())
  }),
  http.get('*/api/defects/:id', async ({ params }) => {
    await delay(LATENCY)
    const defect = engine.getDefects().find((d) => d.id === params.id)
    return defect ? HttpResponse.json(defect) : notFound('缺陷不存在')
  }),
  http.get('*/api/lists', async () => {
    await delay(LATENCY)
    return HttpResponse.json(engine.getLists())
  }),
  http.get('*/api/stats', async ({ request }) => {
    await delay(LATENCY)
    const url = new URL(request.url)
    const range = (url.searchParams.get('range') ?? '90d') as StatsRange
    return HttpResponse.json(engine.getStats(range, url.searchParams.get('version') || undefined))
  }),
  http.get('*/api/notifications', async () => {
    await delay(LATENCY)
    return HttpResponse.json(engine.getNotifications())
  }),
  http.post('*/api/notifications/read', () => run(() => engine.markAllRead())),

  /* 清单 */
  http.post('*/api/lists', async ({ request }) => {
    const body = (await request.json()) as { name: string; defectIds: string[] }
    return run(() => ({ id: engine.createList(body) }))
  }),
  http.patch('*/api/lists/:id', async ({ params, request }) => {
    const body = (await request.json()) as { name: string; defectIds: string[] }
    return run(() => engine.updateList(String(params.id), body))
  }),
  http.delete('*/api/lists/:id', ({ params }) => run(() => engine.deleteList(String(params.id)))),
  http.post('*/api/lists/:id/pin', ({ params }) => run(() => engine.pinList(String(params.id)))),
  http.delete('*/api/lists/:id/pin', ({ params }) => run(() => engine.unpinList(String(params.id)))),
  http.post('*/api/lists/:id/defects', async ({ params, request }) => {
    const body = (await request.json()) as { defectId: string }
    return run(() => engine.addToList(String(params.id), body.defectId))
  }),
  http.delete('*/api/lists/:id/defects/:defectId', ({ params }) =>
    run(() => engine.removeFromList(String(params.id), String(params.defectId))),
  ),

  /* 缺陷操作 */
  http.post('*/api/defects/:id/resume', ({ params }) => run(() => engine.resumeDefect(String(params.id)))),
  http.post('*/api/defects/:id/process-now', ({ params }) => run(() => engine.processNow(String(params.id)))),
  http.post('*/api/defects/:id/pin', ({ params }) => run(() => engine.pinDefect(String(params.id)))),
  http.delete('*/api/defects/:id/pin', ({ params }) => run(() => engine.unpinDefect(String(params.id)))),
  http.post('*/api/defects/:id/recheck', ({ params }) => run(() => engine.recheck(String(params.id)))),
  http.post('*/api/defects/:id/accept', ({ params }) => run(() => engine.accept(String(params.id)))), // 假接口不模拟提交信息
  http.post('*/api/defects/:id/reject', async ({ params, request }) => {
    const body = (await request.json()) as { keepChanges: boolean; category: RejectCategory; reason?: string }
    return run(() => engine.reject(String(params.id), body))
  }),
  http.get('*/api/setup/app-icon', () => new HttpResponse(PLACEHOLDER_ICON, { headers: { 'Content-Type': 'image/png' } })), // 假接口没有真实的应用图标,给一个 1 像素的占位
  // 假接口里直接「选中」一个应用。默认是已知的 Fork;测试可以改 mockPick 来模拟选了不认识的应用
  http.post('*/api/setup/pick-app', () => HttpResponse.json(mockPick())),
  http.post('*/api/defects/:id/open-review', () => run(() => undefined)), // 假接口里没有真实的仓库可打开
  http.post('*/api/defects/:id/open-editor', () => run(() => undefined)),
  http.post('*/api/defects/:id/reprocess', ({ params }) => run(() => engine.reprocess(String(params.id)))),
  http.post('*/api/defects/:id/pass', async ({ params, request }) => {
    const body = (await request.json()) as { category: PassCategory; reason?: string }
    return run(() => engine.pass(String(params.id), body))
  }),

  /* 等待补充 */
  http.post('*/api/defects/:id/continue', ({ params }) => run(() => engine.continueWaiting(String(params.id)))),
  http.post('*/api/defects/:id/nudge', ({ params }) => run(() => engine.nudge(String(params.id)))),

  /* 开发调试,只存在于假接口里 */
  http.post('*/api/dev/fail', async ({ request }) => {
    const { id } = (await request.json()) as { id?: string }
    return run(() => {
      const target = id ?? engine.getDefects().find((d) => d.state === 'analyzing')?.id
      if (!target) throw new Error('现在没有正在处理的缺陷')
      engine.simulateError(target)
    })
  }),
  http.post('*/api/dev/needs-info', async ({ request }) => {
    const { id } = (await request.json()) as { id?: string }
    return run(() => {
      const target = id ?? engine.getDefects().find((d) => d.state === 'analyzing')?.id
      if (!target) throw new Error('现在没有正在处理的缺陷')
      engine.simulateNeedsInfo(target)
    })
  }),
  http.post('*/api/dev/reply', async ({ request }) => {
    const { id, enough } = (await request.json()) as { id?: string; enough: boolean }
    return run(() => {
      const target = id ?? engine.getDefects().find((d) => d.state === 'waiting_reply')?.id
      if (!target) throw new Error('现在没有等待补充的缺陷')
      engine.simulateReply(target, enough)
    })
  }),
  http.post('*/api/dev/timeout', async ({ request }) => {
    const { id } = (await request.json()) as { id?: string }
    return run(() => {
      const target = id ?? engine.getDefects().find((d) => d.state === 'waiting_reply')?.id
      if (!target) throw new Error('现在没有等待补充的缺陷')
      engine.simulateTimeout(target)
    })
  }),
  http.post('*/api/dev/next-day', () => run(() => engine.nextDay())),
  http.post('*/api/dev/new-defect', () => run(() => engine.simulateNewDefect())),
  http.post('*/api/dev/bulk', async ({ request }) => {
    const { count } = (await request.json()) as { count: number }
    return run(() => engine.addDefects(fakeDefects(count)))
  }),
  http.post('*/api/dev/reset', () =>
    run(() => {
      engine.reset()
      setup.resetSetup()
    }),
  ),

  /* 事件流:数据变化、提示和接受进度 */
  sse('*/api/events', ({ client }) => {
    const off = engine.subscribe((e) => {
      try {
        client.send({ data: JSON.stringify(e) })
      } catch {
        off()
      }
    })
  }),
]

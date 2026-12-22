import { useEffect } from 'react'
import { useAppData, useSetup } from '@/api/queries'
import { Spinner } from '@/components/common/feedback'
import { NotifyPermissionBanner } from '@/components/notify-permission-banner'
import { Toaster } from '@/components/ui/sonner'
import { AcceptDialog } from '@/dialogs/accept-dialog'
import { DeleteListDialog } from '@/dialogs/delete-list-dialog'
import { PassDialog } from '@/dialogs/pass-dialog'
import { ReprocessDialog } from '@/dialogs/reprocess-dialog'
import { RejectDialog } from '@/dialogs/reject-dialog'
import { DetailDrawer } from '@/drawers/detail-drawer'
import { ListEditor } from '@/drawers/list-editor'
import { DebugPanel } from '@/layout/debug-panel'
import { Rail } from '@/layout/rail'
import { DefectsPage } from '@/pages/defects-page'
import { StatsPage } from '@/pages/stats-page'
import { OnboardPage, SettingsPage } from '@/pages/settings-page'
import { defectFromUrl } from '@/lib/notify'
import { useUi } from '@/store/ui'

const PAGES = { work: DefectsPage, stats: StatsPage, settings: SettingsPage }

/** 引擎在运行之后才能用的主界面。 */
function Workspace() {
  const view = useUi((s) => s.view)
  const { isPending, isError, error } = useAppData()
  const demo = useSetup().data?.mode === 'dev'
  const Page = PAGES[view === 'onboard' ? 'work' : view]

  // 地址里带 ?defect=BUG-xxxx 时(外部链接、通知)直接打开那个缺陷的详情,然后把参数去掉,刷新不会反复弹出
  useEffect(() => {
    const id = defectFromUrl(window.location.search)
    if (!id) return
    useUi.getState().openAndLocate(id)
    window.history.replaceState(null, '', window.location.pathname)
  }, [])

  // 切换页面时回到顶部
  useEffect(() => {
    document.getElementById('page-scroll')?.scrollTo({ top: 0 })
  }, [view])

  if (isPending) {
    return (
      <div className="grid h-full place-items-center">
        <Spinner className="size-6" />
      </div>
    )
  }
  if (isError) {
    return (
      <div className="grid h-full place-items-center text-center text-muted-foreground">
        <div>
          <h2 className="mb-1.5 text-[17px] font-semibold text-foreground">连接不上服务</h2>
          <p>{error instanceof Error ? error.message : '请检查后端是否已启动。'}</p>
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-screen">
      <Rail />
      <div className="flex min-w-0 flex-1 flex-col">
        <main id="page-scroll" className="flex-1 overflow-auto">
          <Page />
        </main>
      </div>
      <DetailDrawer />
      <ListEditor />
      <AcceptDialog />
      <RejectDialog />
      <PassDialog />
      <ReprocessDialog />
      <DeleteListDialog />
      <Toaster />
      <NotifyPermissionBanner />
      {demo && <DebugPanel />}
    </div>
  )
}

/**
 * 先看首次设置有没有完成:没完成就只显示首次启动页(这时后端的工作类接口还不可用,不能去请求缺陷和清单),
 * 完成之后才进入主界面。
 */
export default function App() {
  const setup = useSetup()
  const go = useUi((s) => s.go)
  const ready = setup.data?.ready
  const onboarding = useUi((s) => s.view === 'onboard')

  // 没就绪时记下「当前在首次启动页」:就绪之后留在这一页,让用户自己点「开始使用」
  useEffect(() => {
    if (ready === false) go('onboard')
  }, [ready, go])

  if (setup.isPending) {
    return (
      <div className="grid h-full place-items-center">
        <Spinner className="size-6" />
      </div>
    )
  }
  if (setup.isError) {
    return (
      <div className="grid h-full place-items-center text-center text-muted-foreground">
        <div>
          <h2 className="mb-1.5 text-[17px] font-semibold text-foreground">连接不上服务</h2>
          <p>{setup.error instanceof Error ? setup.error.message : '请检查后端是否已启动。'}</p>
        </div>
      </div>
    )
  }
  // 准备过程中已有项目就绪时仍保留此表单,不清掉正在填写的其它项目草稿。
  if (!setup.data.ready || onboarding) {
    return (
      <main className="h-screen overflow-auto">
        <OnboardPage />
        <Toaster />
      </main>
    )
  }
  return <Workspace />
}

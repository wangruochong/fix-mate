import { useEffect } from 'react'
import { useAppData, useSetup } from '@/api/queries'
import { Spinner } from '@/components/common/feedback'
import { Toaster } from '@/components/ui/sonner'
import { AcceptDialog } from '@/dialogs/accept-dialog'
import { DeleteListDialog } from '@/dialogs/delete-list-dialog'
import { PassDialog } from '@/dialogs/pass-dialog'
import { RejectDialog } from '@/dialogs/reject-dialog'
import { UrgentDialog } from '@/dialogs/urgent-dialog'
import { DetailDrawer } from '@/drawers/detail-drawer'
import { ListEditor } from '@/drawers/list-editor'
import { DebugPanel } from '@/layout/debug-panel'
import { Rail } from '@/layout/rail'
import { UrgentBar } from '@/layout/urgent-bar'
import { DefectsPage } from '@/pages/defects-page'
import { ListsPage } from '@/pages/lists-page'
import { SearchPage } from '@/pages/search-page'
import { OnboardPage, SettingsPage } from '@/pages/settings-page'
import { pickViewList } from '@/lib/work'
import { useUi } from '@/store/ui'

const PAGES = { work: DefectsPage, lists: ListsPage, search: SearchPage, settings: SettingsPage, onboard: OnboardPage }

/** 引擎在运行之后才能用的主界面。 */
function Workspace() {
  const view = useUi((s) => s.view)
  const { lists, isPending, isError, error } = useAppData()
  const viewListId = useUi((s) => s.viewListId)
  const setViewListId = useUi((s) => s.setViewListId)
  const Page = PAGES[view]

  // 缺陷页首次显示时固定住当前清单,之后不会因为别的清单开始处理而自动切换
  useEffect(() => {
    if (viewListId !== null || lists.length === 0) return
    const sorted = [...lists].sort((a, b) => Number(!!b.urgent) - Number(!!a.urgent))
    setViewListId(pickViewList(sorted, null)?.id ?? null)
  }, [viewListId, lists, setViewListId])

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
      {view !== 'onboard' && <Rail />}
      <div className="flex min-w-0 flex-1 flex-col">
        {view !== 'onboard' && <UrgentBar />}
        <main id="page-scroll" className="flex-1 overflow-auto">
          <Page />
        </main>
      </div>
      <DetailDrawer />
      <ListEditor />
      <AcceptDialog />
      <RejectDialog />
      <PassDialog />
      <UrgentDialog />
      <DeleteListDialog />
      <Toaster />
      {import.meta.env.DEV && <DebugPanel />}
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
  if (!setup.data.ready) {
    return (
      <main className="h-screen overflow-auto">
        <OnboardPage />
        <Toaster />
      </main>
    )
  }
  return <Workspace />
}

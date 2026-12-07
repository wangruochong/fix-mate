import { create } from 'zustand'

export type View = 'work' | 'search' | 'settings' | 'onboard'

export type DrawerState =
  | { kind: 'detail'; defectId: string }
  | { kind: 'edit'; listId?: string }
  | null

export type DialogState =
  | { kind: 'accept' | 'reject' | 'pass'; defectId: string }
  | { kind: 'deleteList'; listId: string }
  | null

export interface AcceptProgress {
  /** 已完成的步骤数;失败时是失败的那一步(从 0 开始) */
  step: number
  ota?: string
  /** 流程在 step 这一步失败,值是原因 */
  error?: string
}

/** 纯界面状态。业务数据都来自接口,不放在这里。 */
interface UiState {
  view: View
  /** 缺陷页只看哪个清单;null 是全部缺陷 */
  viewListId: string | null
  drawer: DrawerState
  dialog: DialogState
  searchQuery: string
  /** 已搜索过的关键词;为空表示还没搜索 */
  searchedQuery: string
  /** 接受流程的进度,由 SSE 事件更新 */
  acceptProgress: Record<string, AcceptProgress>

  go: (view: View) => void
  setViewListId: (listId: string | null) => void
  openDetail: (defectId: string) => void
  openEditor: (listId?: string) => void
  closeDrawer: () => void
  openDialog: (dialog: NonNullable<DialogState>) => void
  closeDialog: () => void
  setSearchQuery: (q: string) => void
  runSearch: () => void
  setAcceptProgress: (defectId: string, p: AcceptProgress) => void
  clearAcceptProgress: (defectId: string) => void
}

export const useUi = create<UiState>((set) => ({
  view: 'work',
  viewListId: null,
  drawer: null,
  dialog: null,
  searchQuery: '',
  searchedQuery: '',
  acceptProgress: {},

  // 侧栏开着时不允许切换页面,与原型一致
  go: (view) => set((s) => (s.drawer ? s : { view })),
  setViewListId: (listId) => set({ viewListId: listId }),
  openDetail: (defectId) => set({ drawer: { kind: 'detail', defectId } }),
  openEditor: (listId) => set({ drawer: { kind: 'edit', listId } }),
  closeDrawer: () => set({ drawer: null }),
  openDialog: (dialog) => set({ dialog }),
  closeDialog: () => set({ dialog: null }),
  setSearchQuery: (searchQuery) => set({ searchQuery }),
  runSearch: () => set((s) => ({ searchedQuery: s.searchQuery.trim() })),
  setAcceptProgress: (defectId, p) => set((s) => ({ acceptProgress: { ...s.acceptProgress, [defectId]: p } })),
  clearAcceptProgress: (defectId) =>
    set((s) => {
      const { [defectId]: _, ...rest } = s.acceptProgress
      return { acceptProgress: rest }
    }),
}))

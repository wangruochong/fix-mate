import { create } from 'zustand'

export type View = 'work' | 'stats' | 'settings' | 'onboard'

export type DrawerState =
  | { kind: 'detail'; defectId: string }
  | { kind: 'edit'; listId?: string }
  | null

export type DialogState =
  | { kind: 'accept' | 'reject' | 'pass' | 'reprocess'; defectId: string }
  | { kind: 'deleteList'; listId: string }
  | null

export interface AcceptProgress {
  /** 已完成的步骤数;失败时是失败的那一步(从 0 开始) */
  step: number
  ota?: string
  /** 第 5 步(打 OTA 包)的状态:正在打 / 排队等待 / 并入等待中的包 */
  /** 流程在 step 这一步失败,值是原因 */
  error?: string
  kind?: 'conflict' | 'adjusted'
  /** 接受前阶段正在做的事(取最新代码、AI 核对方案……),step 仍是 0 */
  note?: string
}

/** 纯界面状态。业务数据都来自接口,不放在这里。 */
interface UiState {
  view: View
  /** 缺陷页只看哪个清单;null 是全部缺陷 */
  viewListId: string | null
  /** 缺陷页只看哪个项目;null 为全部,空字符串为未标明项目。 */
  viewProject: string | null
  drawer: DrawerState
  dialog: DialogState
  /** 接受流程的进度,由 SSE 事件更新 */
  acceptProgress: Record<string, AcceptProgress>
  /** 要在缺陷列表里定位的缺陷(点通知打开时):缺陷页滚到那一行并闪一下,做完清掉。seq 让同一个缺陷能再定位一次 */
  locate: { defectId: string; seq: number } | null

  go: (view: View) => void
  setViewListId: (listId: string | null) => void
  setViewProject: (project: string | null) => void
  openDetail: (defectId: string) => void
  /** 从通知打开缺陷:打开详情,并回到缺陷页、在列表里定位到它(展开它所在的分组、滚过去、闪一下) */
  openAndLocate: (defectId: string) => void
  clearLocate: () => void
  openEditor: (listId?: string) => void
  closeDrawer: () => void
  openDialog: (dialog: NonNullable<DialogState>) => void
  closeDialog: () => void
  setAcceptProgress: (defectId: string, p: AcceptProgress) => void
  clearAcceptProgress: (defectId: string) => void
}

export const useUi = create<UiState>((set) => ({
  view: 'work',
  viewListId: null,
  viewProject: null,
  drawer: null,
  dialog: null,
  acceptProgress: {},
  locate: null,

  // 侧栏开着时不允许切换页面,与原型一致
  go: (view) => set((s) => (s.drawer ? s : { view })),
  setViewListId: (listId) => set({ viewListId: listId }),
  setViewProject: (project) => set({ viewProject: project }),
  openDetail: (defectId) => set({ drawer: { kind: 'detail', defectId } }),
  // 不走 go():侧栏开着时 go() 不切页面,而这里就是要回到缺陷页
  openAndLocate: (defectId) =>
    set((s) => ({ view: 'work', drawer: { kind: 'detail', defectId }, locate: { defectId, seq: (s.locate?.seq ?? 0) + 1 } })),
  clearLocate: () => set({ locate: null }),
  openEditor: (listId) => set({ drawer: { kind: 'edit', listId } }),
  closeDrawer: () => set({ drawer: null }),
  openDialog: (dialog) => set({ dialog }),
  closeDialog: () => set({ dialog: null }),
  setAcceptProgress: (defectId, p) => set((s) => ({ acceptProgress: { ...s.acceptProgress, [defectId]: p } })),
  clearAcceptProgress: (defectId) =>
    set((s) => {
      const { [defectId]: _, ...rest } = s.acceptProgress
      return { acceptProgress: rest }
    }),
}))

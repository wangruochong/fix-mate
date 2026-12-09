import { FolderOpen, Info, TriangleAlert } from 'lucide-react'
import { useState } from 'react'
import { actions } from '@/api/actions'
import { Spinner } from '@/components/common/feedback'
import { Tag } from '@/components/common/tag'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import type { SetupState, WorkspaceStatus } from '@/types/settings'
import { SettingRow, fieldClass } from './parts'

const WORKSPACE_TAG: Record<WorkspaceStatus, { label: string; tone: 'good' | 'bad' | 'gray' | 'warn' }> = {
  uninitialized: { label: '未初始化', tone: 'gray' },
  initializing: { label: '准备中…', tone: 'warn' },
  ready: { label: '已就绪', tone: 'good' },
  failed: { label: '准备失败', tone: 'bad' },
}

/** 信息按钮:想了解 FixMate 怎么处理项目的人点开看,不打扰其他人。 */
function ProjectInfo() {
  return (
    <Popover>
      <PopoverTrigger
        aria-label="了解 FixMate 如何使用项目"
        className="grid size-5 place-items-center rounded-full text-muted-foreground hover:bg-subtle hover:text-foreground"
      >
        <Info className="size-3.5" />
      </PopoverTrigger>
      <PopoverContent align="start" className="w-[300px] gap-1.5 p-3 text-xs leading-relaxed font-normal">
        <p>FixMate 只会读取你的项目,不会修改它。</p>
        <p>修复缺陷用的是 FixMate 自己准备的一份工作仓库,放在数据目录里,分支、改动和提交都在里面进行。</p>
        <p>准备过程在后台进行,第一次可能要几分钟。</p>
      </PopoverContent>
    </Popover>
  )
}

/**
 * 项目:用户只需要告诉 FixMate 两件事——项目根目录和主分支。
 * FixMate 会在自己的数据目录里准备一份专属工作仓库(位置由系统决定,下面只读显示),
 * 所有分支、工作目录、接受操作都只发生在里面,不碰你日常开发的目录。
 */
export function ProjectSection({ setup }: { setup: SetupState }) {
  const { settings, workspace } = setup
  const [projectDir, setProjectDir] = useState(settings.projectDir)
  const [branch, setBranch] = useState(settings.mainBranch)
  const [saving, setSaving] = useState(false)
  const [retrying, setRetrying] = useState(false)

  const preparing = workspace.status === 'initializing'
  const tag = WORKSPACE_TAG[workspace.status]

  const save = async () => {
    setSaving(true)
    try {
      await actions.saveSettings({ ...settings, projectDir: projectDir.trim(), mainBranch: branch.trim() })
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setSaving(false)
    }
  }
  const retry = async () => {
    setRetrying(true)
    try {
      await actions.prepareWorkspace()
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setRetrying(false)
    }
  }

  return (
    <SettingRow
      icon={FolderOpen}
      title={
        <span className="inline-flex items-center gap-1.5">
          项目
          <ProjectInfo />
        </span>
      }
      desc="你日常开发用的项目根目录和主分支。"
      below={
        <div className="flex flex-col gap-2.5">
          <div className="grid grid-cols-[1fr_140px_auto] gap-2.5">
            <Input
              className={fieldClass}
              value={projectDir}
              onChange={(e) => setProjectDir(e.target.value)}
              placeholder="项目根目录,如 ~/work/mbo-android"
              aria-label="项目根目录"
            />
            <Input className={fieldClass} value={branch} onChange={(e) => setBranch(e.target.value)} placeholder="主分支" aria-label="主分支" />
            <Button disabled={saving || preparing || !projectDir.trim() || !branch.trim()} onClick={() => void save()}>
              {(saving || preparing) && <Spinner className="size-3.5" />}
              保存并准备
            </Button>
          </div>

          <div className="flex flex-col gap-2 rounded-md bg-panel-2 px-3 py-2.5" aria-label="工作仓库状态">
            <div className="flex items-center gap-2.5">
              <b className="text-[13px] font-semibold">工作仓库</b>
              <Tag tone={tag.tone}>{tag.label}</Tag>
              <span className={workspace.status === 'failed' ? 'min-w-0 flex-1 text-xs text-danger' : 'min-w-0 flex-1 text-xs text-muted-foreground'}>
                {workspace.detail}
              </span>
              {(workspace.status === 'failed' || workspace.status === 'ready') && (
                <Button size="sm" variant="outline" disabled={retrying} onClick={() => void retry()}>
                  {retrying && <Spinner className="size-3.5" />}
                  重新准备
                </Button>
              )}
            </div>
            {workspace.repoPath && (
              <dl className="grid grid-cols-[72px_1fr] gap-x-2 gap-y-1 font-mono text-xs text-muted-foreground">
                <dt>专属仓库</dt>
                <dd className="truncate">{workspace.repoPath}</dd>
                <dt>工作目录</dt>
                <dd className="truncate">{workspace.worktreesPath}</dd>
              </dl>
            )}
            {workspace.warning && (
              <div role="alert" className="flex items-start gap-2 rounded-md bg-warning-soft px-3 py-2 text-xs text-warning">
                <TriangleAlert className="mt-px size-3.5 shrink-0" />
                <span>{workspace.warning}</span>
              </div>
            )}
            {preparing && <span className="text-xs text-muted-foreground">大仓库第一次准备可能需要几分钟。用的是你自己的 Git 凭据(SSH 密钥或凭据助手)。</span>}
          </div>
        </div>
      }
    />
  )
}

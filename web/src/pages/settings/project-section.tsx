import { FolderOpen, Info, Plus, Trash2, TriangleAlert } from 'lucide-react'
import { useState } from 'react'
import { actions } from '@/api/actions'
import { Spinner } from '@/components/common/feedback'
import { Tag } from '@/components/common/tag'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { gitProjectChanged, isCompleteGitProject, trimGitProject, usesLegacyWorkspace } from '@/lib/settings'
import type { GitProject, SetupState, WorkspaceState, WorkspaceStatus } from '@/types/settings'
import { DialogShell } from '@/dialogs/dialog-shell'
import { LabeledField, SettingRow, fieldClass } from './parts'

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
        <p>FixMate 只会读取你的项目,不会修改你日常开发用的目录。</p>
        <p>每个项目有一份专属工作仓库,分支、改动和提交都在里面进行。同一个仓库的不同主分支也可以各配一个项目。</p>
        <p>准备过程在后台进行,第一次可能要几分钟。</p>
      </PopoverContent>
    </Popover>
  )
}

function WorkspacePanel({ workspace }: { workspace: WorkspaceState }) {
  const tag = WORKSPACE_TAG[workspace.status]
  return (
    <div className="flex flex-col gap-2 rounded-md bg-panel-2 px-3 py-2.5" aria-label="工作仓库状态">
      <div className="flex flex-wrap items-center gap-2.5">
        <b className="text-[13px] font-semibold">工作仓库</b>
        <Tag tone={tag.tone}>{tag.label}</Tag>
        <span className={workspace.status === 'failed' ? 'min-w-0 flex-1 text-xs text-danger' : 'min-w-0 flex-1 text-xs text-muted-foreground'}>
          {workspace.detail}
        </span>
      </div>
      {workspace.repoPath && (
        <dl className="grid grid-cols-[72px_1fr] gap-x-2 gap-y-1 font-mono text-xs text-muted-foreground">
          <dt>专属仓库</dt>
          <dd className="truncate" title={workspace.repoPath}>{workspace.repoPath}</dd>
          <dt>工作目录</dt>
          <dd className="truncate" title={workspace.worktreesPath}>{workspace.worktreesPath}</dd>
        </dl>
      )}
      {workspace.warning && (
        <div role="alert" className="flex items-start gap-2 rounded-md bg-warning-soft px-3 py-2 text-xs text-warning">
          <TriangleAlert className="mt-px size-3.5 shrink-0" />
          <span>{workspace.warning}</span>
        </div>
      )}
      {workspace.status === 'initializing' && <span className="text-xs text-muted-foreground">大仓库第一次准备可能需要几分钟。用的是你自己的 Git 凭据(SSH 密钥或凭据助手)。</span>}
    </div>
  )
}

function ProjectError({ error }: { error: string }) {
  return error ? <span role="alert" className="text-xs text-danger">{error}</span> : null
}

/** 系统窗口返回后只更新草稿;取消不动。 */
function useProjectDirectoryPicker(onPick: (path: string) => void, setError: (message: string) => void) {
  const [picking, setPicking] = useState(false)
  const pick = async () => {
    setPicking(true)
    setError('')
    try {
      const { path } = await actions.pickProjectDir()
      if (path !== null) onPick(path)
    } catch (e) {
      setError(e instanceof Error ? e.message : '无法选择项目目录')
    } finally {
      setPicking(false)
    }
  }
  return { picking, pick }
}

function ProjectDirectoryField({ path, picking, disabled, onPick }: {
  path: string; picking: boolean; disabled: boolean; onPick: () => void
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5 text-xs text-muted-foreground">
      <span>项目根目录</span>
      <div className="flex flex-wrap items-center gap-2" aria-busy={picking}>
        <Input aria-label="项目根目录" className={`${fieldClass} min-w-0 flex-1 truncate`} value={path} readOnly title={path} placeholder="尚未选择目录" />
        <Button type="button" size="sm" variant="outline" disabled={disabled || picking} onClick={onPick}>
          {picking ? <Spinner className="size-3.5" /> : <FolderOpen />}
          {picking ? '等待选择…' : '选择目录…'}
        </Button>
      </div>
    </div>
  )
}

/** 正常设置和首次启动共用项目列表;演示沙盒继续用原先的单仓库。 */
export function ProjectSection({ setup }: { setup: SetupState }) {
  return usesLegacyWorkspace(setup) ? <LegacyProjectSection setup={setup} /> : <GitProjectSection setup={setup} />
}

function GitProjectSection({ setup }: { setup: SetupState }) {
  const projects = setup.settings.projects ?? []
  // 一次只编辑一个新增草稿;已有项目各自保留输入。其它行保存/准备时不会提交草稿。
  const [adding, setAdding] = useState(false)
  return (
    <SettingRow
      icon={FolderOpen}
      title={<span className="inline-flex items-center gap-1.5">Git 项目 <ProjectInfo /></span>}
      desc="项目名称需与飞书缺陷的项目名称一致。每个项目单独指定项目根目录和主分支。"
      below={
        <div className="flex flex-col gap-3">
          {projects.length === 0 && !adding && <p className="text-xs text-muted-foreground">还没有配置 Git 项目。先添加并准备至少一个项目。</p>}
          {projects.map((project) => (
            <GitProjectRow
              key={project.id ?? project.name}
              project={project}
              workspace={setup.workspaces?.find((w) => w.id === project.id)?.workspace}
            />
          ))}
          {adding ? <GitProjectRow key="new-project" onClose={() => setAdding(false)} /> : (
            <div>
              <Button size="sm" variant="outline" onClick={() => setAdding(true)}><Plus />添加 Git 项目</Button>
            </div>
          )}
        </div>
      }
    />
  )
}

const EMPTY_PROJECT: GitProject = { name: '', projectDir: '', mainBranch: '' }
const EMPTY_WORKSPACE: WorkspaceState = { status: 'uninitialized', detail: '尚未准备工作仓库。', repoPath: '', worktreesPath: '', warning: '' }

function GitProjectRow({ project, workspace = EMPTY_WORKSPACE, onClose }: { project?: GitProject; workspace?: WorkspaceState; onClose?: () => void }) {
  const [draft, setDraft] = useState<GitProject | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [deleting, setDeleting] = useState(false)
  const values = draft ?? project ?? EMPTY_PROJECT
  const trimmed = trimGitProject(values)
  const edited = !project || gitProjectChanged(trimmed, project)
  const preparing = workspace.status === 'initializing'
  const label = project ? `Git 项目 ${project.name}` : '新增 Git 项目'
  const change = (key: keyof Omit<GitProject, 'id'>, value: string) => {
    setDraft((current) => ({ ...(current ?? project ?? EMPTY_PROJECT), [key]: value }))
    setError('')
  }

  const { picking, pick } = useProjectDirectoryPicker((path) => change('projectDir', path), setError)
  const unavailable = busy || preparing || picking

  const run = async (remove = false) => {
    setBusy(true)
    setError('')
    try {
      if (remove || edited) {
        await actions.saveSettings((saved) => {
          const projects = saved.projects ?? []
          if (!project) return { projects: [...projects, trimmed] }
          if (!projects.some((p) => p.id === project.id)) throw new Error('此项目已经移除，请刷新设置后重试。')
          return {
            projects: remove
              ? projects.filter((p) => p.id !== project.id)
              : projects.map((p) => p.id === project.id ? trimmed : p),
          }
        }, { quiet: true })
        setDraft(null)
        onClose?.()
      } else if (project?.id) {
        await actions.prepareWorkspace({ projectId: project.id, quiet: true })
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : '操作失败')
    } finally {
      setBusy(false)
      setDeleting(false)
    }
  }

  return (
    <form
      aria-label={label}
      className="flex flex-col gap-2.5 rounded-lg border p-3"
      onSubmit={(e) => {
        e.preventDefault()
        if (!unavailable && edited && isCompleteGitProject(trimmed) && (!project || project.id)) void run()
      }}
    >
      <div className="grid gap-2.5 sm:grid-cols-[1fr_1.6fr_1fr]">
        <LabeledField label="项目名称">
          <Input className={fieldClass} value={values.name} disabled={busy} onChange={(e) => change('name', e.target.value)} placeholder="如 TP1" autoComplete="off" />
        </LabeledField>
        <ProjectDirectoryField path={values.projectDir} picking={picking} disabled={busy || preparing} onPick={() => void pick()} />
        <LabeledField label="主分支">
          <Input className={fieldClass} value={values.mainBranch} disabled={busy} onChange={(e) => change('mainBranch', e.target.value)} placeholder="如 main" autoComplete="off" />
        </LabeledField>
      </div>
      {project && <WorkspacePanel workspace={workspace} />}
      <ProjectError error={error} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        {project ? (
          <Button type="button" size="sm" variant="ghost" disabled={unavailable || !project.id} onClick={() => setDeleting(true)}>
            <Trash2 />移除项目
          </Button>
        ) : <Button type="button" size="sm" variant="ghost" disabled={busy || picking} onClick={onClose}>取消添加</Button>}
        {edited ? (
          <Button type="submit" size="sm" disabled={unavailable || !isCompleteGitProject(trimmed) || (!!project && !project.id)}>
            {busy && <Spinner className="size-3.5" />}保存并准备
          </Button>
        ) : (
          <Button type="button" size="sm" variant="outline" disabled={unavailable || !project?.id} onClick={() => void run()}>
            {(busy || preparing) && <Spinner className="size-3.5" />}
            {workspace.status === 'failed' ? '重试准备' : '重新准备'}
          </Button>
        )}
      </div>
      {project && deleting && (
        <DialogShell
          open
          onClose={() => { if (!busy) setDeleting(false) }}
          title={`移除 Git 项目「${project.name}」？`}
          desc="移除后不再用这个项目处理新缺陷，不会修改你日常开发用的代码目录。"
          footer={<><Button type="button" variant="outline" disabled={busy} onClick={() => setDeleting(false)}>取消</Button><Button type="button" variant="danger" disabled={busy} onClick={() => void run(true)}>确认移除</Button></>}
        />
      )}
    </form>
  )
}

function LegacyProjectSection({ setup }: { setup: SetupState }) {
  const { settings, workspace } = setup
  const [projectDir, setProjectDir] = useState(settings.projectDir)
  const [branch, setBranch] = useState(settings.mainBranch)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const preparing = workspace.status === 'initializing'
  const { picking, pick } = useProjectDirectoryPicker(setProjectDir, setError)
  const edited = projectDir.trim() !== settings.projectDir || branch.trim() !== settings.mainBranch
  const run = async () => {
    setBusy(true)
    setError('')
    try {
      if (edited) await actions.saveSettings({ projectDir: projectDir.trim(), mainBranch: branch.trim() }, { quiet: true })
      else await actions.prepareWorkspace({ quiet: true })
    } catch (e) {
      setError(e instanceof Error ? e.message : '操作失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <SettingRow
      icon={FolderOpen}
      title={<span className="inline-flex items-center gap-1.5">项目 <ProjectInfo /></span>}
      desc="你日常开发用的项目根目录和主分支。"
      below={
        <div className="flex flex-col gap-2.5">
          <div className="grid items-end gap-2.5 sm:grid-cols-[minmax(0,1fr)_140px_auto]">
            <ProjectDirectoryField path={projectDir} picking={picking} disabled={busy || preparing} onPick={() => void pick()} />
            <Input className={fieldClass} value={branch} onChange={(e) => (setBranch(e.target.value), setError(''))} placeholder="主分支" aria-label="主分支" />
            <Button disabled={busy || preparing || picking || !projectDir.trim() || !branch.trim()} onClick={() => void run()}>
              {(busy || preparing) && <Spinner className="size-3.5" />}
              {edited ? '保存并准备' : '重新准备'}
            </Button>
          </div>
          <ProjectError error={error} />
          <WorkspacePanel workspace={workspace} />
        </div>
      }
    />
  )
}

import { FolderOpen } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'
import { actions } from '@/api/actions'
import { Spinner } from '@/components/common/feedback'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { SetupState } from '@/types/settings'
import { CheckRow, fieldClass } from './parts'

/**
 * 工作仓库:FixMate 专用的克隆。所有分支、工作目录、接受操作都只发生在里面,不碰你日常开发的目录。
 * 两种准备方式:填远端地址让 FixMate 克隆(推荐),或指定一个已经准备好的专用克隆目录。
 */
export function RepoSection({ setup }: { setup: SetupState }) {
  const { settings, checks } = setup
  const [remote, setRemote] = useState(settings.repoRemote)
  const [branch, setBranch] = useState(settings.mainBranch)
  const [dir, setDir] = useState('')
  const [cloning, setCloning] = useState(false)

  const clone = async () => {
    setCloning(true)
    try {
      await actions.cloneRepo(remote.trim(), branch.trim())
      toast.success('已克隆专用仓库')
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setCloning(false)
    }
  }
  const adoptExisting = async () => {
    try {
      await actions.saveSettings({ ...settings, repoDir: dir.trim(), mainBranch: branch.trim() || 'main' })
      setDir('')
    } catch {
      // 失败原因已经由 actions 弹出提示
    }
  }

  return (
    <CheckRow
      icon={FolderOpen}
      title="工作仓库"
      check={checks.repo}
      onRecheck={() => actions.runCheck('repo')}
      below={
        <div className="flex flex-col gap-2.5">
          {settings.repoDir && (
            <div className="rounded-md bg-panel-2 px-3 py-2 font-mono text-xs text-muted-foreground">{settings.repoDir}</div>
          )}
          <div className="grid grid-cols-[1fr_140px_auto] gap-2.5">
            <Input
              className={fieldClass}
              value={remote}
              onChange={(e) => setRemote(e.target.value)}
              placeholder="项目的远端地址,如 git@host:team/app.git 或 https://…"
              aria-label="项目远端地址"
            />
            <Input className={fieldClass} value={branch} onChange={(e) => setBranch(e.target.value)} placeholder="主分支" aria-label="主分支" />
            <Button disabled={cloning || !remote.trim() || !branch.trim()} onClick={() => void clone()}>
              {cloning && <Spinner className="size-3.5" />}
              {cloning ? '正在克隆…' : '克隆专用仓库'}
            </Button>
          </div>
          {cloning && <span className="text-xs text-muted-foreground">大仓库可能需要几分钟,请不要关闭页面。用的是你自己的 Git 凭据(SSH 密钥或凭据助手)。</span>}
          <div className="grid grid-cols-[1fr_auto] gap-2.5">
            <Input
              className={fieldClass}
              value={dir}
              onChange={(e) => setDir(e.target.value)}
              placeholder="或者指定一个已经准备好的专用克隆目录(绝对路径)"
              aria-label="已有的专用克隆目录"
            />
            <Button variant="outline" disabled={!dir.trim()} onClick={() => void adoptExisting()}>
              使用这个目录
            </Button>
          </div>
        </div>
      }
    />
  )
}

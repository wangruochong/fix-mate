import { MessageSquare, Plus, RefreshCw, Rocket, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { actions } from '@/api/actions'
import { Spinner } from '@/components/common/feedback'
import { Button } from '@/components/ui/button'
import { timeAgo } from '@/lib/format'
import { projectsChanged, sameJenkinsProjects, savableProjects, usesLegacyWorkspace } from '@/lib/settings'
import { notify } from '@/lib/toast'
import type { JenkinsProject, SetupState } from '@/types/settings'
import { AutoSaveInput, useSaveSetting } from './auto-save'
import { fieldClass, LabeledField, SettingRow, StatusTag } from './parts'

const num = (value: string) => (value === '' || Number.isNaN(Number(value)) ? 0 : Number(value))

/**
 * 飞书和 Jenkins 两个设置项。设置页和首次启动页共用:首次启动时就能填,不用先「开始使用」再去设置页找。
 * 首次启动时引擎还没运行,没有「立即同步」。
 */
export function IntegrationRows({ setup, onboarding = false }: { setup: SetupState; onboarding?: boolean }) {
  const [syncing, setSyncing] = useState(false)
  const save = useSaveSetting() // 弹窗式提示失败原因
  const saveInline = useSaveSetting({ quiet: true }) // 输入框自己就地显示原因,不再弹一遍
  const saved = setup.settings
  const { checks, sync: syncStatus } = setup

  // Jenkins 项目:新增的空行只留在页面上,标识和 job 都填了才一起保存(后端要求每个项目都有这两项)
  const [projectRows, setProjectRows] = useState<JenkinsProject[]>(saved.jenkinsProjects)
  const [lastSavedProjects, setLastSavedProjects] = useState(saved.jenkinsProjects)
  if (!sameJenkinsProjects(lastSavedProjects, saved.jenkinsProjects)) {
    setLastSavedProjects(saved.jenkinsProjects)
    setProjectRows(saved.jenkinsProjects)
  }
  const saveProjects = async (rows: JenkinsProject[]) => {
    setProjectRows(rows)
    if (!projectsChanged(rows, saved.jenkinsProjects)) return
    await saveInline({ jenkinsProjects: savableProjects(rows) })
  }
  const addProject = () => setProjectRows([...projectRows, { key: '', job: '', commitParam: '' }])
  const removeProject = (index: number) => void saveProjects(projectRows.filter((_, i) => i !== index))
  const sync = async () => {
    setSyncing(true)
    try {
      const { added } = await actions.syncNow()
      notify.success(added ? `同步到 ${added} 个新缺陷` : '已是最新,没有新缺陷')
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setSyncing(false)
    }
  }

  return (
    <>
        <SettingRow
          icon={MessageSquare}
          title="飞书"
          desc={
            syncStatus.connected
              ? syncStatus.lastError
                ? `上次同步失败:${syncStatus.lastError}`
                : syncStatus.lastSyncAt
                  ? `上次同步:${timeAgo(syncStatus.lastSyncAt)}`
                  : '还没有同步过'
              : checks.feishu.status === 'failed'
                ? checks.feishu.detail
                : '拉取分配给你的缺陷、回写状态与评论。通过飞书项目的官方命令行 meegle 登录,FixMate 不保存你的令牌。'
          }
          tone={syncStatus.lastError || checks.feishu.status === 'failed' ? 'bad' : undefined}
          below={
            <div className="flex flex-wrap gap-3">
              <LabeledField label="飞书空间(名称或 key)">
                <AutoSaveInput className={`${fieldClass} w-56`} value={saved.feishuSpace} onSave={(v) => saveInline({ feishuSpace: v }).then(() => {})} placeholder="TP项目管理" />
              </LabeledField>
              <LabeledField label="同步间隔(秒)">
                <AutoSaveInput className={`${fieldClass} w-40`} type="number" min="1" value={String(saved.pollSeconds)} onSave={(v) => saveInline({ pollSeconds: num(v) }).then(() => {})} />
              </LabeledField>
            </div>
          }
        >
          <StatusTag status={checks.feishu.status} />
          {!onboarding && (
            <Button size="sm" variant="outline" disabled={!syncStatus.connected || syncing} onClick={() => void sync()}>
              {syncing ? <Spinner className="size-3.5" /> : <RefreshCw />}
              立即同步
            </Button>
          )}
        </SettingRow>
        <SettingRow
          icon={Rocket}
          title="Jenkins 打包"
          desc={
            checks.jenkins.status === 'ok' || checks.jenkins.status === 'failed'
              ? checks.jenkins.detail
              : '接受方案并 push 后,触发对应项目的 job 打 OTA,用构建的显示名作为版本号。不同项目可以用不同的 job。'
          }
          tone={checks.jenkins.status === 'failed' ? 'bad' : undefined}
          below={
            <div className="grid grid-cols-2 gap-3">
              <LabeledField label="Jenkins 地址">
                <AutoSaveInput className={fieldClass} value={saved.jenkinsUrl} onSave={(v) => saveInline({ jenkinsUrl: v }).then(() => {})} placeholder="https://jenkins.example.com" />
              </LabeledField>
              <LabeledField label="用户名(可选,不需要登录就留空)">
                <AutoSaveInput className={fieldClass} value={saved.jenkinsUser} onSave={(v) => saveInline({ jenkinsUser: v }).then(() => {})} />
              </LabeledField>
              <LabeledField label={setup.hasJenkinsToken ? 'API Token(已保存到系统钥匙串,填新的会替换)' : 'API Token(可选,会保存到系统钥匙串)'}>
                <AutoSaveInput className={fieldClass} type="password" value="" clearOnSave onSave={(v) => saveInline({}, { jenkinsToken: v }).then(() => {})} placeholder={setup.hasJenkinsToken ? '••••••••' : ''} autoComplete="off" />
              </LabeledField>
              {setup.hasJenkinsToken && (
                <div>
                  <Button size="sm" variant="ghost" onClick={() => void save({}, { clearJenkinsToken: true }).catch(() => {})}>
                    删除已保存的 Token
                  </Button>
                </div>
              )}
              <div className="col-span-2 flex flex-col gap-2">
                <span className="text-xs text-muted-foreground">项目与 job(项目标识{usesLegacyWorkspace(setup) ? '要和飞书里的项目名一致' : '要和 Git 项目名称一致'},可以和 job 名不同;提交号参数留空表示不传,由 job 自己拉最新代码{usesLegacyWorkspace(setup) && ';只配置一个项目时,没有标明项目的缺陷用它'})</span>
                {projectRows.map((p, i) => (
                  <div key={i} className="grid grid-cols-[1fr_1.4fr_1fr_auto] items-center gap-2">
                    <AutoSaveInput className={fieldClass} value={p.key} onSave={(v) => saveProjects(projectRows.map((r, j) => (j === i ? { ...r, key: v } : r)))} placeholder="项目标识" aria-label="项目标识" />
                    <AutoSaveInput className={fieldClass} value={p.job} onSave={(v) => saveProjects(projectRows.map((r, j) => (j === i ? { ...r, job: v } : r)))} placeholder="Job 名称,如 android-ota" aria-label="Job 名称" />
                    <AutoSaveInput className={fieldClass} value={p.commitParam} onSave={(v) => saveProjects(projectRows.map((r, j) => (j === i ? { ...r, commitParam: v } : r)))} placeholder="提交号参数(可选)" aria-label="提交号参数" />
                    <Button size="icon" variant="ghost" aria-label="删除这个项目" onClick={() => removeProject(i)}>
                      <Trash2 />
                    </Button>
                  </div>
                ))}
                <div>
                  <Button size="sm" variant="outline" onClick={addProject}>
                    <Plus />
                    添加项目
                  </Button>
                </div>
              </div>
            </div>
          }
        >
          <StatusTag status={checks.jenkins.status} />
        </SettingRow>
    </>
  )
}

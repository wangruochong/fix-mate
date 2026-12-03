import { Bell, Bot, FolderOpen, GitCompare, MessageSquare, PartyPopper, Plus, RefreshCw, Rocket, Trash2, User } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'
import { actions } from '@/api/actions'
import { diffToolIconUrl } from '@/api/client'
import { useSetup } from '@/api/queries'
import { Spinner } from '@/components/common/feedback'
import { Switch } from '@/components/common/switch'
import { PageContainer, PageHeader } from '@/components/page'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { appName, isAppPath, timeAgo } from '@/lib/format'
import { useUi } from '@/store/ui'
import type { AppSettings, JenkinsProject, SetupState } from '@/types/settings'
import { CheckRow, fieldClass, Section, SectionTitle, SettingRow, StatusTag } from './settings/parts'
import { ProjectSection } from './settings/project-section'

const selectClass = `${fieldClass} rounded-md border border-input`

function LabeledField({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
      {label}
      {children}
    </label>
  )
}

/**
 * 外部 diff 工具的「已选值」:一个和输入框同类外观的容器,里面是应用图标、名字和路径,操作按钮在容器右侧。
 * 图标来自后端对**已保存**设置的读取,所以刚选、还没点保存时先显示通用图标,保存之后才是应用自己的图标;
 * 图标读不到(手填的旧应用名等)也退化成通用图标。没选时同样位置显示一个空框,选与没选的版本位置不跳。
 */
function DiffToolField({
  path,
  saved,
  picking,
  onPick,
  onClear,
}: {
  path: string
  saved: string
  picking: boolean
  onPick: () => void
  onClear: () => void
}) {
  const [failed, setFailed] = useState<string | null>(null)
  const showIcon = !!path && path === saved && isAppPath(path) && failed !== path // 手填的应用名没有图标,不去请求
  return (
    <div className="max-w-[560px]">
      <div className="flex min-h-[52px] items-center gap-3 rounded-md border border-input bg-card px-3 py-2" title={path}>
        {path ? (
          <>
            {showIcon ? (
              <img
                src={diffToolIconUrl(path)}
                alt=""
                className="size-7 shrink-0 rounded-md"
                onError={() => setFailed(path)}
              />
            ) : (
              <div className="grid size-7 shrink-0 place-items-center rounded-md bg-primary-soft text-primary">
                <GitCompare className="size-4" />
              </div>
            )}
            <div className="min-w-0 flex-1">
              <div className="text-sm leading-tight font-semibold">{appName(path)}</div>
              {/* 路径:看得见但不抢眼,和页面里其它说明文字同一档;过长时截断,完整路径在悬停提示里 */}
              <div className="mt-0.5 truncate font-mono text-xs text-muted-foreground">{path}</div>
            </div>
          </>
        ) : (
          <span className="min-w-0 flex-1 text-[13px] text-muted-foreground">还没有选择</span>
        )}
        <Button size="sm" variant="outline" disabled={picking} onClick={onPick}>
          {picking ? <Spinner className="size-3.5" /> : <FolderOpen />}
          {path ? '重新选择…' : '选择应用…'}
        </Button>
        {path && (
          <Button size="sm" variant="ghost" onClick={onClear}>
            清除
          </Button>
        )}
      </div>
      {path && path !== saved && <p className="mt-1.5 text-[12.5px] text-warning">点页面底部的「保存设置」后生效</p>}
    </div>
  )
}

/** 设置页。普通设置先改在草稿里,点「保存」才生效;通知开关是即时生效的。 */
export function SettingsPage() {
  const setup = useSetup().data
  if (!setup) return null
  return <SettingsForm setup={setup} />
}

function SettingsForm({ setup }: { setup: SetupState }) {
  const [edits, setEdits] = useState<Partial<AppSettings>>({})
  const [token, setToken] = useState('')
  const [saving, setSaving] = useState(false)
  const [syncing, setSyncing] = useState(false)

  const draft: AppSettings = { ...setup.settings, ...edits }
  const set = (patch: Partial<AppSettings>) => setEdits((e) => ({ ...e, ...patch }))
  const dirty = Object.keys(edits).length > 0 || token !== ''
  const setProject = (index: number, patch: Partial<JenkinsProject>) =>
    set({ jenkinsProjects: draft.jenkinsProjects.map((p, i) => (i === index ? { ...p, ...patch } : p)) })
  const addProject = () =>
    set({ jenkinsProjects: [...draft.jenkinsProjects, { key: '', job: '', commitParam: 'COMMIT' }] })
  const removeProject = (index: number) => set({ jenkinsProjects: draft.jenkinsProjects.filter((_, i) => i !== index) })
  const num = (value: string) => (value === '' || Number.isNaN(Number(value)) ? 0 : Number(value))

  const save = async () => {
    setSaving(true)
    try {
      await actions.saveSettings(draft, { jenkinsToken: token || undefined })
      setEdits({})
      setToken('')
      toast.success('设置已保存')
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setSaving(false)
    }
  }
  // 选择应用的窗口由后端调起(浏览器拿不到本机路径)。只改草稿,点「保存」才生效;取消选择就什么都不变
  const [picking, setPicking] = useState(false)
  const pickDiffTool = async () => {
    setPicking(true)
    try {
      const path = await actions.pickApp()
      if (path) set({ diffTool: path })
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setPicking(false)
    }
  }
  const sync = async () => {
    setSyncing(true)
    try {
      const { added } = await actions.syncNow()
      toast.success(added ? `同步到 ${added} 个新缺陷` : '已是最新,没有新缺陷')
    } catch {
      // 失败原因已经由 actions 弹出提示
    } finally {
      setSyncing(false)
    }
  }
  const toggle = (patch: Partial<AppSettings>) => void actions.saveSettings({ ...setup.settings, ...patch })

  const dev = setup.mode === 'dev'
  const { checks, sync: syncStatus } = setup

  return (
    <PageContainer className="max-w-[760px]">
      <PageHeader title="设置" desc="环境检查、项目、改代码、飞书和 Jenkins" />

      <SectionTitle>环境</SectionTitle>
      <Section>
        <CheckRow icon={User} title="Git 身份" check={checks.git} onRecheck={() => actions.runCheck('git')} />
        <CheckRow icon={Bot} title="Claude Code" check={checks.claude} onRecheck={() => actions.runCheck('claude')} />
        <ProjectSection setup={setup} />
      </Section>

      <SectionTitle>改代码</SectionTitle>
      <Section>
        <SettingRow
          icon={Bot}
          title="Claude Code 参数"
          desc="每个缺陷都有费用和时间上限,超过就停止。不填模型就用 Claude Code 的默认模型。"
          below={
            <div className="grid grid-cols-2 gap-3">
              {dev && (
                <LabeledField label="改代码用谁">
                  <select className={selectClass} value={draft.fixer} onChange={(e) => set({ fixer: e.target.value as AppSettings['fixer'] })}>
                    <option value="claude">真正的 Claude Code(会花钱)</option>
                    <option value="fake">假的(只用于开发)</option>
                  </select>
                </LabeledField>
              )}
              <LabeledField label="模型(可选)">
                <Input className={fieldClass} value={draft.claudeModel} onChange={(e) => set({ claudeModel: e.target.value })} placeholder="默认" />
              </LabeledField>
              <LabeledField label="判断费用上限(美元)">
                <Input className={fieldClass} type="number" min="0" step="0.1" value={draft.claudeAssessBudget} onChange={(e) => set({ claudeAssessBudget: num(e.target.value) })} />
              </LabeledField>
              <LabeledField label="改代码费用上限(美元)">
                <Input className={fieldClass} type="number" min="0" step="0.5" value={draft.claudeFixBudget} onChange={(e) => set({ claudeFixBudget: num(e.target.value) })} />
              </LabeledField>
              <LabeledField label="整体超时(秒)">
                <Input className={fieldClass} type="number" min="60" step="60" value={draft.claudeTimeout} onChange={(e) => set({ claudeTimeout: num(e.target.value) })} />
              </LabeledField>
            </div>
          }
        />
      </Section>

      <SectionTitle>审核</SectionTitle>
      <Section>
        <SettingRow
          icon={GitCompare}
          title="外部 diff 工具"
          desc="待审核的缺陷可以点「去审核」,用它打开修复的改动,例如 Fork、Sublime Merge。"
          below={
            <DiffToolField
              path={draft.diffTool}
              saved={setup.settings.diffTool}
              picking={picking}
              onPick={() => void pickDiffTool()}
              onClear={() => set({ diffTool: '' })}
            />
          }
        />
      </Section>

      <SectionTitle>飞书和 Jenkins</SectionTitle>
      <Section>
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
                <Input className={`${fieldClass} w-56`} value={draft.feishuSpace} onChange={(e) => set({ feishuSpace: e.target.value })} placeholder="TP项目管理" />
              </LabeledField>
              <LabeledField label="同步间隔(秒)">
                <Input className={`${fieldClass} w-40`} type="number" min="1" value={draft.pollSeconds} onChange={(e) => set({ pollSeconds: num(e.target.value) })} />
              </LabeledField>
            </div>
          }
        >
          <StatusTag status={checks.feishu.status} />
          <Button size="sm" variant="outline" disabled={!syncStatus.connected || syncing} onClick={() => void sync()}>
            {syncing ? <Spinner className="size-3.5" /> : <RefreshCw />}
            立即同步
          </Button>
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
                <Input className={fieldClass} value={draft.jenkinsUrl} onChange={(e) => set({ jenkinsUrl: e.target.value })} placeholder="https://jenkins.example.com" />
              </LabeledField>
              <LabeledField label="用户名(可选,不需要登录就留空)">
                <Input className={fieldClass} value={draft.jenkinsUser} onChange={(e) => set({ jenkinsUser: e.target.value })} />
              </LabeledField>
              <LabeledField label={setup.hasJenkinsToken ? 'API Token(已保存到系统钥匙串,留空表示不改)' : 'API Token(可选,会保存到系统钥匙串)'}>
                <Input className={fieldClass} type="password" value={token} onChange={(e) => setToken(e.target.value)} placeholder={setup.hasJenkinsToken ? '••••••••' : ''} autoComplete="off" />
              </LabeledField>
              {setup.hasJenkinsToken && (
                <div>
                  <Button size="sm" variant="ghost" onClick={() => void actions.saveSettings(setup.settings, { clearJenkinsToken: true })}>
                    删除已保存的 Token
                  </Button>
                </div>
              )}
              <div className="col-span-2 flex flex-col gap-2">
                <span className="text-xs text-muted-foreground">项目与 job(项目标识要和飞书里的项目名一致,可以和 job 名不同;提交号参数留空表示不传,由 job 自己拉最新代码;只配置一个项目时,没有标明项目的缺陷用它)</span>
                {draft.jenkinsProjects.map((p, i) => (
                  <div key={i} className="grid grid-cols-[1fr_1.4fr_1fr_auto] items-center gap-2">
                    <Input className={fieldClass} value={p.key} onChange={(e) => setProject(i, { key: e.target.value })} placeholder="项目标识" aria-label="项目标识" />
                    <Input className={fieldClass} value={p.job} onChange={(e) => setProject(i, { job: e.target.value })} placeholder="Job 名称,如 android-ota" aria-label="Job 名称" />
                    <Input className={fieldClass} value={p.commitParam} onChange={(e) => setProject(i, { commitParam: e.target.value })} placeholder="提交号参数(可选)" aria-label="提交号参数" />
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
      </Section>

      <SectionTitle>通知</SectionTitle>
      <Section>
        <SettingRow icon={Bell} title="收到新缺陷时通知" desc="应用内弹窗和通知列表">
          <Switch label="收到新缺陷时通知" checked={setup.settings.notifyNewDefect} onCheckedChange={(v) => toggle({ notifyNewDefect: v })} />
        </SettingRow>
        <SettingRow icon={PartyPopper} title="清单处理完成时通知" desc="当前清单里的缺陷都处理完后提醒你">
          <Switch label="清单处理完成时通知" checked={setup.settings.notifyListDone} onCheckedChange={(v) => toggle({ notifyListDone: v })} />
        </SettingRow>
      </Section>

      {dirty && (
        <div className="sticky bottom-4 mt-2 flex items-center gap-3 rounded-xl border bg-card px-4 py-3 shadow-pop">
          <span className="flex-1 text-[13px] text-muted-foreground">有尚未保存的修改</span>
          <Button
            variant="outline"
            onClick={() => {
              setEdits({})
              setToken('')
            }}
          >
            放弃
          </Button>
          <Button disabled={saving} onClick={() => void save()}>
            {saving && <Spinner className="size-3.5" />}
            保存设置
          </Button>
        </div>
      )}
    </PageContainer>
  )
}

/** 首次启动页:把必要的环境检查列成清单,全部通过才能开始使用。 */
export function OnboardPage() {
  const setup = useSetup().data
  const go = useUi((s) => s.go)
  if (!setup) return null
  const { checks } = setup
  const needClaude = setup.settings.fixer === 'claude'

  return (
    <PageContainer className="max-w-[760px]">
      <div className="mt-[30px] mb-5 text-center">
        <div className="mx-auto mb-4 grid size-14 place-items-center rounded-[17px] bg-gradient-to-br from-[#7a7af0] to-[#4b4bc8] text-[28px] font-extrabold text-white shadow-[0_6px_16px_rgb(91_91_214/0.35)]">
          F
        </div>
        <h1 className="text-[28px] font-bold">欢迎使用 FixMate</h1>
        <p className="mt-1.5 text-muted-foreground">自动拉取飞书缺陷,让 AI 帮你修,你只负责审核。先把下面几项准备好。</p>
      </div>
      <Section>
        <CheckRow icon={User} title="1. Git 身份" check={checks.git} onRecheck={() => actions.runCheck('git')} />
        {needClaude && <CheckRow icon={Bot} title="2. Claude Code" check={checks.claude} onRecheck={() => actions.runCheck('claude')} />}
        <ProjectSection setup={setup} />
        <SettingRow icon={MessageSquare} title="飞书和 Jenkins" desc="还没有接入,可以先使用。接入前能让 AI 修复并审核,暂时不能接受方案。">
          <StatusTag status="not_connected" />
        </SettingRow>
      </Section>
      <div className="text-center">
        <Button size="lg" disabled={!setup.ready} onClick={() => go('work')}>
          开始使用
        </Button>
        {!setup.ready && <p className="mt-2 text-xs text-muted-foreground">需要先通过上面的检查</p>}
      </div>
    </PageContainer>
  )
}

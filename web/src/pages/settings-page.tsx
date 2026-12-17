import { Bell, BellRing, Bot, Code2, Copy, FolderOpen, GitCompare, MessageCircleQuestion, User, Zap } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { useState } from 'react'
import { notify } from '@/lib/toast'
import { actions } from '@/api/actions'
import { appIconUrl, type AppKind } from '@/api/client'
import { useSetup } from '@/api/queries'
import { Spinner } from '@/components/common/feedback'
import { formatCost } from '@/lib/format'
import { notificationPermission, requestNotificationPermission } from '@/lib/notify'
import { reportPresence } from '@/lib/presence'
import { Switch } from '@/components/common/switch'
import { PageContainer, PageHeader } from '@/components/page'
import { Button } from '@/components/ui/button'
import { appName, isAppPath } from '@/lib/format'
import { useUi } from '@/store/ui'
import type { AppSettings, SetupState } from '@/types/settings'
import { AutoSaveInput, useSaveSetting } from './settings/auto-save'
import { useAppSetting } from './settings/use-app-setting'
import { ConfirmAppDialog } from './settings/confirm-app-dialog'
import { CheckRow, fieldClass, LabeledField, Section, SectionTitle, SettingRow } from './settings/parts'
import { ClaudeSelect } from './settings/claude-select'
import { IntegrationRows } from './settings/integrations'
import { ProjectSection } from './settings/project-section'

const selectClass = `${fieldClass} rounded-md border border-input`

/**
 * 一个「用哪个应用」设置的「已选值」(外部 diff 工具、代码编辑器共用):一个和输入框同类外观的容器,
 * 里面是应用图标、名字和路径,操作按钮在容器右侧。
 * 选完立即保存,所以显示的就是已保存的值。图标读不到(旧的手填应用名等)时退化成通用图标。
 * 没选时同样位置显示一个空框,选与没选的版本位置不跳。
 */
function AppField({
  which,
  icon: Icon,
  path,
  picking,
  onPick,
  onClear,
}: {
  which: AppKind
  icon: LucideIcon
  path: string
  picking: boolean
  onPick: () => void
  onClear: () => void
}) {
  const [failed, setFailed] = useState<string | null>(null)
  const showIcon = !!path && isAppPath(path) && failed !== path // 手填的应用名没有图标,不去请求
  return (
    <div className="max-w-[560px]">
      <div className="flex min-h-[64px] items-center gap-3.5 rounded-md border border-input bg-card px-3.5 py-3" title={path}>
        {path ? (
          <>
            {showIcon ? (
              <img
                src={appIconUrl(which, path)}
                alt=""
                className="size-10 shrink-0 rounded-[9px]"
                onError={() => setFailed(path)}
              />
            ) : (
              <div className="grid size-10 shrink-0 place-items-center rounded-[9px] bg-primary-soft text-primary">
                <Icon className="size-5" />
              </div>
            )}
            <div className="min-w-0 flex-1">
              <div className="text-[15px] leading-tight font-semibold">{appName(path)}</div>
              {/* 路径:看得见但不抢眼,和页面里其它说明文字同一档;过长时截断,完整路径在悬停提示里 */}
              <div className="mt-0.5 truncate font-mono text-xs text-muted-foreground">{path}</div>
            </div>
          </>
        ) : (
          <span className="min-w-0 flex-1 text-[13px] text-muted-foreground">还没有选择</span>
        )}
        <Button size="sm" variant="outline" disabled={picking} onClick={onPick}>
          {picking ? <Spinner className="size-3.5" /> : <FolderOpen />}
          选择
        </Button>
        {path && (
          <Button size="sm" variant="ghost" onClick={onClear}>
            清除
          </Button>
        )}
      </div>
    </div>
  )
}

/** 设置页。每个设置项改完就保存(输入框是失焦或回车时),没有草稿和保存栏。 */
export function SettingsPage() {
  const setup = useSetup().data
  if (!setup) return null
  return <SettingsForm setup={setup} />
}

function SettingsForm({ setup }: { setup: SetupState }) {
  const save = useSaveSetting(setup) // 弹窗式提示失败原因(下拉、按钮、开关没有地方就地显示)
  const saveInline = useSaveSetting(setup, { quiet: true }) // 输入框自己就地显示原因,不再弹一遍
  const saved = setup.settings
  // 每个设置项改完就保存(输入框是失焦或回车时),所以没有「草稿」和底部的保存栏。
  // 保存失败时原因已经由 actions 弹出提示,输入框自己也会标红并保留用户输入的值
  const num = (value: string) => (value === '' || Number.isNaN(Number(value)) ? 0 : Number(value))

  // 「用哪个应用」的两个设置(外部 diff 工具、代码编辑器)用同一套选择、确认、保存逻辑
  const diffTool = useAppSetting('diff', 'diffTool', save)
  const editor = useAppSetting('editor', 'editorApp', save)
  const toggle = (patch: Partial<AppSettings>) => void save(patch).catch(() => {})
  // 打开系统通知时请求浏览器授权;被拒绝或不支持时说清楚怎么办(开关仍然保存,授权后马上生效)
  const [permission, setPermission] = useState(notificationPermission)
  const askPermission = async () => {
    const result = await requestNotificationPermission()
    setPermission(result)
    reportPresence() // 授权状态变了,马上告诉后端(它据此决定要不要自己发)
    if (result === 'denied') notify.error('系统拒绝了通知权限', '请在 macOS「系统设置 → 通知」里允许你用的浏览器发送通知,再回来重试')
    else if (result === 'unsupported') notify.error('这个浏览器不支持系统通知')
  }

  const dev = setup.mode === 'dev'
  const { checks } = setup

  return (
    <PageContainer className="max-w-[760px]">
      <PageHeader title="设置" desc="环境检查、自动处理、项目、改代码、飞书和 Jenkins" />

      <SectionTitle>环境</SectionTitle>
      <Section>
        <CheckRow icon={User} title="Git 身份" check={checks.git} onRecheck={() => actions.runCheck('git')} />
        <CheckRow icon={Bot} title="Claude Code" check={checks.claude} onRecheck={() => actions.runCheck('claude')} />
        <ProjectSection setup={setup} />
      </Section>

      <SectionTitle>自动处理</SectionTitle>
      <Section>
        <SettingRow
          icon={Zap}
          title="自动处理缺陷"
          desc="新缺陷到达后自动排队处理,只修到待审核,接受仍由你确认。会自动调用 Claude 产生费用。"
          below={
            saved.autoProcess && (
              <div className="grid grid-cols-2 gap-3">
                <LabeledField label={`每天最多自动处理(个,0 表示不限制)· 今天已处理 ${setup.autoToday} 个`}>
                  <AutoSaveInput className={fieldClass} type="number" min="0" step="1" value={String(saved.autoDailyLimit)} onSave={(v) => saveInline({ autoDailyLimit: num(v) }).then(() => {})} />
                </LabeledField>
                <LabeledField label={`每天最多花费(美元,0 表示不限制)· 今天已花 ${formatCost(setup.costToday)}`}>
                  <AutoSaveInput className={fieldClass} type="number" min="0" step="1" value={String(saved.autoDailyBudget)} onSave={(v) => saveInline({ autoDailyBudget: num(v) }).then(() => {})} />
                </LabeledField>
                <p className="col-span-2 text-xs text-muted-foreground">个数或花费任何一个用完(设为 0 就是不限制),新缺陷就留在队列里,第二天继续。发版周一天可能来几十个,建议主要靠花费上限。你置顶的、手动点继续的缺陷不受这两个限制。单个缺陷的费用上限在下面「改代码」里。</p>
              </div>
            )
          }
        >
          <Switch label="自动处理缺陷" checked={saved.autoProcess} onCheckedChange={(v) => toggle({ autoProcess: v })} />
        </SettingRow>
        <SettingRow
          icon={MessageCircleQuestion}
          title="信息不足时,在评论区 @ 创建人"
          desc="AI 觉得描述不清楚时,会在飞书缺陷的评论区 @ 创建人,请他补充,并等待回复(最多 3 轮、3 天)。关闭后,信息不足的缺陷会转给你手动处理。"
        >
          <Switch label="信息不足时 @ 创建人" checked={saved.askCreator} onCheckedChange={(v) => toggle({ askCreator: v })} />
        </SettingRow>
      </Section>

      <SectionTitle>改代码</SectionTitle>
      <Section>
        <SettingRow
          icon={Bot}
          title="Claude Code 参数"
          desc="判断(只读代码)和改代码可以分别选模型和强度。选「默认」就用 Claude Code 自己的默认;强度越高通常越慢、越贵。灰色的选项是不允许选的,后面写着原因。每个缺陷都有费用和时间上限,超过就停止。"
          below={
            <div className="grid grid-cols-2 gap-3">
              {dev && (
                <LabeledField label="改代码用谁">
                  <select className={selectClass} value={saved.fixer} onChange={(e) => void save({ fixer: e.target.value as AppSettings['fixer'] }).catch(() => {})}>
                    <option value="claude">真正的 Claude Code(会花钱)</option>
                    <option value="fake">假的(只用于开发)</option>
                  </select>
                </LabeledField>
              )}
              <LabeledField label="判断用的模型">
                <ClaudeSelect label="判断用的模型" stage="assess" choices={setup.claudeOptions.models} value={saved.claudeAssessModel} onChange={(v) => toggle({ claudeAssessModel: v })} />
              </LabeledField>
              <LabeledField label="判断的强度">
                <ClaudeSelect label="判断的强度" stage="assess" choices={setup.claudeOptions.efforts} value={saved.claudeAssessEffort} onChange={(v) => toggle({ claudeAssessEffort: v })} />
              </LabeledField>
              <LabeledField label="改代码用的模型">
                <ClaudeSelect label="改代码用的模型" stage="fix" choices={setup.claudeOptions.models} value={saved.claudeFixModel} onChange={(v) => toggle({ claudeFixModel: v })} />
              </LabeledField>
              <LabeledField label="改代码的强度">
                <ClaudeSelect label="改代码的强度" stage="fix" choices={setup.claudeOptions.efforts} value={saved.claudeFixEffort} onChange={(v) => toggle({ claudeFixEffort: v })} />
              </LabeledField>
              <LabeledField label="判断费用上限(美元)">
                <AutoSaveInput className={fieldClass} type="number" min="0" step="0.1" value={String(saved.claudeAssessBudget)} onSave={(v) => saveInline({ claudeAssessBudget: num(v) }).then(() => {})} />
              </LabeledField>
              <LabeledField label="改代码费用上限(美元)">
                <AutoSaveInput className={fieldClass} type="number" min="0" step="0.5" value={String(saved.claudeFixBudget)} onSave={(v) => saveInline({ claudeFixBudget: num(v) }).then(() => {})} />
              </LabeledField>
              <LabeledField label="整体超时(秒)">
                <AutoSaveInput className={fieldClass} type="number" min="60" step="60" value={String(saved.claudeTimeout)} onSave={(v) => saveInline({ claudeTimeout: num(v) }).then(() => {})} />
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
            <AppField
              which="diff"
              icon={GitCompare}
              path={saved.diffTool}
              picking={diffTool.picking}
              onPick={() => void diffTool.pick()}
              onClear={() => void diffTool.apply('')}
            />
          }
        />
        <SettingRow
          icon={Code2}
          title="代码编辑器"
          desc="diff 不够清楚、想看整个项目时,点「在编辑器中打开」,用它打开这个修复所在的完整项目,例如 VS Code。"
          below={
            <AppField
              which="editor"
              icon={Code2}
              path={saved.editorApp}
              picking={editor.picking}
              onPick={() => void editor.pick()}
              onClear={() => void editor.apply('')}
            />
          }
        />
      </Section>

      <SectionTitle>飞书和 Jenkins</SectionTitle>
      <Section>
        <IntegrationRows setup={setup} />
      </Section>

      <SectionTitle>通知</SectionTitle>
      <Section>
        <SettingRow
          icon={BellRing}
          title="系统通知"
          desc={`你没在看这个窗口时,用系统通知提醒你:方案就绪等你审核、处理不了转给你、对方已回复、收到新缺陷(受下面那个开关控制)。${permissionHint(permission)}`}
        >
          <Switch
            label="系统通知"
            checked={saved.systemNotify}
            onCheckedChange={(v) => {
              toggle({ systemNotify: v })
              if (v) void askPermission()
            }}
          />
        </SettingRow>
        <SettingRow icon={Bell} title="收到新缺陷时通知" desc="应用内弹窗和通知列表;系统通知开着时,窗口不在前台也会通知">
          <Switch label="收到新缺陷时通知" checked={saved.notifyNewDefect} onCheckedChange={(v) => toggle({ notifyNewDefect: v })} />
        </SettingRow>
      </Section>

      <AboutLine version={setup.version} system={setup.system} />

      <ConfirmAppDialog kind="diff" path={diffTool.pending} onConfirm={diffTool.confirm} onCancel={diffTool.cancel} />
      <ConfirmAppDialog kind="editor" path={editor.pending} onConfirm={editor.confirm} onCancel={editor.cancel} />
    </PageContainer>
  )
}

/** 设置页底部:版本号和运行环境,可以一键复制(用户反馈问题时一起给出,能直接知道用的是哪一版)。 */
function AboutLine({ version, system }: { version: string; system: string }) {
  if (!version) return null
  const text = `FixMate ${version}${system ? ` · ${system}` : ''}`
  const copy = () =>
    navigator.clipboard.writeText(text).then(
      () => notify.success('已复制', text),
      () => notify.error('复制失败', '请直接选中文字复制'),
    )
  return (
    <p className="mt-6 flex items-center justify-center gap-2 text-xs text-faint" data-testid="about-line">
      <span>{text}</span>
      <button type="button" onClick={() => void copy()} title="复制版本信息" aria-label="复制版本信息" className="hover:text-foreground">
        <Copy className="size-3.5" />
      </button>
    </p>
  )
}

/** 浏览器通知的授权状态说明:没授权也不会收不到,由 FixMate 用 macOS 通知补发,只是点了不能跳转到缺陷。 */
function permissionHint(permission: ReturnType<typeof notificationPermission>) {
  switch (permission) {
    case 'granted':
      return '浏览器通知已授权:点通知会回到这里并打开那个缺陷。'
    case 'denied':
      return '浏览器拒绝了通知权限(可在 Chrome 地址栏左侧的站点设置里允许,并在 macOS「系统设置 → 通知」里允许 Chrome)。现在由 FixMate 自己的通知小应用补发(第一次要在 macOS 弹出的提示里点「允许」,没点的话到「系统设置 → 通知 → FixMate」里打开),点它会打开这个缺陷。'
    case 'unsupported':
      return '这个浏览器不支持通知,由 FixMate 自己的通知小应用补发,点它会打开这个缺陷(第一次要在 macOS 的提示里点「允许」)。'
    default:
      return '浏览器还没授权:先点页面上方的「开启通知」;没授权时由 FixMate 自己的通知小应用补发,点它会打开这个缺陷。'
  }
}

/** 首次启动页:把必要的环境检查列成清单,全部通过才能开始使用。 */
/** 「开始使用」还不能点时,说清楚还缺什么。 */
function missingText(setup: SetupState) {
  const missing: string[] = []
  if (setup.checks.git.status !== 'ok') missing.push('Git 身份')
  if (setup.settings.fixer === 'claude' && setup.checks.claude.status !== 'ok') missing.push('Claude Code 登录')
  if (setup.workspace.status !== 'ready') missing.push('项目(填写项目根目录并点「保存并准备」)')
  return missing.length ? `还需要:${missing.join('、')}` : '正在检查,请稍候'
}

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
        <IntegrationRows setup={setup} onboarding />
      </Section>
      <div className="text-center">
        <Button size="lg" disabled={!setup.ready} onClick={() => go('work')}>
          开始使用
        </Button>
        {!setup.ready && <p className="mt-2 text-xs text-muted-foreground">{missingText(setup)}</p>}
      </div>
    </PageContainer>
  )
}

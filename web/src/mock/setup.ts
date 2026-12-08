import { engine } from './engine'
import type { AppSettings, SetupState, WorkspaceState } from '@/types/settings'

/** 假接口里的设置状态:全部检查通过、已经就绪,用来让界面开发和测试不依赖真实环境。 */
const defaults: AppSettings = {
  projectDir: '~/work/mbo-android',
  mainBranch: 'main',
  fixer: 'fake',
  claudeModel: '',
  claudeAssessBudget: 0.5,
  claudeFixBudget: 3,
  claudeTimeout: 1200,
  pollSeconds: 60,
  feishuSpace: 'TP项目管理',
  jenkinsUrl: 'https://jenkins.mbo.local',
  jenkinsUser: 'ci-bot',
  jenkinsProjects: [{ key: 'android', job: 'android-ota', commitParam: 'COMMIT' }],
  diffTool: '',
  editorApp: '',
  autoProcess: true,
  autoDailyLimit: 0,
  autoDailyBudget: 20,
  askCreator: true,
  notifyNewDefect: true,
  systemNotify: true,
}

let settings: AppSettings = { ...defaults }
let hasJenkinsToken = false

const ok = (detail: string) => ({ status: 'ok' as const, detail })

/** 假接口里保存设置就立刻准备好;没有项目根目录就是未初始化 */
function workspaceState(): WorkspaceState {
  if (!settings.projectDir) return { status: 'uninitialized', detail: '还没有设置项目根目录。', repoPath: '', worktreesPath: '' }
  return {
    status: 'ready',
    detail: `${projectName()} · ${settings.mainBranch} · 已是最新 · 工作区干净`,
    repoPath: `~/.fixmate/projects/${projectName()}-3fa9c21b/repo`,
    worktreesPath: `~/.fixmate/projects/${projectName()}-3fa9c21b/worktrees`,
  }
}

const projectName = () => settings.projectDir.split('/').filter(Boolean).pop() ?? ''

export function setupState(): SetupState {
  const workspace = workspaceState()
  return {
    ready: workspace.status === 'ready',
    mode: 'dev',
    checks: {
      git: ok('王若冲 <me@example.com>'),
      claude: ok('已登录'),
      feishu: { status: 'not_connected', detail: '尚未接入' },
      jenkins: { status: 'not_connected', detail: '尚未接入' },
    },
    workspace,
    settings,
    hasJenkinsToken,
    sync: { connected: false },
    repoName: projectName(),
    engineRunning: true,
    feishuUrl: '',
    autoToday: engine.getAutoStatus().today,
    costToday: engine.getAutoStatus().costToday,
    reloaded: false,
  }
}

export function saveSettings(next: AppSettings, opts: { jenkinsToken?: string; clearJenkinsToken?: boolean }) {
  if (next.pollSeconds < 1) throw new Error('同步间隔不能少于 1 秒')
  if (next.autoDailyLimit < 0) throw new Error('每天最多自动处理的个数不能是负数(0 表示不限制)')
  if (next.autoDailyBudget < 0) throw new Error('每天最多花费不能是负数(0 表示不限制)')
  settings = { ...next }
  engine.setAutoProcess(next.autoProcess)
  engine.setAutoDailyLimit(next.autoDailyLimit)
  engine.setAutoDailyBudget(next.autoDailyBudget)
  engine.setAskCreator(next.askCreator)
  if (opts.clearJenkinsToken) hasJenkinsToken = false
  else if (opts.jenkinsToken) hasJenkinsToken = true
  return setupState()
}

export function resetSetup() {
  settings = { ...defaults }
  engine.setAutoProcess(defaults.autoProcess)
  engine.setAutoDailyLimit(defaults.autoDailyLimit)
  engine.setAutoDailyBudget(defaults.autoDailyBudget)
  engine.setAskCreator(defaults.askCreator)
  hasJenkinsToken = false
}

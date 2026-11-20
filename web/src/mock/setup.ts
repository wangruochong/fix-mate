import type { AppSettings, SetupState } from '@/types/settings'

/** 假接口里的设置状态:全部检查通过、已经就绪,用来让界面开发和测试不依赖真实环境。 */
const defaults: AppSettings = {
  repoRemote: 'git@git.example.com:mbo/mbo-android.git',
  repoDir: '~/.fixmate/repo',
  mainBranch: 'main',
  fixer: 'fake',
  claudeModel: '',
  claudeAssessBudget: 0.5,
  claudeFixBudget: 3,
  claudeTimeout: 1200,
  pollSeconds: 60,
  jenkinsUrl: 'https://jenkins.mbo.local',
  jenkinsJob: 'android-ota',
  jenkinsUser: 'ci-bot',
  notifyNewDefect: true,
  notifyListDone: true,
}

let settings: AppSettings = { ...defaults }
let hasJenkinsToken = false

const ok = (detail: string) => ({ status: 'ok' as const, detail })

export function setupState(): SetupState {
  return {
    ready: true,
    mode: 'dev',
    checks: {
      git: ok('王若冲 <me@example.com>'),
      claude: ok('已登录'),
      repo: ok('mbo-android · main · 工作区干净'),
      feishu: { status: 'not_connected', detail: '尚未接入' },
      jenkins: { status: 'not_connected', detail: '尚未接入' },
    },
    settings,
    hasJenkinsToken,
    sync: { connected: false },
    repoName: 'mbo-android',
    engineRunning: true,
  }
}

export function saveSettings(next: AppSettings, opts: { jenkinsToken?: string; clearJenkinsToken?: boolean }) {
  if (next.pollSeconds < 1) throw new Error('同步间隔不能少于 1 秒')
  settings = { ...next }
  if (opts.clearJenkinsToken) hasJenkinsToken = false
  else if (opts.jenkinsToken) hasJenkinsToken = true
  return setupState()
}

export function cloneRepo(remote: string, branch: string) {
  settings = { ...settings, repoRemote: remote, mainBranch: branch, repoDir: '~/.fixmate/repo' }
  return setupState()
}

export function resetSetup() {
  settings = { ...defaults }
  hasJenkinsToken = false
}

import type { GitProject, JenkinsProject, SetupState } from '@/types/settings'

/** 只有开发演示和显式使用遗留单仓库的开发环境展示旧设置。 */
export const usesLegacyWorkspace = (setup: SetupState) =>
  setup.mode === 'dev' && !setup.settings.projects?.length && !!(setup.repoName || setup.settings.projectDir)

export const workspaceBranch = (setup: SetupState | undefined) => setup && usesLegacyWorkspace(setup) ? setup.settings.mainBranch : ''

export const trimGitProject = (p: GitProject): GitProject => ({
  ...p,
  name: p.name.trim(),
  projectDir: p.projectDir.trim(),
  mainBranch: p.mainBranch.trim(),
})

export const isCompleteGitProject = (p: GitProject) => !!(p.name && p.projectDir && p.mainBranch)

export const gitProjectChanged = (p: GitProject, saved: GitProject) =>
  p.name !== saved.name || p.projectDir !== saved.projectDir || p.mainBranch !== saved.mainBranch

/**
 * 设置页自动保存时,Jenkins 项目列表里「哪些行可以存」。
 *
 * 后端要求每个项目都有项目标识和 job 名称。用户点「添加项目」后新行是空的,
 * 这时如果就保存,后端会拒绝整个设置。所以空行只留在页面上,等标识和 job 都填了才一起保存;
 * 在此之前,已经完整的其它项目照常保存(用户改别的行不能被一个没填完的新行卡住)。
 */
export const isCompleteProject = (p: JenkinsProject) => p.key.trim() !== '' && p.job.trim() !== ''

/** 要保存的项目列表:只含完整的行,顺序不变。 */
export const savableProjects = (rows: JenkinsProject[]) => rows.filter(isCompleteProject)

/** 状态请求返回的是一次新对象;Jenkins 项目没实际变化时不应用它,以免清掉正在填写的行。 */
export function sameJenkinsProjects(a: JenkinsProject[], b: JenkinsProject[]) {
  return a.length === b.length && a.every((p, i) => p.key === b[i].key && p.job === b[i].job && p.commitParam === b[i].commitParam)
}

/** 页面上的行和已保存的列表是否一致(忽略还没填完、不会被保存的行)。用来判断失焦时要不要真的发请求。 */
export const projectsChanged = (rows: JenkinsProject[], saved: JenkinsProject[]) => !sameJenkinsProjects(savableProjects(rows), saved)

import type { JenkinsProject } from '@/types/settings'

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

/** 页面上的行和已保存的列表是否一致(忽略还没填完、不会被保存的行)。用来判断失焦时要不要真的发请求。 */
export function projectsChanged(rows: JenkinsProject[], saved: JenkinsProject[]): boolean {
  const next = savableProjects(rows)
  if (next.length !== saved.length) return true
  return next.some((p, i) => p.key !== saved[i].key || p.job !== saved[i].job || p.commitParam !== saved[i].commitParam)
}

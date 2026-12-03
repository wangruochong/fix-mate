import { describe, expect, it } from 'vitest'
import { isCompleteProject, projectsChanged, savableProjects } from './settings'

const row = (key: string, job: string, commitParam = 'COMMIT') => ({ key, job, commitParam })

describe('Jenkins 项目的自动保存', () => {
  it('只有标识和 job 都填了才算完整', () => {
    expect(isCompleteProject(row('TP1', 'Tripeaks1_OTA'))).toBe(true)
    expect(isCompleteProject(row('TP1', ''))).toBe(false)
    expect(isCompleteProject(row('', 'Tripeaks1_OTA'))).toBe(false)
    expect(isCompleteProject(row('  ', '  '))).toBe(false) // 只有空白也不算
  })
  it('提交号参数留空是允许的(job 没有这个参数时不传)', () => {
    expect(isCompleteProject(row('TP1', 'Tripeaks1_OTA', ''))).toBe(true)
  })
  it('保存时去掉没填完的行,别的行照常保存', () => {
    const rows = [row('TP1', 'a'), row('', ''), row('TP4', 'b')]
    expect(savableProjects(rows)).toEqual([row('TP1', 'a'), row('TP4', 'b')])
  })
  it('点「添加项目」产生的空行不算变化,失焦时不会发请求', () => {
    const saved = [row('TP1', 'a')]
    expect(projectsChanged([row('TP1', 'a'), row('', '', 'COMMIT')], saved)).toBe(false)
  })
  it('空行填完后才算变化', () => {
    const saved = [row('TP1', 'a')]
    expect(projectsChanged([row('TP1', 'a'), row('TP4', '')], saved)).toBe(false) // 还差 job
    expect(projectsChanged([row('TP1', 'a'), row('TP4', 'b')], saved)).toBe(true)
  })
  it('改了已有行的内容、删除行都算变化', () => {
    const saved = [row('TP1', 'a'), row('TP4', 'b')]
    expect(projectsChanged([row('TP1', 'a2'), row('TP4', 'b')], saved)).toBe(true)
    expect(projectsChanged([row('TP1', 'a')], saved)).toBe(true)
    expect(projectsChanged(saved, saved)).toBe(false)
  })
})

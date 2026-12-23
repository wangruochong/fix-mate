import { describe, expect, it } from 'vitest'
import type { Defect } from '@/types/defect'
import { defectProject, matchesProject, continueLabel, handOffNote, needsReprocess, searchDefects, stateLabel } from './defect'

const d = (id: string, title: string): Defect => ({
  id, title, type: 'Bug', priority: 'Major', requirement: 'r', version: 'v', reporter: 'x',
  createdAt: '2026-11-01T00:00:00Z', description: '', state: 'queued', notes: [],
})
const ds = [d('BUG-2481', '登录页点击「忘记密码」无响应'), d('BUG-2462', '登录失败时提示信息不准确'), d('SUG-1120', '希望设置页支持深色模式手动切换')]

describe('searchDefects', () => {
  it('空关键词没有结果', () => expect(searchDefects(ds, '  ')).toEqual([]))
  it('标题包含关键词', () => expect(searchDefects(ds, '登录').map((x) => x.id)).toEqual(['BUG-2481', 'BUG-2462']))
  it('编号也能搜,不分大小写', () => expect(searchDefects(ds, 'sug-11').map((x) => x.id)).toEqual(['SUG-1120']))
  it('包含的排在前面,模糊匹配(字符按顺序出现)的追加在后面', () => {
    expect(searchDefects(ds, '登录提示').map((x) => x.id)).toEqual(['BUG-2462']) // 「登录」…「提示」按顺序出现
    expect(searchDefects(ds, '设深').map((x) => x.id)).toEqual(['SUG-1120'])
  })
  it('没有匹配返回空', () => expect(searchDefects(ds, 'zzzz')).toEqual([]))
})

describe('stateLabel:已暂停按原因拆开显示', () => {
  const paused = (pause: Defect['pause']) => ({ state: 'paused' as const, pause })
  it('给置顶/立即处理的缺陷让位:让位中(系统自动恢复)', () => {
    expect(stateLabel(paused({ cause: 'preempted', at: '' }))).toBe('让位中')
  })
  it('转给你:按原因显示处理出错或信息不足', () => {
    expect(stateLabel(paused({ cause: 'user', reason: 'error', at: '' }))).toBe('处理出错')
    expect(stateLabel(paused({ cause: 'user', reason: 'needs_info', at: '' }))).toBe('信息不足')
  })
  it('没有原因的旧数据按处理出错显示', () => {
    expect(stateLabel(paused({ cause: 'user', at: '' }))).toBe('处理出错')
    expect(stateLabel({ state: 'paused' })).toBe('处理出错')
  })
  it('不是已暂停的缺陷用普通的状态名', () => {
    expect(stateLabel({ state: 'queued' })).toBe('排队中')
    expect(stateLabel({ state: 'waiting_reply' })).toBe('等对方回复')
  })
  it('继续按钮:信息不足是「已补充好,继续」,出错是「重试」', () => {
    expect(continueLabel({ pause: { cause: 'user', reason: 'needs_info', at: '' } })).toBe('已补充好,继续')
    expect(continueLabel({ pause: { cause: 'user', reason: 'error', at: '' } })).toBe('重试')
    expect(continueLabel({})).toBe('重试')
  })
})

describe('转给你的原因:AI 判断不是代码问题、没法处理', () => {
  const user = (reason: 'not_code' | 'blocked' | 'needs_info' | 'error', note?: string) => ({ cause: 'user' as const, reason, at: '', note })
  it('显示名和下一步按钮', () => {
    expect(stateLabel({ state: 'paused', pause: user('not_code') })).toBe('需要你判断')
    expect(stateLabel({ state: 'paused', pause: user('blocked') })).toBe('无法处理')
    expect(continueLabel({ pause: user('not_code') })).toBe('重新处理')
  })
  it('这两种要重新处理(重读飞书、重新判断),不是继续', () => {
    expect(needsReprocess({ pause: user('not_code') })).toBe(true)
    expect(needsReprocess({ pause: user('blocked') })).toBe(true)
    expect(needsReprocess({ pause: user('needs_info') })).toBe(false)
    expect(needsReprocess({ pause: user('error') })).toBe(false)
  })
  it('原因永远不为空:旧数据没写时给兜底说明', () => {
    expect(handOffNote({ pause: user('not_code', '建议类,没有确定的代码目标') })).toBe('建议类,没有确定的代码目标')
    expect(handOffNote({ pause: user('error') })).toContain('没有留下具体原因')
    expect(handOffNote({ pause: user('error', '  ') })).toContain('没有留下具体原因')
  })
})

describe('缺陷项目标签和筛选', () => {
  it('优先按绑定项目筛选,没有绑定时仍显示飞书项目', () => {
    expect(defectProject({ targetProject: 'TP1', project: 'TP4' })).toBe('TP1')
    expect(defectProject({ project: 'TP4' })).toBe('TP4')
    expect(matchesProject({ targetProject: 'TP1', project: 'TP4' }, 'TP1')).toBe(true)
    expect(matchesProject({ targetProject: 'TP1', project: 'TP4' }, 'TP4')).toBe(false)
  })
  it('「全部项目」和「未标明项目」是不同的筛选', () => {
    expect(matchesProject({}, '')).toBe(true)
    expect(matchesProject({ project: 'TP4' }, '')).toBe(false)
    expect(matchesProject({ project: 'TP4' }, null)).toBe(true)
  })
})

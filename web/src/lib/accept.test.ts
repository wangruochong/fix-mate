import { describe, expect, it } from 'vitest'
import { ACCEPT_STEP_NAMES, ACCEPT_STEP_SHORT, acceptBadgeText, acceptStepText, acceptSteps, cleanPrefix, commitMessage, isReleaseLocked, releaseTarget } from './accept'

describe('接受流程文案', () => {
  it('共 7 步', () => expect(acceptSteps('fixmate/BUG-1')).toHaveLength(7))
  it('将修复合入并推送到这个项目的主分支,不是固定的 main', () => {
    expect(acceptSteps('fixmate/BUG-1', 'release/weekly')[0]).toEqual(['切换到主分支 ', { code: 'release/weekly' }])
    expect(acceptStepText('b', 3, 3, undefined, 'release/weekly')).toEqual(['push 到 ', { code: 'origin/release/weekly' }])
    expect(acceptSteps('b', '')[3]).toEqual(['push 到远端主分支'])
  })
  it('第 5 步完成前不显示版本号', () => {
    expect(acceptStepText('b', 4, 4, '3.8.0.2417')).toEqual(['Jenkins 打 OTA 包(预计约 1 分钟)'])
  })
  it('第 5 步完成后显示 OTA 版本号', () => {
    expect(acceptStepText('b', 4, 5, '3.8.0.2417')).toEqual(['OTA 已完成,版本号 ', { code: '3.8.0.2417' }])
  })
  it('第 7 步完成后显示评论内容', () => {
    expect(acceptStepText('b', 6, 7, '3.8.0.2417')).toEqual(['已评论 ', { code: '#3.8.0.2417' }])
  })
  it('其它步骤沿用原文案', () => {
    expect(acceptStepText('fixmate/BUG-1', 1, 0)).toEqual(['cherry-pick ', { code: 'fixmate/BUG-1' }, ' 上的提交'])
  })
})

describe('提交信息', () => {
  it('没有前缀时是 [缺陷编号]标题', () => {
    expect(commitMessage('BUG-1', '活动入口不显示红点')).toBe('[BUG-1]活动入口不显示红点')
    expect(commitMessage('BUG-1', '活动入口不显示红点', '   ')).toBe('[BUG-1]活动入口不显示红点')
  })
  it('有前缀时是 [前缀][缺陷编号]标题', () => {
    expect(commitMessage('BUG-1', '活动入口不显示红点', 'pepper_path')).toBe('[pepper_path][BUG-1]活动入口不显示红点')
  })
  it('前缀里的方括号和换行会被去掉,不能伪造格式或多行', () => {
    expect(cleanPrefix('a]\n[b')).toBe('a b')
    expect(commitMessage('BUG-1', '标题\n第二行', '[x]')).toBe('[x][BUG-1]标题 第二行')
  })
})

describe('acceptBadgeText', () => {
  it('显示当前步骤的短名字和进度', () => {
    expect(acceptBadgeText(0)).toBe('切主分支 1/7')
    expect(acceptBadgeText(3)).toBe('推送远端 4/7')
    expect(acceptBadgeText(6)).toBe('飞书评论 7/7')
  })
  it('短名字和完整步骤一一对应', () => {
    expect(ACCEPT_STEP_SHORT).toHaveLength(ACCEPT_STEP_NAMES.length)
  })
  it('步骤超出范围时只显示序号', () => {
    expect(acceptBadgeText(9)).toBe('10/7')
  })
})

describe('发布目标和已开始发布的记录', () => {
  it('请求使用后端目标和修复提交,不混用临时分支或全局主分支', () => {
    const fix = { confidence: 100, branch: 'fixmate/a', commit: 'abc123', judge: '', summary: [], conclusion: [], files: [], conflicts: [], checks: [] }
    expect(releaseTarget({ targetProject: 'TP1', targetBranch: 'release/weekly', targetJob: 'app/ota', fix })).toEqual({
      targetProject: 'TP1', targetBranch: 'release/weekly', targetJob: 'app/ota', fixCommit: 'abc123',
    })
    expect(JSON.stringify(releaseTarget({}))).toBe('{}')
  })
  it('优先用后端的锁定状态,兼容演示数据的步骤判定', () => {
    const earlyError = { step: 1, message: '', files: [] }
    const lateError = { ...earlyError, step: 4 }
    expect(isReleaseLocked({ acceptError: earlyError, releaseLocked: true })).toBe(true)
    expect(isReleaseLocked({ acceptError: lateError, releaseLocked: false })).toBe(false)
    expect(isReleaseLocked({ acceptError: lateError })).toBe(true)
  })
})

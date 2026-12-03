import { describe, expect, it } from 'vitest'
import { appName, feishuDefectUrl, isAppPath } from './format'

describe('应用的显示名', () => {
  it('.app 路径显示成不带后缀的名字', () => {
    expect(appName('/Applications/Fork.app')).toBe('Fork')
    expect(appName('/Applications/Sublime Merge.app/')).toBe('Sublime Merge')
    expect(appName('/Users/me/Applications/Beyond Compare.APP')).toBe('Beyond Compare')
  })
  it('旧设置里手填的应用名原样显示', () => {
    expect(appName('Fork')).toBe('Fork')
  })
  it('空的或只有斜杠时不会显示成空白', () => {
    expect(appName('/')).toBe('/')
  })
})

describe('是不是 .app 路径', () => {
  it('完整的 .app 路径才有图标可读', () => {
    expect(isAppPath('/Applications/Fork.app')).toBe(true)
    expect(isAppPath('/Applications/Sublime Merge.app/')).toBe(true)
  })
  it('手填的应用名、空值和别的路径不是', () => {
    expect(isAppPath('Fork')).toBe(false)
    expect(isAppPath('')).toBe(false)
    expect(isAppPath('/etc/passwd')).toBe(false)
  })
})

describe('缺陷在飞书里的地址', () => {
  const base = 'https://project.feishu.cn/tp000'
  it('用飞书的缺陷类型和纯数字编号拼出详情页', () => {
    expect(feishuDefectUrl(base, 'BUG-7192328198')).toBe('https://project.feishu.cn/tp000/issue/detail/7192328198')
  })
  it('网址前缀末尾有斜杠也不会拼出两个', () => {
    expect(feishuDefectUrl(`${base}/`, 'BUG-1')).toBe('https://project.feishu.cn/tp000/issue/detail/1')
  })
  it('还没连上飞书(没有网址前缀)时没有地址', () => {
    expect(feishuDefectUrl('', 'BUG-7192328198')).toBeNull()
  })
  it('不是从飞书导入的缺陷没有对应页面', () => {
    expect(feishuDefectUrl(base, 'BUG-2481abc')).toBeNull() // 编号不是纯数字
    expect(feishuDefectUrl(base, 'SUG-1120')).toBeNull() // 演示数据里的别的前缀
    expect(feishuDefectUrl(base, '')).toBeNull()
  })
})

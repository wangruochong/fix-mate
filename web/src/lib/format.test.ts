import { describe, expect, it } from 'vitest'
import { appName, isAppPath } from './format'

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

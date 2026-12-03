import { describe, expect, it } from 'vitest'
import { appName } from './format'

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

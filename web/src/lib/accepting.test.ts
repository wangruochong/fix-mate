import { describe, expect, it } from 'vitest'
import { acceptingOf } from './accepting'

describe('acceptingOf', () => {
  it('没有实时进度时用后端给的 accepting(刷新页面后)', () => {
    expect(acceptingOf({ accepting: { step: 3 } })).toEqual({ step: 3, ota: undefined })
    expect(acceptingOf({})).toBeNull()
  })
  it('有实时进度时以它为准', () => {
    expect(acceptingOf({ accepting: { step: 1 } }, { step: 4, ota: '226451' })).toEqual({ step: 4, ota: '226451' })
  })
  it('接受前阶段正在做的事带着 note,七步开始后没有', () => {
    expect(acceptingOf({}, { step: 0, note: 'AI 正在最新代码上核对方案…' })).toEqual({ step: 0, ota: undefined, note: 'AI 正在最新代码上核对方案…' })
    expect(acceptingOf({ accepting: { step: 0, note: '正在取最新代码…' } })).toEqual({ step: 0, note: '正在取最新代码…' })
  })
  it('失败或已完成的不算接受中', () => {
    expect(acceptingOf({ accepting: { step: 1 } }, { step: 4, error: '出错了' })).toBeNull()
    expect(acceptingOf({}, { step: 7 })).toBeNull()
  })
})

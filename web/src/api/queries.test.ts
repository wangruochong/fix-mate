import { describe, expect, it } from 'vitest'
import { ApiError } from './client'
import { isStarting } from './queries'

describe('引擎重新装配期间的 503', () => {
  it('503 是「正在应用新设置」,不是出错', () => {
    expect(isStarting(new ApiError(503, '请先完成首次设置(或者设置正在应用中,请稍后重试)。'))).toBe(true)
  })
  it('别的错误仍然是错误,真的连不上服务时要显示错误页', () => {
    expect(isStarting(new ApiError(500, '内部错误'))).toBe(false)
    expect(isStarting(new ApiError(404, '缺陷不存在'))).toBe(false)
    expect(isStarting(new TypeError('Failed to fetch'))).toBe(false)
    expect(isStarting(null)).toBe(false)
  })
})

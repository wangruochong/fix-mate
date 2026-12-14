import { describe, expect, it } from 'vitest'
import { presenceReport } from './presence'

const front = { visible: true, focused: true }
const elsewhere = { visible: true, focused: false } // 标签页开着,但人在别的应用里

describe('presenceReport', () => {
  it('窗口可见且有焦点才算在前台', () => {
    expect(presenceReport(front, 'granted', true).foreground).toBe(true)
    expect(presenceReport(elsewhere, 'granted', true).foreground).toBe(false)
    expect(presenceReport({ visible: false, focused: true }, 'granted', true).foreground).toBe(false)
  })
  it('只有浏览器已授权、设置里也开着系统通知,才报告「浏览器能发通知」', () => {
    expect(presenceReport(elsewhere, 'granted', true).browserNotify).toBe(true)
    expect(presenceReport(elsewhere, 'default', true).browserNotify).toBe(false) // 从没被请求授权:用户的真实情况
    expect(presenceReport(elsewhere, 'denied', true).browserNotify).toBe(false)
    expect(presenceReport(elsewhere, 'unsupported', true).browserNotify).toBe(false)
    expect(presenceReport(elsewhere, 'granted', false).browserNotify).toBe(false)
  })
})

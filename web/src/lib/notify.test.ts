import { describe, expect, it } from 'vitest'
import type { ServerEvent, SystemNotifyKind } from '@/types/events'
import { defectFromUrl, shouldSystemNotify } from './notify'

type ToastEvent = Extract<ServerEvent, { type: 'toast' }>
const ev = (system?: SystemNotifyKind, extra: Partial<ToastEvent> = {}): ToastEvent => ({
  type: 'toast', title: 't', body: 'b', kind: 'new', defectId: 'BUG-1', quiet: false, system, ...extra,
})
const on = { systemNotify: true, notifyNewDefect: true }
const background = { visible: false, focused: false }

describe('shouldSystemNotify', () => {
  it('窗口不在前台时,方案就绪、转给你、对方已回复都发', () => {
    for (const k of ['ready', 'needs_you', 'replied'] as const) expect(shouldSystemNotify(ev(k), on, background)).toBe(true)
  })
  it('窗口在前台(可见且有焦点)时不发,应用里已经有提示了', () => {
    expect(shouldSystemNotify(ev('ready'), on, { visible: true, focused: true })).toBe(false)
  })
  it('可见但没有焦点(在别的应用里)、或标签页在后台,都算不在前台', () => {
    expect(shouldSystemNotify(ev('ready'), on, { visible: true, focused: false })).toBe(true)
    expect(shouldSystemNotify(ev('ready'), on, { visible: false, focused: true })).toBe(true)
  })
  it('设置里关了系统通知就不发', () => {
    expect(shouldSystemNotify(ev('ready'), { ...on, systemNotify: false }, background)).toBe(false)
  })
  it('没标类别的提示(操作反馈、置顶等)和安静的提示不发', () => {
    expect(shouldSystemNotify(ev(undefined), on, background)).toBe(false)
    expect(shouldSystemNotify(ev('ready', { quiet: true }), on, background)).toBe(false)
  })
  it('收到新缺陷还要看「收到新缺陷时通知」开关', () => {
    expect(shouldSystemNotify(ev('new_defect'), on, background)).toBe(true)
    expect(shouldSystemNotify(ev('new_defect'), { ...on, notifyNewDefect: false }, background)).toBe(false)
    expect(shouldSystemNotify(ev('ready'), { ...on, notifyNewDefect: false }, background)).toBe(true) // 别的事件不受它影响
  })
})

describe('defectFromUrl', () => {
  it('取出缺陷编号', () => expect(defectFromUrl('?defect=BUG-2481')).toBe('BUG-2481'))
  it('没有参数返回空', () => expect(defectFromUrl('')).toBeNull())
  it('不是缺陷编号的格式不接受,免得被拿来乱塞内容', () => {
    expect(defectFromUrl('?defect=<script>')).toBeNull()
    expect(defectFromUrl('?defect=../x')).toBeNull()
  })
})

import { describe, expect, it } from 'vitest'
import type { Defect } from '@/types/defect'
import { reviewActionFor, reviewPosition } from './review-keys'

const free = { typing: false, dialogOpen: false }

describe('reviewActionFor', () => {
  it('按键对应动作,不分大小写', () => {
    expect(reviewActionFor({ key: 'j' }, free)).toBe('next')
    expect(reviewActionFor({ key: 'K' }, free)).toBe('prev')
    expect(reviewActionFor({ key: 'a' }, free)).toBe('accept')
    expect(reviewActionFor({ key: 'r' }, free)).toBe('reject')
    expect(reviewActionFor({ key: 's' }, free)).toBe('pass')
    expect(reviewActionFor({ key: 'o' }, free)).toBe('openReview')
    expect(reviewActionFor({ key: 'e' }, free)).toBe('openEditor')
    expect(reviewActionFor({ key: 'c' }, free)).toBeNull() // 手动复核已经去掉,C 不再有动作
    expect(reviewActionFor({ key: '?' }, free)).toBe('help')
  })
  it('在输入框里打字、或已经有对话框时不触发', () => {
    expect(reviewActionFor({ key: 'a' }, { typing: true, dialogOpen: false })).toBeNull()
    expect(reviewActionFor({ key: 'a' }, { typing: false, dialogOpen: true })).toBeNull()
  })
  it('按着 ⌘ / Ctrl / Alt 不触发,不和浏览器自己的快捷键冲突', () => {
    expect(reviewActionFor({ key: 'r', metaKey: true }, free)).toBeNull() // ⌘R 是刷新
    expect(reviewActionFor({ key: 'a', ctrlKey: true }, free)).toBeNull()
    expect(reviewActionFor({ key: 'e', altKey: true }, free)).toBeNull()
  })
  it('没有绑定的键返回空', () => {
    expect(reviewActionFor({ key: 'x' }, free)).toBeNull()
    expect(reviewActionFor({ key: 'Enter' }, free)).toBeNull() // 回车不能直接接受
  })
})

describe('reviewPosition', () => {
  const d = (id: string, state: Defect['state']) => ({ id, state })
  const list = [d('a', 'queued'), d('r1', 'review'), d('x', 'accepted'), d('r2', 'review'), d('r3', 'review')]
  it('第几个、一共几个、上一个和下一个(只数待审核的)', () => {
    expect(reviewPosition(list, 'r2')).toEqual({ index: 2, total: 3, prev: 'r1', next: 'r3' })
    expect(reviewPosition(list, 'r1')).toEqual({ index: 1, total: 3, prev: undefined, next: 'r2' })
    expect(reviewPosition(list, 'r3')).toEqual({ index: 3, total: 3, prev: 'r2', next: undefined })
  })
  it('不是待审核的缺陷没有位置', () => {
    expect(reviewPosition(list, 'a')).toBeNull()
    expect(reviewPosition(list, 'nope')).toBeNull()
  })
})

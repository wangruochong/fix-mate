import { describe, expect, it } from 'vitest'
import { afterEach, beforeEach, vi } from 'vitest'
import { appName, atLeast, feishuDefectUrl, formatCost, isAppPath, sourceMediaText } from './format'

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

describe('至少等一段时间(点击后的转圈不能一闪而过)', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('任务很快完成时,也要等满最短时间才返回', async () => {
    let done = false
    const p = atLeast(Promise.resolve('ok'), 600).then((v) => ((done = true), v))
    await vi.advanceTimersByTimeAsync(300)
    expect(done).toBe(false) // 任务早就完成了,但还没到 600ms
    await vi.advanceTimersByTimeAsync(300)
    expect(await p).toBe('ok')
  })
  it('任务比最短时间还慢时,不会再额外多等', async () => {
    let done = false
    const slow = new Promise<string>((resolve) => setTimeout(() => resolve('slow'), 1000))
    const p = atLeast(slow, 600).then((v) => ((done = true), v))
    await vi.advanceTimersByTimeAsync(999)
    expect(done).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(await p).toBe('slow')
  })
  it('任务失败时立刻抛出,不再等,用户要尽快看到错误', async () => {
    const p = atLeast(Promise.reject(new Error('找不到应用')), 600)
    const caught = p.catch((e: Error) => e.message)
    await vi.advanceTimersByTimeAsync(0)
    expect(await caught).toBe('找不到应用')
  })
})

describe('formatCost', () => {
  it('显示成美元,保留两位', () => {
    expect(formatCost(0.42)).toBe('$0.42')
    expect(formatCost(3)).toBe('$3.00')
    expect(formatCost(0)).toBe('$0.00')
  })
  it('不到一分钱显示 <$0.01', () => expect(formatCost(0.003)).toBe('<$0.01'))
})

describe('飞书里的图片和视频的说明', () => {
  const none = { images: 0, videos: [], others: [], failed: 0, skipped: 0 }
  it('什么都没有就不显示', () => {
    expect(sourceMediaText(undefined)).toBeNull()
    expect(sourceMediaText(none)).toBeNull()
    expect(sourceMediaText({ ...none, others: ['a.zip'] })).toBeNull()
  })
  it('图片:已获取，供 AI 参考', () => {
    expect(sourceMediaText({ ...none, images: 3 })).toBe('飞书里有 3 张图片(已获取，供 AI 参考)')
  })
  it('视频:点名,并提醒在补充信息里写几句', () => {
    expect(sourceMediaText({ ...none, images: 3, videos: ['IMG_8460.MP4'] })).toBe(
      '飞书里有 3 张图片(已获取，供 AI 参考)、1 个视频 IMG_8460.MP4(AI 无法查看,需要时请在「补充信息」里写几句)',
    )
  })
  it('下载失败和超限各补一句,为 0 的部分省略', () => {
    expect(sourceMediaText({ ...none, images: 1, failed: 2, skipped: 4 })).toBe(
      '飞书里有 1 张图片(已获取，供 AI 参考)。2 张下载失败。已有 4 张超出数量上限未读取',
    )
    expect(sourceMediaText({ ...none, failed: 2 })).toBe('飞书里的图片:2 张下载失败')
  })
})

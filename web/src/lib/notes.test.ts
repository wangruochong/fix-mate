import { describe, expect, it } from 'vitest'
import { imagesFromClipboard, MAX_IMAGE_BYTES, MAX_NOTE_IMAGES, pastedName, validateFiles } from './notes'

const png = (name = 'a.png', size = 100) => ({ type: 'image/png', size, name })

describe('校验要添加的图片', () => {
  it('合格的图片全部通过', () => {
    const r = validateFiles([], [png('a.png'), { type: 'image/webp', size: 1, name: 'b.webp' }])
    expect(r.accepted).toHaveLength(2)
    expect(r.errors).toEqual([])
  })
  it('不是支持的图片类型,说明原因', () => {
    const r = validateFiles([], [{ type: 'application/pdf', size: 1, name: 'x.pdf' }])
    expect(r.accepted).toEqual([])
    expect(r.errors[0]).toContain('x.pdf')
  })
  it('超过 5MB 的不收,刚好 5MB 的收', () => {
    expect(validateFiles([], [png('big.png', MAX_IMAGE_BYTES + 1)]).errors[0]).toContain('5MB')
    expect(validateFiles([], [png('ok.png', MAX_IMAGE_BYTES)]).accepted).toHaveLength(1)
  })
  it('总数连同已选的一起算,超出的不收但不影响前面的', () => {
    const existing = Array.from({ length: MAX_NOTE_IMAGES - 1 }, () => png())
    const r = validateFiles(existing, [png('1.png'), png('2.png')])
    expect(r.accepted.map((f) => f.name)).toEqual(['1.png'])
    expect(r.errors).toHaveLength(1)
  })
})

describe('从剪贴板取图片', () => {
  const item = (kind: string, type: string, file: File | null) => ({ kind, type, getAsFile: () => file })
  it('只取图片文件,文字和其它文件不取', () => {
    const img = { name: 'image.png' } as File
    const got = imagesFromClipboard([item('string', 'text/plain', null), item('file', 'application/zip', {} as File), item('file', 'image/png', img)])
    expect(got).toEqual([img])
  })
  it('没有图片时是空数组', () => {
    expect(imagesFromClipboard([item('string', 'text/plain', null)])).toEqual([])
  })
})

describe('粘贴截图的默认文件名', () => {
  it('按时间和类型命名', () => {
    expect(pastedName('image/png', new Date(2026, 0, 2, 3, 4, 5))).toBe('截图 03:04:05.png')
    expect(pastedName('image/jpeg', new Date(2026, 0, 2, 13, 14, 15))).toBe('截图 13:14:15.jpg')
  })
})

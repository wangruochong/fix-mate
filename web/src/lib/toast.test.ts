import { describe, expect, it } from 'vitest'

// 读出所有源码文本(Vite 在构建时展开,不需要 Node 的文件接口)
const files = import.meta.glob(['/src/**/*.ts', '/src/**/*.tsx', '!/src/**/*.test.ts'], {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>

describe('界面提示', () => {
  it('不直接调用 sonner 的 toast:Toaster 是 unstyled 的,直接调用得到的是没有任何样式的文字,会叠在页面上', () => {
    const allowed = ['lib/toast.tsx', 'components/ui/sonner.tsx']
    const offenders = Object.entries(files)
      .filter(([path]) => !allowed.some((ok) => path.endsWith(ok)))
      .filter(([, text]) => /from ['"]sonner['"]/.test(text))
      .map(([path]) => path)
    expect(offenders, '请改用 `@/lib/toast` 的 notify.success / notify.error').toEqual([])
  })
  it('确实读到了源码(防止上面的检查因为读不到文件而空转)', () => {
    expect(Object.keys(files).length).toBeGreaterThan(30)
    expect(Object.keys(files).some((p) => p.endsWith('lib/toast.tsx'))).toBe(true)
  })
})

import { useLayoutEffect, useRef, type RefObject } from 'react'

/**
 * 列表顺序变化时的动画,让用户注意到「置顶、立即处理」改变了处理顺序。
 *
 * 容器里每个要参与动画的行带 `data-flip="<id>"`。顺序(ids)变化后:每一行从旧位置滑到新位置(FLIP);
 * 其中位置变化超过一行的(被置顶、被插队的那几行,而不是被顺带挤开一行的)再闪一下高亮。
 * 第一次显示、新出现的行、没有顺序变化的重绘都不动。系统设置了「减少动态效果」时不动。
 */
export function useReorderAnimation(containerRef: RefObject<HTMLElement | null>, ids: string[]) {
  const prev = useRef<{ top: Map<string, number>; index: Map<string, number> } | null>(null)
  const key = ids.join('|')

  useLayoutEffect(() => {
    const el = containerRef.current
    if (!el) return
    const base = el.getBoundingClientRect().top // 相对容器量位置,页面滚动不影响
    const top = new Map<string, number>()
    const index = new Map(ids.map((id, i) => [id, i]))
    const rows = [...el.querySelectorAll<HTMLElement>('[data-flip]')]
    for (const row of rows) top.set(row.dataset.flip!, row.getBoundingClientRect().top - base)

    const last = prev.current
    prev.current = { top, index }
    if (!last || typeof rows[0]?.animate !== 'function') return
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return

    for (const row of rows) {
      const id = row.dataset.flip!
      const before = last.top.get(id)
      const now = top.get(id)
      if (before === undefined || now === undefined) continue
      if (Math.abs(before - now) >= 1) {
        row.animate([{ transform: `translateY(${before - now}px)` }, { transform: 'none' }], { duration: 380, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' })
      }
      const moved = Math.abs((last.index.get(id) ?? 0) - (index.get(id) ?? 0))
      if (moved > 1) {
        row.animate(
          [{ boxShadow: '0 0 0 2px var(--primary)', backgroundColor: 'var(--primary-soft)' }, { boxShadow: '0 0 0 0 transparent' }],
          { duration: 1400, easing: 'ease-out' },
        )
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key])
}

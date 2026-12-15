import { cn } from 'cn'
import type { LucideIcon } from 'lucide-react'

export interface GroupNavItem {
  /** 分组标题所在元素的 id */
  id: string
  label: string
  count: number
  /** 导航项前面的图标 */
  icon?: LucideIcon
}

/**
 * 缺陷页的分组导航:列出各个分组和数量,点一个就把列表滚动到那个分组的标题。
 * 没有缺陷的分组灰着、点不了(位置不变,免得导航跟着数据跳)。当前滚动到的分组高亮。
 * 竖排用在宽屏(挂在内容列左边的空白处),横排(一排小标签)用在放不下竖排的窄窗口。
 */
export function GroupNav({ items, active, onSelect, horizontal = false, className }: { items: GroupNavItem[]; active?: string; onSelect: (id: string) => void; horizontal?: boolean; className?: string }) {
  return (
    <nav aria-label="分组导航" className={cn('flex gap-0.5', horizontal ? 'flex-row flex-wrap gap-1.5' : 'flex-col', className)}>
      {items.map((it) => (
        <button
          type="button"
          key={it.id}
          disabled={it.count === 0}
          aria-current={active === it.id ? 'true' : undefined}
          onClick={() => onSelect(it.id)}
          className={cn(
            'flex items-center justify-between gap-2 text-[13px] text-muted-foreground transition-colors hover:bg-subtle hover:text-foreground disabled:pointer-events-none disabled:opacity-40',
            horizontal ? 'rounded-full border bg-card px-3 py-1' : 'rounded-md border-l-2 border-transparent px-2.5 py-1.5 text-left',
            active === it.id && (horizontal ? 'border-primary bg-primary-soft font-medium text-primary-text hover:bg-primary-soft hover:text-primary-text' : 'border-primary bg-primary-soft font-medium text-primary-text hover:bg-primary-soft hover:text-primary-text'),
          )}
        >
          <span className="flex min-w-0 items-center gap-2">
            {it.icon && <it.icon className="size-4 flex-none" />}
            <span className="truncate">{it.label}</span>
          </span>
          <span className={cn('font-mono text-xs', active === it.id && 'rounded-full bg-primary px-1.5 py-px text-white')}>{it.count}</span>
        </button>
      ))}
    </nav>
  )
}

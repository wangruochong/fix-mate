import { Search } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { cn } from 'cn'
import { PriorityDot, ProjectTag, StateBadge } from '@/components/common/defect-bits'
import { searchDefects } from '@/lib/defect'
import type { Defect } from '@/types/defect'

const MAX_RESULTS = 8

/**
 * 缺陷页的搜索框:在传入的缺陷(当前列表,已按清单和项目筛选)里按编号或标题模糊匹配,
 * 弹出匹配的缺陷;选中一个后交给 onPick(缺陷页负责滚动并高亮)。
 * 键盘:「/」或 ⌘K 聚焦,↑↓ 选择,回车确认,Esc 关闭。
 */
export function DefectSearch({ defects, onPick, className }: { defects: Defect[]; onPick: (id: string) => void; className?: string }) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  const all = useMemo(() => searchDefects(defects, query), [defects, query])
  const results = all.slice(0, MAX_RESULTS)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable
      if ((e.key.toLowerCase() === 'k' && (e.metaKey || e.ctrlKey)) || (e.key === '/' && !typing)) {
        e.preventDefault()
        input.current?.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const pick = (d: Defect) => {
    setOpen(false)
    setQuery('')
    input.current?.blur()
    onPick(d.id)
  }
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      setOpen(false)
      input.current?.blur()
    } else if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActive((a) => Math.min(a + 1, results.length - 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActive((a) => Math.max(a - 1, 0))
    } else if (e.key === 'Enter' && results[active]) {
      e.preventDefault()
      pick(results[active])
    }
  }
  const showPanel = open && query.trim() !== ''

  return (
    <div className={cn('relative', className)}>
      <label className="flex h-9 items-center gap-2 rounded-lg border bg-card px-3 text-faint focus-within:border-primary focus-within:ring-3 focus-within:ring-primary-soft">
        <Search className="size-4 flex-none" />
        <input
          ref={input}
          role="combobox"
          aria-expanded={showPanel}
          aria-controls="defect-search-results"
          aria-label="搜索缺陷"
          value={query}
          placeholder="搜索缺陷(编号或标题)"
          onChange={(e) => {
            setQuery(e.target.value)
            setActive(0)
            setOpen(true)
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setOpen(false)}
          onKeyDown={onKeyDown}
          className="min-w-0 flex-1 bg-transparent text-[13px] text-foreground outline-none placeholder:text-faint"
        />
        {!query && (
          <kbd title="按 / 聚焦搜索框" className="flex-none rounded border bg-subtle px-1.5 font-mono text-[11px] leading-[18px] text-muted-foreground">
            /
          </kbd>
        )}
      </label>
      {showPanel && (
        // onMouseDown 里阻止默认行为,这样点选项时输入框不会先失焦把面板关掉
        <div id="defect-search-results" role="listbox" aria-label="匹配的缺陷" onMouseDown={(e) => e.preventDefault()} className="absolute top-full left-0 z-30 mt-1.5 w-[460px] max-w-[calc(100vw-120px)] overflow-hidden rounded-lg border bg-popover shadow-pop">
          {results.length === 0 ? (
            <div className="px-4 py-5 text-center text-[13px] text-muted-foreground">没有找到相关缺陷</div>
          ) : (
            <>
              {results.map((d, i) => (
                <button
                  type="button"
                  role="option"
                  aria-selected={i === active}
                  key={d.id}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => pick(d)}
                  className={cn('flex w-full items-center gap-2.5 px-3.5 py-2.5 text-left', i === active && 'bg-primary-soft')}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2 text-xs">
                      <span className="font-mono text-muted-foreground">{d.id}</span>
                      <PriorityDot priority={d.priority} />
                      <ProjectTag defect={d} />
                    </div>
                    <div className="truncate text-[13.5px] font-medium">{d.title}</div>
                  </div>
                  <StateBadge defect={d} />
                </button>
              ))}
              {all.length > results.length && <div className="border-t px-4 py-2 text-xs text-faint">还有 {all.length - results.length} 个匹配,继续输入缩小范围</div>}
            </>
          )}
        </div>
      )}
    </div>
  )
}

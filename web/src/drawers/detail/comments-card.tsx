import { useQuery } from '@tanstack/react-query'
import { ChevronRight, MessagesSquare, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { cn } from 'cn'
import { api } from '@/api/client'
import { Card, CardTitle, Spinner } from '@/components/common/feedback'
import { timeAgo } from '@/lib/format'
import type { FeishuComment, WaitMessage } from '@/types/defect'

/**
 * 飞书评论区里的全部评论:审核时参考 QA 补充的复现步骤、同事的结论,不用再打开飞书。
 * 每次展开时实时从飞书读取(不存库,始终是最新的),所以默认收起,用到才读;等对方回复时默认展开(就是在等这里的回复)。
 * 读不到(没登录、断网)时说明原因;等对方回复时,读不到或飞书上没有评论,就退回显示本机记下的那段对话。
 */
export function CommentsCard({ defectId, defaultOpen = false, fallback }: { defectId: string; defaultOpen?: boolean; fallback?: WaitMessage[] }) {
  const [open, setOpen] = useState(defaultOpen)
  const query = useQuery({
    queryKey: ['comments', defectId],
    queryFn: () => api<FeishuComment[]>(`/defects/${defectId}/comments`),
    enabled: open,
    staleTime: 30_000,
    retry: false,
  })
  const count = query.data?.length
  return (
    <Card>
      <div className="flex items-center gap-2">
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex min-w-0 flex-1 items-center gap-1.5 text-left">
          <ChevronRight className={cn('size-4 flex-none text-faint transition-transform', open && 'rotate-90')} />
          <CardTitle icon={MessagesSquare} sub={open && count !== undefined ? `${count} 条` : '来自飞书,展开时实时读取'}>
            飞书评论
          </CardTitle>
        </button>
        {open && (
          <button type="button" title="重新读取" aria-label="重新读取评论" onClick={() => void query.refetch()} className="text-faint hover:text-foreground">
            <RefreshCw className={cn('size-3.5', query.isFetching && 'animate-spin')} />
          </button>
        )}
      </div>
      {open && (
        <div className="mt-2">
          {query.isPending ? (
            <p className="flex items-center gap-2 text-[13px] text-muted-foreground">
              <Spinner className="size-3.5" />
              正在从飞书读取评论…
            </p>
          ) : query.isError ? (
            <>
              <p className="text-[13px] text-danger">{query.error.message}</p>
              {fallback && fallback.length > 0 && <Thread items={fallback.map((m) => ({ author: m.name, at: m.at, text: m.text, own: m.who === 'ai' }))} />}
            </>
          ) : count === 0 && fallback && fallback.length > 0 ? (
            // 飞书上读不到(比如演示数据),但本机记着 AI 提问的那段对话:显示本机的
            <Thread items={fallback.map((m) => ({ author: m.name, at: m.at, text: m.text, own: m.who === 'ai' }))} />
          ) : count === 0 ? (
            <p className="text-[13px] text-muted-foreground">飞书上还没有评论</p>
          ) : (
            <Thread items={query.data ?? []} />
          )}
        </div>
      )}
    </Card>
  )
}

function Thread({ items }: { items: FeishuComment[] }) {
  return (
    <ul className="space-y-2.5" data-testid="feishu-comments">
      {items.map((c, i) => (
        <li key={`${c.at ?? ''}-${i}`} className={cn('flex flex-col gap-0.5', !c.own && 'items-end')}>
          <span className="text-xs text-faint">
            {c.author}
            {c.own && '(FixMate 代发)'}
            {c.at && ` · ${timeAgo(c.at)}`}
          </span>
          <p className={cn('max-w-[88%] rounded-lg px-3 py-2 text-[13px] whitespace-pre-wrap', c.own ? 'bg-subtle' : 'bg-primary-soft text-primary-text')}>{c.text}</p>
        </li>
      ))}
    </ul>
  )
}

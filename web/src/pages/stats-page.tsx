import { BarChart3 } from 'lucide-react'
import { useState } from 'react'
import { cn } from 'cn'
import { useStats } from '@/api/queries'
import { EmptyBlock, Spinner } from '@/components/common/feedback'
import { PageContainer, PageHeader } from '@/components/page'
import { PASS_CATEGORY_LABEL, REJECT_CATEGORY_LABEL } from '@/lib/defect'
import { formatCost, formatDuration } from '@/lib/format'
import type { Stats, StatsRange } from '@/types/stats'

const RANGES: { key: StatsRange; label: string }[] = [
  { key: '7d', label: '近 7 天' },
  { key: '30d', label: '近 30 天' },
  { key: '90d', label: '近 90 天' },
  { key: 'all', label: '全部' },
]

/** 样本太少时,百分比没有意义,旁边要提醒一句(数字本身不隐藏)。 */
const FEW = 5

const card = 'rounded-lg border bg-card p-4'

const md = (iso: string) => {
  const d = new Date(iso)
  return `${d.getMonth() + 1}/${d.getDate()}`
}

function Kpi({ label, value, sub, note }: { label: string; value: string; sub: string; note?: string }) {
  return (
    <div className={card}>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1.5 text-[26px] leading-none font-bold tracking-[0.2px]">{value}</div>
      <div className="mt-2 text-xs text-muted-foreground">{sub}</div>
      {note && <div className="mt-1 text-xs text-warning">{note}</div>}
    </div>
  )
}

/** 横条:标签、个数、按最大值缩放的条。 */
function Bar({ label, count, max, tone = 'bg-primary', extra }: { label: string; count: number; max: number; tone?: string; extra?: string }) {
  return (
    <div className="text-[13px]">
      <div className="mb-1 flex items-baseline justify-between gap-2">
        <span>{label}</span>
        <span className="font-mono text-xs text-muted-foreground">
          {count}
          {extra && <span className="ml-1.5 text-faint">{extra}</span>}
        </span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-subtle">
        <div className={cn('h-full rounded-full', tone)} style={{ width: `${max === 0 ? 0 : Math.max((count / max) * 100, count > 0 ? 2 : 0)}%` }} />
      </div>
    </div>
  )
}

function Funnel({ s }: { s: Stats }) {
  const max = s.funnel[0].count
  return (
    <div className={card}>
      <h3 className="mb-3 text-[13.5px] font-semibold">处理漏斗</h3>
      <div className="flex flex-col gap-2.5">
        {s.funnel.map((f, i) => {
          const prev = i === 0 ? null : s.funnel[i - 1].count
          return <Bar key={f.key} label={f.label} count={f.count} max={max} extra={prev && prev > 0 ? `${Math.round((f.count / prev) * 100)}% 来自上一步` : undefined} />
        })}
      </div>
      <div className="mt-3 text-xs text-muted-foreground">
        AI 可修复率 {s.fixableRate.assessed === 0 ? '—' : `${Math.round((s.fixableRate.fixable / s.fixableRate.assessed) * 100)}%`}({s.fixableRate.fixable} / {s.fixableRate.assessed} 个判断过的)
      </div>
      <h4 className="mt-4 mb-2 text-xs font-semibold text-faint">最终结果</h4>
      <ul className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-[13px]">
        {s.breakdown.map((b) => (
          <li key={b.key} className="flex items-baseline justify-between gap-2">
            <span className="text-muted-foreground">{b.label}</span>
            <span className="font-mono text-xs">{b.count}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

const SEGMENTS = [
  { key: 'accepted', label: '接受', tone: 'bg-success' },
  { key: 'rejected', label: '拒绝', tone: 'bg-danger' },
  { key: 'skipped', label: '跳过', tone: 'bg-faint' },
  { key: 'other', label: '还在处理', tone: 'bg-primary-soft' },
] as const

/** 按到达的那一周分柱,每根柱子是这一周收到的缺陷最终的结果。忙的周(发版周)一眼能看出来。 */
function WeeklyChart({ s }: { s: Stats }) {
  const max = Math.max(1, ...s.weekly.map((w) => w.received))
  const H = 130
  return (
    <div className={card}>
      <h3 className="mb-1 text-[13.5px] font-semibold">每周收到的缺陷</h3>
      <p className="mb-3 text-xs text-muted-foreground">按缺陷到达的那一周分,颜色是它们最终的结果</p>
      <div className="flex items-end gap-1.5 overflow-x-auto pb-1" role="img" aria-label="每周收到的缺陷柱状图">
        {s.weekly.map((w) => (
          <div
            key={w.weekStart}
            className="flex min-w-7 flex-1 flex-col items-center gap-1"
            title={`${md(w.weekStart)} 起的一周收到 ${w.received} 个:接受 ${w.accepted}、拒绝 ${w.rejected}、跳过 ${w.skipped}、还在处理 ${w.other}`}
          >
            <span className="font-mono text-[11px] text-muted-foreground">{w.received || ''}</span>
            <div className="flex w-full flex-col-reverse overflow-hidden rounded-sm" style={{ height: H }}>
              <div className="flex w-full flex-col-reverse justify-start" style={{ height: `${(w.received / max) * 100}%` }}>
                {SEGMENTS.map((seg) => (
                  <div key={seg.key} className={seg.tone} style={{ height: `${w.received === 0 ? 0 : (w[seg.key] / w.received) * 100}%` }} />
                ))}
              </div>
            </div>
            <span className="font-mono text-[11px] text-faint">{md(w.weekStart)}</span>
          </div>
        ))}
      </div>
      <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        {SEGMENTS.map((seg) => (
          <li key={seg.key} className="flex items-center gap-1.5">
            <i className={cn('size-2 rounded-sm', seg.tone)} />
            {seg.label}
          </li>
        ))}
      </ul>
    </div>
  )
}

function ByType({ s }: { s: Stats }) {
  return (
    <div className={card}>
      <h3 className="mb-3 text-[13.5px] font-semibold">按缺陷类型</h3>
      <table className="w-full text-[13px]">
        <thead>
          <tr className="text-left text-xs text-faint">
            <th className="pb-1.5 font-medium">类型</th>
            <th className="pb-1.5 text-right font-medium">收到</th>
            <th className="pb-1.5 text-right font-medium">接受</th>
            <th className="pb-1.5 text-right font-medium">接受率</th>
            <th className="pb-1.5 text-right font-medium">平均花费</th>
          </tr>
        </thead>
        <tbody>
          {s.byType.map((t) => (
            <tr key={t.type} className="border-t">
              <td className="py-1.5">{t.type}</td>
              <td className="py-1.5 text-right font-mono text-xs">{t.received}</td>
              <td className="py-1.5 text-right font-mono text-xs">{t.accepted}</td>
              <td className="py-1.5 text-right font-mono text-xs">{t.reviewed === 0 ? '—' : `${Math.round((t.accepted / t.reviewed) * 100)}% (${t.accepted}/${t.reviewed})`}</td>
              <td className="py-1.5 text-right font-mono text-xs">{formatCost(t.avgCost)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Reasons({ title, hint, items }: { title: string; hint: string; items: { label: string; count: number }[] }) {
  const max = items[0]?.count ?? 0
  return (
    <div className={card}>
      <h3 className="mb-1 text-[13.5px] font-semibold">{title}</h3>
      <p className="mb-3 text-xs text-muted-foreground">{hint}</p>
      {items.length === 0 ? (
        <div className="text-[13px] text-faint">这段时间没有</div>
      ) : (
        <div className="flex flex-col gap-2.5">
          {items.map((it) => (
            <Bar key={it.label} label={it.label} count={it.count} max={max} tone="bg-primary/70" />
          ))}
        </div>
      )}
    </div>
  )
}

function Waiting({ s }: { s: Stats }) {
  const w = s.waiting
  return (
    <div className={card}>
      <h3 className="mb-1 text-[13.5px] font-semibold">等对方回复</h3>
      <p className="mb-3 text-xs text-muted-foreground">AI 觉得信息不足,在评论区 @ 创建人提问的情况</p>
      {w.asked === 0 ? (
        <div className="text-[13px] text-faint">这段时间没有需要 @ 创建人的缺陷</div>
      ) : (
        <ul className="flex flex-col gap-1.5 text-[13px]">
          <li className="flex justify-between"><span className="text-muted-foreground">@ 过的缺陷</span><span className="font-mono text-xs">{w.asked}</span></li>
          <li className="flex justify-between"><span className="text-muted-foreground">平均每个 @ 了几次</span><span className="font-mono text-xs">{w.avgMentions === null ? '—' : w.avgMentions.toFixed(1)}</span></li>
          <li className="flex justify-between"><span className="text-muted-foreground">补充后继续处理的</span><span className="font-mono text-xs">{w.resumed}</span></li>
          <li className="flex justify-between"><span className="text-muted-foreground">没等到回复、自动跳过的</span><span className="font-mono text-xs">{w.timedOut}</span></li>
        </ul>
      )}
    </div>
  )
}

/**
 * 统计页:FixMate 处理了多少缺陷、修得怎么样、花了多少钱、快不快、卡在哪。
 * 缺陷是突发的(平时几个,发版那一周几十个),所以按周看、也能按规划版本看。数据由后端汇总好返回,这里只展示。
 */
export function StatsPage() {
  const [range, setRange] = useState<StatsRange>('90d')
  const [version, setVersion] = useState<string>()
  const { data: s, isPending } = useStats(range, version)

  const controls = (
    <div className="flex flex-wrap items-center gap-2.5">
      <div role="radiogroup" aria-label="时间范围" className="inline-flex rounded-lg border bg-card p-0.5">
        {RANGES.map((r) => (
          <button
            key={r.key}
            type="button"
            role="radio"
            aria-checked={range === r.key}
            onClick={() => setRange(r.key)}
            className={cn('h-7 rounded-md px-3 text-[12.5px] text-muted-foreground transition-colors hover:text-foreground', range === r.key && 'bg-primary-soft font-medium text-primary-text hover:text-primary-text')}
          >
            {r.label}
          </button>
        ))}
      </div>
      <select
        aria-label="规划版本"
        value={version ?? ''}
        onChange={(e) => setVersion(e.target.value || undefined)}
        className="h-8 w-36 rounded-md border border-input bg-card px-2.5 text-[12.5px]"
      >
        <option value="">全部版本</option>
        {(s?.versions ?? []).map((v) => (
          <option key={v} value={v}>
            {v}
          </option>
        ))}
      </select>
    </div>
  )

  return (
    <PageContainer>
      <PageHeader title="统计" desc="FixMate 处理了多少缺陷、修得怎么样、花了多少钱。按缺陷到达的时间算;发版那一周缺陷多,可以按规划版本看。" />
      <div className="mb-4">{controls}</div>
      {isPending || !s ? (
        <div className="grid place-items-center py-24">
          <Spinner className="size-6" />
        </div>
      ) : s.totals.received === 0 ? (
        <EmptyBlock icon={BarChart3} title="这个范围里还没有缺陷" desc="换一个时间范围或版本试试。FixMate 处理缺陷之后,这里会出现统计。" />
      ) : (
        <div className="flex flex-col gap-3.5">
          <div className="text-xs text-muted-foreground">
            {md(s.from)} – {md(s.to)} · 收到 {s.totals.received} 个缺陷{s.version ? `(只看 ${s.version})` : ''}
          </div>
          <div className="grid grid-cols-2 gap-3.5 lg:grid-cols-4">
            <Kpi
              label="接受率"
              value={s.acceptRate.reviewed === 0 ? '—' : `${Math.round((s.acceptRate.accepted / s.acceptRate.reviewed) * 100)}%`}
              sub={`${s.acceptRate.accepted} / ${s.acceptRate.reviewed} 个已审核的方案`}
              note={s.acceptRate.reviewed > 0 && s.acceptRate.reviewed < FEW ? '样本较少,仅供参考' : undefined}
            />
            <Kpi label="每个被接受缺陷的花费" value={s.cost.perAccepted === null ? '—' : formatCost(s.cost.perAccepted)} sub={`共花 ${formatCost(s.cost.total)} · 平均每个缺陷 ${s.cost.perDefect === null ? '—' : formatCost(s.cost.perDefect)}`} />
            <Kpi label="方案就绪(中位)" value={formatDuration(s.durations.toReadyMedianMin)} sub="从缺陷到达到方案出来" />
            <Kpi label="等你审核(中位)" value={formatDuration(s.durations.reviewWaitMedianMin)} sub="方案出来后,到你审核完" />
          </div>
          <WeeklyChart s={s} />
          <div className="grid gap-3.5 lg:grid-cols-2">
            <Funnel s={s} />
            <div className="flex flex-col gap-3.5">
              <ByType s={s} />
              <Waiting s={s} />
            </div>
          </div>
          <div className="grid gap-3.5 lg:grid-cols-2">
            <Reasons title="拒绝的原因" hint="被你拒绝的方案,主要是因为什么" items={s.rejectReasons.map((r) => ({ label: REJECT_CATEGORY_LABEL[r.category], count: r.count }))} />
            <Reasons title="跳过的原因" hint="你跳过的和系统自动跳过的" items={s.skipReasons.map((r) => ({ label: PASS_CATEGORY_LABEL[r.category], count: r.count }))} />
          </div>
        </div>
      )}
    </PageContainer>
  )
}

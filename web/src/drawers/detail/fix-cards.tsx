import { AlertTriangle, CheckCircle2, ChevronRight, File, GitBranch, Layers, MinusCircle, Route, ShieldCheck, Sparkles, XCircle } from 'lucide-react'
import { useState } from 'react'
import { cn } from 'cn'
import { Card, CardTitle, Mono } from '@/components/common/feedback'
import { Rich } from '@/components/common/rich'
import { Tag } from '@/components/common/tag'
import type { CheckResult, Fix, FixFile, Repro } from '@/types/defect'

const chip = 'inline-flex h-7 items-center gap-1.5 rounded-md bg-subtle px-2.5 text-[12.5px] text-muted-foreground'

/** 结论摘要是缓存起来给后续缺陷参考的,对审核这一个缺陷不是必须看的,默认折叠。 */
function ConclusionNote({ conclusion }: { conclusion: Fix['conclusion'] }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="mt-3 rounded-lg border border-dashed bg-panel-2 px-3 py-2 text-[13px] text-muted-foreground">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="flex w-full items-center gap-1.5 text-left">
        <ChevronRight className={cn('size-3.5 text-faint transition-transform', open && 'rotate-90')} />
        <b className="text-foreground">结论摘要</b>
        <span className="text-xs text-faint">(已缓存,供后续缺陷参考)</span>
      </button>
      {open && (
        <div className="mt-1.5">
          <Rich text={conclusion} />
        </div>
      )}
    </div>
  )
}

/** 复现路径:AI 读代码推断出来的,没有实际运行,所以一直带着「推断,未实际运行」的标注。 */
function ReproCard({ repro }: { repro: Repro }) {
  return (
    <Card>
      <CardTitle icon={Route}>
        复现路径
        <Tag tone="gray">推断,未实际运行</Tag>
      </CardTitle>
      {repro.status === 'inferred' ? (
        <ol className="flex list-decimal flex-col gap-1 pl-[18px]">
          {repro.steps.map((step, i) => (
            <li key={i}>{step}</li>
          ))}
        </ol>
      ) : (
        <p className="opacity-90">
          没能从代码推断出复现路径。{repro.note}
        </p>
      )}
    </Card>
  )
}

const CHECK_ICON = {
  ok: <CheckCircle2 className="mt-0.5 size-4 flex-none text-success" />,
  warn: <AlertTriangle className="mt-0.5 size-4 flex-none text-warning" />,
  fail: <XCircle className="mt-0.5 size-4 flex-none text-danger" />,
  skipped: <MinusCircle className="mt-0.5 size-4 flex-none text-faint" />,
} as const

/**
 * 自动检查:修复生成后 FixMate 做的轻量检查(coffee 语法、项目自带检查)。不是构建和测试,所以标题旁一直写明范围。
 * 有错误时用琥珀色卡片:AI 已经被要求修过一次,还在的就是要你重点看的地方。
 */
function ChecksCard({ checks }: { checks: CheckResult[] }) {
  const failed = checks.some((c) => c.status === 'fail')
  const warned = checks.some((c) => c.status === 'warn')
  return (
    <Card tone={failed ? 'warn' : 'default'}>
      <CardTitle icon={ShieldCheck}>
        自动检查
        <Tag tone={failed ? 'bad' : warned ? 'warn' : 'good'}>{failed ? '有错误' : warned ? '有提示' : '通过'}</Tag>
      </CardTitle>
      <ul className="flex flex-col gap-2">
        {checks.map((c) => (
          <li key={c.name} className="flex gap-2">
            {CHECK_ICON[c.status]}
            <div className="min-w-0">
              <b>{c.name}</b>
              <p className="whitespace-pre-wrap text-[13px] opacity-90">{c.detail}</p>
            </div>
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-muted-foreground">只是语法和项目自带的轻量检查,不是构建和测试,请审核时自己验证。</p>
    </Card>
  )
}

/** 待审核缺陷的 AI 判断、修复方案(含可折叠的代码对比)和关联提示。 */
export function FixCards({ fix, mainBranch }: { fix: Fix; mainBranch: string }) {
  const additions = fix.files.reduce((a, f) => a + f.additions, 0)
  const deletions = fix.files.reduce((a, f) => a + f.deletions, 0)
  return (
    <>
      <Card>
        <CardTitle icon={Sparkles}>
          AI 判断
          <Tag tone="good">可通过代码修复 · 置信度 {fix.confidence}%</Tag>
        </CardTitle>
        <p className="opacity-90">{fix.judge}</p>
        {/* 很多人会默认 AI 改完代码测过了。它没有:FixMate 里的 Claude 只能读写文件,不能构建、测试或运行应用 */}
        <p className="mt-2 text-xs text-muted-foreground">AI 只读写文件,没有运行构建和测试。请在审核时自己验证。</p>
      </Card>

      {fix.repro && <ReproCard repro={fix.repro} />}

      <Card>
        <CardTitle icon={Layers} sub={`${fix.files.length} 个文件 · +${additions} −${deletions}`}>
          修复方案
        </CardTitle>
        <ul className="flex list-disc flex-col gap-1 pl-[18px]">
          {fix.summary.map((s, i) => (
            <li key={i}>
              <Rich text={s} />
            </li>
          ))}
        </ul>
        <div className="mt-3 flex flex-wrap gap-2">
          <span className={chip}>
            <GitBranch className="size-[13px]" />
            <Mono>{fix.branch}</Mono>
          </span>
          <span className={cn(chip, 'font-mono text-xs')}>{fix.commit}</span>
          <span className={chip}>基于 {mainBranch}</span>
        </div>
        <ConclusionNote conclusion={fix.conclusion} />
        {fix.files.map((f, i) => (
          <FileDiff key={f.name} file={f} defaultOpen={i === 0} />
        ))}
      </Card>

      {fix.adjusted && (
        <Card tone="info">
          <CardTitle icon={Sparkles}>方案已根据最新代码调整过</CardTitle>
          <p className="opacity-90">{fix.adjusted}</p>
        </Card>
      )}

      {fix.checks && fix.checks.length > 0 && <ChecksCard checks={fix.checks} />}

      {fix.conflicts.length > 0 && (
        <Card tone="warn">
          <CardTitle icon={AlertTriangle}>关联提示</CardTitle>
          {fix.conflicts.map((c) => (
            <p key={`${c.with}-${c.file}`} className="opacity-90">
              {mainBranch} 上的 <b>{c.with}</b> 修改了同一文件 <Mono>{c.file}</Mono>
              {c.range ? `(第 ${c.range} 行附近)` : ''}。接受时会自动在最新代码上核对这个方案。
            </p>
          ))}
        </Card>
      )}
    </>
  )
}

const LINE_STYLE = {
  add: 'bg-success-soft text-success',
  del: 'bg-danger-soft text-danger',
  ctx: 'text-faint',
  hunk: 'text-faint',
} as const

/** 一个文件的改动,点击标题折叠或展开。 */
function FileDiff({ file, defaultOpen }: { file: FixFile; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className="mt-2.5 overflow-hidden rounded-md border">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="flex w-full items-center gap-2 bg-panel-2 px-3 py-2 text-left text-[12.5px]"
        aria-expanded={open}
      >
        <ChevronRight className={cn('size-3.5 text-faint transition-transform', open && 'rotate-90')} />
        <File className="size-3.5" />
        <Mono>{file.name}</Mono>
        <span className="flex-1" />
        <Mono className="text-success">+{file.additions}</Mono>
        <Mono className="text-danger">−{file.deletions}</Mono>
      </button>
      {open && (
        <div className="overflow-auto font-mono text-xs leading-[1.65]">
          {file.lines.map((l, i) => (
            <div key={i} className={cn('px-3 whitespace-pre', LINE_STYLE[l.kind])}>
              {l.text}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

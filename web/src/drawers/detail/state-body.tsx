import { AlertTriangle, Check, Clock, Flame, MessageCircleQuestion, Pause, RefreshCw, SkipForward, X } from 'lucide-react'
import { actions } from '@/api/actions'
import { useSetup } from '@/api/queries'
import { Card, CardTitle, Mono, Note, Spinner } from '@/components/common/feedback'
import { Rich } from '@/components/common/rich'
import { Stepper } from '@/components/common/stepper'
import { Tag } from '@/components/common/tag'
import { Button } from '@/components/ui/button'
import { ACCEPT_STEP_NAMES } from '@/lib/accept'
import { continueLabel, PASS_CATEGORY_LABEL, REJECT_CATEGORY_LABEL, STEPS } from '@/lib/defect'
import { partialResult } from '@/lib/detail'
import { MAX_QUESTIONS, queuePosition, questionCount } from '@/lib/work'
import { clock, timeAgo } from '@/lib/format'
import { cn } from 'cn'
import { useAccepting } from '@/lib/use-accepting'
import { useUi } from '@/store/ui'
import type { Defect, WaitInfo } from '@/types/defect'
import { FixCards } from './fix-cards'

const SKELETON = 'my-2 h-3 animate-shimmer rounded-sm bg-[linear-gradient(90deg,var(--subtle),var(--panel-2),var(--subtle))] bg-[length:200%_100%]'

/** 详情主体里随状态变化的部分。描述、所属清单等公共部分在 detail-drawer 里。 */
/** 去掉句末的标点:说明文字后面要接别的句子,不去掉会出现「。。」 */
const trimEnd = (text: string) => text.replace(/[\s。.!?;,，;]+$/u, '')

export function StateBody({ defect, defects }: { defect: Defect; defects: Defect[] }) {
  const step = defect.step ?? 0
  const autoOn = useSetup().data?.settings.autoProcess ?? true
  const accepting = useAccepting(defect)
  const openDialog = useUi((s) => s.openDialog)
  switch (defect.state) {
    case 'review':
      return (
        <>
          {accepting && (
            <Card tone="good">
              <CardTitle icon={Spinner} sub={`第 ${Math.min(accepting.step + 1, 7)} / 7 步`}>
                正在接受并发布
              </CardTitle>
              <p className="opacity-90">{ACCEPT_STEP_NAMES[Math.min(accepting.step, 6)]}…… 过程在后台进行,你可以继续做别的。</p>
              <div>
                <Button size="sm" variant="outline" onClick={() => openDialog({ kind: 'accept', defectId: defect.id })}>
                  查看进度
                </Button>
              </div>
            </Card>
          )}
          {defect.acceptError && (
            <Card tone="warn">
              <CardTitle icon={AlertTriangle}>
                {defect.acceptError.step < 0
                  ? '接受前的检查没通过'
                  : `接受卡在了第 ${defect.acceptError.step + 1} 步「${ACCEPT_STEP_NAMES[defect.acceptError.step]}」`}
              </CardTitle>
              <p className="opacity-90">{defect.acceptError.message}</p>
              <Note>
                {defect.acceptError.step < 0
                  ? '还没有做任何改动(没有 push、没有打包)。按上面的提示处理好后,点「重试接受」。'
                  : '前面已完成的步骤不会重做。点「重试接受」会从这一步继续。'}
              </Note>
            </Card>
          )}
          {defect.needsRecheck && <RecheckCard defect={defect} />}
          {defect.fix && <FixCards fix={defect.fix} />}
        </>
      )

    case 'analyzing':
      return (
        <>
          <Stepper cur={Math.min(step, 2)} />
          {defect.rebased && (
            <Card tone="info">
              <CardTitle icon={RefreshCw}>已同步最新代码</CardTitle>
              <p className="opacity-90">
                最新代码已合入 main。AI 已把这个缺陷的临时分支变基到最新 main,并结合之前保存的中间结果快速复核,然后从暂停处继续。
              </p>
            </Card>
          )}
          <Card>
            <CardTitle icon={Spinner} sub={`${STEPS[Math.min(step, 2)]}…`}>
              AI 正在处理
            </CardTitle>
            <div className={SKELETON} style={{ width: '90%' }} />
            <div className={SKELETON} style={{ width: '72%' }} />
            <div className={SKELETON} style={{ width: '81%' }} />
          </Card>
        </>
      )

    case 'paused':
      return (
        <>
          <Stepper cur={step} paused />
          {defect.pause?.cause === 'preempted' && (
            <Card tone="info">
              <CardTitle icon={Flame}>给更紧急的缺陷让位</CardTitle>
              <p className="opacity-90">
                AI 去处理你置顶的缺陷(或新来的 Blocker 级缺陷)了,已保存这个缺陷的进度。
                {defect.pause.yielded && !autoOn ? '自动处理已关闭,它不会自动恢复:点「继续处理」让它接着做。' : '它处理完后会自动恢复,不需要手动操作。'}
              </p>
            </Card>
          )}
          {defect.pause?.note && step < 2 && (
            <Card tone="warn">
              <CardTitle icon={MessageCircleQuestion}>{defect.pause.reason === 'needs_info' ? '信息不足,需要你补充' : '处理出错,需要你处理'}</CardTitle>
              <p className="opacity-90">
                {trimEnd(defect.pause.note)}。
                {defect.pause.reason === 'needs_info'
                  ? `你处理好之后点「${continueLabel(defect)}」。`
                  : `点「${continueLabel(defect)}」再试一次;反复出错的话,可以先在上面的「补充信息」里告诉 AI 该看哪些文件或怎么做。`}
              </p>
            </Card>
          )}
          <Card tone="warn">
            <CardTitle icon={Pause} sub={`暂停于 ${defect.pause ? clock(defect.pause.at) : '--'}`}>
              已保存的中间结果
            </CardTitle>
            <ul className="flex list-disc flex-col gap-1 pl-[18px]">
              {partialResult(defect).map((line, i) => (
                <li key={i}>
                  <Rich text={line} />
                </li>
              ))}
            </ul>
          </Card>
        </>
      )

    case 'waiting_reply':
      return defect.wait ? <WaitingCard wait={defect.wait} /> : null

    case 'queued':
      return <QueuedCard defect={defect} defects={defects} />

    case 'passed':
      return (
        <Card>
          <CardTitle icon={SkipForward}>
            已跳过
            {defect.outcome?.kind === 'passed' && defect.outcome.auto && <Tag tone="soft">自动跳过</Tag>}
            {defect.outcome?.kind === 'passed' && <Tag>{PASS_CATEGORY_LABEL[defect.outcome.category]}</Tag>}
          </CardTitle>
          <p className="opacity-90">{defect.outcome?.kind === 'passed' ? defect.outcome.reason : ''}</p>
        </Card>
      )

    case 'rejected': {
      const o = defect.outcome?.kind === 'rejected' ? defect.outcome : undefined
      return (
        <Card>
          <CardTitle icon={X}>
            已拒绝该方案
            {o && <Tag tone="bad">{REJECT_CATEGORY_LABEL[o.category]}</Tag>}
          </CardTitle>
          <p className="opacity-90">{o?.reason || '没有补充说明'}</p>
          <div className="mt-3.5 flex flex-wrap gap-2.5">
            <Tag tone={o?.keepChanges ? 'good' : 'gray'}>{o?.keepChanges ? '已保留 AI 修改' : '已丢弃 AI 修改'}</Tag>
          </div>
          {o?.keepChanges && (
            <Note>
              修改已通过 <Mono>git cherry-pick -n</Mono> 放入 main 的工作区(未提交),临时分支已删除。
            </Note>
          )}
        </Card>
      )
    }

    case 'accepted': {
      const o = defect.outcome?.kind === 'accepted' ? defect.outcome : undefined
      return (
        <Card>
          <CardTitle icon={Check} sub={o ? `commit ${o.commit}` : undefined}>
            已接受并发布
          </CardTitle>
          <ul className="flex flex-col gap-2">
            {['已 cherry-pick 到 main 并 push', '已删除本地临时分支', 'Jenkins 已打包 OTA', '飞书缺陷已标记为已解决'].map((t) => (
              <li key={t} className="flex items-center gap-2 text-[13px] text-muted-foreground">
                <Check className="size-3.5 text-success" />
                {t}
              </li>
            ))}
          </ul>
          {o && (
            <>
              <div className="mt-3.5 flex flex-wrap gap-2.5">
                <Tag tone="good">OTA {o.ota}</Tag>
              </div>
              <div className="mt-2.5 rounded-lg border bg-panel-2 px-3 py-2.5 text-[13px]">
                <span className="text-faint">已在飞书评论:</span> <Mono>#{o.ota}</Mono>
              </div>
            </>
          )}
        </Card>
      )
    }
  }
}

/** 方案可能过期:说明原因、给出缓存结论,并提供「立即复核」。 */
function RecheckCard({ defect }: { defect: Defect }) {
  return (
    <Card tone="info" id="recheck-card">
      <CardTitle
        icon={RefreshCw}
        sub={defect.cached ? `生成于 ${clock(defect.cached.at)} · 基线 ${defect.cached.baseCommit}` : undefined}
      >
        方案可能已过期,需要先复核
      </CardTitle>
      <p className="opacity-90">
        该方案生成于你审核其它缺陷期间,基于较早的代码。接受前,AI 会结合<b>最新 main</b> 与下方<b>缓存结论</b>重新处理,避免与已合入的修改冲突。
      </p>
      {defect.cached && (
        <div className="mt-3 rounded-lg border border-dashed bg-panel-2 px-3 py-2.5 text-[13px] text-muted-foreground">
          <b className="text-foreground">缓存结论</b>:{defect.cached.text}
        </div>
      )}
      <div className="mt-3">
        <Button size="sm" data-shortcut="recheck" disabled={defect.rechecking} onClick={() => void actions.recheck(defect.id)}>
          {defect.rechecking ? (
            <>
              <Spinner />
              正在复核…
            </>
          ) : (
            <>
              <RefreshCw />
              立即复核
            </>
          )}
        </Button>
      </div>
    </Card>
  )
}

/** 等待补充:AI 觉得信息不够,已在飞书评论区 @ 创建人提问。显示问了什么、每一轮的问答、等了多久。 */
function WaitingCard({ wait: w }: { wait: WaitInfo }) {
  const deadline = new Date(w.deadlineAt)
  return (
    <>
      <Card tone="info">
        <CardTitle icon={MessageCircleQuestion} sub={`第 ${w.round} / ${w.maxRounds} 轮`}>
          等对方补充信息
        </CardTitle>
        <p className="opacity-90">AI 判断信息不够,已在飞书评论区 @ {w.askedName} 请补充。对方回复后,AI 会自动继续;不用你守着。</p>
        <ol className="mt-3 list-decimal space-y-1 pl-5 text-[13px]">
          {w.questions.map((q) => (
            <li key={q}>{q}</li>
          ))}
        </ol>
        <Note>
          已等 {timeAgo(w.askedAt)} · 已提问 {questionCount(w)}/{MAX_QUESTIONS} 次(催一下不占次数,问满后仍不足会转给你处理) · 上次检查评论 {timeAgo(w.lastCheckedAt)} · {deadline.getMonth() + 1} 月 {deadline.getDate()} 日前一直没有回复,将自动跳过
        </Note>
      </Card>
      <Card>
        <CardTitle>对话记录</CardTitle>
        <ul className="space-y-2.5">
          {w.thread.map((m) => (
            <li key={`${m.at}-${m.who}`} className={cn('flex flex-col gap-0.5', m.who === 'human' && 'items-end')}>
              <span className="text-xs text-faint">
                {m.name} · {timeAgo(m.at)}
              </span>
              <p className={cn('max-w-[88%] rounded-lg px-3 py-2 text-[13px]', m.who === 'ai' ? 'bg-subtle' : 'bg-primary-soft text-primary-text')}>{m.text}</p>
            </li>
          ))}
        </ul>
      </Card>
    </>
  )
}

/** 排队中:说明排第几、为什么还没开始。 */
function QueuedCard({ defect, defects }: { defect: Defect; defects: Defect[] }) {
  const autoOn = useSetup().data?.settings.autoProcess ?? true
  const pos = queuePosition(defects, defect.id)
  return (
    <Card>
      <CardTitle icon={Clock} sub={pos > 0 ? `处理顺序第 ${pos} 个` : undefined}>
        排队中
      </CardTitle>
      <p className="opacity-90">
        {defect.pinned
          ? `已置顶,排在置顶缺陷之后依次处理,前面还有 ${Math.max(pos - 1, 0)} 个缺陷。`
          : autoOn
            ? `按到达顺序处理,前面还有 ${Math.max(pos - 1, 0)} 个缺陷,轮到它时会自动开始。想让它早点做:在列表里点它右边的图钉置顶(排到置顶队列末尾,不打断正在处理的);想马上做:点右上角的「立即处理」(暂停正在处理的,先做这个)。`
            : '自动处理已关闭,所以不会自动开始。置顶它,或在设置里打开自动处理。'}
      </p>
    </Card>
  )
}

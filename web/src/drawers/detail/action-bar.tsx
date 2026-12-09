import { BellRing, Check, ChevronRight, Code2, ExternalLink, Play, RefreshCw, RotateCcw, SkipForward, X } from 'lucide-react'
import { cn } from 'cn'
import { useState } from 'react'
import { actions } from '@/api/actions'
import { Spinner } from '@/components/common/feedback'
import { Button } from '@/components/ui/button'
import { continueLabel, isFinal, STEPS } from '@/lib/defect'
import { nextReviewFor } from '@/lib/detail'
import { notify } from '@/lib/toast'
import { MAX_MENTIONS, mentionCount } from '@/lib/work'
import { useUi } from '@/store/ui'
import { OpenButton } from './open-button'
import type { Defect } from '@/types/defect'
import type { DefectList } from '@/types/list'

function Bar({ hint, left, children }: { hint?: React.ReactNode; left?: React.ReactNode; children?: React.ReactNode }) {
  return (
    <div className="flex-none border-t bg-card px-6 py-3.5">
      <div className="flex items-center gap-2.5">
        {/* 左边:有 left 就放按钮(待审核时的「去审核」「在编辑器中打开」),否则是一行提示文字 */}
        {left ? (
          <div className="flex flex-1 items-center gap-2.5">{left}</div>
        ) : (
          <span className="flex-1 text-xs leading-snug text-muted-foreground">{hint}</span>
        )}
        {children}
      </div>
    </div>
  )
}

/**
 * 重新评估:结合新的补充信息,保留已有的探索(AI 会话、分支、费用、补充),只丢弃已有结论,回到待处理队列。
 * 待审核时原方案会被替换,所以先弹确认框;其它状态直接做。
 */
function ReevaluateButton({ defect, compact = false }: { defect: Defect; compact?: boolean }) {
  const openDialog = useUi((s) => s.openDialog)
  // 后端要先去飞书读这条缺陷的最新内容(要几秒),读完才会改状态,期间按钮给出反馈,免得以为没点中
  const [busy, setBusy] = useState(false)
  const run = () => {
    setBusy(true)
    actions
      .reprocess(defect.id)
      .then(
        () => notify.success('已加入待处理队列', '将结合补充信息重新评估'),
        () => {}, // 失败提示已由 call 弹出
      )
      .finally(() => setBusy(false))
  }
  return (
    <Button
      variant="outline"
      size={compact ? 'icon' : 'default'}
      aria-label="重新评估"
      title={busy ? '正在读取飞书上的最新内容…' : '结合新的补充信息,保留已有的探索,重新判断并处理'}
      disabled={busy}
      onClick={() => (defect.state === 'review' ? openDialog({ kind: 'reprocess', defectId: defect.id }) : run())}
    >
      {busy ? <Spinner className="size-4" /> : <RotateCcw />}
      {!compact && (busy ? '正在读取飞书…' : '重新评估')}
    </Button>
  )
}

/** 「接受并发布」的悬停说明:接受前要知道会发生什么,以及为什么现在点不了、或者要重试。 */
function acceptTitle(defect: Defect) {
  if (defect.needsRecheck) return '请先完成复核,再接受该方案'
  if (defect.acceptError) return '上次接受没有完成,重试会从失败的那一步继续,已完成的步骤不会重做'
  return '接受后将 cherry-pick 到 main、push 并通过 Jenkins 打 OTA'
}

/**
 * 待审核时放在底部栏左侧的两个入口:在外部应用里查看这个修复。
 * 它们和右边的「跳过 / 拒绝 / 接受并发布」不是同等的功能(只是辅助查看),所以分在两侧,不混在一起。
 * 两个都打开同一个审核目录(停在这个修复的提交上),只是用不同的应用:git 客户端看 diff,编辑器看整个项目。
 */
function ReviewLinks({ defectId }: { defectId: string }) {
  const note = '打开的是 FixMate 专门的审核目录,只用来查看,请不要在里面修改,下次打开时会被覆盖。'
  return (
    <>
      <OpenButton
        label="去审核"
        shortcut="openReview"
        icon={ExternalLink}
        title="用你设置的 git 客户端查看这次修复的改动"
        run={() => actions.openReview(defectId)}
        doneTitle="已打开审核目录"
        doneBody={`在 git 客户端里查看这个修复的改动,看完回到这里接受或拒绝。${note}`}
      />
      <OpenButton
        label="在编辑器中打开"
        shortcut="openEditor"
        icon={Code2}
        title="用你设置的代码编辑器打开整个项目,看完整的上下文"
        run={() => actions.openEditor(defectId)}
        doneTitle="已在编辑器中打开"
        doneBody={`打开的是这个修复所在的完整项目。${note}`}
      />
    </>
  )
}

/**
 * 点了还不能点的「接受并发布」时,把用户带到该做的那一步:滚动到「此方案需要复核」卡片并让它脉动两下。
 * (按钮是灰的,新用户不一定知道要先点「立即复核」。)
 */
function guideToRecheck() {
  const card = document.getElementById('recheck-card')
  if (!card) return
  card.scrollIntoView({ behavior: 'smooth', block: 'center' })
  card.animate(
    [{ boxShadow: '0 0 0 0 color-mix(in srgb, var(--primary) 0%, transparent)' }, { boxShadow: '0 0 0 5px color-mix(in srgb, var(--primary) 40%, transparent)' }, { boxShadow: '0 0 0 0 color-mix(in srgb, var(--primary) 0%, transparent)' }],
    { duration: 800, iterations: 2, easing: 'ease-in-out' },
  )
}

/** 底部固定操作栏,随缺陷状态变化。没有可做的操作时返回空。 */
export function ActionBar({ defect, lists, defects }: { defect: Defect; lists: DefectList[]; defects: Defect[] }) {
  const openDialog = useUi((s) => s.openDialog)
  const openDetail = useUi((s) => s.openDetail)
  const viewListId = useUi((s) => s.viewListId)
  const accepting = useUi((s) => {
    const p = s.acceptProgress[defect.id]
    return !!p && p.step < 7 && !p.error
  })
  const id = defect.id

  // 已跳过、已拒绝:补充信息后(或 AI 判断错了)可以重新评估。已接受的已经 push 并打了包,不能重来
  const canReprocess = defect.state === 'passed' || defect.state === 'rejected'
  // 终态之后,如果还有待审核的缺陷,引导去下一个
  if (isFinal(defect)) {
    const r = nextReviewFor(defect, defects, lists, viewListId)
    if (!r && !canReprocess) return null
    return (
      <Bar
        hint={
          canReprocess || !r
            ? '在飞书或上面的「补充信息」里补充后,点「重新评估」,会结合最新内容重新判断,已有的探索会保留'
            : `${r.list ? `「${r.list.name}」里` : ''}还有 ${r.count} 个待审核的缺陷`
        }
      >
        {canReprocess && <ReevaluateButton defect={defect} />}
        {r && (
          <Button onClick={() => openDetail(r.next.id)}>
            下一个待审核
            <ChevronRight />
          </Button>
        )}
      </Bar>
    )
  }

  switch (defect.state) {
    case 'review': {
      const mustRecheck = !!defect.needsRecheck && !defect.rechecking && !accepting // 要先复核:按钮看起来是灰的但可以点,点了会指给用户看该做什么
      const blocked = !!defect.rechecking || accepting // 复核中、接受中:真的不能点
      return (
        <Bar
          left={
            <>
              <ReviewLinks defectId={id} />
              {/* 待审核的底部栏已经很挤,只放图标 */}
              <ReevaluateButton defect={defect} compact />
            </>
          }
        >
          {mustRecheck && (
            <span className="mr-1 inline-flex min-w-0 items-center gap-1 text-xs whitespace-nowrap text-danger">
              <RefreshCw className="size-3.5" />
              先复核才能接受
            </span>
          )}
          <Button variant="outline" data-shortcut="pass" onClick={() => openDialog({ kind: 'pass', defectId: id })}>
            <SkipForward />
            跳过
          </Button>
          <Button variant="danger" data-shortcut="reject" onClick={() => openDialog({ kind: 'reject', defectId: id })}>
            <X />
            拒绝
          </Button>
          <Button
            variant="good"
            size="lg"
            data-shortcut="accept"
            disabled={blocked}
            aria-disabled={mustRecheck || blocked}
            className={cn(mustRecheck && 'opacity-45')}
            title={acceptTitle(defect)}
            onClick={() => (mustRecheck ? guideToRecheck() : openDialog({ kind: 'accept', defectId: id }))}
          >
            <Check />
            {defect.acceptError ? '重试接受' : '接受并发布'}
          </Button>
        </Bar>
      )
    }

    case 'paused':
      if (defect.pause?.cause === 'preempted') {
        return (
          <Bar hint="置顶的缺陷处理完后会自动恢复,无需手动操作">
            <ReevaluateButton defect={defect} />
          </Bar>
        )
      }
      return (
        <Bar hint={`你处理好之后点「${continueLabel(defect)}」,它会重新排队,从「${STEPS[defect.step ?? 0]}」接着处理,不会重复已完成的步骤。不想做了可以跳过`}>
          <ReevaluateButton defect={defect} />
          <Button variant="outline" onClick={() => openDialog({ kind: 'pass', defectId: id })}>
            <SkipForward />
            跳过
          </Button>
          <Button onClick={() => void actions.resumeDefect(id)}>
            <Play />
            {continueLabel(defect)}
          </Button>
        </Bar>
      )

    case 'waiting_reply':
      return (
        <Bar hint="对方回复后会自动继续。等不及可以催一下,或不等了直接用现有信息判断">
          <ReevaluateButton defect={defect} />
          <Button variant="outline" onClick={() => openDialog({ kind: 'pass', defectId: id })}>
            <SkipForward />
            跳过
          </Button>
          <Button
            variant="outline"
            disabled={!!defect.wait && mentionCount(defect.wait) >= MAX_MENTIONS}
            title={defect.wait && mentionCount(defect.wait) >= MAX_MENTIONS ? `已 @ 过 ${MAX_MENTIONS} 次,不能再催了` : '再 @ 一次催一下(24 小时内限一次,算一次 @)'}
            onClick={() => void actions.nudge(id).catch(() => {})}
          >
            <BellRing />
            催一下
          </Button>
          <Button onClick={() => void actions.continueWaiting(id)}>
            <Play />
            继续处理
          </Button>
        </Bar>
      )

    case 'queued':
      return (
        <Bar hint="按处理顺序轮到它时会自动开始,想让它先做可以置顶">
          <ReevaluateButton defect={defect} />
        </Bar>
      )

    case 'analyzing':
      return (
        <Bar hint="正在处理。补充信息后会自动打断当前这一轮,带着补充接着处理">
          <ReevaluateButton defect={defect} />
        </Bar>
      )
  }
  return null
}

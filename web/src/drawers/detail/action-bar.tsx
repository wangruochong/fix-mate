import { BellRing, Check, ChevronRight, Code2, ExternalLink, Pause, Play, RotateCcw, SkipForward, X } from 'lucide-react'
import { actions } from '@/api/actions'
import { Button } from '@/components/ui/button'
import { isFinal, listsOf, STEPS } from '@/lib/defect'
import { nextReviewFor, queuedInfo } from '@/lib/detail'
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
        icon={ExternalLink}
        title="用你设置的 git 客户端查看这次修复的改动"
        run={() => actions.openReview(defectId)}
        doneTitle="已打开审核目录"
        doneBody={`在 git 客户端里查看这个修复的改动,看完回到这里接受或拒绝。${note}`}
      />
      <OpenButton
        label="在编辑器中打开"
        icon={Code2}
        title="用你设置的代码编辑器打开整个项目,看完整的上下文"
        run={() => actions.openEditor(defectId)}
        doneTitle="已在编辑器中打开"
        doneBody={`打开的是这个修复所在的完整项目。${note}`}
      />
    </>
  )
}

/** 底部固定操作栏,随缺陷状态变化。没有可做的操作时返回空。 */
export function ActionBar({ defect, lists, defectMap }: { defect: Defect; lists: DefectList[]; defectMap: Map<string, Defect> }) {
  const openDialog = useUi((s) => s.openDialog)
  const openDetail = useUi((s) => s.openDetail)
  const viewListId = useUi((s) => s.viewListId)
  const accepting = useUi((s) => {
    const p = s.acceptProgress[defect.id]
    return !!p && p.step < 7 && !p.error
  })
  const id = defect.id

  // 已跳过、已拒绝:信息补充后(或 AI 判断错了)可以重新处理。已接受的已经 push 并打了包,不能重来
  const canReprocess = defect.state === 'passed' || defect.state === 'rejected'
  // 终态之后,如果同一清单里还有待审核的缺陷,引导去下一个
  if (isFinal(defect)) {
    const r = nextReviewFor(defect, lists, defectMap, viewListId)
    if (!r && !canReprocess) return null
    return (
      <Bar
        hint={
          canReprocess || !r
            ? '在飞书补充信息后,点「重新处理」,会按飞书上的最新内容从头再来一遍'
            : `「${r.list.name}」还有 ${r.count} 个待审核的缺陷`
        }
      >
        {canReprocess && (
          <Button variant="outline" onClick={() => void actions.reprocess(id)}>
            <RotateCcw />
            重新处理
          </Button>
        )}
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
      const blocked = !!defect.needsRecheck || !!defect.rechecking || accepting
      return (
        <Bar left={<ReviewLinks defectId={id} />}>
          <Button variant="outline" onClick={() => openDialog({ kind: 'pass', defectId: id })}>
            <SkipForward />
            跳过
          </Button>
          <Button variant="danger" onClick={() => openDialog({ kind: 'reject', defectId: id })}>
            <X />
            拒绝
          </Button>
          <Button
            variant="good"
            size="lg"
            disabled={blocked}
            title={acceptTitle(defect)}
            onClick={() => openDialog({ kind: 'accept', defectId: id })}
          >
            <Check />
            {defect.acceptError ? '重试接受' : '接受并发布'}
          </Button>
        </Bar>
      )
    }

    case 'analyzing':
      return (
        <Bar hint="暂停后会保存当前进度,之后可以从这里接着处理">
          <Button variant="outline" onClick={() => void actions.pauseDefect(id)}>
            <Pause />
            暂停修复
          </Button>
        </Bar>
      )

    case 'paused': {
      const mine = listsOf(lists, id)
      const live = mine.some((l) => l.state === 'running' || l.state === 'queued')
      if (defect.pause?.cause === 'preempted' && live) return <Bar hint="紧急处理完成后会自动恢复,无需手动操作" />
      return (
        <Bar
          hint={
            mine.length
              ? `继续后从「${STEPS[defect.step ?? 0]}」接着处理,不会重复已完成的步骤`
              : `继续后重新排队,由自动处理从「${STEPS[defect.step ?? 0]}」接着处理`
          }
        >
          <Button onClick={() => void actions.resumeDefect(id)}>
            <Play />
            继续修复
          </Button>
        </Bar>
      )
    }

    case 'waiting_reply':
      return (
        <Bar hint="对方回复后会自动继续。等不及可以催一下,或不等了直接用现有信息判断">
          <Button variant="outline" onClick={() => openDialog({ kind: 'pass', defectId: id })}>
            <SkipForward />
            跳过
          </Button>
          <Button variant="outline" onClick={() => void actions.nudge(id).catch(() => {})}>
            <BellRing />
            催一下
          </Button>
          <Button onClick={() => void actions.continueWaiting(id)}>
            <Play />
            继续处理
          </Button>
        </Bar>
      )

    case 'queued': {
      const info = queuedInfo(defect, lists, defectMap)
      if (info.kind !== 'listed' || !info.startLabel) return null
      return (
        <Bar hint="开始后,AI 会按清单顺序逐个修复">
          <Button onClick={() => void actions.startList(info.list.id)}>
            <Play />
            {info.startLabel}「{info.list.name}」
          </Button>
        </Bar>
      )
    }
  }
  return null
}

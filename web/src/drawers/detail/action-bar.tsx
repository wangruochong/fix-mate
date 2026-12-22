import { BellRing, Check, ChevronRight, Code2, ExternalLink, Play, RotateCcw, SkipForward, X } from 'lucide-react'
import { actions } from '@/api/actions'
import { useSetup } from '@/api/queries'
import { Spinner } from '@/components/common/feedback'
import { Button } from '@/components/ui/button'
import { isReleaseLocked } from '@/lib/accept'
import { continueLabel, fixSteps, isFinal, needsReprocess } from '@/lib/defect'
import { nextReviewFor } from '@/lib/detail'
import { workspaceBranch } from '@/lib/settings'
import { notify } from '@/lib/toast'
import { useAccepting } from '@/lib/use-accepting'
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
 * 重新处理:结合新的补充信息,保留已有的探索(AI 会话、分支、费用、补充),只丢弃已有结论,回到待处理队列。
 * 待审核时原方案会被替换,所以先弹确认框;其它状态直接做。
 */
function ReprocessButton({ defect, compact = false }: { defect: Defect; compact?: boolean }) {
  const openDialog = useUi((s) => s.openDialog)
  // 点了界面立刻按「回到队列」显示(乐观更新);后端读完飞书最新内容后才算成功,失败时由 call 弹出原因并恢复
  const run = () =>
    actions.reprocess(defect.id).then(
      () => notify.success('已加入待处理队列', '将结合补充信息重新处理'),
      () => {},
    )
  return (
    <Button
      variant="outline"
      size={compact ? 'icon' : 'default'}
      aria-label="重新处理"
      title="结合新的补充信息,保留已有的探索,重新判断并处理"
      onClick={() => (defect.state === 'review' ? openDialog({ kind: 'reprocess', defectId: defect.id }) : void run())}
    >
      <RotateCcw />
      {!compact && '重新处理'}
    </Button>
  )
}

/** 「接受并发布」的悬停说明:接受前要知道会发生什么,以及为什么现在点不了、或者要重试。 */
function acceptTitle(defect: Defect, branch: string) {
  if (defect.acceptError && !defect.acceptError.kind) {
    if (defect.acceptError.step === 4) return '请先在 Jenkins 核对 OTA 是否已发布，重试可能触发新构建'
    return '上次接受没有完成,重试会从失败的那一步继续,已完成的步骤不会重做'
  }
  if (defect.needsRecheck) return `接受时会先拉取最新 ${branch},并在最新代码上核对这个方案`
  if (defect.projectIssue) return defect.projectIssue
  return `接受后将 cherry-pick 到 ${branch}、push 并通过 Jenkins 打 OTA`
}

/**
 * 待审核时放在底部栏左侧的两个入口:在外部应用里查看这个修复。
 * 它们和右边的「跳过 / 拒绝 / 接受并发布」不是同等的功能(只是辅助查看),所以分在两侧,不混在一起。
 * 两个都打开同一个审核目录(停在这个修复的提交上),只是用不同的应用:git 客户端看 diff,编辑器看整个项目。
 */
export function ReviewLinks({ defectId, conflict = false, shortcuts = true }: { defectId: string; conflict?: boolean; shortcuts?: boolean }) {
  // 有冲突现场时,这两个按钮打开的是缺陷自己的冲突现场目录:要在里面解决冲突,不能再说「不要修改」
  const note = conflict
    ? '打开的是这个缺陷自己的冲突现场(变基停在冲突上,不会被别的缺陷的审核覆盖):请在这里解决冲突,`git add` 后 `git rebase --continue`(Fork 里点「继续变基」),然后回来点「我已解决冲突」。'
    : '打开的是 FixMate 专门的审核目录,只用来查看,请不要在里面修改,下次打开时会被覆盖。'
  return (
    <>
      <OpenButton
        label="去审核"
        shortcut={shortcuts ? 'openReview' : undefined}
        icon={ExternalLink}
        title="用你设置的 git 客户端查看这次修复的改动"
        run={() => actions.openReview(defectId)}
        doneTitle="已打开审核目录"
        doneBody={`在 git 客户端里查看这个修复的改动,看完回到这里接受或拒绝。${note}`}
      />
      <OpenButton
        label="在编辑器中打开"
        shortcut={shortcuts ? 'openEditor' : undefined}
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
export function ActionBar({ defect, lists, defects }: { defect: Defect; lists: DefectList[]; defects: Defect[] }) {
  const openDialog = useUi((s) => s.openDialog)
  const openDetail = useUi((s) => s.openDetail)
  const viewListId = useUi((s) => s.viewListId)
  const accepting = !!useAccepting(defect)
  const setup = useSetup().data
  const autoOn = setup?.settings.autoProcess ?? true
  const branch = defect.targetBranch || workspaceBranch(setup) || '主分支'
  const id = defect.id

  // 已跳过、已拒绝:补充信息后(或 AI 判断错了)可以重新处理。已接受的已经 push 并打了包,不能重来
  const canReprocess = defect.state === 'passed' || defect.state === 'rejected'
  // 终态之后,如果还有待审核的缺陷,引导去下一个
  if (isFinal(defect)) {
    const r = nextReviewFor(defect, defects, lists, viewListId)
    if (!r && !canReprocess) return null
    return (
      <Bar
        hint={
          canReprocess || !r
            ? '在飞书或上面的「补充信息」里补充后,点「重新处理」,会结合最新内容重新判断,已有的探索会保留'
            : `${r.list ? `「${r.list.name}」里` : ''}还有 ${r.count} 个待审核的缺陷`
        }
      >
        {canReprocess && <ReprocessButton defect={defect} />}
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
      const conflict = defect.acceptError?.kind === 'conflict' && !accepting // 有没解决的冲突:接受按钮不可用,要先解决
      // 接受失败(普通失败,不是冲突或方案被调整)时做到了哪一步:第 3 步(索引 2)删了临时分支,第 4 步(索引 3)推送到 main
      const failedAt = defect.acceptError && !defect.acceptError.kind ? defect.acceptError.step : -1
      const releaseLocked = isReleaseLocked(defect) // 已开始合入或推送,只能重试接受
      const branchGone = failedAt >= 2 // 临时分支可能已删:去审核、在编辑器中打开会找不到分支
      // 接受中、已推送的失败:只给「查看进度」或「重试接受」,跳过、拒绝、重新处理、去审核都没有意义(后端也会拒绝)
      const locked = accepting || releaseLocked
      const lockedHint = accepting ? '正在接受并发布,完成前不能跳过、拒绝或重新处理'
        : failedAt === 4 ? `修复已经推送到 ${branch}，请先核对 Jenkins 构建是否已发布。`
          : defect.releaseLocked ? '这次接受已有进度，请重试接受以完成剩下的发布步骤。'
            : `修复已经推送到 ${branch},只能重试接受,完成剩下的发布步骤`
      const acceptButton = (
        <Button
          variant="good"
          size="lg"
          data-shortcut="accept"
          disabled={conflict}
          title={accepting ? '接受正在后台进行,点开查看进度' : conflict ? '有没解决的冲突:请先解决冲突并 git rebase --continue,再点「我已解决冲突」' : acceptTitle(defect, branch)}
          onClick={() => openDialog({ kind: 'accept', defectId: id })}
        >
          {accepting ? <Spinner className="size-4" /> : <Check />}
          {accepting ? '查看接受进度' : releaseLocked || (defect.acceptError && !defect.acceptError.kind) ? '重试接受' : '接受并发布'}
        </Button>
      )
      if (locked) return <Bar hint={lockedHint}>{acceptButton}</Bar>
      return (
        <Bar
          left={
            <>
              {!branchGone && <ReviewLinks defectId={id} conflict={conflict} />}
              {/* 待审核的底部栏已经很挤,只放图标 */}
              <ReprocessButton defect={defect} compact />
            </>
          }
        >
          <Button variant="outline" data-shortcut="pass" onClick={() => openDialog({ kind: 'pass', defectId: id })}>
            <SkipForward />
            跳过
          </Button>
          <Button variant="danger" data-shortcut="reject" onClick={() => openDialog({ kind: 'reject', defectId: id })}>
            <X />
            拒绝
          </Button>
          {acceptButton}
        </Bar>
      )
    }

    case 'paused':
      if (defect.pause?.cause === 'preempted') {
        return autoOn || !defect.pause.yielded ? (
          <Bar hint="按处理顺序轮到它时会自动恢复,无需手动操作" />
        ) : (
          <Bar hint="自动处理已关闭,它不会自动恢复。点「继续处理」让它排进处理顺序接着做;想马上做,点右上角的「立即处理」">
            <Button onClick={() => void actions.resumeDefect(id)}>
              <Play />
              继续处理
            </Button>
          </Bar>
        )
      }
      return (
        <Bar
          hint={
            defect.pause?.reason === 'not_code'
              ? '同意 AI 的判断就点「跳过」。觉得它判断错了,先在上面的「补充信息」里写清楚,再点「重新处理」'
              : defect.pause?.reason === 'blocked'
                ? '在飞书里补全后点「重新处理」(会重新读取飞书上的最新内容)。不需要处理就点「跳过」'
                : defect.pause?.reason === 'needs_info'
                  ? `补充好之后点「${continueLabel(defect)}」,它会带着你的补充重新判断。不想做了可以跳过`
                  : `点「${continueLabel(defect)}」,它会重新排队,从「${fixSteps(branch)[defect.step ?? 0]}」接着处理,不会重复已完成的步骤。需要你先处理的问题,详情里有说明。不想做了可以跳过`
          }
        >
          <Button variant="outline" onClick={() => openDialog({ kind: 'pass', defectId: id })}>
            <SkipForward />
            跳过
          </Button>
          {needsReprocess(defect) ? (
            <ReprocessButton defect={defect} />
          ) : (
            <Button onClick={() => void actions.resumeDefect(id)}>
              <Play />
              {continueLabel(defect)}
            </Button>
          )}
        </Bar>
      )

    case 'waiting_reply':
      return (
        <Bar hint="对方回复后会自动继续。等不及可以催一下,或不等了直接用现有信息判断">
          <Button variant="outline" onClick={() => openDialog({ kind: 'pass', defectId: id })}>
            <SkipForward />
            跳过
          </Button>
          <Button
            variant="outline"
            title="再 @ 一次催一下(24 小时内限一次,不占提问次数)"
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
        <Bar
          hint={
            autoOn
              ? '按处理顺序轮到它时会自动开始,想让它先做可以置顶'
              : '自动处理已关闭,不会自动开始。点「开始处理」让它排进处理顺序,或置顶它、点右上角的「立即处理」'
          }
        >
          {!autoOn && (
            <Button
              variant="outline"
              onClick={() => void actions.startManually(id).then(
                () => notify.success('已安排手动处理', '轮到它时开始处理'),
                () => {},
              )}
            >
              <Play />
              开始处理
            </Button>
          )}
        </Bar>
      )

    case 'analyzing':
      // 处理中不给「重新处理」:点了会让正在跑的 AI 停下、丢掉结论,还要重新排队(队列里有别人就排到后面);
      // 想让它参考新信息,补充信息会自动打断当前这一轮并接着做,不丢进度
      return <Bar hint="正在处理。补充信息后会自动打断当前这一轮,带着补充接着处理" />
  }
  return null
}

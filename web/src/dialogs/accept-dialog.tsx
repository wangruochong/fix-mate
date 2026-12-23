import { useEffect, useRef, useState } from 'react'
import { Check, X } from 'lucide-react'
import { cn } from 'cn'
import { actions } from '@/api/actions'
import { useAppData, useSetup } from '@/api/queries'
import { Note, Spinner } from '@/components/common/feedback'
import { Rich } from '@/components/common/rich'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { useUi } from '@/store/ui'
import { acceptingOf } from '@/lib/accepting'
import { ACCEPT_STEP_NAMES, acceptStepText, acceptSteps, commitMessage, isReleaseLocked, lastPrefix, releaseTarget, rememberPrefix } from '@/lib/accept'
import { usesLegacyWorkspace, workspaceBranch } from '@/lib/settings'
import type { Defect } from '@/types/defect'
import { DialogShell } from './dialog-shell'

/** 接受方案:先确认,确认后展示 7 步进度,可转到后台继续。 */
export function AcceptDialog() {
  const dialog = useUi((s) => s.dialog)
  const closeDialog = useUi((s) => s.closeDialog)
  const { defectMap } = useAppData()
  const defect = dialog?.kind === 'accept' ? defectMap.get(dialog.defectId) : undefined
  return defect?.fix ? <AcceptBody key={defect.id} defect={defect} onClose={closeDialog} /> : null
}

function AcceptBody({ defect, onClose }: { defect: Defect; onClose: () => void }) {
  const live = useUi((s) => s.acceptProgress[defect.id])
  // 刷新页面后没有实时进度,但后端知道它在接受中:也显示进度,不再显示确认页
  const accepting = acceptingOf(defect, live)
  const progress = live ?? (accepting ? { step: accepting.step, ota: accepting.ota, note: accepting.note } : undefined)
  const setup = useSetup().data
  const legacy = !!setup && usesLegacyWorkspace(setup)
  // 冻结用户看到的发布目标。SSE 刷新后如果目标变了,不要默默把按钮改成确认另一个发布。
  const [target] = useState(() => releaseTarget(defect))
  const [branch] = useState(defect.fix!.branch)
  const current = releaseTarget(defect)
  const mainBranch = target.targetBranch || workspaceBranch(setup)
  const changed = (Object.keys(target) as (keyof typeof target)[]).some((key) => target[key] !== current[key])
  const locked = isReleaseLocked(defect)
  const missingTarget = !target.targetProject || !target.targetBranch || !target.fixCommit
  const targetIssue = defect.projectIssue || (missingTarget ? '还没有可确认的 Git 项目、主分支或修复提交，请检查项目配置后重试。' : '')
  // 已进入发布流程时由后端按原发布记录续跑,不因现在的项目设置或提示而拦住。
  const blocker = defect.state !== 'review' || (changed && !locked)
    ? '修复方案或发布目标已变更。请关闭窗口后重新查看并确认。'
    : legacy || locked ? '' : targetIssue
  const submitting = useRef(false)
  const step = progress?.step ?? -1
  const finished = step >= 7
  const failed = progress?.error !== undefined
  // 提交信息前缀:默认带上次填的。同一项目不同功能的前缀不一样,所以每次都可以改;重试时后端沿用第一次填的
  const [prefix, setPrefix] = useState(lastPrefix)

  const confirm = async () => {
    if (blocker || submitting.current) return
    submitting.current = true
    useUi.getState().setAcceptProgress(defect.id, { step: 0 })
    try {
      rememberPrefix(prefix)
      await actions.accept(defect.id, { prefix, ...target })
    } catch {
      useUi.getState().clearAcceptProgress(defect.id)
    } finally {
      submitting.current = false
    }
  }
  const done = () => {
    useUi.getState().clearAcceptProgress(defect.id)
    onClose()
  }
  // 确认框里按 ⌘↵ 也能确认接受(单独按 A 只是打开这个框,不会直接发布,所以这里要主动按一次)
  useEffect(() => {
    if (progress || blocker) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
        e.preventDefault()
        void confirm()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [progress, prefix, blocker])

  if (!progress) {
    return (
      <DialogShell
        open
        onClose={onClose}
        title={`接受 ${defect.id} 的修复方案`}
        desc={locked ? '确认后将继续这次发布，不会重复已完成的步骤。' : '确认后将自动完成以下步骤,无需手动操作。'}
        footer={
          <>
            <Button variant="outline" onClick={onClose}>取消</Button>
            <Button variant="good" disabled={!!blocker} onClick={() => void confirm()}>
              <Check />
              确认接受
            </Button>
          </>
        }
      >
        {!legacy && (
          <dl className="mb-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 rounded-md bg-panel-2 px-3 py-2 text-xs">
            <dt className="text-muted-foreground">目标项目</dt><dd className="min-w-0 break-all">{target.targetProject || '—'}</dd>
            <dt className="text-muted-foreground">主分支</dt><dd className="min-w-0 font-mono break-all">{target.targetBranch || '—'}</dd>
            <dt className="text-muted-foreground">Jenkins job</dt><dd className="min-w-0 font-mono break-all">{target.targetJob || '—'}</dd>
          </dl>
        )}
        {blocker && <p role="alert" className="mb-2 text-sm text-danger">{blocker}</p>}
        <ul className="flex flex-col gap-0.5">
          {acceptSteps(branch, mainBranch).map((text, i) => (
            <StepRow key={i} index={i} state="todo">
              <Rich text={text} />
            </StepRow>
          ))}
        </ul>
        <label className="mt-3 flex flex-col gap-1.5 text-xs text-muted-foreground">
          提交信息前缀(可选,例如活动名;方括号由系统加)
          <Input value={prefix} maxLength={60} onChange={(e) => setPrefix(e.target.value)} placeholder="例如 pepper_path" />
        </label>
        <Note>
          提交信息:<code className="font-mono text-xs break-all">{commitMessage(defect.id, defect.title, prefix)}</code>
        </Note>
        <Note>
          评论格式:<code className="font-mono text-xs">#{'{ota_version}'}</code>,例如 <code className="font-mono text-xs">#3.8.0.2417</code>
        </Note>
      </DialogShell>
    )
  }

  // 接受前阶段的两种结果(不是失败):冲突要用户去解决,方案被 AI 调整了要用户重新确认
  const failureKind = progress?.kind ?? defect.acceptError?.kind
  if (failed && failureKind) {
    const conflict = failureKind === 'conflict'
    return (
      <DialogShell
        open
        onClose={done}
        title={conflict ? `${defect.id} 和 ${mainBranch || '主分支'} 上的最新代码冲突` : `${defect.id} 的方案已根据最新代码调整`}
        desc={progress.error}
        footer={<Button onClick={done}>知道了</Button>}
      >
        <Note>
          {conflict
            ? '什么都没有推送,也没有打包。冲突现场已经准备在这个缺陷自己的工作目录里,详情页里有按钮可以直接打开;解决冲突并 git rebase --continue 后,点「我已解决冲突」。'
            : '什么都没有推送,也没有打包。请在详情页重新看一下调整后的改动,没问题再点「接受并发布」。'}
        </Note>
      </DialogShell>
    )
  }

  // 失败:关闭时清掉进度,下次打开又是确认页;也可以直接点重试,会从失败的那一步继续
  if (failed) {
    return (
      <DialogShell
        open
        onClose={done}
        title={step < 0 ? `接受 ${defect.id} 前的检查没通过` : `接受 ${defect.id} 卡在了第 ${step + 1} 步`}
        desc={progress.error}
        footer={
          <>
            <Button variant="outline" onClick={done}>关闭</Button>
            <Button disabled={!!blocker} onClick={() => void confirm()}>重试接受</Button>
          </>
        }
      >
        {blocker && <p role="alert" className="mb-2 text-sm text-danger">{blocker}</p>}
        <ul className="flex flex-col gap-0.5">
          {acceptSteps(branch, mainBranch).map((_, i) => (
            <StepRow key={i} index={i} state={i < step ? 'ok' : i === step ? 'fail' : 'todo'}>
              <Rich text={i === step ? [`${ACCEPT_STEP_NAMES[i]}(失败)`] : acceptStepText(branch, i, step, progress.ota, mainBranch)} />
            </StepRow>
          ))}
        </ul>
        <Note>
          {step < 0
            ? '还没有做任何改动(没有 push、没有打包)。按上面的提示处理好后,点「重试接受」。'
            : '已完成的步骤不会重做。如果失败的是「打 OTA 包」或「飞书评论」,请先确认它是否已经生效,再重试。'}
        </Note>
      </DialogShell>
    )
  }

  return (
    <DialogShell
      open
      onClose={finished ? done : onClose}
      title={finished ? '已接受并发布' : `正在处理 ${defect.id}`}
      desc={finished ? '缺陷已标记为已接受。' : '请稍候,期间可以关闭窗口,过程在后台继续。'}
      footer={
        finished ? (
          <Button onClick={done}>完成</Button>
        ) : (
          <Button variant="outline" onClick={onClose}>转到后台</Button>
        )
      }
    >
      {progress.note && (
        <p className="mb-2 flex items-center gap-2 text-sm text-muted-foreground" data-testid="accept-note">
          <Spinner className="size-3.5" />
          {progress.note}
        </p>
      )}
      <ul className="flex flex-col gap-0.5">
        {acceptSteps(branch, mainBranch).map((_, i) => (
          <StepRow key={i} index={i} state={i < step ? 'ok' : i === step && (!progress.note || step > 0) ? 'run' : 'todo'}>
            <Rich text={acceptStepText(branch, i, step, progress.ota, mainBranch)} />
          </StepRow>
        ))}
      </ul>
    </DialogShell>
  )
}

function StepRow({ index, state, children }: { index: number; state: 'todo' | 'run' | 'ok' | 'fail'; children: React.ReactNode }) {
  return (
    <li className={cn('flex items-center gap-2.5 px-1 py-[7px] text-[13.5px] text-muted-foreground', state !== 'todo' && 'text-foreground', state === 'fail' && 'text-danger')}>
      <span
        className={cn(
          'grid size-5 shrink-0 place-items-center rounded-full bg-subtle text-[11px] font-bold text-faint',
          state === 'run' && 'bg-transparent',
          state === 'ok' && 'bg-success text-white',
          state === 'fail' && 'bg-danger text-white',
        )}
      >
        {state === 'ok' ? <Check className="size-3" /> : state === 'fail' ? <X className="size-3" /> : state === 'run' ? <Spinner /> : index + 1}
      </span>
      <span>{children}</span>
    </li>
  )
}

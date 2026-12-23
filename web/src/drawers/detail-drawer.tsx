import { AlertTriangle, ExternalLink, MessageSquare, X } from 'lucide-react'
import { useCallback, useState } from 'react'
import { useAppData, useSetup } from '@/api/queries'
import { Card, CardTitle, Note } from '@/components/common/feedback'
import { ACCEPT_STEP_NAMES } from '@/lib/accept'
import type { Defect } from '@/types/defect'
import { PinTag, PriorityDot, ProjectTag, StateBadge } from '@/components/common/defect-bits'
import { Tag } from '@/components/common/tag'
import { Drawer } from '@/components/drawer'
import { Button } from '@/components/ui/button'
import { ProcessNowButton } from '@/components/process-now-button'
import { feishuDefectUrl, formatCost, sourceMediaText, timeAgo } from '@/lib/format'
import { acceptingOf } from '@/lib/accepting'
import { matchesProject } from '@/lib/defect'
import { useUi } from '@/store/ui'
import { ActionBar } from './detail/action-bar'
import { ReviewNav } from './detail/review-nav'
import { useReviewShortcuts } from './detail/use-review-shortcuts'
import { ListBox } from './detail/list-box'
import { CommentsCard } from './detail/comments-card'
import { DefectDescription } from './detail/defect-description'
import { NotesSection } from './detail/notes-section'
import { StateBody } from './detail/state-body'

/** 缺陷详情:占半屏的右侧侧栏,头部、可滚动主体和底部操作栏三段。 */
export function DetailDrawer() {
  const drawer = useUi((s) => s.drawer)
  const closeDrawer = useUi((s) => s.closeDrawer)
  const { lists, defects, defectMap } = useAppData()
  const viewProject = useUi((s) => s.viewProject)
  const open = drawer?.kind === 'detail'
  const [helpOpen, setHelpOpen] = useState(false)
  const defect = open ? defectMap.get(drawer.defectId) : undefined
  const liveAccept = useUi((s) => (defect ? s.acceptProgress[defect.id] : undefined))
  const accepting = defect ? acceptingOf(defect, liveAccept) : null
  // 链接的域名和空间来自后端(已登录的飞书和设置里的空间),没有对应页面时不显示按钮
  const feishuUrl = useSetup().data?.feishuUrl ?? ''
  const openUrl = defect ? feishuDefectUrl(feishuUrl, defect.id) : null
  const toggleHelp = useCallback(() => setHelpOpen((v) => !v), [])
  const reviewScope = defect && matchesProject(defect, viewProject) && viewProject !== null
    ? defects.filter((d) => matchesProject(d, viewProject))
    : defects
  useReviewShortcuts(defect, reviewScope, toggleHelp)

  return (
    <Drawer open={open && !!defect} onClose={closeDrawer}>
      {defect && (
        <>
          <div className="flex flex-none items-center gap-2.5 border-b px-5 py-[13px]">
            <span className="font-mono text-xs text-muted-foreground">{defect.id}</span>
            {/* 接受中时下面有「正在接受并发布」卡片,标题栏再显示一遍是多余的 */}
            {!accepting && <StateBadge defect={defect} />}
            <PriorityDot priority={defect.priority} />
            <PinTag defect={defect} />
            <span className="flex-1" />
            <ReviewNav defect={defect} defects={reviewScope} helpOpen={helpOpen} onHelpOpenChange={setHelpOpen} />
            <ProcessNowButton defect={defect} />
            {openUrl && (
              <Button
                variant="outline"
                size="sm"
                nativeButton={false}
                render={<a href={openUrl} target="_blank" rel="noreferrer" title={openUrl} />}
              >
                <ExternalLink />
                在飞书中打开
              </Button>
            )}
            <Button variant="ghost" size="icon" onClick={closeDrawer} title="关闭 (Esc)" aria-label="关闭">
              <X />
            </Button>
          </div>

          {/* 切换缺陷时重置滚动位置 */}
          <div key={defect.id} className="flex-1 overflow-auto px-6 pt-[22px] pb-[30px]">
            <div className="flex flex-col gap-3.5">
              <div>
                <h1 className="line-clamp-2 text-[21px] leading-snug font-semibold tracking-[0.2px]" title={defect.title}>
                  {defect.title}
                </h1>
                <div className="mt-2.5 flex flex-wrap gap-1.5">
                  <Tag>{defect.type}</Tag>
                  <ProjectTag defect={defect} />
                  {defect.creatorName ? <Tag>创建人 {defect.creatorName}</Tag> : defect.reporter && <Tag>报告人 {defect.reporter}</Tag>}
                  <Tag>{timeAgo(defect.createdAt)}</Tag>
                  {defect.cost !== undefined && <Tag title="到目前为止花在 Claude 上的费用(判断和修复累计)">花费 {formatCost(defect.cost)}</Tag>}
                </div>
              </div>

              {/* 需求和版本只是背景信息,不用卡片占位置 */}
              <div className="flex flex-col gap-1.5 px-0.5">
                <MetaRow label="关联需求" value={defect.requirement} />
                <MetaRow label="规划版本" value={defect.version} />
              </div>

              {defect.projectIssue && (
                <Card tone="warn">
                  <CardTitle icon={AlertTriangle}>项目配置提示</CardTitle>
                  <p className="opacity-90">{defect.projectIssue}</p>
                </Card>
              )}

              {defect.sourceChanged && (
                <Card tone="warn">
                  <CardTitle icon={AlertTriangle}>飞书上的内容有更新</CardTitle>
                  <p className="opacity-90">标题、描述等已经同步到这里,但 AI 之前的结论是基于旧内容得出的。需要的话点「重新处理」,让 AI 按最新内容再判断。</p>
                </Card>
              )}

              <Card>
                <CardTitle icon={MessageSquare} sub="来自飞书">
                  缺陷描述
                </CardTitle>
                <DefectDescription key={defect.id} defectId={defect.id} description={defect.description} openUrl={openUrl} />
                {sourceMediaText(defect.sourceMedia) && (
                  <p className="mt-2 text-xs text-faint" data-testid="source-media">
                    {sourceMediaText(defect.sourceMedia)}
                  </p>
                )}
              </Card>

              <NotesSection defect={defect} />

              {/* 等对方回复时默认展开:就是在等这里的回复;其它时候收起,用到才去飞书读 */}
              <CommentsCard
                key={defect.id}
                defectId={defect.id}
                defaultOpen={defect.state === 'waiting_reply'}
                fallback={defect.state === 'waiting_reply' ? defect.wait?.thread : undefined}
              />

              <StateBody defect={defect} defects={defects} />

              <ListBox defect={defect} lists={lists} />
              {!accepting && <AcceptFailure defect={defect} />}
            </div>
          </div>

          <ActionBar defect={defect} lists={lists} defects={reviewScope} />
        </>
      )}
    </Drawer>
  )
}

function AcceptFailure({ defect }: { defect: Defect }) {
  const error = defect.acceptError
  if (defect.state !== 'review' || !error || error.kind) return null
  const { step, message } = error
  return (
    <Card tone="warn" data-testid="accept-failure-detail">
      <CardTitle icon={AlertTriangle}>
        {step < 0 ? '接受前的检查没通过' : `接受卡在了第 ${step + 1} 步「${ACCEPT_STEP_NAMES[step]}」`}
      </CardTitle>
      <p className="whitespace-pre-line break-words opacity-90">{message}</p>
      <Note>
        {step < 0
          ? '没有推送或打包。按上面的提示处理好后，再点「重试接受」。'
          : step === 4
            ? '修复已推送，飞书尚未回写。请先在 Jenkins 核对 OTA 是否已经发布，再决定是否重试。'
            : step === 6
              ? '请先去飞书核对版本号评论是否已发出，再决定是否重试。'
              : '前面已完成的步骤不会重做。按上面的提示处理后，可从这一步继续。'}
      </Note>
    </Card>
  )
}

function MetaRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-start gap-3.5 text-[13px]">
      <label className="w-[58px] flex-none pt-px text-xs text-faint">{label}</label>
      <span className="line-clamp-2 min-w-0 flex-1 leading-normal" title={value}>
        {value}
      </span>
    </div>
  )
}

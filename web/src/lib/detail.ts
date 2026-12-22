import type { Defect, RichText } from '@/types/defect'
import type { DefectList } from '@/types/list'

/** 已暂停缺陷的「已保存的中间结果」,由暂停时所处的步骤、已有结果和分支名生成。 */
export function partialResult(d: Pick<Defect, 'id' | 'step' | 'pause' | 'targetBranch'>, mainBranch = d.targetBranch || 'main'): RichText[] {
  const step = d.step ?? 0
  const lines: RichText[] = []
  lines.push(
    step >= 1
      ? [`判断完成:可通过修改代码解决,置信度 ${d.pause?.confidence ?? 90}%`]
      : ['正在分析缺陷描述,还没有得出结论'],
  )
  if (step >= 2) {
    lines.push([`已基于 ${mainBranch} 创建临时分支 `, { code: `fixmate/${d.id}` }])
    lines.push([d.pause?.note ?? '已定位到相关代码,已完成的修改保存在临时分支上'])
    lines.push(['暂停时未提交的修改保存在该缺陷独立的工作目录里,不影响你自己的工作区'])
  }
  return lines
}

/**
 * 缺陷进入终态后,下一个待审核的缺陷。
 * 正在看某个清单(且缺陷在其中)时只在这个清单里找,否则在全部缺陷里找。defects 是后端给的顺序。
 */
export function nextReviewFor(d: Pick<Defect, 'id'>, defects: Defect[], lists: DefectList[], viewListId: string | null) {
  const viewing = viewListId ? lists.find((l) => l.id === viewListId) : undefined
  const scope = viewing?.defectIds.includes(d.id) ? viewing : undefined
  const reviews = defects.filter((x) => x.state === 'review' && x.id !== d.id && (!scope || scope.defectIds.includes(x.id)))
  return reviews.length ? { list: scope, next: reviews[0], count: reviews.length } : undefined
}

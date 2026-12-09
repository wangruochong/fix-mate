import type { Defect } from '@/types/defect'

/** 乐观更新:动作刚发出、后端还没回应时,界面先按预期结果显示。这里是把覆盖的改动叠到服务端数据上(纯函数)。 */
export type DefectPatch = Partial<Defect>

export function applyPatches(defects: Defect[], patches: Record<string, DefectPatch>): Defect[] {
  if (Object.keys(patches).length === 0) return defects
  return defects.map((d) => (patches[d.id] ? { ...d, ...patches[d.id] } : d))
}

/** 重新评估的预期结果:结论清掉、回到排队中(后端会按既定顺序决定是否马上开始)。 */
export const REEVALUATE_PATCH: DefectPatch = {
  state: 'queued',
  fix: undefined,
  outcome: undefined,
  pause: undefined,
  wait: undefined,
  step: undefined,
  needsRecheck: undefined,
  cached: undefined,
  acceptError: undefined,
  sourceChanged: undefined,
}

import { useUi } from '@/store/ui'
import type { Defect } from '@/types/defect'
import { acceptingOf } from './accepting'

/** 这个缺陷是不是正在接受中(见 acceptingOf)。列表行、详情、底部栏、接受框共用,保证各处说的一致。 */
export function useAccepting(defect: Pick<Defect, 'id' | 'accepting'>) {
  const live = useUi((s) => s.acceptProgress[defect.id])
  return acceptingOf(defect, live)
}

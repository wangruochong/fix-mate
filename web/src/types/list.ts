/**
 * 清单:可选的分组,用来筛选缺陷和整体置顶。清单不决定缺陷要不要处理、什么时候处理——
 * 处理顺序只由「置顶列表 + 到达顺序」决定,见设计文档第 3 节。
 */
export interface DefectList {
  id: string
  name: string
  createdAt: string
  /** 缺陷在清单中的顺序 */
  defectIds: string[]
}

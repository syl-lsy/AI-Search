/**
 * src/api/artifacts.ts — 产物域端点（api.md §5.2 列表；REQ-024 产物面板消费面）。
 * 经 src/api/client.ts 唯一出口（§8.4）；URL 契约完整路径。
 * §5.3 下载不经本模块——download_path 原样锚点跳转（AnswerActions.vue:88-91 先例），
 * 形态守卫见 src/utils/artifactDisplay.ts isArtifactDownloadPath。
 */
import { apiGet } from './client'
import type { ArtifactListData } from '@/types/api'

/**
 * §5.2 产物列表（REQ-024；后端实装状态钉注见 api.md §5.2 v1.36——列表端点未实装期
 * 真服务 404，调用方 artifactStore 静默降级不阻断答案渲染）。
 * threadId 由视图层 isUuid 收窄后传入（§8.3 路由参数纪律——AnswerView threadId computed 先例）。
 */
export function listArtifacts(threadId: string): Promise<ArtifactListData> {
  return apiGet<ArtifactListData>(`/api/v1/threads/${threadId}/artifacts`)
}

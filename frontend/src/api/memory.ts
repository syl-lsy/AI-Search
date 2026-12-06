/**
 * src/api/memory.ts — 记忆域端点（memory-api.md §4 P0 五端点；frontend-api.md §4 memoryStore 行
 * v1.51「经 api/memory.ts 唯一出口」）。经 src/api/client.ts 唯一出口；URL 契约完整路径（§8.4）；
 * 类型全部取 types/api.d.ts 镜像（§8.5）。
 *
 * P0（批次 3）只读五函数：settings GET/PUT + items 列表/单条 + profile 查看。
 * P1 端点族（手工添加/编辑/删除/清空/导出/profile 编辑/抽取任务/restore/conflicts/resolve，
 * memory-api §4.5~4.17）随批次 5/6 随批落——本批不预登（frontend-api.md §8.5 v1.51 ⑥）。
 */
import { apiGet, apiPut } from './client'
import type {
  MemoryCategory,
  MemoryItem,
  MemoryOrigin,
  MemoryProfile,
  MemorySettings,
  MemoryValidity,
  UpdateMemorySettingsRequest,
} from '@/types/api'

/**
 * §4.3 查询参数（本批内联形状——契约类型名 MemoryListQuery 归批次 5/6 镜像登记
 * 〔frontend-api.md §8.5 v1.51 ⑥「P1 面类型…本批不预登」〕，落型时以该名收编本形状，
 * api 层签名形状零变更）。P0 store 面消费 limit/offset 分页 + 过滤参数透传；
 * q/category/origin/validity 的筛选 **UI** 归 P1（批次 5/6 检索筛选族）。
 */
export interface MemoryItemsQuery {
  limit?: number
  offset?: number
  q?: string
  category?: MemoryCategory
  origin?: MemoryOrigin
  validity?: MemoryValidity | 'all'
}

/** §4.1 GET /api/v1/memory/settings —— 记忆开关（P0） */
export function fetchSettings(): Promise<MemorySettings> {
  return apiGet<MemorySettings>('/api/v1/memory/settings')
}

/** §4.2 PUT /api/v1/memory/settings —— 更新开关（至少一字段；400001 无有效字段/类型非法） */
export function updateSettings(body: UpdateMemorySettingsRequest): Promise<MemorySettings> {
  return apiPut<MemorySettings>('/api/v1/memory/settings', body)
}

/** §4.3 GET /api/v1/memory/items —— 记忆列表（P0 只读；缺省 limit=50&offset=0&validity=current） */
export function fetchItems(query: MemoryItemsQuery = {}): Promise<MemoryListData> {
  return apiGet<MemoryListData>('/api/v1/memory/items', {
    params: { limit: 50, offset: 0, ...query },
  })
}

/** §4.3 响应 data（{total, items[]} 信封内形态——memory-api.md §4.3 示例） */
export interface MemoryListData {
  total: number
  items: MemoryItem[]
}

/** §4.4 GET /api/v1/memory/items/{memory_id} —— 单条（P0；404001 不存在或不属于当前用户；
 * 路径段插值一律 encode——特殊字符防路径变形） */
export function fetchMemory(memoryId: string): Promise<MemoryItem> {
  return apiGet<MemoryItem>(`/api/v1/memory/items/${encodeURIComponent(memoryId)}`)
}

/** §4.10 GET /api/v1/memory/profile —— profile 卡查看（P0；markdown=""+updated_at=null=尚未生成） */
export function fetchProfile(): Promise<MemoryProfile> {
  return apiGet<MemoryProfile>('/api/v1/memory/profile')
}

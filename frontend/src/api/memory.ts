/**
 * src/api/memory.ts — 记忆域端点（memory-api.md §4 P0 五端点 + P1 九函数族 + 批次 6 抽取任务族；
 * frontend-api.md §4 memoryStore 行 v1.52/v1.53「经 api/memory.ts 唯一出口」+ §8.5 v1.52 ③
 * P1 函数族九函数 / v1.53 jobs 三函数唯一出口登记（与 store 动作一一同名委托））。
 * 经 src/api/client.ts 唯一出口；URL 契约完整路径（§8.4）；类型全部取 types/api.d.ts 镜像（§8.5）。
 *
 * P0（批次 3）只读五函数：settings GET/PUT + items 列表/单条 + profile 查看。
 * P1（批次 5，M6）：手工添加（§4.5）/编辑（§4.6）/删除（§4.7）/清空（§4.8）/导出（§4.9）/
 * profile 编辑（§4.11）/restore（§4.15）/conflicts 列表（§4.16）/resolve（§4.17）。
 * 抽取任务族（批次 6，M6——b3 挂账#7 核销）：列表（§4.12）/详情（§4.13）/手动触发（§4.14）。
 *
 * 错误码面（视图 toast 分支判据）：
 *  - 400001 双语义：PII 直拒（§3.2——message 契约钉死「含敏感信息，未保存」，前端按该钉值
 *    判分支走固定词条 toast、零原文回显）与参数校验（其余 message 直达 toast）；
 *  - 403001：memory_enabled=false（§4.5/§4.11/§4.14/§4.17）或画像未开启（§4.11 v1.6）；
 *  - 404001：条目不存在/越权（§4.4/4.6/4.7/4.13/4.14/4.15 单条族）；
 *  - 409004：该线程已有进行中的记忆抽取任务（§4.14 手动触发冲突——DB 部分唯一索引兜底）。
 */
import { apiDelete, apiDownload, apiGet, apiPatch, apiPost, apiPut } from './client'
import type {
  ClearMemoryRequest,
  CreateMemoryItemRequest,
  ExtractionJob,
  ExtractionJobDetail,
  ExtractionJobsQuery,
  MemoryCategory,
  MemoryClearData,
  MemoryConflictsData,
  MemoryConflictsQuery,
  MemoryDeleteData,
  MemoryItem,
  MemoryOrigin,
  MemoryProfile,
  MemorySettings,
  MemoryValidity,
  PatchMemoryItemRequest,
  ResolveConflictData,
  ResolveConflictRequest,
  SaveMemoryProfileRequest,
  TriggerExtractionData,
  UpdateMemorySettingsRequest,
} from '@/types/api'

/**
 * §4.3 查询参数（挂账#5 核销：契约类型名 MemoryListQuery 收编本形状——frontend-api.md
 * §8.5 v1.52 ③；api 层签名零变更，批次 3 期名 MemoryItemsQuery 作废）。
 * P0 store 面消费 limit/offset 分页 + 过滤参数透传；q/category/origin/validity 的筛选
 * **UI** 归后续批次（本批不展开检索筛选族）。
 */
export interface MemoryListQuery {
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

/** §4.3 GET /api/v1/memory/items —— 记忆列表（缺省 limit=50&offset=0&validity=current） */
export function fetchItems(query: MemoryListQuery = {}): Promise<MemoryListData> {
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

/* ---------------- P1 九函数族（v1.52 ③，与 store P1 动作一一同名委托） ---------------- */

/** §4.5 POST /api/v1/memory/items —— 手工添加（201；origin=user_manual、confidence=1.0。
 * 400001：text 1~500 校验/category 非法枚举/**PII 直拒**（v1.6，message 钉死）；403001：
 * memory_enabled=false） */
export function addItem(body: CreateMemoryItemRequest): Promise<MemoryItem> {
  return apiPost<MemoryItem>('/api/v1/memory/items', body)
}

/** §4.6 PATCH /api/v1/memory/items/{memory_id} —— 编辑（200 更新后条目；origin 置 user_edit、
 * 重嵌入自动执行。400001/404001；新 text PII 门 400001 v1.6） */
export function editItem(memoryId: string, body: PatchMemoryItemRequest): Promise<MemoryItem> {
  return apiPatch<MemoryItem>(`/api/v1/memory/items/${encodeURIComponent(memoryId)}`, body)
}

/** §4.7 DELETE /api/v1/memory/items/{memory_id} —— 删除（物理删除唯一出口 + before 快照审计；
 * 200 {deleted:true}；404001） */
export function removeItem(memoryId: string): Promise<MemoryDeleteData> {
  return apiDelete<MemoryDeleteData>(`/api/v1/memory/items/${encodeURIComponent(memoryId)}`)
}

/** §4.8 POST /api/v1/memory/clear —— 清空（200 {deleted:N}；scope=all 联动清空 profile v1.6；
 * **不受 memory_enabled 限制**（关闭后清空是合法高频操作）） */
export function clearAll(body: ClearMemoryRequest): Promise<MemoryClearData> {
  return apiPost<MemoryClearData>('/api/v1/memory/clear', body)
}

/** §4.9 GET /api/v1/memory/export —— 导出（200 FileResponse memories_{YYYYMMDD}_{HHmm}.json，
 * **不走成功信封**——apiDownload 直取 Blob（§2「同 artifacts download_path 用法、直接请求/保存」
 * 惯例；api.d.ts MemoryExportFile 为文件体镜像、非信封 data 形态）） */
export function exportMemory(): Promise<Blob> {
  return apiDownload('/api/v1/memory/export')
}

/** §4.11 PUT /api/v1/memory/profile —— profile 卡编辑（≤2000 字符；响应 data 同 §4.10。
 * 400001/403001（profile_enabled=false 非空拒绝 + 「画像功能未开启」；**空 markdown=清空画像，
 * 不受开关限制** v1.6；markdown PII 门 400001 直拒不落库） */
export function saveProfile(body: SaveMemoryProfileRequest): Promise<MemoryProfile> {
  return apiPut<MemoryProfile>('/api/v1/memory/profile', body)
}

/** §4.15 POST /api/v1/memory/items/{memory_id}/restore —— 恢复（superseded/stale/expired→current；
 * 归档条目按原 key 回植+重嵌入一次；superseded_by 链时间线翻转。响应 200 data 同 §4.4（MemoryItem）；
 * 404001 / 400001（current 条目无可恢复态） */
export function restoreItem(memoryId: string): Promise<MemoryItem> {
  return apiPost<MemoryItem>(`/api/v1/memory/items/${encodeURIComponent(memoryId)}/restore`)
}

/** §4.16 GET /api/v1/memory/conflicts —— 待裁决冲突列表（status 缺省 pending；
 * policy=auto_time_first 恒空；HITL 审批面数据源） */
export function loadConflicts(query?: MemoryConflictsQuery): Promise<MemoryConflictsData> {
  return apiGet<MemoryConflictsData>('/api/v1/memory/conflicts', {
    params: { status: 'pending', ...query },
  })
}

/** §4.17 POST /api/v1/memory/conflicts/{memory_id}/resolve —— 冲突裁决（verdict 四值
 * new|old|both|dismiss + note 可选；200 {resolved:true}；400001 verdict 非法/404001/403001
 * memory_enabled=false） */
export function resolveConflict(memoryId: string, body: ResolveConflictRequest): Promise<ResolveConflictData> {
  return apiPost<ResolveConflictData>(`/api/v1/memory/conflicts/${encodeURIComponent(memoryId)}/resolve`, body)
}

/* ---------------- 抽取任务族三函数（批次 6，v1.53 ③——与 store 动作一一同名委托） ---------------- */

/** §4.12 响应 data（{total, items[]} 信封内形态——memory-api.md §4.12 示例；MemoryListData 同构） */
export interface ExtractionJobsData {
  total: number
  items: ExtractionJob[]
}

/** §4.12 GET /api/v1/memory/extraction/jobs —— 抽取任务列表（缺省 limit=50&offset=0；
 * input_turn_count 只计非无痕轮〔memory-api §4.12 v1.2 注〕） */
export function loadJobs(query: ExtractionJobsQuery = {}): Promise<ExtractionJobsData> {
  return apiGet<ExtractionJobsData>('/api/v1/memory/extraction/jobs', {
    params: { limit: 50, offset: 0, ...query },
  })
}

/** §4.13 GET /api/v1/memory/extraction/jobs/{job_id} —— 任务详情（列表项字段 + applied
 * [{op,key,reason}] + input_turn_ids[]；candidates 原始输出不进 API 面；404001） */
export function jobDetail(jobId: string): Promise<ExtractionJobDetail> {
  return apiGet<ExtractionJobDetail>(`/api/v1/memory/extraction/jobs/${encodeURIComponent(jobId)}`)
}

/** §4.14 POST /api/v1/memory/extraction/jobs —— 手动触发/补偿（201 {job_id, status:"pending"}；
 * 404001 线程不存在/409004 已有 pending·running 任务/403001 memory_enabled=false；
 * **不受** implicit_learning_enabled 限制〔用户显式动作优先于自动调度开关〕；
 * 手动触发同样只消费非无痕轮〔§3.3 门控〕） */
export function triggerJob(threadId: string): Promise<TriggerExtractionData> {
  return apiPost<TriggerExtractionData>('/api/v1/memory/extraction/jobs', { thread_id: threadId })
}

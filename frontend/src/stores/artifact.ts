/**
 * src/stores/artifact.ts — artifactStore（REQ-024 产物面板数据源，frontend-api.md §5
 * ArtifactPanel 行「artifactStore（GET artifacts + export）」；api.md §5.2 消费面）。
 *
 * 职责（附属面纪律——产物区零阻断答案渲染）：
 *   - 线程门控同步 syncThread(tid, hasArtifacts)：AnswerView.loadThread（2.3 就位）唯一调用；
 *     **has_artifacts=true 才拉取**（A11 第二条 GWT 前半——纯 fast 线程零网络请求），false 一律
 *     空态零渲染（非空壳）；
 *   - 拉取 load()：GET §5.2（经 api/artifacts.ts 唯一出口）→ 信封 data 过 isArtifactListData +
 *     逐条 isArtifactListItem 守卫（畸形行静默丢弃，沿 followups 先例）→ items/total/loaded；
 *   - **失败静默**：任何失败（业务码/网络/信封畸形）只置 failed 标记 + console.warn 留痕，
 *     零 toast、零 throw——面板是附属面，拉取失败不投递任何错误反馈到主答案流；
 *   - done 对账刷新 refreshOnTurnSettled()：AnswerView 终态收敛 watch 唯一调用（轮 done→2.5
 *     对账回写终态后拾取增量产物行）；仍受 has_artifacts 门控（fast 线程全程零请求）；
 *   - in-flight 去重：在途窗口内的刷新重入合并为单次追加拉取（终态风暴收敛；
 *     挂起标记按目标线程追踪——过期响应返回不清其他线程的挂起补拉，收尾修复轮 F-C）；
 *   - 切线程竞态：响应到达时 threadId 已切 → 过期整包丢弃（不污染新线程态）。
 *   - M7 门控翻转 markArtifactsLocally(tid)（v1.56 增，REQ-077/A63⑥）：SSE done.artifacts
 *     非空 → 本地置 hasArtifacts=true + 触发 load（先翻转后刷新，不等 ThreadDetail 重取）。
 *
 * 边界注记（v1.56 清偿原缺口）：「页内首轮新产出产物不翻转本地门控」曾为已知缺口（面板待
 * 下一次进入线程才出现）——markArtifactsLocally 治本后，页内 done(artifacts) 即翻转+拉取；
 * ThreadDetail 后续对账以服务端值为准（服务端此时亦为 true，无回翻窗口）。
 */
import { ref } from 'vue'
import { defineStore } from 'pinia'

import { listArtifacts } from '@/api/artifacts'
import { isArtifactListData, isArtifactListItem } from '@/utils/guards'
import type { ArtifactListItem } from '@/types/api'

export const useArtifactStore = defineStore('artifact', () => {
  /** 当前同步线程（竞态判定的锚点；null=未同步） */
  const threadId = ref<string | null>(null)
  /** 2.3 has_artifacts 投影门控：false = 纯 fast 线程——零请求零渲染（A11 第二条 GWT） */
  const hasArtifacts = ref(false)
  /** §5.2 items（已过条目守卫；畸形行静默丢弃） */
  const items = ref<ArtifactListItem[]>([])
  /** §5.2 total（原值投影——守卫丢弃不改写 total，与列表头计数语义一致） */
  const total = ref(0)
  /** 至少一次成功拉取（面板渲染不受此限——渲染门控在组件侧 hasArtifacts ∧ items 非空） */
  const loaded = ref(false)
  /** 最近一次拉取失败标记（静默降级，零 toast 零阻断；成功拉取即复位） */
  const failed = ref(false)

  /** in-flight 防重入 + 挂起期重入合并标记（按目标线程追踪——收尾修复轮 F-C） */
  let inFlight = false
  let pendingReloadFor: string | null = null

  function resetState(): void {
    threadId.value = null
    hasArtifacts.value = false
    items.value = []
    total.value = 0
    loaded.value = false
    failed.value = false
    pendingReloadFor = null
  }

  /** 显式复位（AnswerView 线程切换清理段调用；与 syncThread 不同处=不触发拉取） */
  function reset(): void {
    resetState()
  }

  /**
   * 2.3 骨架就位后的线程同步（AnswerView.loadThread 唯一调用）：重置态 → 落门控 →
   * has_artifacts=true 才拉取（A11 GWT——纯 fast 线程零网络请求）。永不 reject（load 静默）。
   */
  function syncThread(tid: string, hasArtifactsFlag: boolean): void {
    resetState()
    threadId.value = tid
    hasArtifacts.value = hasArtifactsFlag
    if (hasArtifactsFlag) void load()
  }

  /** 拉取本体：静默语义唯一承载处——任何失败只置 failed + console.warn，零 toast 零 throw */
  async function load(): Promise<void> {
    const tid = threadId.value
    if (tid === null || !hasArtifacts.value) return
    if (inFlight) {
      pendingReloadFor = tid
      return
    }
    inFlight = true
    try {
      const data: unknown = await listArtifacts(tid)
      if (threadId.value !== tid) return // 切线程竞态：过期整包丢弃
      if (!isArtifactListData(data)) {
        failed.value = true
        console.warn('[artifactStore] 产物列表信封形态异常（静默降级）')
        return
      }
      items.value = data.items.filter(isArtifactListItem)
      total.value = data.total
      loaded.value = true
      failed.value = false
    } catch (error) {
      if (threadId.value !== tid) return
      failed.value = true
      // 附属面静默留痕（frontend-api.md §1 产物行「拉取失败静默」口径——不投递错误反馈）
      console.warn('[artifactStore] 产物列表拉取失败（静默降级，不阻断答案渲染）', error)
    } finally {
      inFlight = false
      // 挂起重入按「目标线程」调度（收尾修复轮 F-C）：A 的过期响应返回时 threadId
      // 已是 B——按本请求 tid 比对会把 B 的挂起标记一并清掉（B 补拉丢失、面板静默
      // 空态）。取标记后清零，仅当目标线程仍是当前线程时补发。
      const pendingTid = pendingReloadFor
      pendingReloadFor = null
      if (pendingTid !== null && pendingTid === threadId.value && hasArtifacts.value) {
        void load()
      }
    }
  }

  /**
   * done 对账刷新（AnswerView 轮终态收敛 watch 唯一调用）：仍受 has_artifacts 门控与
   * in-flight 去重约束；失败沿 load 静默语义（不重试不 toast——下次终态/重进线程自然重试）。
   */
  function refreshOnTurnSettled(): void {
    void load()
  }

  /**
   * M7 门控翻转（frontend-api.md §4 artifactStore 行 v1.56，REQ-077/A63⑥——上方「页内首轮
   * 不翻转」边界缺口治本）：SSE done.artifacts 非空时由 turnStore done 派发调用——本地置
   * hasArtifacts=true（先翻转，同步置位不等 ThreadDetail 重取）→ 触发 load()（后刷新）。
   * 竞态保护：tid 与当前同步线程不匹配 → 不翻转（防旧线程 done 晚到污染当前线程门控）；
   * 门控已 true → 幂等早退（不与 refreshOnTurnSettled 终态刷新叠加重复拉取）。ThreadDetail
   * 后续对账以服务端值为准（服务端此时亦为 true，无回翻窗口——syncThread 权威覆盖不变）。
   */
  function markArtifactsLocally(tid: string): void {
    if (threadId.value !== tid) return
    if (hasArtifacts.value) return
    hasArtifacts.value = true
    void load()
  }

  return {
    threadId,
    hasArtifacts,
    items,
    total,
    loaded,
    failed,
    syncThread,
    refreshOnTurnSettled,
    markArtifactsLocally,
    reset,
  }
})

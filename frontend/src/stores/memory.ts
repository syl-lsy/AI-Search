/**
 * src/stores/memory.ts — memoryStore（frontend-api.md §4 memoryStore 行；v1.51 P0/P1 分期细化 +
 * v1.52 P1 动作面收编定名。setup store，§8.2）。
 *
 * P0 面（批次 3 已落）：settings（三键含 profile_enabled〔v1.6 默认 false〕+ updated_at，
 * memory-api §4.1）、记忆列表/分页（页码状态机——KbDocPagination 整页替换语义先例）/
 * profile 卡（§4.10 空文档占位）。
 * P1 面（本批，v1.52 ② 收编定名——动作与 api/memory.ts P1 九函数族一一同名委托）：
 * addItem(body)/editItem(memoryId, body)/removeItem(memoryId)/clearAll(body)/exportMemory()/
 * saveProfile(body)/restoreItem(memoryId)/loadConflicts(query?)/resolveConflict(memoryId, body)
 * （api.md 总表 #25~30+#45~47）；v1.2 期占位签名 save()/edit(id)/remove(id)/clearAll(scope)/
 * export()/search(q) 随 v1.52 收编作废；loadJobs()（§4.12~4.14 抽取任务族）归批次 6；
 * 检索筛选不设独立 search 动作——复用既有 fetch()/listQuery 扩参（MemoryListQuery，api 层
 * 签名零变更，挂账#5）。
 *
 * 动作（P0 只读四动作 + 翻页承载）：loadSettings() / toggle(key) / fetch()（首屏，回第 1 页）/
 * goToPage(p)（页码翻页，fetch 的翻页承载） / loadProfile()。全部经 src/api/memory.ts 唯一出口；
 * 不受无痕门控（控制面照常——memory-api §4 澄清/§0a 矩阵行 6）。
 *
 * 错误语义（与 kbStore 同族）：
 *  - loadSettings/toggle/loadProfile 及 P1 写动作失败上抛由视图 toast 服务端 message
 *    （§2 信封约定；400001 双语义——PII 直拒按契约钉死 message 判固定词条分支，其余校验
 *    message 直达；404001 单条族走视图 goneToast 分支）；
 *  - fetch/goToPage 失败上抛且记 itemsError——视图渲染列表错误条+重试（设计稿交互态 10/B 板
 *    err-panel 显式呈现，管理面错误不静默——与轮内「记忆故障静默降级」REQ-035 分域）。
 *  - toggle：乐观翻转 + PUT {key:next} 至少一字段 → 失败回滚 + 400001 兜底 toast（视图）；
 *    在途防重入（togglingKeys）；settings 未加载时 no-op。
 *  - P1 写动作 =「写成功 → 权威回写/刷新」形态（无乐观投影可回滚）；写后列表刷新失败不吞写
 *    成功事实（刷新错误静默——itemsError 状态承载，写结果上抛前已成立）。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import * as memoryApi from '@/api/memory'
import type { MemoryListQuery } from '@/api/memory'
import type {
  ClearMemoryRequest,
  CreateMemoryItemRequest,
  MemoryClearData,
  MemoryConflictItem,
  MemoryConflictsData,
  MemoryConflictsQuery,
  MemoryItem,
  MemoryProfile,
  MemorySettings,
  MemoryDeleteData,
  PatchMemoryItemRequest,
  ResolveConflictData,
  ResolveConflictRequest,
  SaveMemoryProfileRequest,
} from '@/types/api'

/** §4.3 每页 50（GET /memory/items 缺省形态；threads §2.2 / kb §4.3 每页 50 同款先例） */
const PAGE_SIZE = 50

export type MemorySettingsKey = keyof Pick<
  MemorySettings,
  'memory_enabled' | 'implicit_learning_enabled' | 'profile_enabled'
>

export const useMemoryStore = defineStore('memory', () => {
  /* ---------- settings（§4.1/4.2） ---------- */
  const settings = ref<MemorySettings | null>(null)
  const settingsLoading = ref(false)
  /** toggle 在途键集（防重入 + 视图开关冻结投影） */
  const togglingKeys = ref<Set<MemorySettingsKey>>(new Set())

  /** 在途开关投影（视图消费：switch disabled/冻结） */
  function toggling(key: MemorySettingsKey): boolean {
    return togglingKeys.value.has(key)
  }

  /** §4.1 GET settings（失败上抛——视图 toast 服务端 message；管理面错误显式呈现原则） */
  async function loadSettings(): Promise<MemorySettings> {
    settingsLoading.value = true
    try {
      const data = await memoryApi.fetchSettings()
      settings.value = data
      return data
    } finally {
      settingsLoading.value = false
    }
  }

  /**
   * §4.2 PUT settings 开关切换（三键同族）：乐观翻转 → PUT {key:next}（至少一字段契约）→
   * 响应权威回写（updated_at 随响应）；失败回滚 + 上抛（视图 toast——400001 兜底等）。
   * settings 未加载（null）时 no-op（开关区未就绪不发送写请求）。
   */
  async function toggle(key: MemorySettingsKey): Promise<void> {
    if (settings.value === null || togglingKeys.value.has(key)) return
    const prev = settings.value
    const next = !prev[key]
    // 乐观翻转（响应式 Set 替换保投影）
    settings.value = { ...prev, [key]: next }
    togglingKeys.value = new Set(togglingKeys.value).add(key)
    try {
      settings.value = await memoryApi.updateSettings({ [key]: next })
    } catch (error) {
      settings.value = prev // 回滚（400001 兜底/网络错——服务端 message 由视图 toast）
      throw error
    } finally {
      const rest = new Set(togglingKeys.value)
      rest.delete(key)
      togglingKeys.value = rest
    }
  }

  /* ---------- 条目列表（§4.3：页码整页替换状态机，KbDocPagination 先例） ---------- */
  const items = ref<MemoryItem[]>([])
  const itemsTotal = ref(0)
  const currentPage = ref(1)
  const loadingItems = ref(false)
  const loadingPage = ref(false)
  const itemsError = ref<string | null>(null)
  /** P0 缺省 validity=current（§4.3 缺省语义；检索筛选扩参经 listQuery） */
  const listQuery = ref<MemoryListQuery>({})
  /** 总页数（页码控件数据源）：ceil(total/pageSize)；空库=1 页（钳制下界） */
  const totalPages = computed(() => Math.max(1, Math.ceil(itemsTotal.value / PAGE_SIZE)))

  /**
   * 当前页拉取内核（页替换语义）：limit=50&offset=(currentPage-1)*50 整页替换 + itemsTotal；
   * loadingPage 防重入；删除致当前页超出末页（空页）→ 自愈回退末页重拉一次（末页必非空，
   * kbStore 同款）。
   */
  async function refreshCurrentPage(): Promise<void> {
    if (loadingPage.value) return
    loadingPage.value = true
    try {
      const offset = (currentPage.value - 1) * PAGE_SIZE
      const data = await memoryApi.fetchItems({ ...listQuery.value, limit: PAGE_SIZE, offset })
      items.value = data.items
      itemsTotal.value = data.total
      if (data.items.length === 0 && data.total > 0 && currentPage.value > 1) {
        currentPage.value = totalPages.value
        loadingPage.value = false
        await refreshCurrentPage()
        return
      }
    } finally {
      loadingPage.value = false
    }
  }

  /**
   * 首屏/重置：回第 1 页 + itemsError 清位；失败记 itemsError（视图错误条+重试）并上抛
   * （视图 catch 静默——错误条已显式呈现，避免 toast 双报）。
   */
  async function fetch(): Promise<void> {
    currentPage.value = 1
    loadingItems.value = true
    itemsError.value = null
    try {
      await refreshCurrentPage()
    } catch (error) {
      itemsError.value = error instanceof Error ? error.message : String(error)
      throw error
    } finally {
      loadingItems.value = false
    }
  }

  /**
   * 页码翻页（KbDocPagination @change 承载）：边界钳制 1..totalPages、同页 no-op、防重入；
   * 失败记 itemsError + 上抛（同 fetch 错误语义）。
   */
  async function goToPage(page: number): Promise<void> {
    const target = Math.min(Math.max(1, Math.floor(page)), totalPages.value)
    if (loadingPage.value || target === currentPage.value) return
    const prevPage = currentPage.value
    currentPage.value = target
    itemsError.value = null
    try {
      await refreshCurrentPage()
    } catch (error) {
      currentPage.value = prevPage // 翻页失败回退原页（列表内容保持一致）
      itemsError.value = error instanceof Error ? error.message : String(error)
      throw error
    }
  }

  /* ---------- profile 卡（§4.10） ---------- */
  const profile = ref<MemoryProfile | null>(null)
  const profileLoading = ref(false)

  /** §4.10 GET profile（markdown=""+updated_at=null = 尚未生成空态；失败上抛——视图 toast） */
  async function loadProfile(): Promise<MemoryProfile> {
    profileLoading.value = true
    try {
      const data = await memoryApi.fetchProfile()
      profile.value = data
      return data
    } finally {
      profileLoading.value = false
    }
  }

  /* ---------- P1 写面（§4.5~4.9/4.15~4.17；v1.52 收编定名，api/memory.ts 同名委托） ---------- */

  /**
   * §4.5 手工添加（POST；origin=user_manual、confidence=1.0）：成功后回第 1 页刷新
   * （新条目按 updated_at 落首屏）；400001（1~500 校验/category 枚举/**PII 直拒**）/403001
   * （memory_enabled=false）上抛由视图 toast。添加成功后列表刷新失败不吞写成功事实
   * （静默——itemsError 状态承载）。
   */
  async function addItem(body: CreateMemoryItemRequest): Promise<MemoryItem> {
    const created = await memoryApi.addItem(body)
    try {
      await fetch()
    } catch {
      // 写已成功；刷新失败由 itemsError 显式呈现，不覆盖成功结果
    }
    return created
  }

  /**
   * §4.6 编辑（PATCH；origin 置 user_edit、重嵌入自动执行）：响应权威替换 items 中对应条
   * （就地替换保排序/分页位置，零整页重拉）。400001（校验/PII）/404001 上抛。
   */
  async function editItem(memoryId: string, body: PatchMemoryItemRequest): Promise<MemoryItem> {
    const edited = await memoryApi.editItem(memoryId, body)
    items.value = items.value.map((it) => (it.memory_id === edited.memory_id ? edited : it))
    return edited
  }

  /**
   * §4.7 物理删除（DELETE；物理删除唯一出口 + before 快照审计）：本地移除 + total-1 +
   * 当前页刷新（空页自愈在 refreshCurrentPage 内建）。404001 上抛（视图 goneToast）。
   */
  async function removeItem(memoryId: string): Promise<MemoryDeleteData> {
    const result = await memoryApi.removeItem(memoryId)
    items.value = items.value.filter((it) => it.memory_id !== memoryId)
    itemsTotal.value = Math.max(0, itemsTotal.value - 1)
    try {
      await refreshCurrentPage()
    } catch {
      // 删除已成功；刷新失败由 itemsError 承载
    }
    return result
  }

  /**
   * §4.8 清空（POST clear；scope=all|auto，**不受 memory_enabled 限制**）：返回删除数；
   * scope=all 联动清空 profile（§4.8 v1.6）——服务端已清，前端同步权威态（重载 profile，
   * 失败静默不吞清空成功）。400001/网络错上抛。
   */
  async function clearAll(body: ClearMemoryRequest): Promise<MemoryClearData> {
    const result = await memoryApi.clearAll(body)
    try {
      await fetch()
    } catch {
      // 清空已成功；刷新失败由 itemsError 承载
    }
    if (body.scope === 'all') {
      try {
        await loadProfile()
      } catch {
        // 画像权威态刷新失败静默（下次进入页面重拉）
      }
    }
    return result
  }

  /** §4.9 导出（GET export FileResponse 不走信封）：透传 Blob（保存动作由组件承载——
   * a.download 契约文件名模式，store 零 DOM 副作用）。失败上抛（视图 toast）。 */
  async function exportMemory(): Promise<Blob> {
    return memoryApi.exportMemory()
  }

  /**
   * §4.11 profile 卡编辑（PUT ≤2000 字符；响应权威回写 profile 态）：403001（画像未开启，
   * v1.6——**空 markdown=清空画像不受开关限制**）/400001（含 PII 直拒不落库）上抛。
   */
  async function saveProfile(body: SaveMemoryProfileRequest): Promise<MemoryProfile> {
    const saved = await memoryApi.saveProfile(body)
    profile.value = saved
    return saved
  }

  /**
   * §4.15 恢复（superseded/stale/expired→current；归档条目按原 key 回植+重嵌入一次）：
   * 恢复改写 validity/updated_at 排序位 → 当前页刷新取权威序。404001 / 400001（current
   * 条目无可恢复态）上抛。
   */
  async function restoreItem(memoryId: string): Promise<MemoryItem> {
    const restored = await memoryApi.restoreItem(memoryId)
    try {
      await refreshCurrentPage()
    } catch {
      // 恢复已成功；刷新失败由 itemsError 承载
    }
    return restored
  }

  /* ---------- P1 冲突裁决面（§4.16/4.17，HITL 异步审批——ADR-M5 管理面承载） ---------- */

  /** §4.16 待裁决冲突列表（status 缺省 pending；policy=auto_time_first 恒空）。失败上抛（视图 toast）。 */
  const conflicts = ref<MemoryConflictItem[]>([])
  const conflictsLoading = ref(false)

  async function loadConflicts(query?: MemoryConflictsQuery): Promise<MemoryConflictsData> {
    conflictsLoading.value = true
    try {
      const data = await memoryApi.loadConflicts(query)
      conflicts.value = data.items
      return data
    } finally {
      conflictsLoading.value = false
    }
  }

  /**
   * §4.17 冲突裁决（verdict 四值 new|old|both|dismiss + note 可选）：成功后冲突列表重载
   * （提交后本卡消失）+ 列表刷新（裁决改写 validity 排序位，设计稿「提交后本卡消失、列表
   * 即时刷新」）。失败上抛（卡片保留可重试——400001 verdict 非法/404001/403001）。
   */
  async function resolveConflict(memoryId: string, body: ResolveConflictRequest): Promise<ResolveConflictData> {
    const result = await memoryApi.resolveConflict(memoryId, body)
    try {
      await loadConflicts()
    } catch {
      // 裁决已成功；冲突列表重载失败静默（下次进入页面重拉）
    }
    try {
      await refreshCurrentPage()
    } catch {
      // 列表刷新失败由 itemsError 承载
    }
    return result
  }

  return {
    // settings
    settings,
    settingsLoading,
    loadSettings,
    toggle,
    toggling,
    // items（分页）
    items,
    itemsTotal,
    currentPage,
    totalPages,
    loadingItems,
    loadingPage,
    itemsError,
    listQuery,
    fetch,
    goToPage,
    // profile
    profile,
    profileLoading,
    loadProfile,
    // P1 写面（v1.52 收编定名——api/memory.ts 九函数族同名委托）
    addItem,
    editItem,
    removeItem,
    clearAll,
    exportMemory,
    saveProfile,
    restoreItem,
    // P1 冲突裁决面（§4.16/4.17）
    conflicts,
    conflictsLoading,
    loadConflicts,
    resolveConflict,
  }
})

/**
 * src/stores/memory.ts — memoryStore（frontend-api.md §4 memoryStore 行；v1.51 P0/P1 分期细化，
 * P0 归批次 3。setup store，§8.2）。
 *
 * P0 面（本批）：settings（三键含 profile_enabled〔v1.6 默认 false〕+ updated_at，memory-api §4.1）、
 * 记忆列表/分页（页码状态机——KbDocPagination 整页替换语义先例）/profile 卡（§4.10 空文档占位）。
 * P1 面（批次 5/6，分期注不展开——v1.2 登记签名保留）：search(q)/save()/edit(id)/remove(id)/
 * clearAll(scope)/export()/saveProfile()/loadJobs() + restore(id)/resolveConflict(id, verdict)。
 *
 * 动作（契约 P0 只读四动作 + 翻页承载）：loadSettings() / toggle(key) / fetch()（首屏，回第 1 页）/
 * goToPage(p)（页码翻页，fetch 的翻页承载） / loadProfile()。全部经 src/api/memory.ts 唯一出口；
 * 不受无痕门控（控制面照常——memory-api §4 澄清/§0a 矩阵行 6）。
 *
 * 错误语义（与 kbStore 同族）：
 *  - loadSettings/toggle/loadProfile 失败上抛由视图 toast 服务端 message（§2 信封约定）；
 *  - fetch/goToPage 失败上抛且记 itemsError——视图渲染列表错误条+重试（设计稿交互态 10/B 板
 *    err-panel 显式呈现，管理面错误不静默——与轮内「记忆故障静默降级」REQ-035 分域）。
 *  - toggle：乐观翻转 + PUT {key:next} 至少一字段 → 失败回滚 + 400001 兜底 toast（视图）；
 *    在途防重入（togglingKeys）；settings 未加载时 no-op。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import * as memoryApi from '@/api/memory'
import type { MemoryItemsQuery } from '@/api/memory'
import type { MemoryItem, MemoryProfile, MemorySettings } from '@/types/api'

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
  /** P0 缺省 validity=current（§4.3 缺省语义；P1 检索筛选 UI 扩参） */
  const listQuery = ref<MemoryItemsQuery>({})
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
  }
})

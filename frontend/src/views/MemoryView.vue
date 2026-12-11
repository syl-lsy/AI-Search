<script setup lang="ts">
/**
 * MemoryView（/memory，M5/M6——frontend-api.md §1/§5 MemoryView 行 v1.51 P0 五块 + v1.52
 * P1 编辑面批次 5 落位；设计稿 docs/design/07-memory.html 分区照稿）。
 *
 * 页序（P0 五块 + P1 三块）：页头 → 403001 关闭态警示条 → 开关区三 Toggle 卡（+ 侧列
 * 导出/清空 P1 入口）→ profile 卡（空态两分支）→ 待裁决冲突区（P1，D9 审批卡——空不渲染）
 * → 记忆条目列表（P1 行级编辑/删除/恢复 + 加载/空/错误三态 + 页码分页 + 添加入口）。
 *
 * P1 模态编排（本页承载）：MemoryEditModal（create/edit 两用——§4.5 手工添加/§4.6 编辑）、
 * ProfileEditModal（§4.11 profile 编辑——ProfileCard 卡头编辑钮承接，f12 清偿 2026-12-10）、
 * 删除确认 ThreadModal（alertdialog——§4.7 物理删除唯一出口二次确认）、ClearConfirmModal
 * （§4.8 二次确认 + scope=all 联动清画像）、MemoryExportButton（§4.9）。
 *
 * 403001 写入口禁用投影（逐节错误面核定，不扩面）：memory_enabled=false 禁用四类——「添加记忆」
 * 钮（§4.5 有 403001）、条目行级编辑钮（§4.6 有 403001，memory-api v1.12 补登=A21 GWT⑥
 * 编辑门控，经 MemoryList→MemoryItemRow editDisabled prop 透传）、profile 编辑钮（§4.11 有
 * 403001 双语义——画像未开启侧由卡态可见性承接：未开启引导态不渲染编辑钮，经 ProfileCard
 * editDisabled prop）、手动触发钮（§4.14 有 403001）；冲突裁决钮禁用投影由 ConflictCard 内
 * 消费同一设置态（§4.17 有 403001）。删除/恢复（§4.7/4.15 错误面无 403001）与清空/导出
 * （§4.8/4.9 契约明文「不受 memory_enabled 限制」）照常可用。
 *
 * 错误语义：settings 首载失败 toast 服务端 message + 开关区错误条失败终态（重试钮重载，
 * 重试路径不 toast 双报）；profile 失败 toast 服务端 message；列表失败渲染错误条+重试；
 * P1 写面 400001 双语义分支——PII 直拒按契约钉死 message（§3.2「含敏感信息，未保存」）
 * 走固定词条 toast（零原文回显、弹窗保留可改后重试），其余 400001 校验 message 直达；
 * 404001 单条族走 goneToast 固定词条（D14 两 toast 分立）；403001 走 memoryDisabledTitle
 * 固定词条（§4.5/§4.6 v1.12——弹窗在途总开关被关的竞态兜底，A21 GWT⑥）。
 * 无痕三件照常可用（控制面不受无痕影响——memory-api §0a 矩阵行 6）；API 经 src/api/memory.ts
 * 唯一出口。
 */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import KbDocPagination from '@/components/library/KbDocPagination.vue'
import ClearConfirmModal from '@/components/memory/ClearConfirmModal.vue'
import MemoryConflictCard from '@/components/memory/MemoryConflictCard.vue'
import MemoryEditModal from '@/components/memory/MemoryEditModal.vue'
import MemoryExportButton from '@/components/memory/MemoryExportButton.vue'
import MemoryList from '@/components/memory/MemoryList.vue'
import MemoryToggle from '@/components/memory/MemoryToggle.vue'
import ProfileCard from '@/components/memory/ProfileCard.vue'
import ProfileEditModal from '@/components/memory/ProfileEditModal.vue'
import ThreadModal from '@/components/threads/ThreadModal.vue'
import UiIcon from '@/components/icons/UiIcon.vue'
import DOMPurify from 'dompurify'
import { normalizeError } from '@/api/client'
import { toast } from '@/composables/toast'
import { useMemoryStore } from '@/stores/memory'
import type { MemorySettingsKey } from '@/stores/memory'
import type { ExtractionAppliedOp, ExtractionJob, ExtractionJobDetail, ExtractionJobStatus, ExtractionTriggerType, MemoryCategory, MemoryItem } from '@/types/api'

const { t } = useI18n()
const store = useMemoryStore()

/** 三卡配置（图标/文案键映射；off 态预告文案键——profileOffHint 为契约原文） */
const TOGGLES: Array<{
  key: MemorySettingsKey
  icon: string
  iconDim?: boolean
  titleKey: string
  descKey: string
  hintKey: string
  badgeKey?: string
}> = [
  { key: 'memory_enabled', icon: 'i-memory', titleKey: 'memory.switchMaster', descKey: 'memory.switchMasterDesc', hintKey: 'memory.masterOffHint' },
  { key: 'implicit_learning_enabled', icon: 'i-refresh', titleKey: 'memory.switchLearning', descKey: 'memory.switchLearningDesc', hintKey: 'memory.learningOffHint' },
  { key: 'profile_enabled', icon: 'i-spark', iconDim: true, titleKey: 'memory.switchProfile', descKey: 'memory.switchProfileDesc', hintKey: 'memory.profileOffHint', badgeKey: 'memory.profileDefaultBadge' },
]

/** toggle 失败 toast 服务端 message（400001 兜底等——§2 信封约定；乐观回滚在 store 内完成） */
async function onToggle(key: MemorySettingsKey): Promise<void> {
  try {
    await store.toggle(key)
  } catch (error) {
    toast(normalizeError(error).message)
  }
}

/** profile 卡开启钮：走 onToggle 同族通道（乐观翻转 + PUT + 失败回滚 toast 服务端 message） */
async function onEnableProfile(): Promise<void> {
  await onToggle('profile_enabled')
}

/** 列表重试（错误条重试钮） */
async function onRetry(): Promise<void> {
  try {
    await store.fetch()
  } catch {
    // 错误条已显式呈现（itemsError），不 toast 双报
  }
}

async function onPageChange(page: number): Promise<void> {
  try {
    await store.goToPage(page)
  } catch {
    // 同上——itemsError 承载
  }
}

const settingsFailed = ref(false)
/** settings 失败终态消息（服务端 message——开关区错误条显式呈现，沿列表 err-panel 形态） */
const settingsError = ref('')

/* ---------- P1 编辑面状态（批次 5：模态编排 + 写动作 toast 分支） ---------- */

/**
 * memory-api §3.2/§4.5 契约钉死文案——400001 双语义（PII 直拒/参数校验同码）唯一可判据：
 * 命中该 message → 固定词条 toast（零原文回显）；其余 400001 为校验错误（服务端 message 直达）。
 */
const PII_REJECT_MESSAGE = '含敏感信息，未保存'

/** P1 写面错误 toast 分支：PII 400001 → 固定词条；404001 单条族 → goneToast（D14）；
 * 403001 → 关闭态固定词条（§4.5/§4.6 v1.12——弹窗在途总开关被关的竞态兜底，A21 GWT⑥；
 * 条目写面 403001 单语义=memory_enabled=false，无 profile 侧双语义判别；§4.7/4.15 错误面
 * 无 403001，分支对删除/恢复不可达为防御位）；其余 → 服务端 message 直达（§2 信封约定） */
function toastWriteError(error: unknown): void {
  const api = normalizeError(error)
  if (api.code === '400001' && api.message === PII_REJECT_MESSAGE) {
    toast(t('memory.piiRejectedSave'))
    return
  }
  if (api.code === '404001') {
    toast(t('memory.goneToast'))
    return
  }
  if (api.code === '403001') {
    toast(t('memory.memoryDisabledTitle'))
    return
  }
  toast(api.message)
}

/** §4.5 手工添加入口禁用投影（403001 门控——仅添加面；settings 未加载不预判禁用） */
const addDisabled = computed(() => store.settings !== null && store.settings.memory_enabled === false)

/* MemoryEditModal（create/edit 两用） */
const editModalOpen = ref(false)
const editMode = ref<'create' | 'edit'>('create')
/** edit 模式目标条目（§4.6 预填 + memory_id 提交键） */
const editTarget = ref<MemoryItem | null>(null)
const editSubmitting = ref(false)

function openAdd(): void {
  editMode.value = 'create'
  editTarget.value = null
  editModalOpen.value = true
}

function onRowEdit(item: MemoryItem): void {
  editMode.value = 'edit'
  editTarget.value = item
  editModalOpen.value = true
}

/** §4.6 403001 门控投影（memory_enabled=false → 条目行级编辑钮禁用——添加钮/触发钮同款
 * 先例；memory-api v1.12 补登 PATCH items 403001=A21 GWT⑥ 编辑门控；settings 未加载
 * 不预判禁用）经 MemoryList→MemoryItemRow editDisabled prop 透传（删除/恢复钮零扩面） */
const itemEditDisabled = computed(
  () => store.settings !== null && store.settings.memory_enabled === false,
)

/** §4.5/§4.6 提交：成功关弹窗（create 静默——列表刷新即反馈）；失败 toast 分支且弹窗保留
 * （PII 直拒不关弹窗——用户可改文案重试） */
async function onEditSubmit(payload: { text: string; category: MemoryCategory }): Promise<void> {
  if (editSubmitting.value) return
  editSubmitting.value = true
  try {
    if (editMode.value === 'create') {
      await store.addItem(payload)
    } else if (editTarget.value !== null) {
      await store.editItem(editTarget.value.memory_id, payload)
    }
    editModalOpen.value = false
  } catch (error) {
    toastWriteError(error)
  } finally {
    editSubmitting.value = false
  }
}

/* 删除确认（§4.7 物理删除唯一出口——alertdialog 二次确认） */
const deleteTarget = ref<MemoryItem | null>(null)
const deleteOpen = computed({
  get: () => deleteTarget.value !== null,
  set: (open: boolean) => {
    if (!open) deleteTarget.value = null
  },
})
const deleteSubmitting = ref(false)
/** 删除确认弹窗正文预览（与行内文本同源 DOMPurify 纵深） */
const deletePreviewText = computed(() => DOMPurify.sanitize(deleteTarget.value?.text ?? ''))

function onRowRemove(item: MemoryItem): void {
  deleteTarget.value = item
}

async function onDeleteConfirm(): Promise<void> {
  if (deleteTarget.value === null || deleteSubmitting.value) return
  deleteSubmitting.value = true
  try {
    await store.removeItem(deleteTarget.value.memory_id)
    deleteTarget.value = null
  } catch (error) {
    toastWriteError(error)
  } finally {
    deleteSubmitting.value = false
  }
}

/** §4.15 恢复（无确认弹窗——软失效恢复非破坏性；成功 toast restoredToast） */
async function onRowRestore(item: MemoryItem): Promise<void> {
  try {
    await store.restoreItem(item.memory_id)
    toast(t('memory.restoredToast'))
  } catch (error) {
    toastWriteError(error)
  }
}

/* ClearConfirmModal（§4.8 二次确认；scope=all 联动清画像在 store 内承接） */
const clearOpen = ref(false)
const clearSubmitting = ref(false)

async function onClearConfirm(scope: 'all' | 'auto'): Promise<void> {
  if (clearSubmitting.value) return
  clearSubmitting.value = true
  try {
    await store.clearAll({ scope })
    clearOpen.value = false
  } catch (error) {
    toast(normalizeError(error).message)
  } finally {
    clearSubmitting.value = false
  }
}

/** 冲突卡 resolved 事件承接：store.resolveConflict 内已重载 conflicts + 刷新列表——本页
 * 零额外动作；conflicts 清空时冲突区整区自然消失（v-if 驱动） */
function onConflictResolved(): void {}

/* ProfileEditModal（§4.11 profile 编辑——ProfileCard 卡头编辑钮承接，f12 清偿 2026-12-10） */

/**
 * memory-api §4.11/v1.6 + memory_service.update_profile 双开关门序——403001 双语义唯一可判据
 * （同码不同 message）：「画像功能未开启」=profile_enabled=false 拒非空保存；「记忆功能已关闭」
 * =memory_enabled=false（A21 GWT#6 文案）。
 */
const PROFILE_NOT_ENABLED_MESSAGE = '画像功能未开启'

const profileEditOpen = ref(false)
const profileSubmitting = ref(false)

function onProfileEdit(): void {
  profileEditOpen.value = true
}

/** §4.11 提交：成功关弹窗（store.saveProfile 权威回写 profile 态——卡片即时更新即反馈，
 * 静默沿 editItem 先例）；失败 toast 分支且弹窗保留（PII 直拒/开关态——可改文案或开开关后
 * 重试） */
async function onProfileSubmit(payload: { markdown: string }): Promise<void> {
  if (profileSubmitting.value) return
  profileSubmitting.value = true
  try {
    await store.saveProfile(payload)
    profileEditOpen.value = false
  } catch (error) {
    toastProfileSaveError(error)
  } finally {
    profileSubmitting.value = false
  }
}

/** §4.11 错误分支：403001 双语义按契约 message 分支固定词条（画像未开启/总开关关闭——
 * memory_service.update_profile 门序 message 原文）；PII 400001 与其余沿 toastWriteError
 * （PII 钉值固定词条/服务端 message 直达；404001 不在 §4.11 错误面，分支不可达为防御位） */
function toastProfileSaveError(error: unknown): void {
  const api = normalizeError(error)
  if (api.code === '403001' && api.message === PROFILE_NOT_ENABLED_MESSAGE) {
    toast(t('memory.profileLockedToast'))
    return
  }
  if (api.code === '403001') {
    toast(t('memory.memoryDisabledTitle'))
    return
  }
  toastWriteError(error)
}

/** §4.11 403001 门控投影（memory_enabled=false → 编辑钮禁用——添加钮/裁决钮同款先例；
 * settings 未加载不预判禁用） */
const profileEditDisabled = computed(
  () => store.settings !== null && store.settings.memory_enabled === false,
)

/* ---------- D13 抽取任务列表（批次 6，§4.12~4.14 消费面——b3 挂账#7 核销） ---------- */

/** §4.12 任务列表首屏（缺省 limit=50&offset=0 形态；检索筛选 UI 契约未登记不预落）。
 * 失败 toast 服务端 message（管理面显式呈现——conflicts 同款；空态/列表承载不因此双态）。 */
async function reloadJobs(): Promise<void> {
  try {
    await store.loadJobs()
  } catch (error) {
    toast(normalizeError(error).message)
  }
}

/** 状态徽标：词条键五域对齐 ExtractionJobStatus 枚举（memory.jobStatus*）+ 着色
 * （running accent / completed success / failed danger / pending·skipped 中性 outline） */
const STATUS_CLASS: Record<ExtractionJobStatus, string> = {
  pending: 'badge-outline',
  running: 'badge-accent',
  completed: 'badge-success',
  failed: 'badge-danger',
  skipped: 'badge-outline',
}

function statusText(status: ExtractionJobStatus): string {
  return t(`memory.jobStatus${status.charAt(0).toUpperCase()}${status.slice(1)}`)
}

function triggerText(triggerType: ExtractionTriggerType): string {
  const key =
    triggerType === 'thread_idle'
      ? 'memory.triggerIdle'
      : triggerType === 'new_thread'
        ? 'memory.triggerNewThread'
        : triggerType === 'manual'
          ? 'memory.triggerManual'
          : 'memory.triggerRecover'
  return t(key)
}

/** applied op 徽标：词条四域对齐 AUDN 决策枚举（memory.appliedOp*）+ 着色 */
const OP_CLASS: Record<ExtractionAppliedOp['op'], string> = {
  add: 'badge-success',
  update: 'badge-accent',
  delete: 'badge-danger',
  invalidate: 'badge-warning',
}

function appliedOpText(op: ExtractionAppliedOp['op']): string {
  return t(`memory.appliedOp${op.charAt(0).toUpperCase()}${op.slice(1)}`)
}

const jobDateFormatter = new Intl.DateTimeFormat(undefined, { dateStyle: 'short', timeStyle: 'short' })
function jobDate(iso: string): string {
  return jobDateFormatter.format(new Date(iso))
}

/**
 * usage 元数据投影（FE-2 清偿，2026-12-09 评审）：后端 MemoryJobUsage 两键均可空——
 * cost_usd 恒 null（M2 先例 USD 通道不可得）→ 仅 tokens 段；cost_usd 非空（契约 §4.12
 * 示例形态，schema 合法）→ 全量段；双空 → 空串（模板侧整段不渲染，零占位零死分支）。
 */
function jobUsageText(job: ExtractionJob): string {
  const usage = job.usage
  if (usage === null) return ''
  if (usage.total_tokens !== null && usage.cost_usd !== null) {
    return t('memory.jobUsage', { tokens: usage.total_tokens, cost: usage.cost_usd.toFixed(4) })
  }
  if (usage.total_tokens !== null) {
    return t('memory.jobUsageTokens', { tokens: usage.total_tokens })
  }
  return ''
}

/** applied 折叠展示（按行展开即拉 jobDetail——store 不缓存详情，本页会话级缓存：
 * 收起复开不重复请求；superseded_by 链随 reason 原文呈现，零解析零再加工） */
const appliedOpenIds = ref<Set<string>>(new Set())
const appliedDetails = ref<Record<string, ExtractionJobDetail>>({})
const appliedLoadingIds = ref<Set<string>>(new Set())

async function toggleApplied(job: ExtractionJob): Promise<void> {
  const id = job.job_id
  const next = new Set(appliedOpenIds.value)
  if (next.has(id)) {
    next.delete(id)
    appliedOpenIds.value = next
    return
  }
  next.add(id)
  appliedOpenIds.value = next
  if (appliedDetails.value[id] !== undefined || appliedLoadingIds.value.has(id)) return
  const loading = new Set(appliedLoadingIds.value)
  loading.add(id)
  appliedLoadingIds.value = loading
  try {
    const detail = await store.jobDetail(id)
    appliedDetails.value = { ...appliedDetails.value, [id]: detail }
  } catch (error) {
    toast(normalizeError(error).message)
  } finally {
    const rest = new Set(appliedLoadingIds.value)
    rest.delete(id)
    appliedLoadingIds.value = rest
  }
}

/** 手动触发（§4.14）：store.triggerJob 承载成功 toast + 409004 冲突/403001 关闭态固定词条
 * 分支（返回 null）——本页只承接其余错误（404001/网络）服务端 message 直达；
 * 触发在途按 thread_id 冻结（同线程多 job 行共用一线程触发面） */
const triggeringThreadIds = ref<Set<string>>(new Set())

async function onTriggerJob(job: ExtractionJob): Promise<void> {
  if (triggeringThreadIds.value.has(job.thread_id)) return
  const next = new Set(triggeringThreadIds.value)
  next.add(job.thread_id)
  triggeringThreadIds.value = next
  try {
    await store.triggerJob(job.thread_id)
  } catch (error) {
    toast(normalizeError(error).message)
  } finally {
    const rest = new Set(triggeringThreadIds.value)
    rest.delete(job.thread_id)
    triggeringThreadIds.value = rest
  }
}

/** §4.14 403001 门控投影（memory_enabled=false → 触发钮禁用——添加钮同款先例；
 * settings 未加载不预判禁用） */
const jobTriggerDisabled = computed(
  () => store.settings !== null && store.settings.memory_enabled === false,
)

function jobTriggerBusy(job: ExtractionJob): boolean {
  return triggeringThreadIds.value.has(job.thread_id)
}

/** applied 行投影（模板侧零非空断言——详情会话级缓存收窄：null/缺键/空数组统一空行集） */
function appliedRows(jobId: string): ExtractionAppliedOp[] {
  return appliedDetails.value[jobId]?.applied ?? []
}

/** settings 加载/重试内核：成功清失败态与错误消息；失败记错误条状态（呈现通道由调用方定——
 * 首载 toast 服务端 message，重试路径错误条已显式呈现不 toast 双报）。在途防重入不在本层
 * （store.settingsLoading 投影给重试钮 disabled + err-d 占位文案，重写入口不清旧错误消息——
 * 在途期错误条显示加载占位而非空文案） */
async function reloadSettings(): Promise<void> {
  try {
    await store.loadSettings()
    settingsFailed.value = false
    settingsError.value = ''
  } catch (error) {
    settingsFailed.value = true
    settingsError.value = normalizeError(error).message
  }
}

/** 开关区错误条重试（失败停留错误条——沿列表 onRetry 口径，不 toast 双报） */
function onRetrySettings(): void {
  void reloadSettings()
}

onMounted(() => {
  void reloadSettings().then(() => {
    if (settingsFailed.value) {
      // 首载失败 toast 服务端 message（§2 信封约定；管理面错误显式呈现）
      toast(settingsError.value)
    }
  })
  void store.loadProfile().catch((error: unknown) => {
    toast(normalizeError(error).message)
  })
  void onRetry()
  // P1：待裁决冲突列表（§4.16；失败 toast 服务端 message——管理面显式呈现，不阻断其余区块）
  void store.loadConflicts().catch((error: unknown) => {
    toast(normalizeError(error).message)
  })
  // P1 批次 6：抽取任务列表（§4.12；失败 toast 服务端 message——管理面显式呈现，不阻断其余区块）
  void reloadJobs()
})
</script>

<template>
  <section class="page" data-testid="memory-view">
    <div class="page-inner">
      <!-- 页头（设计稿 page-head 照稿；legend 审稿标注不属实现面） -->
      <div class="page-head">
        <div>
          <h1 class="page-title" data-testid="memory-title">{{ $t('memory.title') }}</h1>
          <p class="page-sub">{{ $t('memory.pageSub') }}</p>
        </div>
      </div>

      <!-- 403001 关闭态警示条（memory_enabled=false，设计稿交互态 10 照稿；写类操作入口禁用
           在 P0 无承载对象——P0 唯一写面为 settings PUT 本身不受 403001 门控，P1 写钮随批次 5/6
           挂本条的禁用投影） -->
      <div
        v-if="store.settings !== null && store.settings.memory_enabled === false"
        class="disabled-strip"
        role="alert"
        data-testid="memory-disabled-strip"
      >
        <UiIcon name="i-alert" class="strip-icon" />
        <div>
          <div class="strip-t">{{ $t('memory.memoryDisabledTitle') }}</div>
          <div class="strip-d">{{ $t('memory.memoryDisabledDesc') }}</div>
        </div>
      </div>

      <!-- ① 开关区三 Toggle 卡（P0）+ 侧列导出/清空 P1 入口（设计稿 sw-side 照稿） -->
      <section class="sec">
        <h2 class="sec-title">{{ $t('memory.sectionToggles') }}</h2>
        <div class="sw-layout">
          <div class="sw-row">
            <template v-if="store.settings !== null">
              <MemoryToggle
                v-for="cfg in TOGGLES"
                :key="cfg.key"
                :title="t(cfg.titleKey)"
                :desc="t(cfg.descKey)"
                :hint="t(cfg.hintKey)"
                :badge="cfg.badgeKey ? t(cfg.badgeKey) : undefined"
                :icon="cfg.icon"
                :icon-dim="cfg.iconDim"
                :setting-key="cfg.key"
                :model-value="store.settings[cfg.key]"
                :busy="store.toggling(cfg.key)"
                @toggle="onToggle(cfg.key)"
              />
            </template>
            <template v-else-if="settingsFailed === false">
              <div v-for="n in 3" :key="n" class="sw-card skel-box" data-testid="memory-skeleton">
                <div class="skeleton skel-line"></div>
                <div class="skeleton skel-line short"></div>
              </div>
            </template>
            <!-- 失败终态（settings 加载失败不再双分支皆空——err-panel 照抄列表区形态，
                 class 复用列表区既有样式；重试钮调 reloadSettings，在途期 disabled +
                 占位文案防连点并发） -->
            <template v-else>
              <div class="err-panel" data-testid="memory-settings-error-panel">
                <UiIcon name="i-alert" class="err-icon" />
                <div class="err-txt">
                  <div class="err-t">{{ $t('memory.loadFailed') }}</div>
                  <div class="err-d">{{ store.settingsLoading ? $t('memory.loading') : settingsError }}</div>
                </div>
                <button
                  type="button"
                  class="btn btn-bordered btn-sm"
                  data-testid="memory-settings-retry"
                  :disabled="store.settingsLoading"
                  @click="onRetrySettings"
                >
                  <UiIcon name="i-refresh" size="sm" />{{ $t('memory.retry') }}
                </button>
              </div>
            </template>
          </div>
          <!-- P1 侧列（设计稿 sw-side）：导出（§4.9）+ 清空（§4.8——不受总开关限制，
               两档二次确认弹窗） -->
          <div class="sw-side">
            <MemoryExportButton />
            <button
              type="button"
              class="btn btn-bordered btn-sm clear-btn"
              data-testid="memory-clear"
              :aria-label="$t('memory.clear')"
              @click="clearOpen = true"
            >
              <UiIcon name="i-trash" size="sm" />{{ $t('memory.clear') }}
            </button>
          </div>
        </div>
      </section>

      <!-- ② profile 卡（P0 空态两分支 + P1 编辑入口 §4.11——卡头编辑钮 emit edit 本页编排） -->
      <section class="sec">
        <h2 class="sec-title">{{ $t('memory.sectionProfile') }}</h2>
        <ProfileCard
          :profile-enabled="store.settings?.profile_enabled === true"
          :profile="store.profile"
          :edit-disabled="profileEditDisabled"
          @enable="onEnableProfile"
          @edit="onProfileEdit"
        />
      </section>

      <!-- ③.5 待裁决冲突区（P1，D9——处理事项优先可见；policy=auto_time_first 恒空/零冲突
           整区不渲染，无空区块惯例） -->
      <section v-if="store.conflicts.length > 0" class="sec" data-testid="memory-conflict-section">
        <h2 class="sec-title">
          {{ $t('memory.conflictTitle') }}
          <span class="badge badge-warning conflict-count">{{ $t('memory.conflictCount', { n: store.conflicts.length }) }}</span>
        </h2>
        <div class="conflict-stack">
          <MemoryConflictCard
            v-for="c in store.conflicts"
            :key="c.memory_id"
            :conflict="c"
            @resolved="onConflictResolved"
          />
        </div>
      </section>

      <!-- ③.7 抽取任务列表（批次 6 D13 线框⑤归并，§4.12~4.14 消费面——区块头恒渲染 +
           空态/列表两态；job 行 = 状态徽标 + 触发类型 + 元数据 + applied 折叠 + 手动触发钮） -->
      <section class="sec" data-testid="memory-jobs-section">
        <h2 class="sec-title">{{ $t('memory.jobsTitle') }}</h2>

        <!-- 加载骨架（列表区 skel 形态复用） -->
        <div v-if="store.jobsLoading" data-testid="memory-jobs-skeleton">
          <div v-for="n in 2" :key="n" class="mem-skel skeleton"></div>
        </div>

        <!-- 空态（契约登记面 memory.jobsEmpty；无痕轮零输入的任务不会出现于此） -->
        <div v-else-if="store.jobs.length === 0" class="empty" data-testid="memory-jobs-empty">
          <span class="e-ico"><UiIcon name="i-refresh" /></span>
          <div class="e-t">{{ $t('memory.jobsEmpty') }}</div>
        </div>

        <!-- 任务行列表 -->
        <template v-else>
          <div
            v-for="job in store.jobs"
            :key="job.job_id"
            class="job-row"
            :data-testid="`memory-job-row-${job.job_id}`"
          >
            <div class="job-main">
              <span
                class="badge"
                :class="STATUS_CLASS[job.status]"
                :data-testid="`memory-job-status-${job.job_id}`"
              >{{ statusText(job.status) }}</span>
              <span class="badge badge-outline">{{ triggerText(job.trigger_type) }}</span>
              <span class="job-thread" :title="job.thread_id">{{ job.thread_id.slice(0, 8) }}</span>
              <span class="job-meta">{{ $t('memory.jobTurns', { n: job.input_turn_count }) }}</span>
              <span class="job-meta">{{ $t('memory.jobApplied', { n: job.applied_count }) }}</span>
              <span v-if="jobUsageText(job) !== ''" class="job-meta">{{ jobUsageText(job) }}</span>
              <span class="job-meta">{{ jobDate(job.created_at) }}</span>
            </div>
            <div v-if="job.status === 'failed' && job.fail_reason !== null" class="job-fail">
              {{ $t('memory.jobFail') }}：{{ job.fail_reason }}
            </div>
            <div class="job-actions">
              <button
                type="button"
                class="btn btn-bordered btn-sm"
                :data-testid="`memory-job-applied-toggle-${job.job_id}`"
                :aria-expanded="appliedOpenIds.has(job.job_id) ? 'true' : 'false'"
                @click="toggleApplied(job)"
              >
                <UiIcon name="i-chev-d" size="sm" :class="{ flip: appliedOpenIds.has(job.job_id) }" />
                {{ $t('memory.jobAppliedTitle') }}
              </button>
              <button
                type="button"
                class="btn btn-primary btn-sm"
                :data-testid="`memory-job-trigger-${job.job_id}`"
                :aria-label="$t('memory.jobTrigger')"
                :disabled="jobTriggerDisabled || jobTriggerBusy(job)"
                @click="onTriggerJob(job)"
              >
                <UiIcon name="i-refresh" size="sm" />{{ $t('memory.jobTrigger') }}
              </button>
            </div>
            <!-- applied 折叠面板（§4.13 详情面：op 徽标 + key + reason——superseded_by 链随
                 reason 原文呈现；applied=null（pending/running 期）→「本轮无写入」） -->
            <div
              v-if="appliedOpenIds.has(job.job_id)"
              class="job-applied"
              :data-testid="`memory-job-applied-${job.job_id}`"
            >
              <div class="job-applied-head">{{ $t('memory.jobAppliedTitle') }}</div>
              <template v-if="appliedRows(job.job_id).length > 0">
                <div
                  v-for="(opRow, opIdx) in appliedRows(job.job_id)"
                  :key="`${opRow.key}-${opIdx}`"
                  class="ap-op-row"
                >
                  <span class="badge" :class="OP_CLASS[opRow.op]">{{ appliedOpText(opRow.op) }}</span>
                  <span class="ap-op-key">{{ opRow.key }}</span>
                  <span class="ap-op-reason">{{ opRow.reason }}</span>
                </div>
              </template>
              <div v-else-if="!appliedLoadingIds.has(job.job_id)" class="job-applied-empty">
                {{ $t('memory.jobAppliedNone') }}
              </div>
            </div>
          </div>
        </template>
      </section>

      <!-- ④ 记忆条目列表（P1 行级编辑/删除/恢复 + 三态 + 分页 + 手工添加入口） -->
      <section class="sec">
        <div class="sec-head-row">
          <h2 class="sec-title">{{ $t('memory.sectionItems') }}</h2>
          <!-- 手工添加入口（§4.5；403001 门控投影——memory_enabled=false 禁用） -->
          <button
            type="button"
            class="btn btn-primary btn-sm"
            data-testid="memory-add"
            :aria-label="$t('memory.addItem')"
            :disabled="addDisabled"
            @click="openAdd"
          >
            <UiIcon name="i-plus" size="sm" />{{ $t('memory.addItem') }}
          </button>
        </div>

        <!-- 加载骨架（设计稿 A 板 skel-card 形态） -->
        <div v-if="store.loadingItems" data-testid="memory-skeleton">
          <div v-for="n in 3" :key="n" class="mem-skel skeleton"></div>
        </div>

        <!-- 错误态（err-panel + 重试；管理面显式呈现——与轮内静默分域） -->
        <div v-else-if="store.itemsError !== null" class="err-panel" data-testid="memory-error-panel">
          <UiIcon name="i-alert" class="err-icon" />
          <div class="err-txt">
            <div class="err-t">{{ $t('memory.loadFailed') }}</div>
            <div class="err-d">{{ store.itemsError }}</div>
          </div>
          <button type="button" class="btn btn-bordered btn-sm" data-testid="memory-retry" @click="onRetry">
            <UiIcon name="i-refresh" size="sm" />{{ $t('memory.retry') }}
          </button>
        </div>

        <!-- 空态（REQ-032/A16 GWT#2：空态说明且无报错） -->
        <div v-else-if="store.items.length === 0" class="empty" data-testid="memory-empty">
          <span class="e-ico"><UiIcon name="i-memory" /></span>
          <div class="e-t">{{ $t('memory.empty') }}</div>
        </div>

        <!-- 列表（P1 行级操作卡） -->
        <template v-else>
          <MemoryList
            :items="store.items"
            :edit-disabled="itemEditDisabled"
            @edit="onRowEdit"
            @remove="onRowRemove"
            @restore="onRowRestore"
          />
          <div v-if="store.totalPages > 1" class="pagi-wrap" data-testid="memory-pagination">
            <KbDocPagination
              :page="store.currentPage"
              :total-pages="store.totalPages"
              :disabled="store.loadingPage"
              @change="onPageChange"
            />
          </div>
        </template>
      </section>

      <!-- P1 模态编排：MemoryEditModal（create/edit 两用） -->
      <MemoryEditModal
        :open="editModalOpen"
        :mode="editMode"
        :initial-text="editTarget?.text"
        :initial-category="editTarget?.category"
        :submitting="editSubmitting"
        @close="editModalOpen = false"
        @submit="onEditSubmit"
      />

      <!-- profile 编辑弹窗（§4.11——空 markdown=清空画像不受双开关限制 v1.6；
           403001 双语义分支在 toastProfileSaveError） -->
      <ProfileEditModal
        :open="profileEditOpen"
        :initial-markdown="store.profile?.markdown ?? ''"
        :submitting="profileSubmitting"
        @close="profileEditOpen = false"
        @submit="onProfileSubmit"
      />

      <!-- 删除确认（§4.7 物理删除唯一出口——alertdialog 二次确认，ThreadModal 壳） -->
      <ThreadModal
        :open="deleteOpen"
        :title="$t('memory.deleteConfirmTitle')"
        role="alertdialog"
        @update:open="deleteOpen = $event"
        @close="deleteOpen = false"
      >
        <div v-if="deleteTarget !== null" data-testid="memory-delete-modal">
          <p class="del-preview">{{ deletePreviewText }}</p>
          <p class="del-warn">{{ $t('memory.deleteConfirm') }}</p>
          <div class="del-foot">
            <button
              type="button"
              class="btn btn-bordered btn-sm"
              data-testid="memory-delete-cancel"
              @click="deleteOpen = false"
            >
              {{ $t('common.cancel') }}
            </button>
            <button
              type="button"
              class="btn btn-danger btn-sm"
              data-testid="memory-delete-confirm"
              :disabled="deleteSubmitting"
              @click="onDeleteConfirm"
            >
              {{ $t('memory.delete') }}
            </button>
          </div>
        </div>
      </ThreadModal>

      <!-- 清空二次确认（§4.8；scope 两档，缺省 auto） -->
      <ClearConfirmModal
        :open="clearOpen"
        :submitting="clearSubmitting"
        @close="clearOpen = false"
        @confirm="onClearConfirm"
      />
    </div>
  </section>
</template>

<style scoped>
/* 页面骨架（沿 LibraryView .page/.page-inner/.page-head 惯例；tokens 变量全量） */
.page {
  flex: 1;
  overflow-y: auto;
  min-height: 0;
}
.page-inner {
  max-width: 1020px;
  margin: 0 auto;
  padding: var(--space-8) var(--space-8) var(--space-16);
}
.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-4);
  margin-bottom: var(--space-6);
}
.page-title {
  font-size: var(--text-2xl);
  line-height: var(--text-2xl--lh, 1.4);
  font-weight: var(--weight-semibold);
}
.page-sub {
  margin-top: var(--space-1);
  color: var(--color-text-tertiary);
  font-size: var(--text-base);
  max-width: 760px;
  line-height: 1.7;
}
.sec {
  margin-top: var(--space-10);
}
.sec-title {
  font-size: var(--text-xl);
  line-height: var(--text-xl--lh, 1.5);
  font-weight: var(--weight-semibold);
  margin-bottom: var(--space-4);
}
/* 403001 关闭态警示条（设计稿 .disabled-strip 照稿） */
.disabled-strip {
  display: flex;
  align-items: flex-start;
  gap: var(--space-3);
  background: var(--color-warning-bg);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
}
.strip-icon {
  color: var(--color-warning);
  margin-top: 2px;
  flex: none;
}
.strip-t {
  font-size: var(--text-sm);
  font-weight: var(--weight-medium);
  color: var(--color-warning);
}
.strip-d {
  margin-top: 2px;
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  line-height: 1.55;
}
/* 开关区（三卡横排；窄屏换行由 MemoryToggle 内断点承接） */
.sw-row {
  display: flex;
  gap: var(--space-4);
  align-items: stretch;
  flex-wrap: wrap;
}
.skel-box {
  min-height: 120px;
}
.skel-line {
  height: 22px;
  margin-bottom: var(--space-3);
}
.skel-line.short {
  width: 60%;
}
/* 列表三态 */
.mem-skel {
  height: 96px;
  border-radius: var(--radius-lg);
  margin-bottom: var(--space-3);
}
.err-panel {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  padding: var(--space-5);
}
.err-icon {
  color: var(--color-danger);
  flex: none;
}
.err-txt {
  flex: 1;
  min-width: 0;
}
.err-t {
  font-weight: var(--weight-medium);
  color: var(--color-text-primary);
}
.err-d {
  margin-top: 2px;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
}
.empty {
  display: grid;
  justify-items: center;
  gap: var(--space-2);
  padding: var(--space-12) var(--space-6);
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-lg);
  text-align: center;
}
.e-ico {
  width: 48px;
  height: 48px;
  border-radius: var(--radius-full);
  display: grid;
  place-items: center;
  background: var(--color-surface);
  border: 1px solid var(--color-border-strong);
  color: var(--color-text-faint);
}
.e-t {
  font-size: var(--text-lg);
  font-weight: var(--weight-medium);
  color: var(--color-text-primary);
}
.pagi-wrap {
  margin-top: var(--space-4);
}
/* 开关区 + P1 侧列（设计稿 sw-side 照稿：导出/清空纵向靠右） */
.sw-layout {
  display: flex;
  align-items: flex-start;
  gap: var(--space-4);
}
.sw-layout .sw-row {
  flex: 1;
  min-width: 0;
}
.sw-side {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: var(--space-2);
  flex: none;
}
.clear-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  color: var(--color-danger);
}
.clear-btn:hover {
  color: var(--color-danger);
}
/* 冲突区（P1 D9） */
.conflict-count {
  margin-left: var(--space-2);
  vertical-align: 2px;
}
.conflict-stack {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
/* 抽取任务区（批次 6 D13——job 行卡片） */
.job-row {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  padding: var(--space-3) var(--space-4);
  margin-bottom: var(--space-3);
}
.job-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.job-thread {
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  font-family: var(--font-mono, monospace);
}
.job-meta {
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  font-variant-numeric: tabular-nums;
}
.job-fail {
  margin-top: var(--space-2);
  font-size: var(--text-xs);
  color: var(--color-danger);
  overflow-wrap: anywhere;
}
.job-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--space-2);
  margin-top: var(--space-2);
}
.job-actions .flip {
  transform: rotate(180deg);
}
.job-applied {
  margin-top: var(--space-2);
  background: var(--color-surface-hover);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
}
.job-applied-head {
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
  margin-bottom: var(--space-1);
}
.ap-op-row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-1) 0;
  font-size: var(--text-sm);
}
.ap-op-row + .ap-op-row {
  border-top: 1px solid var(--color-border);
}
.ap-op-key {
  font-weight: var(--weight-medium);
  color: var(--color-text-primary);
  overflow-wrap: anywhere;
}
.ap-op-reason {
  flex: 1;
  min-width: 0;
  font-size: var(--text-xs);
  color: var(--color-text-secondary);
  overflow-wrap: anywhere;
}
.job-applied-empty {
  font-size: var(--text-sm);
  color: var(--color-text-tertiary);
}
/* 条目区头行（标题 + 手工添加入口） */
.sec-head-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  margin-bottom: var(--space-4);
}
.sec-head-row .sec-title {
  margin-bottom: 0;
}
/* 删除确认弹窗正文（物理删除唯一出口警示） */
.del-preview {
  background: var(--color-surface-hover);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
  font-size: var(--text-sm);
  line-height: 1.7;
  color: var(--color-text-primary);
  overflow-wrap: anywhere;
  margin-bottom: var(--space-3);
}
.del-warn {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  line-height: 1.7;
  margin-bottom: var(--space-3);
}
.del-foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--space-2);
}
@media (max-width: 900px) {
  .sw-layout {
    flex-direction: column;
  }
  .sw-side {
    flex-direction: row;
  }
}
@media (max-width: 720px) {
  .page-inner {
    padding: var(--space-6) var(--space-4) var(--space-12);
  }
}
</style>

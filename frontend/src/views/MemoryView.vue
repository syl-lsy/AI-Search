<script setup lang="ts">
/**
 * MemoryView（/memory，M5/M6 批次 3 P0——frontend-api.md §1/§5 MemoryView 行 v1.51；
 * 设计稿 docs/design/07-memory.html P0 分区照稿；P1 面〔编辑/删除/添加/清空/导出/冲突审批/
 * 检索筛选/命中胶囊/restore/抽取任务〕一律不做——稿内 P1 区块跳过，归批次 5/6）。
 *
 * 页序（P0 五块）：页头 → 403001 关闭态警示条（memory_enabled=false）→ 开关区三 Toggle 卡
 * （总开关/后台自动学习/个人画像，切换即时持久化 PUT §4.2）→ profile 卡（空态两分支）→
 * 记忆条目列表（只读 + 加载/空/错误三态 + 页码分页）。
 * 无痕三件照常可用（控制面不受无痕影响——memory-api §0a 矩阵行 6）；store 动作经 memoryStore
 * P0 四动作（loadSettings/toggle/fetch/loadProfile）+ goToPage；API 经 src/api/memory.ts 唯一出口。
 * 错误语义：settings 首载失败 toast 服务端 message + 开关区错误条失败终态（重试钮重载，
 * 重试路径不 toast 双报）；profile 失败 toast 服务端 message；列表失败渲染错误条+重试
 * （管理面显式呈现——与轮内「记忆故障静默降级」REQ-035 分域）。
 */
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import KbDocPagination from '@/components/library/KbDocPagination.vue'
import MemoryList from '@/components/memory/MemoryList.vue'
import MemoryToggle from '@/components/memory/MemoryToggle.vue'
import ProfileCard from '@/components/memory/ProfileCard.vue'
import UiIcon from '@/components/icons/UiIcon.vue'
import { normalizeError } from '@/api/client'
import { toast } from '@/composables/toast'
import { useMemoryStore } from '@/stores/memory'
import type { MemorySettingsKey } from '@/stores/memory'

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

      <!-- ① 开关区三 Toggle 卡（P0） -->
      <section class="sec">
        <h2 class="sec-title">{{ $t('memory.sectionToggles') }}</h2>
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
      </section>

      <!-- ② profile 卡（P0 空态两分支） -->
      <section class="sec">
        <h2 class="sec-title">{{ $t('memory.sectionProfile') }}</h2>
        <ProfileCard
          :profile-enabled="store.settings?.profile_enabled === true"
          :profile="store.profile"
          @enable="onEnableProfile"
        />
      </section>

      <!-- ③ 记忆条目列表（P0 只读 + 三态 + 分页） -->
      <section class="sec">
        <h2 class="sec-title">{{ $t('memory.sectionItems') }}</h2>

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

        <!-- 列表（只读卡） -->
        <template v-else>
          <MemoryList :items="store.items" />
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
@media (max-width: 720px) {
  .page-inner {
    padding: var(--space-6) var(--space-4) var(--space-12);
  }
}
</style>

<script setup lang="ts">
/**
 * ArtifactPanel — 线程产物面板（REQ-024/A11，api.md §5.2 列表 / §5.3 下载；frontend-api.md
 * §5 ArtifactPanel 行消费面，PRD REQ-024）。
 *
 * 数据源 = artifactStore（src/stores/artifact.ts——syncThread 门控拉取 + done 对账刷新，
 * AnswerView 编排调用；组件自身零网络）。
 *
 * 契约面：
 *   - 非空壳（A11 第二条 GWT）：has_artifacts=false 或 items 空 → 整块不渲染
 *     （store 门控未过本组件 v-if 即不出块——纯 fast 线程全程零产物痕迹）；
 *   - 只读（PRD REQ-024「产物对前端只读：可浏览、可下载，不可上传/改名/删除」）：
 *     组件内零上传/改名/删除控件（component 断言锁），行内唯一可点元素 = 下载锚点；
 *   - 下载 = download_path 原样锚点（api.md §5.3：前端不做 blob/createObjectURL/axios 下载，
 *     服务端 FileResponse/302 驱动）；形态守卫 isArtifactDownloadPath（AnswerActions.vue:91
 *     DOWNLOAD_PATH_PATTERN 同款线形）——非法形态（javascript: 伪协议/协议相对等契约回归）
 *     该行降级纯文本文件名、锚点不渲染（被动渲染面无点击上下文，与 AnswerActions 点击态
 *     toast 分工：静默降级 + 零产出可点 href，无 toast）；
 *   - 列表行 = 类型徽标（report=badge-accent / code_output=badge-outline，tokens 徽标先例）
 *     + 文件名 + 大小（formatBytes 人类可读）+ 生成时间（formatArtifactTime 本地时区）；
 *   - 展开折叠沿 Timeline 先例（头钮 aria-expanded/aria-controls，默认收起——A11 GWT
 *     「展开产物列表」形态）。
 * 样式全走 tokens.css 既有变量（§8.6 不自创；超出既有模式的新视觉零）。
 */
import { computed, ref } from 'vue'

import UiIcon from '@/components/icons/UiIcon.vue'
import { useArtifactStore } from '@/stores/artifact'
import { formatArtifactTime, formatBytes, isArtifactDownloadPath } from '@/utils/artifactDisplay'
import type { ArtifactListItem } from '@/types/api'

const store = useArtifactStore()

/**
 * M7 过滤（frontend-api.md §5 ArtifactPanel 行 v1.56 / OQ-64 并存）：线程级面板只渲染
 * `artifact_type ∈ {report, code_output}`——file_gen 条目过滤不渲染（生成文件由轮级
 * GeneratedFileZone 承载，§5 同行）；§5.2 响应形状不变（store 收入面不过滤，过滤在投影面）。
 */
const PANEL_ARTIFACT_TYPES: readonly ArtifactListItem['artifact_type'][] = ['report', 'code_output']

const panelItems = computed(() =>
  store.items.filter((item) => PANEL_ARTIFACT_TYPES.some((t) => t === item.artifact_type)),
)

/** 非空壳门控（A11 第二条 GWT：has_artifacts=false 或过滤后条目空 → 整块不渲染） */
const visible = computed(() => store.hasArtifacts && panelItems.value.length > 0)

/** 行投影：download_path 形态守卫前置——非法形态行降级纯文本（锚点不渲染） */
interface ArtifactRow {
  item: ArtifactListItem
  downloadHref: string | null
}
const rows = computed<ArtifactRow[]>(() =>
  panelItems.value.map((item) => ({
    item,
    downloadHref: isArtifactDownloadPath(item.download_path) ? item.download_path : null,
  })),
)

/** 默认收起（A11 GWT「展开产物列表」）；用户切换后跟随用户选择（Timeline 同构） */
const open = ref(false)
const bodyId = `ap-body-${Math.random().toString(36).slice(2, 8)}`

function toggleOpen(): void {
  open.value = !open.value
}
</script>

<template>
  <section
    v-if="visible"
    class="artifact-panel"
    data-testid="artifact-panel"
    :aria-label="$t('answer.artifactTitle')"
  >
    <button
      type="button"
      class="ap-head"
      data-testid="artifact-panel-toggle"
      :aria-expanded="open ? 'true' : 'false'"
      :aria-controls="bodyId"
      @click="toggleOpen"
    >
      <UiIcon name="i-chev-d" size="sm" class="chev" :class="{ flip: open }" />
      <UiIcon name="i-file" size="sm" />
      {{ $t('answer.artifactTitle') }}
      <span class="ap-count">· {{ panelItems.length }}</span>
    </button>
    <div v-show="open" :id="bodyId" class="ap-body" role="list" data-testid="artifact-panel-body">
      <div
        v-for="row in rows"
        :key="row.item.artifact_id"
        class="ap-row"
        role="listitem"
        data-testid="artifact-row"
      >
        <span
          class="badge"
          :class="row.item.artifact_type === 'report' ? 'badge-accent' : 'badge-outline'"
          data-testid="artifact-type"
        >
          {{ row.item.artifact_type === 'report' ? $t('answer.artifactTypeReport') : $t('answer.artifactTypeCodeOutput') }}
        </span>
        <!-- 下载 = download_path 原样锚点（§5.3；形态守卫见 isArtifactDownloadPath）——
             非法形态降级纯文本（行内零可点 href，只读面不产出逃逸链接） -->
        <a
          v-if="row.downloadHref !== null"
          :href="row.downloadHref"
          class="ap-name"
          data-testid="artifact-download"
        >{{ row.item.filename }}</a>
        <span v-else class="ap-name ap-name-static" data-testid="artifact-name-static">{{ row.item.filename }}</span>
        <span class="ap-meta" data-testid="artifact-size">{{ formatBytes(row.item.size_bytes) }}</span>
        <span class="ap-meta" data-testid="artifact-time">{{ formatArtifactTime(row.item.created_at) }}</span>
      </div>
    </div>
  </section>
</template>

<style scoped>
/* 面板容器沿 Timeline 卡片形态（border+radius+bg tokens；§8.6 不自创样式） */
.artifact-panel {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-bg-primary);
  margin-bottom: var(--space-6);
}
.ap-head {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
  color: var(--color-text-secondary);
  font-size: var(--text-sm);
}
.ap-head:hover {
  color: var(--color-text-primary);
}
.ap-head .chev {
  color: var(--color-text-tertiary);
}
.ap-head .chev.flip {
  transform: rotate(180deg);
}
.ap-count {
  color: var(--color-text-faint);
}
.ap-body {
  padding: 0 var(--space-4) var(--space-3);
  display: flex;
  flex-direction: column;
}
.ap-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  min-height: 34px;
  padding: var(--space-1) 0;
  font-size: var(--text-sm);
  border-top: 1px solid var(--color-border);
}
.ap-row:first-child {
  border-top: none;
}
.ap-name {
  color: var(--color-text-primary);
  text-decoration: none;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1 1 auto;
}
.ap-name:hover {
  text-decoration: underline;
  color: var(--color-accent);
}
.ap-name-static {
  cursor: default;
}
.ap-meta {
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
  white-space: nowrap;
  flex-shrink: 0;
}
</style>

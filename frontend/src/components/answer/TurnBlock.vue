<script setup lang="ts">
/**
 * TurnBlock — 单轮对话块（bubble + 模式徽标 + 状态行 + Timeline + thinking + images + 答案渲染）。
 * 组合件（vue-best-practices：feature 拆分），数据 = turnStore 行投影（TurnState）。
 * 锚点 id 约定：问题块 `turn-{id}-q`、快答容器 `turn-{id}-a`、深度报告标题 id 由 AnswerRenderer 生成。
 * 批次 2「Perplexity 交互对齐」（frontend-api.md §5 v1.18 落位）：
 *   - 问题 hover 操作（REQ-055/A39）：QuestionHoverActions 于气泡侧，hover/focus 双通道显隐；
 *   - 回答底部操作行（REQ-056/A40）：AnswerActions 常驻答案区底部（流式中可见）；
 *   - followups（REQ-046）：FollowupChips 于操作行下方（followups 非空才渲染）。
 * 事件上抛：edit-question（预填追问框）/rerun（原问题原模式重发）/sources（面板定位高亮）/
 * follow（chip 追问）/regenerate（v1.26 REQ-063——degraded/failed-with-sources fast/deep 轮重新
 * 生成〔v1.30 放开 deep：api.md §2.12 前置 3 v1.28〕）→ AnswerView 编排层承接。
 * kb-image-open（v1.54 KB 图片管线批 4，REQ-072/A58）：KB 图点击的溯源下钻上抛——点击先经
 * onKbImageOpen 归一（ref_no 缺席 no-op〔§8.9〕；cite 定位高亮沿既有链路；ref_no 解析到
 * KB 来源且 kb_chunk_id 存在才上抛 source_id），AnswerView 承接 onKbChunk。
 */
import { computed, ref } from 'vue'

import UiIcon from '@/components/icons/UiIcon.vue'
import AnswerActions from '@/components/answer/AnswerActions.vue'
import ApprovalRecall from '@/components/answer/ApprovalRecall.vue'
import GeneratedFileZone from '@/components/answer/GeneratedFileZone.vue'
import IncognitoTurnBanner from '@/components/answer/IncognitoTurnBanner.vue'
import FollowupChips from '@/components/answer/FollowupChips.vue'
import MemoryAppliedBadge from '@/components/answer/MemoryAppliedBadge.vue'
import QuestionHoverActions from '@/components/answer/QuestionHoverActions.vue'
import AnswerRenderer from '@/components/markdown/AnswerRenderer.vue'
import ImageCardRow from '@/components/answer/ImageCardRow.vue'
import Timeline from '@/components/answer/Timeline.vue'
import { API_BASE_URL } from '@/api/client'
import { CONTENT_SAFETY_ERROR_CODE } from '@/constants/errors'
import { QUESTION_CLAMP_THRESHOLD } from '@/constants/ui'
import type { TurnImageItem } from '@/types/api'
import type { TurnState } from '@/stores/turn'

const props = defineProps<{ turn: TurnState; compactNote?: boolean }>()

const emit = defineEmits<{
  /** [n] 引用点击（REQ-003；v1.21 组作用域定位——携带来源轮 turnId，AnswerView 在组容器内定位） */
  cite: [turnId: string, refNo: number]
  'edit-question': [question: string]
  rerun: [question: string]
  sources: []
  follow: [question: string]
  /** 重新生成（v1.26 REQ-063/A47：AnswerActions 第 8 钮——AnswerView 承接 store.regenerate） */
  regenerate: []
  /** HITL 手动重选（v1.46 增：ApprovalRecall 重选入口——AnswerView 承接复用弹窗重选模式编排） */
  reselect: []
  /** KB 图点击（v1.54：ref_no 解析到 KB 来源后上抛 source_id——AnswerView 承接 onKbChunk 下钻） */
  'kb-image-open': [sourceId: string]
}>()

const isLive = computed(() => props.turn.status === 'running' || props.turn.status === 'queued')
/**
 * B13 拒答轮：403002 内容安全拒绝 → 错误卡走中性温和样式分支（非强烈报错红）——
 * 标题走 i18n「内容安全提示」，正文渲染服务端 message 话术；复用既有 errorMsg 渲染通路
 * （SSE error.code / 2.5 error.code 双源）只加分支，其余错误码展示行为零变化。
 */
const isContentSafety = computed(() => props.turn.errorCode === CONTENT_SAFETY_ERROR_CODE)
const doneSeconds = computed(() =>
  props.turn.durationMs !== null && props.turn.durationMs > 0
    ? Math.max(1, Math.round(props.turn.durationMs / 1000))
    : null,
)
/**
 * 降级终态（done finish=degraded / 2.5 degraded 双源）：与 completed 严格区分（§3 done 行）。
 * 双条件判定（B14 修复）：兜底收束轮（api.md §7.4 v1.25）done(degraded, degraded_reason=null)
 * 经 done/2.5 双源投影后 degradedReason 恒 null——单键 degradedReason!==null 会漏判（banner
 * 不渲染 + 状态行误显绿点「已完成」）；status==='degraded'（done.finish / 2.5 status 直写，
 * 双路径均已覆盖）为主键，degradedReason!==null 为投影时序错位的防御性兜底。
 */
const isDegraded = computed(
  () => props.turn.status === 'degraded' || props.turn.degradedReason !== null,
)
const qId = computed(() => `turn-${props.turn.turnId}-q`)
const aId = computed(() => `turn-${props.turn.turnId}-a`)
const headingPrefix = computed(() => props.turn.turnId.slice(0, 8))

/**
 * 回看附图缩略条数据（M4 批次 3 v1.49：2.5 attached_images 四键投影，reconcile 回填；
 * 可选项形态——null/undefined/空数组均视为无附图整块不渲染）。
 */
const attachedImages = computed(() =>
  props.turn.attachedImages !== null && props.turn.attachedImages !== undefined
    ? props.turn.attachedImages
    : [],
)

/** url 相对路径拼 API_BASE_URL 出口同源（api.md §2.14：直连形态 origin+完整路径；缺省同源相对路径） */
function attachSrc(url: string): string {
  return `${API_BASE_URL}${url}`
}

/* ---------- KB 图点击归一（v1.54，§3 images 行 ②③）----------
 * 点击 = ① cite（定位高亮该轮来源卡——沿既有 [n] 联动链路）+ ② kb-image-open（该来源卡
 * 溯源下钻，AnswerView 承接 onKbChunk）。ref_no 缺席（§8.9 缺席不渲染锚点语义）→ no-op；
 * ref_no 解析不到 KB 来源或 kb_chunk_id 缺席（防御：web 同号/存量轮）→ 仅定位不下钻。 */
function onKbImageOpen(item: TurnImageItem): void {
  if (item.ref_no === undefined) return
  emit('cite', props.turn.turnId, item.ref_no)
  const src = props.turn.sources.find(
    (s) => s.ref_no === item.ref_no && s.source_type === 'kb' && typeof s.kb_chunk_id === 'string',
  )
  if (src && typeof src.kb_chunk_id === 'string') emit('kb-image-open', src.source_id)
}

/* ---------- 长问题钳制（修复项⑤：每轮独立实例状态；锚点 qId 在外层 div，展开不影响定位） ---------- */
const expanded = ref(false)
const isLongQuestion = computed(
  () => props.turn.question.length > QUESTION_CLAMP_THRESHOLD || props.turn.question.includes('\n'),
)

/**
 * M7 失败可读原因（§3 stage 行 v1.56/v1.57：stage(file_gen,failed) detail 固定类别话术直渲）：
 * 取时间线最新 file_gen 行 detail（倒序扫描同 lastStageOf 先例——同 key 多段不锚首行）；
 * detail 缺省 → 组件内回落 i18n 通用失败词条。
 */
const fileGenFailReason = computed<string | null>(() => {
  for (let i = props.turn.stages.length - 1; i >= 0; i -= 1) {
    const stage = props.turn.stages[i]
    if (stage && stage.stage_key === 'file_gen') return stage.detail ?? null
  }
  return null
})

/* ---------- 问题 hover/focus 显隐（REQ-055：P1 hover+focus 双触发） ---------- */
const qActionsVisible = ref(false)
</script>

<template>
  <article class="turn-block" data-testid="turn-block" :data-turn-id="turn.turnId">
    <div
      :id="qId"
      class="bubble-row"
      data-testid="turn-question"
      @mouseenter="qActionsVisible = true"
      @mouseleave="qActionsVisible = false"
      @focusin="qActionsVisible = true"
      @focusout="qActionsVisible = false"
    >
      <span class="badge" :class="turn.mode === 'deep' ? 'badge-outline' : 'badge-accent'">
        <UiIcon :name="turn.mode === 'deep' ? 'i-wave' : 'i-zap'" size="sm" />
        {{ turn.mode === 'deep' ? $t('mode.deep') : $t('mode.fast') }}
      </span>
      <!-- 问题 hover 操作（REQ-055/A39）：气泡侧两图标；hover+focus 双通道显隐 -->
      <QuestionHoverActions
        :question="turn.question"
        :visible="qActionsVisible"
        @edit="(q) => emit('edit-question', q)"
      />
      <div class="bubble-wrap">
        <div class="bubble" :class="{ clamped: isLongQuestion && !expanded }">{{ turn.question }}</div>
        <button
          v-if="isLongQuestion"
          type="button"
          class="bubble-toggle"
          data-testid="bubble-toggle"
          :aria-expanded="expanded ? 'true' : 'false'"
          :title="expanded ? $t('answer.collapseQuestion') : $t('answer.expandQuestion')"
          @click="expanded = !expanded"
        >
          {{ expanded ? $t('answer.collapseQuestion') : $t('answer.expandQuestion') }}
          <UiIcon name="i-chev-d" size="sm" :class="{ flip: expanded }" />
        </button>
      </div>
    </div>

    <!-- 回看附图缩略条（M4 批次 3 REQ-025，api.md §2.5 attached_images 四键投影——本批上传
         附图，与 ImageCardRow 的 images（A6 检索配图）语义互斥勿混淆；url 相对路径拼
         API_BASE_URL 出口同源；img src 纯属性插值（禁 v-html 纪律），数组序=position 升序投影） -->
    <div v-if="attachedImages.length > 0" class="attach-strip" data-testid="attached-images">
      <img
        v-for="img in attachedImages"
        :key="img.image_id"
        class="attach-strip-img"
        :src="attachSrc(img.url)"
        alt=""
        loading="lazy"
      />
    </div>

    <!-- 审批回看折叠条（B22 v1.40 批次 3 第三段，OQ-04：默认收起、不进导出；web 直达/shadow/
         canceled 轮组件内部整块不渲染——零审批痕迹；数据源 turn.approval approved 形态 +
         approvalPreviews 流式缓存 + awaiting_ms）；reselect emit 透传 AnswerView（v1.46 重选入口） -->
    <ApprovalRecall :turn="turn" @reselect="emit('reselect')" />

    <!-- 无痕轮次条（M5/M6 批次 3，frontend-api §5 v1.3 行：turn.incognito〔发起 prefsStore +
         2.5 对账双源〕为 true 时渲染；契约钉文案；回看态同渲染；REQ-036 常驻提示的轮内承载） -->
    <IncognitoTurnBanner :incognito="turn.incognito === true" />

    <!-- 命中胶囊（REQ-040 记忆命中透明化，M6 批次 6；frontend-api §3 派发表 memory 行 + §5
         MemoryAppliedBadge 批次 6 消费激活注 v1.53）：数据双源同字段 turn.memory_hits（SSE
         memory 事件 + 2.5 对账投影，stores/turn.ts）——内容门挂载（FE-1 清偿，2026-12-09 评审）：
         SSE 无事件→null 不渲染（无此事件不渲染区块惯例）；2.5 对账空形态
         {profile_used:false,items:[]}（后端恒非 None——schemas/turn.py 默认工厂，零命中轮与
         无痕轮同此形态）→ 不渲染空胶囊（memory-api §5.2「无命中且未用 profile 不渲染空区块」
         + 无痕轮零痕）；内容门 = items 非空 ∨ profile_used（profile-only 空条目为合法渲染态）；
         组件内纯渲染 + DOMPurify 纵深 -->
    <MemoryAppliedBadge
      v-if="turn.memory_hits !== null && (turn.memory_hits.items.length > 0 || turn.memory_hits.profile_used)"
      :hits="turn.memory_hits"
    />

    <div class="status-row" data-testid="turn-status">
      <span
        class="dot"
        :class="
          isLive
            ? 'dot-accent'
            : turn.status === 'canceled'
              ? 'dot-neutral'
              : turn.status === 'failed'
                ? 'dot-danger'
                : isDegraded
                  ? 'dot-warning'
                  : 'dot-success'
        "
      ></span>
      <template v-if="isLive">{{ $t('answer.statusRunning') }}</template>
      <!-- canceled（v1.24 修复：canceled 原无分支掉进 doneSeconds 默认分支误显绿点「已完成」
           ——用户取消非故障非完成，中性点 + 「已取消 Ns」；部分产出照常渲染） -->
      <template v-else-if="turn.status === 'canceled'">
        {{ $t('answer.statusCanceled') }}<template v-if="doneSeconds !== null"> <b>{{ doneSeconds }}s</b></template>
      </template>
      <template v-else-if="isDegraded">
        {{ $t('answer.statusDegraded') }}<template v-if="doneSeconds !== null"> <b>{{ doneSeconds }}s</b></template>
      </template>
      <template v-else-if="doneSeconds !== null">
        {{ $t('answer.statusDone') }} <b>{{ doneSeconds }}s</b>
      </template>
      <template v-else>{{ $t('answer.statusDone') }}</template>
      <template v-if="turn.sources.length > 0">· {{ turn.sources.length }} {{ $t('answer.sourceCount') }}</template>
      <!-- B13：403002 温和卡分支接管错误展示（状态行不再内联错误文本，防双份呈现） -->
      <template v-if="turn.errorMsg && !isContentSafety">· {{ turn.errorMsg }}</template>
    </div>

    <!-- 内容安全温和卡（B13 拒答轮 403002）：中性温和样式（非强烈报错红）；标题走 i18n，
         正文 = 服务端 message 话术；时间线 stage(rewrite|plan, failed) 由既有 Timeline failed
         渲染承担，本卡不重复节点语义 -->
    <div v-if="isContentSafety && turn.errorMsg" class="safety-card" role="status" data-testid="safety-card">
      <UiIcon name="i-shield" size="sm" class="safety-ico" />
      <div class="safety-text">
        <span class="safety-title">{{ $t('answer.contentSafetyTitle') }}</span>
        <span class="safety-msg">{{ turn.errorMsg }}</span>
      </div>
    </div>

    <!-- 思考流渲染载体自 v1.49 起挂载于 Timeline 阶段行（StageThinkingDisclosure，§5 AnswerRenderer
         行——「答案区上方整块 ThinkingPanel」形态作废）；数据源 thinkingByStage（SSE 段归属/聚合帧
         + 2.5 回填），按行 segId 锚定 -->
    <Timeline
      :stages="turn.stages"
      :status="turn.status"
      :show-compact-note="compactNote === true"
      :thinking="turn.thinkingByStage"
      :mode="turn.mode"
    />

    <ImageCardRow :images="turn.images" @open="onKbImageOpen" />

    <!-- DegradedBanner（frontend-api.md §3 done 行 / §5 组件清单；api.md §2.5：研究未完成显著标注）：
         数据源 turn.status === 'degraded' ∨ turn.degradedReason（SSE done + 2.5 对账双源，stores/turn.ts），
         reason 三枚举分立文案；兜底收束轮（api.md §7.4 v1.25）degraded_reason=null → 'none' 空态词条 -->
    <div v-if="isDegraded" class="degraded-banner" role="status" data-testid="degraded-banner">
      <UiIcon name="i-alert" size="sm" class="degraded-ico" />
      <span class="degraded-main">{{ $t('answer.degradedBanner') }}</span>
      <span class="degraded-reason">{{ $t(`answer.degradedReason.${turn.degradedReason ?? 'none'}`) }}</span>
    </div>

    <div v-if="turn.answer_md" :id="aId" data-testid="turn-answer">
      <AnswerRenderer
        :markdown="turn.answer_md"
        :heading-prefix="headingPrefix"
        @cite="(n) => emit('cite', turn.turnId, n)"
      />
    </div>

    <!-- 轮级「生成文件」区（M7 REQ-077/A63；frontend-api.md §5 GeneratedFileZone 行）：
         D1 落位=正文之后、操作行之前；非文件轮 idle 整块零渲染无空壳（A63①——v-if 门控，
         组件内 done 零文件防御二次兜底）；与 FollowupChips 同层级互斥（下方 !fileGenActive） -->
    <GeneratedFileZone
      v-if="turn.fileGenState !== 'idle'"
      :state="turn.fileGenState"
      :files="turn.generatedFiles"
      :thread-id="turn.threadId"
      :fail-reason="fileGenFailReason"
    />

    <!-- 回答底部操作行（REQ-056/A40）：随答案区常驻（流式中可见，操作对已产出内容生效）；
         rerun = 原问题原模式重发（emit 上抛 AnswerView 编排）、sources = 面板定位高亮；
         regenerate = 第 8 钮（v1.26 REQ-063，同轮原地重渲——不新增轮） -->
    <AnswerActions
      v-if="turn.answer_md"
      :turn="turn"
      @rerun="(q) => emit('rerun', q)"
      @sources="emit('sources')"
      @regenerate="emit('regenerate')"
    />

    <!-- followups（REQ-046）：操作行下方行列表（非空才渲染，FollowupChips 内部兜底过滤）；
         点击 chip = 以该文本走既有追问流（emit('follow') → AnswerView）。
         M7 v1.56（REQ-076/A62④）：文件生成轮服务端不发 followups（判定基于意图非结果——
         失败轮同样抑制），FollowupChips 渲染条件追加 !turn.fileGenActive 双保险（§3 followups
         行/§4 turnStore 行——shadow 轮 fileGenActive=false 不误伤，口径见 turn.ts 钉注） -->
    <FollowupChips
      v-if="turn.followups !== null && turn.followups.length > 0 && !turn.fileGenActive"
      :items="turn.followups"
      @follow="(q) => emit('follow', q)"
    />
  </article>
</template>

<style scoped>
.turn-block {
  margin-bottom: var(--space-10);
}
.bubble-row {
  display: flex;
  justify-content: flex-end;
  align-items: flex-start;
  gap: var(--space-2);
  margin-bottom: var(--space-6);
}
/* 回看附图缩略条（M4 批次 3）：tokens 面（§8.6 不自创样式）——问题气泡下方横排小图 */
.attach-strip {
  display: flex;
  gap: var(--space-2);
  margin-bottom: var(--space-4);
}
.attach-strip-img {
  width: 72px;
  height: 72px;
  object-fit: cover;
  border-radius: var(--radius-md);
  border: 1px solid var(--color-border);
  display: block;
}
.bubble-wrap {
  max-width: 72%;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: var(--space-1);
}
.bubble {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
  font-size: var(--text-md);
  line-height: var(--text-md--lh);
  white-space: pre-wrap;
  word-break: break-word;
}
/* 长问题钳制（修复项⑤）：3 行截断；展开按钮切 clamped class */
.bubble.clamped {
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.bubble-toggle {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
  padding: 2px var(--space-2);
  border-radius: var(--radius-full);
  transition: color var(--duration-fast) var(--ease-out), background var(--duration-fast) var(--ease-out);
}
.bubble-toggle:hover {
  color: var(--color-text-primary);
  background: var(--color-surface-ghost);
}
.bubble-toggle .flip {
  transform: rotate(180deg);
}
.status-row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  color: var(--color-text-tertiary);
  font-size: var(--text-sm);
  margin-bottom: var(--space-5);
}
/* 内容安全温和卡（B13 拒答轮 403002）：中性表面色 + 常规边框（danger 语义色不用），§8.6 不自创样式 */
.safety-card {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
  margin-bottom: var(--space-4);
  font-size: var(--text-sm);
}
.safety-card .safety-ico {
  color: var(--color-text-tertiary);
  margin-top: 2px;
  flex-shrink: 0;
}
.safety-card .safety-text {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  min-width: 0;
}
.safety-card .safety-title {
  color: var(--color-text-primary);
  font-weight: var(--weight-medium);
}
.safety-card .safety-msg {
  color: var(--color-text-tertiary);
  white-space: pre-wrap;
  word-break: break-word;
}
/* DegradedBanner（降级终态显著标注；tokens warning 语义色，§8.6 不自创样式） */
.degraded-banner {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  background: var(--color-warning-bg);
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-md);
  padding: var(--space-2) var(--space-3);
  margin-bottom: var(--space-4);
  font-size: var(--text-sm);
}
.degraded-banner .degraded-ico {
  color: var(--color-warning);
}
.degraded-banner .degraded-main {
  color: var(--color-warning);
  font-weight: var(--weight-medium);
}
.degraded-banner .degraded-reason {
  color: var(--color-text-tertiary);
}
</style>

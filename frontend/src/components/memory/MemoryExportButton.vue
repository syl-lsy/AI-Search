<script setup lang="ts">
/**
 * MemoryExportButton — 记忆导出钮（frontend-api.md §5 Memory 管理面 P1 组件族 v1.52；
 * memory-api §4.9 GET /memory/export——200 FileResponse 不走信封，§2「同 artifacts
 * download_path 用法、直接请求/保存」惯例：apiDownload → Blob → a.download 触发保存）。
 *
 * 文件名 = 契约模式 memories_{YYYYMMDD}_{HHmm}.json（apiDownload 仅返 Blob，Content-Disposition
 * 不可达——前端按同一模式现场生成，与服务端命名一致）；成功 toast memory.exportedToast
 * （「已导出 memories_*.json」——设计稿 D14 四 toast 分立之一）；失败 toast 服务端 message
 * （§2 信封约定）。在途防重入（busy 冻结）。
 */
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'

import UiIcon from '@/components/icons/UiIcon.vue'
import { normalizeError } from '@/api/client'
import { toast } from '@/composables/toast'
import { useMemoryStore } from '@/stores/memory'

const { t } = useI18n()
const store = useMemoryStore()

const busy = ref(false)

/** 导出文件名：契约模式 memories_{YYYYMMDD}_{HHmm}.json（本地时间——与服务端 FileResponse
 * 命名模式一致；apiDownload 层拿不到 header，前端按模式生成） */
function exportFilename(now: Date): string {
  const pad = (n: number): string => String(n).padStart(2, '0')
  const ymd = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}`
  const hm = `${pad(now.getHours())}${pad(now.getMinutes())}`
  return `memories_${ymd}_${hm}.json`
}

function triggerDownload(blob: Blob): void {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = exportFilename(new Date())
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}

async function onExport(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    const blob = await store.exportMemory()
    triggerDownload(blob)
    toast(t('memory.exportedToast'))
  } catch (error) {
    toast(normalizeError(error).message)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <button
    type="button"
    class="btn btn-bordered btn-sm export-btn"
    data-testid="memory-export"
    :aria-label="$t('memory.export')"
    :disabled="busy"
    @click="onExport"
  >
    <UiIcon name="i-download" size="sm" />{{ $t('memory.export') }}
  </button>
</template>

<style scoped>
.export-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
</style>

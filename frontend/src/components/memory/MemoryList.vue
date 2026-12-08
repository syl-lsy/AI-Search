<script setup lang="ts">
/**
 * MemoryList — 记忆条目列表（frontend-api.md §5 MemoryView 行 v1.51 P0 ③ + v1.52 P1 行级
 * 操作批次 5 透传）。列表语义（ul.mem-list）；行 = MemoryItemRow（行级编辑/删除/恢复事件
 * 透传——确认弹窗与写动作编排归 MemoryView 页层）。空数组由视图层空态承载（「无空区块」惯例）。
 */
import MemoryItemRow from '@/components/memory/MemoryItemRow.vue'
import type { MemoryItem } from '@/types/api'

defineProps<{ items: MemoryItem[] }>()

const emit = defineEmits<{
  edit: [item: MemoryItem]
  remove: [item: MemoryItem]
  restore: [item: MemoryItem]
}>()
</script>

<template>
  <ul class="mem-list" data-testid="memory-list">
    <MemoryItemRow
      v-for="it in items"
      :key="it.memory_id"
      :item="it"
      @edit="emit('edit', $event)"
      @remove="emit('remove', $event)"
      @restore="emit('restore', $event)"
    />
  </ul>
</template>

<style scoped>
.mem-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: 0;
  margin: 0;
}
</style>

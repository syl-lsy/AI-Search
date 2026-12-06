<script setup lang="ts">
/**
 * MemoryList — 记忆条目列表（frontend-api.md §5 MemoryView 行 v1.51 P0 ③）。
 * 列表语义（ul.mem-list）；行 = MemoryItemRow 只读卡（M5 零操作入口，A16 GWT#4）。
 * 空数组由视图层空态承载（本组件仅在 items 非空时渲染——「无空区块」惯例）。
 */
import MemoryItemRow from '@/components/memory/MemoryItemRow.vue'
import type { MemoryItem } from '@/types/api'

defineProps<{ items: MemoryItem[] }>()
</script>

<template>
  <ul class="mem-list" data-testid="memory-list">
    <MemoryItemRow v-for="it in items" :key="it.memory_id" :item="it" />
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

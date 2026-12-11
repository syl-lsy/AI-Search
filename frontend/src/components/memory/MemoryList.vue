<script setup lang="ts">
/**
 * MemoryList — 记忆条目列表（frontend-api.md §5 MemoryView 行 v1.51 P0 ③ + v1.52 P1 行级
 * 操作批次 5 透传）。列表语义（ul.mem-list）；行 = MemoryItemRow（行级编辑/删除/恢复事件
 * 透传——确认弹窗与写动作编排归 MemoryView 页层）。空数组由视图层空态承载（「无空区块」惯例）。
 * A21 GWT⑥ 编辑门控（memory-api v1.12 §4.6）：editDisabled 向下透传行级编辑钮禁用投影
 * （memory_enabled=false；删除/恢复钮不受门零扩面）。
 */
import MemoryItemRow from '@/components/memory/MemoryItemRow.vue'
import type { MemoryItem } from '@/types/api'

defineProps<{
  items: MemoryItem[]
  /** §4.6 403001 门控投影（memory_enabled=false → 行级编辑钮禁用；v1.12 补登——视图
   * itemEditDisabled 透传；settings 未加载不预判禁用） */
  editDisabled?: boolean
}>()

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
      :edit-disabled="editDisabled"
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

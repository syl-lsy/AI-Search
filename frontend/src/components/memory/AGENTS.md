# components/memory — 记忆管理面组件

> 上级：[../AGENTS.md](../AGENTS.md)｜域总纲：[../../../AGENTS.md](../../../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `MemoryToggle.vue` | 开关区三卡通用开关卡（总开关/自动学习/画像） |
| `ProfileCard.vue` | 画像卡（空态两分支；markdown 经 DOMPurify；编辑钮门控） |
| `ProfileEditModal.vue` | 画像编辑弹窗（§4.11 ≤2000；空=清空画像） |
| `MemoryList.vue` | 条目列表容器（透传 editDisabled 与行级事件） |
| `MemoryItemRow.vue` | 条目卡（text+徽标+元数据+溯源；行级编辑/删除/恢复） |
| `MemoryEditModal.vue` | 添加/编辑弹窗（§4.5/§4.6；text 1~500 + 七值） |
| `MemoryConflictCard.vue` | 冲突审批卡（§4.16/§4.17；四值裁决） |
| `ClearConfirmModal.vue` | 清空二次确认（§4.8；scope auto/all，联动清画像） |
| `MemoryExportButton.vue` | 导出钮（§4.9；apiDownload→Blob） |

## 硬规则
1. 模态编排、写动作与错误 toast 归 MemoryView；组件纯渲染 + emit（编辑失败不关自己）。
2. 语料（text_head、画像）禁 `v-html`；画像 markdown 过 DOMPurify。
3. 403001 禁用仅覆盖确有 403001 的入口（添加/编辑/画像编辑/触发/裁决）；其余不加门。
4. 404001 单条族走 goneToast；400001 双语义按契约 message 钉值分支。

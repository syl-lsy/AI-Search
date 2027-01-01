# components/library — 知识库管理面组件

> 上级：[../AGENTS.md](../AGENTS.md)｜域总纲：[../../../AGENTS.md](../../../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `DocStatusStepper.vue` | 四节点阶段步进条（normalizing→chunking→indexing→ready；failed 按 fail_reason 前缀定位节点；pending 整条不渲染） |
| `FeishuImportJobs.vue` | 飞书导入任务状态面（连接器健康卡 + 任务卡 + failures 详情 + 触发钮两态，409007 守卫前置） |
| `KbDeleteConfirmModal.vue` | 删除级联确认（ThreadModal/alertdialog；三存储清单 kb_chunks‖ES‖MinIO；焦点落取消钮） |
| `KbDocPagination.vue` | 页码分页控件（«‹1…›»；纯投影零 store，交互归 store.goToPage；aria-current） |

## 硬规则
1. 均由 LibraryView 编排；组件纯投影 + emit（`KbDocPagination` 零 store 依赖）。
2. 状态展示投影纯函数放 `utils/kbDisplay.ts`（六态/失败阶段解析/stepperNodes），组件内不写判据。
3. 删除二次确认 + 级联范围提示（三存储）是契约硬要求（api.md §4.5），不可省。
4. 上传/导入错误（413001/415001/409007 等）由视图 toast 服务端 message，组件不自造文案。

# components/threads — 线程管理与通用弹窗壳

> 上级：[../AGENTS.md](../AGENTS.md)｜域总纲：[../../../AGENTS.md](../../../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `ThreadModal.vue` | 通用居中 modal 壳（Teleport/遮罩/×/Esc 三关闭通道；role=dialog\|alertdialog；焦点返还归调用方；被快照/下钻/删除确认/重命名/清空确认等复用） |
| `ThreadActionMenu.vue` | 线程三点菜单（active：置顶/未读↔已读/重命名/归档/删除；archived：取消归档/重命名/删除，置顶与未读隐藏） |
| `ViewFilterRadio.vue` | 三态视图 radio（全部/未读/已归档 → 参数映射；切换重置分页；roving tabindex；失败回滚+toast） |

## 硬规则
1. `ThreadModal` 只承载壳，不实现焦点圈闭（用法为 1~2 个可聚焦元素）；标题/正文/按钮全部 props + 默认插槽。
2. 管理动作调 threadListStore：`renameThread/togglePin/markUnread/markRead/toggleArchive/deleteThread`；删除二次确认前置在菜单/视图层。
3. 视图→参数映射以 `store.setViewFilter` 为准：active→无 archived 参数、unread→`unread=true`、archived→`archived=true`；与 mode chips、q 搜索 AND 叠加。

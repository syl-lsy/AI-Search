# router — vue-router 路由定义

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `index.ts` | `createWebHistory` + `routes`（5 条，全部懒加载）：`/` home、`/thread/:threadId` answer、`/library` library、`/threads` threads、`/memory` memory |

## 硬规则
1. 全部路由懒加载 `() => import('@/views/XxxView.vue')`；导出 `routes` 供测试断言。
2. 路由层不做重定向/参数校验语义：`threadId` 校验在 AnswerView 经 `utils/guards.isUuid` 完成（frontend-api.md §8.3）。
3. 新增页面：加路由 + 同步 frontend-api.md §1 页面映射与 i18n `nav` 词条；路由名（`home`/`answer` 等）与 App.vue 顶栏差异化分支一致。

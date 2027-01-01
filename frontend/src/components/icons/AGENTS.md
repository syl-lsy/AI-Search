# components/icons — 图标 symbol 库与引用助手

> 上级：[../AGENTS.md](../AGENTS.md)｜域总纲：[../../../AGENTS.md](../../../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `AppIconSprite.vue` | 全站图标 symbol 库（`<svg>` defs，路径原文取自 docs/design/01~04 内联图标；在 App.vue 挂载一次，全站 `<use>` 引用） |
| `UiIcon.vue` | symbol 引用助手（props：`name`、`size=sm\|md\|lg` → `.icon/.icon-sm/.icon-lg`；描边走 tokens.css `.stroke` 体系） |

## 硬规则
1. 新增图标：路径取设计稿原文加入 `AppIconSprite`，以 `<UiIcon name="i-xxx" />` 引用；不在组件内联重复 path。
2. 颜色/描边用 tokens.css `.stroke`，禁止在 symbol 上写死颜色。
3. 图标 id 统一 `i-` 前缀，全站唯一。

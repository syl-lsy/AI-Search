# components/common — 全站通用组件

> 上级：[../AGENTS.md](../AGENTS.md)｜域总纲：[../../../AGENTS.md](../../../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
> 路径基 = frontend/src/components/（兄弟目录跨引）。
| 文件 | 职责 |
|---|---|
| `CommandPalette.vue` | 全局命令面板（Cmd/Ctrl+K；↑↓/Enter/Esc；role=dialog） |
| `HitlSheet.vue` | 通用 HITL 弹层壳（业务无关：底部 sheet、倒计时纯展示、关闭确认、a11y） |
| `ThemeSwitcher.vue` | 主题三选弹层（radiogroup/方向键/roving tabindex） |
| `ToastHost.vue` | 全站 toast 出口（App 壳挂载一次，role=status aria-live） |
| `UiTooltip.vue` | 深色气泡 tooltip（主/副两行，hover/focus、300ms 延迟） |
| `IncognitoBanner.vue` | 全站无痕常驻提示条（prefs.incognito=true 时） |
| `IncognitoToggle.vue` | 顶栏无痕开关（切换即持久化，下一轮生效） |

## 硬规则
1. `HitlSheet` 保持**壳纯度**：零业务词/零业务判断，业务内容经 props/slot 注入；业务皮（`answer/ApprovalSheet.vue`）单独维护。
2. 全局开关（无痕/主题）只读写 `stores/prefs`；`localStorage` 读写归 store 且先守卫收窄。
3. 弹层层级见 `constants/ui.ts`：drawer 40 < HITL 45 < Toast 50 < ThreadModal 60；关闭/焦点返还按惯例。
4. 图标经 `icons/UiIcon.vue` 引用 symbol，不内联重复 path。

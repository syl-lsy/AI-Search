# composables — 组合式函数

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `toast.ts` | 模块级 toast 单例队列（4s 自动消失）；`toast(msg)` / `useToasts()`；ToastHost 全站挂载一次 |
| `theme.ts` | `useThemeEffect`：watch prefs.resolvedTheme → 写 `documentElement.dataset.theme`；system 档 matchMedia 实时跟随；卸载清理 |
| `mediaQuery.ts` | `useMediaQuery(query)` 响应式断点（`<720px` 锚点隐藏等） |
| `answerScroll.ts` | `AnswerScrollController` 滚动三件套状态机（跟随 / 8px 上滚接管 / 三途径恢复 / <40px 贴底），REQ-043~045，阈值实现常量 |
| `infiniteScroll.ts` | `useInfiniteScroll` 触底加载（IntersectionObserver sentinel + rootMargin 常量；无 API 静默降级） |

## 硬规则
1. DOM 副作用（主题 dataset、滚动监听）收敛在 composable；数据面状态仍在 store（如 `prefs.resolvedTheme`）。
2. 纯前端阈值常量归本目录或 `constants/ui.ts`；有 Nacos 键的阈值不硬编码在前端（配置三分法）。
3. 监听器一律 `onUnmounted` 清理；回调异常不吞，交由调用方/toast。

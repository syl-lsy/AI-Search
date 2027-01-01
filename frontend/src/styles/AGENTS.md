# styles — 全局样式与设计 tokens

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `tokens.css` | 视觉权威（design tokens v1.5）：`:root` 暗色缺省 + `:root[data-theme='light']` 浅色变量组 + 组件基类（`.badge-*` `.chip` `.btn` `.icon` `.stroke` 等） |
| `index.css` | 全局样式入口：`@import './tokens.css'` 在 `@tailwind` 指令之前（utilities 需赢过 tokens 基类） |
| `hljs-theme.css` | highlight.js 语法高亮映射（全部色值引用 `--color-*` token、随主题跟随；不引官方固定色主题） |

## 硬规则
1. 样式必须使用 `tokens.css` 变量或 `tailwind.config.ts` 映射类，禁止硬编码色值/圆角/间距字面量；发现组件裸值应上报并收编进 tokens。
2. 主题切换机制：`composables/theme.ts` 写 `document.documentElement.dataset.theme`；暗色 `:root` 缺省、浅色 `[data-theme='light']` 覆盖组，新增 token 必须两主题同批补齐。
3. `tokens.css` 是 `docs/design/tokens.css` 原文进全局层（frontend-api.md §6 冻结映射），修改须与设计说明/契约同步。
4. 全局层文件（hljs 配色）非 scoped：`v-html` 产出节点不带 scoped 属性。

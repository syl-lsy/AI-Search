# public — 不经 Vite 打包管线的静态资源

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `theme-init.js` | 首帧主题预置脚本：纯 IIFE 零依赖 ES5，读 `localStorage['ai-search.theme']` + `matchMedia('(prefers-color-scheme: dark)')`，写 `document.documentElement.dataset.theme`，防浅色用户刷新时暗→白闪变 |

## 硬规则
1. `index.html` head 内以 `<script src="/theme-init.js">` 同步阻塞引入，置于样式表与内联基座色 `<style>` 之前；CSP `script-src 'self'` 禁内联脚本，预置逻辑只能走此文件。
2. 语义必须与 `src/stores/prefs.ts`（readStoredTheme）及 `src/composables/theme.ts` 同构：显式 light/dark 原样，`system`/缺省/脏值走 matchMedia，storage 不可用静默走 system 档。
3. 纯 ES5、不参与 vite 构建管线；应用接管后的响应式切换归 `composables/theme.ts`，本脚本不重复监听。
4. 不在此放密钥或环境变量；环境变量走 `.env`（仅 `VITE_*` 暴露给客户端）。

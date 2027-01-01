# frontend — AI Search 前端 SPA（Vue 3 + Vite + TS 严格）

> 上级：[../AGENTS.md](../AGENTS.md)｜契约：[../docs/contract/frontend-api.md](../docs/contract/frontend-api.md)（前端消费面唯一事实源）
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `package.json` | pnpm workspace 成员清单与脚本（dev/build/typecheck/test/test:e2e）；依赖版本 `==` 锁定 |
| `index.html` | 入口 HTML；CSP 最小集（`script-src 'self'`、`img-src 'self' http: https: data:`、`style-src 'self' 'unsafe-inline'`）+ 首帧主题预置脚本 |
| `vite.config.ts` | 别名 `@`→`./src`；host 钉死 `127.0.0.1:5173`；proxy `/api`→`http://127.0.0.1:8300` |
| `vitest.config.ts` | jsdom；收集 `test/unit` `test/integration` `test/component`；coverage `src/**`（排除 main.ts/css/d.ts）四维阈值 80 |
| `playwright.config.ts` | 回归 e2e：`test/e2e`，workers=1、retries=0、timeout 120s、baseURL `localhost:5173`、webServer 自动 `pnpm dev` |
| `playwright.probes.config.ts` | 活体探针专用：`testDir=./probes`，不计回归、不计覆盖率 |
| `tsconfig.json` | strict + noUnusedLocals/Parameters + `noFallthroughCasesInSwitch`；`@/*` 路径别名 |
| `tailwind.config.ts` | 语义色/圆角/间距/字号映射 ↔ `src/styles/tokens.css`（值逐字对齐，冻结映射表 frontend-api.md §6） |
| `postcss.config.js` | Tailwind/autoprefixer 管线 |
| `.env.example` | 环境变量模板（`VITE_API_BASE_URL`；未设/留空=同源走 vite proxy） |
| `src/` | 应用源码（见 [src/AGENTS.md](src/AGENTS.md)） |
| `public/` | 不经 Vite 打包的静态资源（见 [public/AGENTS.md](public/AGENTS.md)） |
| `test/` | 四层测试：`unit`（纯逻辑）/ `integration`（联装）/ `component`（组件渲染）/ `e2e`（真服务 GUI）；`helpers/mockEventSource.ts` 复刻浏览器具名事件派发语义 |
| `probes/` | 活体探针一次性工件（真轮、证据落盘 docs/design/），非回归保护面 |

## 技术栈与配置要点
- Vue 3.5 + Pinia 4 + vue-router 5 + vue-i18n 11 + axios + markdown-it + DOMPurify + highlight.js；Vite 8 + TS 5.9（strict）+ Tailwind 3。
- pnpm workspace 唯一成员（`pnpm-workspace.yaml` 的 `packages: ["frontend"]`）；全部命令从仓库根执行。
- dev proxy 下 `/api`（含 SSE `text/event-stream`）直通 :8300，Vite dev server 无需压缩配置；直连形态（`VITE_API_BASE_URL` 填后端 origin）须后端 CORS 白名单放行 :5173 两 origin。
- CSP 最小集写在 `index.html`：`connect-src` 回落 `default-src 'self'`（dev 走同源 proxy）；跨源直连部署形态须在部署侧补 `connect-src`。

## 硬规则
1. **样式一律用 `src/styles/tokens.css` 变量与 Tailwind 映射**，禁字面量色值；UI 自绘，不引第三方 UI 库（详见 [src/styles/AGENTS.md](src/styles/AGENTS.md)）。
2. **前端类型防线**：`vue-tsc --noEmit` 是静态全量检查（含 `.vue` 模板表达式），但类型 ≠ 运行时正确；`src/types/api.d.ts` 是静态镜像、**非运行时校验器**。防线 = 契约同步镜像 + fixture 测试 + 评审 diff 核对；类型盲区纪律见 [src/types/AGENTS.md](src/types/AGENTS.md)。
3. **契约锚点**：模块与组件文件头普遍标注 `frontend-api.md §N` 与 REQ 编号（内容面以 `frontend-api.md` 为准），改前先读文件头；字段/枚举/事件变更必须与 `docs/contract/*`、`types/api.d.ts` 同批同步。
4. 安全与密钥（前端只读 `VITE_*`，密钥只进 `.env`）、配置三分法、契约冻结与冲突优先级、TDD 与覆盖率 80% 门禁、git 分工、命令从仓库根跑、文档巡检——均按根级 [../AGENTS.md](../AGENTS.md)，本卡不重复。

## 改动流程 / 命令
全部从仓库根执行（Makefile 封装；等价 `pnpm --filter frontend ...`）：
- `make dev-frontend`（:5173）/ `make build-frontend`（`vue-tsc --noEmit && vite build`）
- `make test-frontend`（三层 + 四维覆盖率 80 门禁）/ `make test-frontend-unit|integration|component`
- `make typecheck`（前端 vue-tsc + 后端 typecheck-backend）
- `pnpm --filter frontend test:e2e`（回归 e2e，需真服务 :8300 + :5173；`test/e2e` 是回归保护面）
- 活体探针：`pnpm --filter frontend exec playwright test --config playwright.probes.config.ts`
- 改动前：读目标文件头契约注 → 补 `test/component|integration|unit` 用例 → 实现 → `make typecheck` + 对应测试层。

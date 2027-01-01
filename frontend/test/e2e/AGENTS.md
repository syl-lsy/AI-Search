# frontend/test/e2e — Playwright GUI 黑盒回归

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../AGENTS.md](../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
`*.spec.ts`（10 个）：`home`/`main-flow`/`answer`/`threads`/`library`/`memory`/`artifact-panel`/`deep-artifacts`/`generated-file-zone`/`scroll-trio`。

## 硬规则
1. 配置在 `frontend/playwright.config.ts`：`testDir=./test/e2e`、`webServer=pnpm dev`（:5173，`reuseExistingServer`）、`workers=1`、`retries=0`、`timeout=120s`（长用例 spec 内 `test.setTimeout` 放大）。
2. 打真服务真轮（真 LLM/真 DB），不 mock；运行前确保后端栈在跑。
3. 不计入 vitest 覆盖率门禁（根级门禁口径）；探针不在本目录。
4. 环境性失败（搜源瞬态/时延）单跑复验甄别，不直接判回归。

## 改动流程 / 命令
```bash
pnpm --filter frontend exec playwright test
# 或 package script：pnpm --filter frontend test:e2e
```

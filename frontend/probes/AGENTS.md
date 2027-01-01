# frontend/probes — 活体一次性探针

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../AGENTS.md](../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `deep-main-link-probe.spec.ts` | deep 主链路真浏览器真轮（§7.4 序列/分节先完先读/TOC/[n] 联动） |
| `probe2-export-collision.spec.ts` | 导出报告 + 同分钟覆写 + 409003 碰撞 toast |
| `probe3-degraded-refresh.spec.ts` | 降级回看/注入触发/刷新恢复（前置 L3 注入态） |

## 硬规则
1. 专用 config `frontend/playwright.probes.config.ts`（`testDir=./probes`，超时/串行/webServer 同主配置）；常规 e2e 不收集本目录。
2. 探针是活体一次性工件（真轮、证据落 docs/design/），不计回归、不计覆盖率。
3. 部分 spec 依赖特定运行态（如 probe3 需先注入 L3 态并重启 dev），跑前读 spec 头注；跑完按注记还原运行态。
4. 文件只写证据工件，不做 git 写操作（根级 git 分工）。

## 改动流程 / 命令
```bash
pnpm --filter frontend exec playwright test --config playwright.probes.config.ts
```

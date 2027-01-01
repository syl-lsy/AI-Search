# apps/search-api/test/e2e — 真服务真链契约测试

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `conftest.py` | 子进程起真服务 :18000、重建测试库+alembic head+种子用户、整组 SIGTERM→SIGKILL 清理 |
| `test_fast_round_contract.py` | fast 四硬约束（stage 顺序/[n]↔sources/≤3000 字/语言跟随） |
| `test_deep_round_contract.py` | deep 骨架 {plan,search,reflect,write}（read 数据依赖） |
| `test_hitl_approval_api.py` | HITL 审批 REST 七形态（真 HTTP+真库+真调度器） |
| 其余 `test_*.py` | deep/vision/filegen/followups/fallback/feedback/memory_admin/health 真链 |

## 硬规则
1. 真服务真库真 LLM，读 `.env.test`；awaiting 轮测试内直造不依赖运行态翻键；每用例 finally 自清理。
2. 断言只压可规则判定的契约面（状态码/事件顺序/编号对应/长度/投影结构），不断言文案。
3. 环境性失败（真源零供给/瞬态/真 LLM 长时延）沿 skip 挂牌纪律，单跑复验后定性，不直接当回归。
4. 与 integration 共享测试库，靠 `_test_db_lock` 串行，禁止并发跑。

## 改动流程 / 命令
```bash
make test-e2e
# 等价：uv run pytest apps/search-api/test/e2e/ -q
```

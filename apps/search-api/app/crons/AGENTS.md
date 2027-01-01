# crons — 后台周期任务（注册表 + 一任务一文件）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../AGENTS.md](../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件 | 职责 |
|---|---|
| `__init__.py` | `CRON_TASKS` 注册表与 `CronTask(name, interval_seconds, coroutine_factory)` 定义 |
| `trace_cleanup.py` | Langfuse 过期 trace 清理（每日） |
| `feishu_sync.py` | 飞书导入定时全量 diff（每日，`FEISHU_SYNC_TASK`） |
| `approval_timeout_sweep.py` | HITL 审批超时兜底扫描（30s） |
| `memory_ttl_sweeper.py` | 记忆 TTL 衰减清扫（每日，expire/stale/archive/pending_review 超时） |
| `kb_image_ticket_sweep.py` | KB 图片中继票据过期清扫（300s） |

## 硬规则
1. **新增任务 = 在 `CRON_TASKS` 注册表加一行**；进程内 asyncio 周期循环，由 `main.py` lifespan 拉起、停机 `cancel` + `gather` 优雅取消。
2. `coroutine_factory` 是零参工厂，每轮取得新协程（只能 await 一次）；`interval_seconds` 归代码常量。
3. 任务异常由调度循环捕获记 `CronLog.error`，本周期放弃、下周期重试。
4. 启动钩子（seed/恢复/清理）与 KB worker 不走本注册表（属 main.py / kb_service）。
5. DB 语句全参数绑定、日志零敏感内容；物理删除遵循各任务契约（记忆仅用户显式操作可物理删）。
6. 改间隔/新增任务同步 docstring 与 `test/unit/test_crons.py`。

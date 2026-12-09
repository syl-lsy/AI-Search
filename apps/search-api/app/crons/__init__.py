"""后台周期任务收口（注册表 + 一任务一文件；ARCH §3.1 v1.18 B 项 / ADR-001·010）。

调度口径：进程内 asyncio 周期任务（非 LangGraph Agent Server cron——本项目无
Agent Server，ADR-001/010）。main.py lifespan 启动时遍历 CRON_TASKS：为每项建
常驻周期循环（调用 coroutine_factory() → await → sleep(interval_seconds) 循环），
停机时对句柄 cancel() 并 await gather(..., return_exceptions=True) 优雅取消
（CancelledError 不外泄）。main.py 接线已于 B1 完成（注册 + 停机 gather 收口）；
B2 起 lifespan 启动序在此之上前置资产中心/EventBus/ThreadScheduler/seq 种入，
停机在 cron 取消之后逆序关停 EventBus 与资产中心（main.py lifespan docstring）。

CronTask = (name, interval_seconds, coroutine_factory)：
- name：任务名（日志与排查用，注册表内唯一）；
- interval_seconds：两次执行之间的间隔（秒）；
- coroutine_factory：零参工厂，每轮调度调用它取得一个新协程——协程对象只能
  await 一次，周期任务每轮必须重建（这是工厂而非协程对象的原因）。

与既有机制边界：启动钩子（main.py，一次性 seed/恢复/清理）与 KB worker
（kb_service 常驻队列消费者）不走本注册表（ARCH §3.1 crons 注）。

现有任务：
- trace_cleanup（每日）：Langfuse 过期 trace 清理，见 trace_cleanup.py；
- feishu_sync（每日）：飞书导入定时全量 diff（M3/B20 B 线——api.md §4.7 同步 MVP
  定时形态，24h 代码常量；撞进行中任务/零变更不建行），见 feishu_sync.py；
- approval_timeout_sweep（30s 低频兜底）：HITL 审批超时收口（B22/REQ-069，R32——
  惰性判定为主、本扫描兜底「无人回来」的占线窗口），见 approval_timeout_sweep.py；
- memory_ttl_sweeper（每日，M6 批次 6 落地）：记忆 TTL 衰减清扫（expire/stale/
  archive/pending_review 超时回落；规则参数归 Agent Spec memory 节热更、注册 interval
  为 24h 代码常量），见 memory_ttl_sweeper.py。
- kb_image_ticket_sweep（300s 低频兜底）：KB 图片中继票据过期清扫（REQ-072/A58，
  P3-6——收口进程崩溃残留的 pending/fetched 过期票据行 → failed），见
  kb_image_ticket_sweep.py。
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.crons.approval_timeout_sweep import (
    APPROVAL_SWEEP_INTERVAL_SECONDS,
    sweep_expired_approvals,
)
from app.crons.kb_image_ticket_sweep import (
    KB_IMAGE_TICKET_SWEEP_INTERVAL_SECONDS,
    sweep_expired_image_tickets,
)
from app.crons.memory_ttl_sweeper import (
    MEMORY_TTL_SWEEP_INTERVAL_SECONDS,
    run_memory_ttl_sweep_task,
)
from app.crons.trace_cleanup import (
    TRACE_CLEANUP_INTERVAL_SECONDS,
    cleanup_expired_traces,
)


@dataclass(frozen=True)
class CronTask:
    """单个周期任务注册项：(name, interval_seconds, coroutine_factory) 三元组。"""

    name: str
    interval_seconds: int
    coroutine_factory: Callable[[], Awaitable[None]]


# feishu_sync 在 CronTask 定义之后导入（其模块级 CronTask 构造回引本命名空间——
# 顺序颠倒会撞部分初始化的循环导入）
from app.crons.feishu_sync import FEISHU_SYNC_TASK, run_feishu_sync as run_feishu_sync  # noqa: E402


async def _run_trace_cleanup() -> None:
    """注册表契约适配：批次结果已由 cleanup_expired_traces 内部落 CronLog，此处只消费返回值。"""
    await cleanup_expired_traces()


async def _run_approval_sweep() -> None:
    """注册表契约适配：收口明细已由 sweep_expired_approvals 内部落 CronLog。"""
    await sweep_expired_approvals()


async def _run_memory_ttl_sweep() -> None:
    """注册表契约适配：收口明细已由 run_memory_ttl_sweep_task 内部落 CronLog。"""
    await run_memory_ttl_sweep_task()


async def _run_kb_image_ticket_sweep() -> None:
    """注册表契约适配：收口明细已由 sweep_expired_image_tickets 内部落 CronLog。"""
    await sweep_expired_image_tickets()


# 任务注册表：main.py lifespan 遍历注册为进程内 asyncio 周期任务（调度口径见模块 docstring）
CRON_TASKS: list[CronTask] = [
    CronTask(
        name="trace_cleanup",
        interval_seconds=TRACE_CLEANUP_INTERVAL_SECONDS,
        coroutine_factory=_run_trace_cleanup,
    ),
    FEISHU_SYNC_TASK,
    CronTask(
        name="approval_timeout_sweep",
        interval_seconds=APPROVAL_SWEEP_INTERVAL_SECONDS,
        coroutine_factory=_run_approval_sweep,
    ),
    CronTask(
        name="memory_ttl_sweeper",
        interval_seconds=MEMORY_TTL_SWEEP_INTERVAL_SECONDS,
        coroutine_factory=_run_memory_ttl_sweep,
    ),
    CronTask(
        name="kb_image_ticket_sweep",
        interval_seconds=KB_IMAGE_TICKET_SWEEP_INTERVAL_SECONDS,
        coroutine_factory=_run_kb_image_ticket_sweep,
    ),
]

"""镜像回写（D5：eval_runs / eval_items 行构造 + ORM 落库 + 遗留 running 幂等恢复）。

行规则（规格锁定，test_benchmarks_runner.py 断言面）：
- **多维多行**：每 (item, 维度) 一行 eval_items，维度名落 meta.dimension
  （main=主判分口径；run score/item_passed 只统计 main——维度族 run score=NULL，
  A33 禁跨维度聚合）；
- **not_applicable 行**：passed=NULL、score=NULL、meta.status="not_applicable"
  （不进分母、create_score 同步排除——pipeline 段 5）；
- **cost_usd 恒 NULL**（tokens 口径，USD 换算通道不可得，沿 M2 先例）；
- usage 形状 = {"turns": {...}, "judge": {...}}。

写库面（write_tables/fail_stale_running）为 async ORM 路径：unit 面以 fake mirror
锁行构造契约，真库路径随 s4 live 跑分与批末全量兜住。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.benchmarks.state_machine import STATUS_NOT_APPLICABLE, STATUS_JUDGE_ERROR
from app.db.models import EvalItem, EvalRun

if TYPE_CHECKING:
    # 运行时零 import（打断 pipeline↔mirror 环——pipeline 顶层消费 build_run_row/
    # build_item_rows，行构造函数对 RunSpec/ItemOutcome 仅鸭子类型读属性）
    from app.benchmarks.pipeline import ItemOutcome, RunSpec

#: eval_runs.status 取值字面量（收口单点防散落）
RUN_STATUS_RUNNING: str = "running"
RUN_STATUS_FAILED: str = "failed"
RUN_STATUS_COMPLETED: str = "completed"

__all__ = ["build_run_row", "build_item_rows", "write_tables", "fail_stale_running"]


def build_run_row(
    spec: RunSpec,
    *,
    status: str,
    item_total: int,
    item_passed: int,
    score: float | None,
    usage: dict[str, Any],
    error: str | None = None,
) -> dict[str, Any]:
    """eval_runs 行 dict（cost_usd 恒 NULL；id/created_at 交 ORM/DB 默认面）。"""
    row: dict[str, Any] = {
        "benchmark": spec.benchmark,
        "mode": spec.mode,
        "status": status,
        "model_alias": spec.model_alias,
        "model_name": spec.model_name,
        "prompt_version": spec.prompt_version,
        "agent_spec_version": spec.agent_spec_version,
        "config_snapshot": spec.config_snapshot,
        "item_total": item_total,
        "item_passed": item_passed,
        "score": score,
        "usage": usage,
        "cost_usd": None,  # 恒 NULL（tokens 口径——D11，沿 M2 先例）
    }
    if error is not None:
        # 失败诊断并档 usage（eval_runs 无 error 列——契约零私改；零诊断不带键）
        row["usage"] = {**usage, "error": error}
    return row


def build_item_rows(outcomes: list[ItemOutcome]) -> list[dict[str, Any]]:
    """eval_items 行 dict 列表（多维多行；not_applicable 行 passed/score NULL）。"""
    rows: list[dict[str, Any]] = []
    for outcome in outcomes:
        for verdict in outcome.verdicts:
            not_applicable = verdict.status == STATUS_NOT_APPLICABLE
            judge_error = verdict.status == STATUS_JUDGE_ERROR
            # outcome.meta（judge_error 等条目级诊断）+ verdict.meta（维度观测面如
            # agent_loop 三口径比值）并档行 meta——dimension 键仍单点
            verdict_meta = getattr(verdict, "meta", None) or {}
            meta: dict[str, Any] = {
                "dimension": verdict.dimension,
                **outcome.meta,
                **verdict_meta,
            }
            passed: bool | None
            score: float | None
            if not_applicable:
                passed = None
                score = None
                meta["status"] = STATUS_NOT_APPLICABLE
            elif judge_error:
                # D6：judge_error 行 passed=NULL score=NULL（不进分母）+ meta.status 标记
                passed = None
                score = None
                meta["status"] = STATUS_JUDGE_ERROR
            else:
                passed = verdict.status == "passed"
                score = verdict.score
            rows.append(
                {
                    "item_ref": outcome.item_ref,
                    "question": outcome.question,
                    "expected": outcome.expected,
                    "actual": outcome.actual,
                    "judge_method": outcome.judge_method,
                    "passed": passed,
                    "score": score,
                    "latency_ms": outcome.latency_ms,
                    "meta": meta,
                }
            )
    return rows


async def write_tables(session: AsyncSession, run_row: dict[str, Any], item_rows: list[dict[str, Any]]) -> None:
    """镜像落库（先 run 后 items——FK 依赖；uuid 客户端默认由 ORM 承担）。

    unit fake mirror 只锁行构造契约；本函数为真库路径（批末全量/s4 live 兜住）。
    """
    error = run_row.pop("error", None)
    run = EvalRun(**run_row)
    if error is not None:
        run.usage = {**run_row.get("usage", {}), "error": error}
    session.add(run)
    await session.flush()
    for item_row in item_rows:
        session.add(EvalItem(eval_run_id=run.id, **item_row))
    await session.flush()


async def fail_stale_running(session: AsyncSession) -> int:
    """管线启动幂等恢复：遗留 running 行置 failed（进程重启/上次中断的收口）。

    ORM unit-of-work 形态（select + 属性赋值，全参数绑定零文本拼接）；
    返回收口行数。
    """
    now = datetime.now(UTC)
    stale_rows = (await session.scalars(select(EvalRun).where(EvalRun.status == RUN_STATUS_RUNNING))).all()
    for row in stale_rows:
        row.status = RUN_STATUS_FAILED
        row.finished_at = now
    if stale_rows:
        await session.flush()
    return len(stale_rows)


async def load_running_rows(session: AsyncSession) -> list[EvalRun]:
    """在跑行查询（webhook_runs 幂等/冲突裁决的读取面——同款常量比较 select）。"""
    stmt = select(EvalRun).where(EvalRun.status == RUN_STATUS_RUNNING)
    return list((await session.scalars(stmt)).all())


async def load_recent_runs(session: AsyncSession, limit: int = 50) -> list[EvalRun]:
    """最近 run 行读取（cli report 汇总面——新在前，limit 缺省 50）。"""
    stmt = select(EvalRun).order_by(EvalRun.created_at.desc()).limit(limit)
    return list((await session.scalars(stmt)).all())


async def load_all_items(session: AsyncSession) -> list[EvalItem]:
    """items 全量读取（评测面量级小——cli report 消费，Python 侧按 eval_run_id
    过滤；零变量比较形态）。"""
    return list((await session.scalars(select(EvalItem))).all())


async def mark_run_failed(session: AsyncSession, run_id: str, reason: str) -> bool:
    """单行收口置 failed（评审修复轮 1 P1-4：spawn 失败回滚刚建的 running 行——
    防孤儿 running 行锁死幂等/冲突裁决；session.get 主键读取 + 属性赋值形态）。

    行不存在（已收口/竞态删除）→ False；置成功 → True。
    """
    from uuid import UUID

    row = await session.get(EvalRun, UUID(run_id))
    if row is None or row.status != RUN_STATUS_RUNNING:
        return False
    row.status = RUN_STATUS_FAILED
    row.finished_at = datetime.now(UTC)
    row.usage = {**row.usage, "error": reason[:300]}
    await session.flush()
    await session.commit()
    return True

"""webhook 评测运行裁决（D3：experiments 端点的幂等/冲突/建行——短事务服务面）。

规则（langfuse-webhooks.md v1.0 §2）：
- 同 benchmark+dataset+config_hash 已有 running 行 → 返回该 run_id（幂等 202）；
- 同 benchmark+dataset 其他 config 在跑 → BenchmarkRunConflictException（409009）；
- 无在跑 → 建 eval_runs(status=running, config_snapshot={dataset, config_hash}) 行
  （run_id=eval_runs.id 客户端 uuid4）+ 由端点侧起评测子进程填充。

查询形态：SQLAlchemy ORM select（参数化绑定面与既有代码库同款，零文本拼接）。
依赖方向：api → services ✓（webhooks.py 委托本服务）。
"""

import hashlib
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EvalRun
from app.exception.webhook import BenchmarkRunConflictException

#: eval_runs.status 在跑态（幂等/冲突判据的持久面）
RUN_STATUS_RUNNING = "running"

#: config_snapshot 承载键（幂等/冲突判据 + D5 口径一致性）
_SNAPSHOT_DATASET_KEY = "dataset"
_SNAPSHOT_HASH_KEY = "config_hash"


def config_hash(benchmark: str, dataset: str, config: dict[str, Any]) -> str:
    """同 benchmark+dataset+config 归一哈希（幂等键；sort_keys 确定性 sha256）。"""
    canonical = json.dumps(
        {"benchmark": benchmark, "dataset": dataset, "config": config},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _load_running_rows(session: AsyncSession) -> list[Any]:
    """在跑行查询——委托 mirror.load_running_rows（同一 ORM 形态单点复用）。"""
    from app.benchmarks.mirror import load_running_rows

    return await load_running_rows(session)


async def mark_run_failed(run_id: str, reason: str, *, session_factory: Any) -> bool:
    """spawn 失败回滚：刚建的 running 行置 failed（委托 mirror.mark_run_failed）。"""
    from app.benchmarks.mirror import mark_run_failed as _mirror_mark

    session: AsyncSession = session_factory()
    try:
        return await _mirror_mark(session, run_id, reason)
    finally:
        await session.close()


async def resolve_run_id(
    benchmark: str,
    dataset: str,
    config_hash: str,
    *,
    session_factory: Any,
) -> str:
    """幂等/冲突裁决 + 建 running 行（短事务自管 commit——TurnRunner 例外先例同款）。"""
    session: AsyncSession = session_factory()
    try:
        rows = await _load_running_rows(session)
        same_config = [
            row
            for row in rows
            if isinstance(row.config_snapshot, dict)
            and row.config_snapshot.get(_SNAPSHOT_DATASET_KEY) == dataset
            and row.config_snapshot.get(_SNAPSHOT_HASH_KEY) == config_hash
        ]
        if same_config:
            return str(same_config[0].id)
        if rows:
            raise BenchmarkRunConflictException(
                "评测已在运行",
                detail=f"benchmark={benchmark} running_runs={len(rows)}",
            )
        run = EvalRun(
            benchmark=benchmark,
            mode="fast",
            status=RUN_STATUS_RUNNING,
            model_alias="webhook",
            model_name="webhook",
            prompt_version="webhook",
            agent_spec_version="webhook",
            config_snapshot={"dataset": dataset, "config_hash": config_hash},
        )
        session.add(run)
        await session.flush()
        await session.commit()
        return str(run.id)
    finally:
        await session.close()

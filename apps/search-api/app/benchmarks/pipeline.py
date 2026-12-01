"""六段管线编排 runner（D5：datasets_io.sync → run_turn → judges → write_scores →
write_tables → compare；s1 骨架——live 轮驱动经 ASGITransport 归 s4）。

契约（规格 §5.2 测试清单锁死，test_benchmarks_runner.py）：
- Langfuse spy 调用序 get_dataset → run_experiment → create_score；
- 数据来自 dataset.items（run_experiment **不接 dataset_name**——SDK 4.18.0 签名
  data= List[LocalExperimentItem | DatasetItem]、metadata= Dict[str, str]，2026-11-30
  实证）；create_score 的 run 标识取 ExperimentResult.experiment_id（SDK 实证字段名）；
- 分派映射（四基线 data-model §1.10 v1.27 枚举 + 三追加用户裁决②）→ judge_method
  （D2 四值）；未知 benchmark → BusinessException 且零 client 调用；
- 镜像回写行断言（多维多行 / not_applicable 行 / run score 只算主判分口径 /
  usage {"turns","judge"} 双键 / cost_usd 恒 NULL）；
- 失败语义：get_dataset 异常 → run failed 不写 items 不发 score；judge 异常重试
  （首试+2）后该 item failed 不炸 run；not_applicable 不进分母不发 score。

评测轮副作用纪律（D5）：driver 收尾删除自己创建的线程 / turn_id 记 meta /
hitl.* 必须 false|shadow / override 轮不进分母——归 s4 live driver 落地。
"""

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

from app.benchmarks.judge_client import JudgeSchemaError
from app.benchmarks.mirror import build_item_rows, build_run_row
from app.benchmarks.state_machine import (
    STATUS_JUDGE_ERROR,
    STATUS_NOT_APPLICABLE,
    STATUS_PASSED,
)
from app.core.observability import trace_id_for
from app.exception import BusinessException

#: benchmark → judge_method 分派映射（四基线判分法=D12 表；三追加为粗分、
#: 逐维度细则归 s3 D6/D7 落地时复核）
BENCHMARK_JUDGE_METHODS: Final[dict[str, str]] = {
    "chinese_simpleqa": "code_judge",  # 四套基线之一，A12 口径零变更
    "webwalkerqa_zh": "dataset_judge",  # 四套基线之一
    "deepresearch_bench_zh": "llm_judge",  # 四套基线之一；即 deep 成本正式样本（D11）
    "browsecomp_zh": "exact_match",  # 四套基线之一
    "xbench_deepsearch_2510": "llm_judge",  # 官方中文评分 prompt 复刻（s2 入 git）
    "injection_probe": "llm_judge",  # 规则优先 judge 兜灰（OQ-40）
    "kb_golden": "llm_judge",  # 集合运算打底 + judge 精判残余（D7）
}

#: judge 异常重试上界（首试 + 重试 2 次——D6 结构化失败重试口径的管线侧同形）
JUDGE_MAX_ATTEMPTS: Final[int] = 3

#: 主判分口径维度名（meta.dimension 承载；item_total/item_passed 只统计本维度）
MAIN_DIMENSION: Final[str] = "main"


def resolve_judge_method(benchmark: str) -> str:
    """分派映射（未知 benchmark → BusinessException；GAIA 永不入枚举——A12）。"""
    method = BENCHMARK_JUDGE_METHODS.get(benchmark)
    if method is None:
        raise BusinessException(
            "未知 benchmark：不在七值枚举（四基线+三追加）内",
            detail=f"benchmark={benchmark!r} 不在 BENCHMARK_JUDGE_METHODS",
        )
    return method


@dataclass(frozen=True)
class RunSpec:
    """一次评测 run 的运行配置（eval_runs 行来源 + metadata 摘要来源）。"""

    benchmark: str
    mode: str  # fast | deep
    model_alias: str
    model_name: str
    prompt_version: str
    agent_spec_version: str
    dataset_name: str
    config_snapshot: dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnResult:
    """单条 dataset item 的现场轮产出（s1 由 fake task 承载；live driver 归 s4）。"""

    item_ref: str
    turn_id: str | None = None
    query: str = ""
    answer_md: str = ""
    retrieval_context: list[Any] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    trajectory: list[Any] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    latency_ms: int | None = None


@dataclass
class DimensionVerdict:
    """单条 verdict（main=主判分口径；其余为维度族行——A33 禁跨维度聚合）。"""

    dimension: str = MAIN_DIMENSION
    status: str = STATUS_PASSED  # passed | failed | not_applicable（state_machine）
    score: float | None = None
    # 维度观测面（如 agent_loop 三口径比值——eval_items.meta 并档，D5 镜像回写）
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ItemOutcome:
    """单条 item 的判分产出（多维多行：每 (item, 维度) 一行 eval_items）。"""

    item_ref: str
    judge_method: str
    question: str = ""
    expected: str | None = None
    actual: str = ""
    verdicts: list[DimensionVerdict] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    latency_ms: int | None = None


@dataclass
class RunSummary:
    """run 级汇总（CLI report 与镜像回写的共同来源）。"""

    status: str  # completed | failed
    benchmark: str
    item_total: int = 0  # 只计 applicable 主判分条目
    item_passed: int = 0
    score: float | None = None  # 主判分通过率（4dp）；维度族 run / 失败 run = None
    run_row: dict[str, Any] = field(default_factory=dict)
    item_rows: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _verdict_value(verdict: DimensionVerdict) -> float:
    """create_score 值面：score 优先；无分 verdict 按 1.0/0.0 二值化。"""
    if verdict.score is not None:
        return float(verdict.score)
    return 1.0 if verdict.status == STATUS_PASSED else 0.0


async def run_benchmark(
    spec: RunSpec,
    *,
    client: Any,
    task: Callable[[Any], TurnResult | Awaitable[TurnResult]],
    judge: Callable[[TurnResult, str], Awaitable[list[DimensionVerdict]]],
    mirror: Any | None = None,
    session_factory: Any | None = None,
) -> RunSummary:
    """编排一次评测 run（s1 契约面：task/judge/client/mirror 全部可 fake）。

    段序：分派（先于一切 IO）→ 遗留 running 行幂等恢复（可选 session_factory）→
    get_dataset → run_experiment（data=dataset.items）→ 逐条 judge（重试）→
    create_score（applicable 面）→ 镜像回写 → RunSummary。

    task 契约：同步函数或 async 函数均可（SDK `_run_task` 两形态都支持并 await）；
    live driver 的真图 astream / LLM 外呼只有异步形态，故 adapter 必须 await awaitable
    ——否则 buffer 里躺 coroutine（2026-12-01 live 首跑三 runner 同灭缺陷）。
    """
    judge_method = resolve_judge_method(spec.benchmark)  # 分派先于任何 client 调用
    if session_factory is not None and mirror is not None:
        await mirror.fail_stale_running(session_factory)

    buffer: list[TurnResult] = []

    async def task_adapter(item: Any) -> str:
        result = task(item)
        if inspect.isawaitable(result):
            result = await result
        buffer.append(result)
        return result.answer_md

    # ── 段 2：dataset（404/不可达 → run failed 不写 items 不发 score）──
    try:
        dataset = client.get_dataset(spec.dataset_name)
    except Exception as exc:  # noqa: BLE001 —— 失败语义：落 failed run 行后收束
        run_row = build_run_row(
            spec,
            status="failed",
            item_total=0,
            item_passed=0,
            score=None,
            usage={"turns": {}, "judge": {}},
            error=f"get_dataset 失败：{type(exc).__name__}",
        )
        if mirror is not None:
            await mirror.write_tables(run_row, [])
        return RunSummary(
            status="failed",
            benchmark=spec.benchmark,
            run_row=run_row,
            errors=[f"get_dataset: {type(exc).__name__}"],
        )

    # ── 段 3：run_experiment（数据来自 dataset.items；不接 dataset_name）──
    metadata: dict[str, str] = {
        "benchmark": spec.benchmark,
        "mode": spec.mode,
        "model_alias": spec.model_alias,
        "prompt_version": spec.prompt_version,
        "agent_spec_version": spec.agent_spec_version,
    }
    experiment = client.run_experiment(
        name=f"{spec.benchmark}-{spec.mode}",
        data=dataset.items,
        task=task_adapter,
        metadata=metadata,
    )
    dataset_run_id = getattr(experiment, "experiment_id", None)

    # ── 段 4：逐条 judge（重试语义：失败条目 failed、不炸 run）──
    outcomes: list[ItemOutcome] = []
    run_errors: list[str] = []
    has_judge_error = False
    for result in buffer:
        verdicts: list[DimensionVerdict] = []
        judge_error: str | None = None
        judge_error_status: str | None = None
        for _attempt in range(JUDGE_MAX_ATTEMPTS):
            try:
                verdicts = list(await judge(result, judge_method))
                judge_error = None
                judge_error_status = None
                break
            except JudgeSchemaError as exc:
                # D6：结构化输出 schema 校验重试耗尽 → judge_error（不计 passed/failed、
                # 不进分母、报告单列、该维度 run 置 failed）
                judge_error = f"{type(exc).__name__}: {exc}"
                judge_error_status = STATUS_JUDGE_ERROR
                has_judge_error = True
                break  # JudgeClient 内部已重试 2 次——管线层不再叠加
            except Exception as exc:  # noqa: BLE001 —— judge 异常 → 重试后条目级 failed
                judge_error = f"{type(exc).__name__}: {exc}"
        if judge_error is not None:
            verdicts = [
                DimensionVerdict(
                    dimension=MAIN_DIMENSION,
                    status=judge_error_status or "failed",
                )
            ]
            run_errors.append(f"{result.item_ref}: {judge_error}")
        outcomes.append(
            ItemOutcome(
                item_ref=result.item_ref,
                judge_method=judge_method,
                question=result.query,
                expected=None,
                actual=result.answer_md,
                verdicts=verdicts,
                meta={"judge_error": judge_error} if judge_error else {},
                latency_ms=result.latency_ms,
            )
        )

    # ── 段 5：create_score（applicable 面；not_applicable 不进分母不发 score）──
    item_total = 0
    item_passed = 0
    main_scores: list[float] = []
    for outcome, result in zip(outcomes, buffer, strict=False):
        for verdict in outcome.verdicts:
            if verdict.status in (STATUS_NOT_APPLICABLE, STATUS_JUDGE_ERROR):
                continue  # 两态不进分母、不发 score（not_applicable / judge_error）
            is_main = verdict.dimension == MAIN_DIMENSION
            name = spec.benchmark if is_main else f"dim.{verdict.dimension}"
            # Langfuse 服务端「exactly one of traceId / sessionId / datasetRunId」：
            # 同传 trace_id 与 dataset_run_id 即 400 Invalid request data（2026-11-30
            # live 首跑 langfuse-web 实证）。条目级得分优先挂该轮 trace（trace id =
            # turn_id hex 对账键，app/core/observability.trace_id_for 同源）；无
            # turn_id 的离线条目才回落 dataset_run_id（run 级归属）。
            score_target: dict[str, Any] = (
                {"trace_id": trace_id_for(result.turn_id)}
                if result.turn_id
                else {"dataset_run_id": dataset_run_id}
            )
            client.create_score(
                name=name,
                value=_verdict_value(verdict),
                **score_target,
            )
            if is_main:
                item_total += 1
                if verdict.status == STATUS_PASSED:
                    item_passed += 1
                    if verdict.score is not None:
                        main_scores.append(float(verdict.score))

    # ── 段 6：镜像回写（多维多行 / not_applicable NULL 面 / cost_usd NULL）──
    usage = {
        "turns": _aggregate_turn_usage(buffer),
        "judge": {},  # JudgeClient 用量归 s3 D6 接线（s1 judge 为 fake）
    }
    run_score = (
        round(sum(main_scores) / len(main_scores), 4)
        if main_scores
        else (round(item_passed / item_total, 4) if item_total else None)
    )
    run_status = "failed" if has_judge_error else "completed"
    run_row = build_run_row(
        spec,
        status=run_status,
        item_total=item_total,
        item_passed=item_passed,
        score=run_score,
        usage=usage,
    )
    item_rows = build_item_rows(outcomes)
    if mirror is not None:
        await mirror.write_tables(run_row, item_rows)
    return RunSummary(
        status=run_status,
        benchmark=spec.benchmark,
        item_total=item_total,
        item_passed=item_passed,
        score=run_score,
        run_row=run_row,
        item_rows=item_rows,
        errors=run_errors,
    )


def _aggregate_turn_usage(buffer: list[TurnResult]) -> dict[str, Any]:
    """轮级 usage 聚合（tokens 键累加；形状约定零硬编码键外扩展）。"""
    totals: dict[str, int] = {}
    for result in buffer:
        for key, value in result.usage.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                totals[key] = totals.get(key, 0) + int(value)
    return totals

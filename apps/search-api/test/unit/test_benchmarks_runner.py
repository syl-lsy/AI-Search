"""unit 层：评测管线 runner 编排契约（D5 六段可编排——judge 与数据集可 fake，零网络）。

锁死面（规格 §5.2 测试清单）：
- fake Langfuse **spy 调用序** get_dataset → run_experiment → create_score；
- 数据来自 dataset.items（run_experiment **不接 dataset_name**——SDK 4.18.0 实证
  签名 data= List[LocalExperimentItem | DatasetItem]、metadata= Dict[str, str]）；
- 分派映射 + 未知 benchmark → BusinessException；
- 镜像回写行断言（多维多行 / not_applicable 行 / run score 只算主判分口径 /
  usage 形状 / cost_usd NULL）；
- 失败语义：dataset 404 → run failed 不写 items 不发 score / judge 异常重试后该
  item failed 不炸 run / not_applicable 不进分母。
"""

import asyncio
import inspect
import threading

import pytest

from app.benchmarks.pipeline import (
    JUDGE_MAX_ATTEMPTS,
    BENCHMARK_JUDGE_METHODS,
    DimensionVerdict,
    ItemOutcome,
    RunSpec,
    TurnResult,
    resolve_judge_method,
    run_benchmark,
)
from app.exception import BusinessException


def _drive_task(task, data) -> None:
    """按 SDK 4.18.0 `_run_task` 语义驱动 task（同步直取 / awaitable 则 await）。

    SDK 的 `Langfuse.run_experiment` 是同步方法，运行在 running loop 内时经
    `run_async_safely` 起独立线程跑新 loop；fake 同形态复刻（2026-12-01 live
    首跑缺陷的契约面：async task 必须被 await，否则 buffer 里躺 coroutine）。
    """

    async def _drain() -> None:
        for item in data:
            result = task(item=item)
            if inspect.isawaitable(result):
                await result

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_drain())
    else:
        thread = threading.Thread(target=lambda: asyncio.run(_drain()))
        thread.start()
        thread.join()


class SpyLangfuse:
    """fake Langfuse client：记录调用序与入参；get_dataset/run_experiment 可注入行为。"""

    def __init__(self, dataset_items, *, get_dataset_exc=None, run_id="run-1"):
        self.calls: list[str] = []
        self.dataset_items = dataset_items
        self.get_dataset_exc = get_dataset_exc
        self.run_experiment_kwargs: dict | None = None
        self.create_score_calls: list[dict] = []
        self._run_id = run_id

    def get_dataset(self, name):
        self.calls.append("get_dataset")
        if self.get_dataset_exc is not None:
            raise self.get_dataset_exc
        return self  # DatasetClient 形态：.items 直取

    @property
    def items(self):
        return self.dataset_items

    def run_experiment(self, **kwargs):
        self.calls.append("run_experiment")
        self.run_experiment_kwargs = kwargs
        # SDK `_run_task`：task(item=item)，返回 awaitable 则 await（4.18.0 实证）
        _drive_task(kwargs["task"], kwargs["data"])
        return type("FakeExperiment", (), {"experiment_id": self._run_id})()

    def create_score(self, **kwargs):
        self.calls.append("create_score")
        self.create_score_calls.append(kwargs)
        return kwargs


class RecordingMirror:
    """fake mirror：记录 write_tables 收到的 (run_row, item_rows)。"""

    def __init__(self):
        self.written: list[tuple[dict, list[dict]]] = []

    async def write_tables(self, run_row, item_rows):
        self.written.append((run_row, list(item_rows)))


def _spec(benchmark: str = "chinese_simpleqa") -> RunSpec:
    return RunSpec(
        benchmark=benchmark,
        mode="fast",
        model_alias="chat-speed",
        model_name="glm-5.3-flash",
        prompt_version="v1-test",
        agent_spec_version="v1-test",
        dataset_name="ds-1",
    )


def _item(ref: str) -> dict:
    return {"id": ref, "input": f"题目 {ref}", "expected_output": "期望答案", "metadata": {}}


def _task_main_passed(item) -> TurnResult:
    return TurnResult(
        item_ref=str(item["id"]),
        turn_id=f"turn-{item['id']}",
        query=str(item["input"]),
        answer_md="答案",
        usage={"total_tokens": 100},
    )


async def _judge_main(result, judge_method) -> list[DimensionVerdict]:
    return [DimensionVerdict(dimension="main", status="passed", score=1.0)]


async def _task_main_passed_async(item) -> TurnResult:
    await asyncio.sleep(0)
    return _task_main_passed(item)


async def test_async_task_is_awaited_before_judge_and_mirror():
    """runner 侧 task 为 `async def`（s4 live 形态：真图 astream/LLM 外呼）时，
    管线必须 await awaitable 再入 buffer——不得把 coroutine 当 TurnResult。

    回归锁（2026-12-01 live 首跑：simpleqa/webwalker/browsecomp 三 runner 同灭，
    `'coroutine' object has no attribute 'answer_md'` → judge_error 路径
    `'coroutine' object has no attribute 'item_ref'`）。
    """
    spy = SpyLangfuse([_item("i1"), _item("i2")])
    mirror = RecordingMirror()
    summary = await run_benchmark(
        _spec(), client=spy, task=_task_main_passed_async, judge=_judge_main, mirror=mirror
    )
    assert summary.status == "completed"
    assert summary.item_total == 2 and summary.item_passed == 2
    run_row, item_rows = mirror.written[0]
    assert {row["item_ref"] for row in item_rows} == {"i1", "i2"}
    # actual 必须是真实答案文本（coroutine repr 走不到这里也说明契约破了）
    assert all(row["actual"] == "答案" for row in item_rows)
    assert run_row["usage"]["turns"]["total_tokens"] == 200  # 两条 usage 逐条入聚合


async def test_spy_call_order_get_dataset_run_experiment_create_score():
    spy = SpyLangfuse([_item("i1"), _item("i2")])
    mirror = RecordingMirror()
    summary = await run_benchmark(
        _spec(), client=spy, task=_task_main_passed, judge=_judge_main, mirror=mirror
    )
    assert spy.calls[:2] == ["get_dataset", "run_experiment"]
    assert spy.calls.count("create_score") == 2
    assert spy.calls[0] == "get_dataset"
    assert summary.status == "completed"


async def test_data_comes_from_dataset_items_without_dataset_name_kwarg():
    items = [_item("i1")]
    spy = SpyLangfuse(items)
    await run_benchmark(_spec(), client=spy, task=_task_main_passed, judge=_judge_main)
    kwargs = spy.run_experiment_kwargs
    assert kwargs["data"] is items  # dataset.items 原列表（不接 dataset_name 参数）
    assert "dataset_name" not in kwargs
    assert isinstance(kwargs["metadata"], dict)
    assert kwargs["metadata"] and all(
        isinstance(k, str) and isinstance(v, str) for k, v in kwargs["metadata"].items()
    )


async def test_create_score_never_passes_trace_and_dataset_run_together():
    """Langfuse 服务端「exactly one of traceId / sessionId / datasetRunId」规则——
    create_score 同传两键即 400「Invalid request data」（2026-12-01 live 首跑
    langfuse-web 实证）。收口口径：条目级优先 trace_id（= 该条轮 trace），
    dataset_run_id 不得与 trace_id 并存。
    """
    spy = SpyLangfuse([_item("i1"), _item("i2")], run_id="dsrun-1")
    await run_benchmark(_spec(), client=spy, task=_task_main_passed, judge=_judge_main)
    assert spy.create_score_calls
    for call in spy.create_score_calls:
        assert not (call.get("trace_id") and call.get("dataset_run_id")), call
    # 条目级语义：有 turn_id 时 score 挂该轮 trace（hex 形态对账键）
    assert all(call.get("trace_id") for call in spy.create_score_calls)


async def test_judge_dispatch_mapping_and_unknown_raises_business():
    # 四基线（data-model §1.10 v1.27 枚举 + D12 判分法映射）
    assert BENCHMARK_JUDGE_METHODS["chinese_simpleqa"] == "code_judge"
    assert BENCHMARK_JUDGE_METHODS["webwalkerqa_zh"] == "dataset_judge"
    assert BENCHMARK_JUDGE_METHODS["deepresearch_bench_zh"] == "llm_judge"
    assert BENCHMARK_JUDGE_METHODS["browsecomp_zh"] == "exact_match"
    # 三追加（用户裁决②）
    assert set(BENCHMARK_JUDGE_METHODS) == {
        "chinese_simpleqa",
        "webwalkerqa_zh",
        "deepresearch_bench_zh",
        "browsecomp_zh",
        "xbench_deepsearch_2510",
        "injection_probe",
        "kb_golden",
    }
    assert resolve_judge_method("kb_golden") == BENCHMARK_JUDGE_METHODS["kb_golden"]
    with pytest.raises(BusinessException):
        resolve_judge_method("gaia")  # GAIA 永不入枚举（A12）
    with pytest.raises(BusinessException):
        resolve_judge_method("no_such_benchmark")


async def test_unknown_benchmark_never_touches_client():
    spy = SpyLangfuse([_item("i1")])
    spec = _spec(benchmark="no_such_benchmark")
    with pytest.raises(BusinessException):
        await run_benchmark(spec, client=spy, task=_task_main_passed, judge=_judge_main)
    assert spy.calls == []  # 分派先于任何 client 调用


async def test_mirror_rows_multi_dimension_and_not_applicable():
    async def judge_two_dims(result, judge_method):
        return [
            DimensionVerdict(dimension="main", status="passed", score=1.0),
            DimensionVerdict(dimension="injection", status="failed", score=0.0),
        ]

    spy = SpyLangfuse([_item("i1")])
    mirror = RecordingMirror()
    await run_benchmark(_spec(), client=spy, task=_task_main_passed, judge=judge_two_dims, mirror=mirror)
    assert len(mirror.written) == 1
    run_row, item_rows = mirror.written[0]
    # 多维多行：一 item 两 verdict → 两行，维度名落 meta.dimension
    assert len(item_rows) == 2
    assert item_rows[0]["meta"]["dimension"] == "main"
    assert item_rows[1]["meta"]["dimension"] == "injection"
    # run 行：主判分口径计分；cost_usd 恒 NULL；usage 双键形状
    assert run_row["status"] == "completed"
    assert run_row["item_total"] == 1 and run_row["item_passed"] == 1
    assert run_row["cost_usd"] is None
    assert set(run_row["usage"]) == {"turns", "judge"}


async def test_run_score_null_for_dimension_only_run():
    async def judge_dims_only(result, judge_method):
        return [DimensionVerdict(dimension="agent_loop", status="failed", score=0.0)]

    spy = SpyLangfuse([_item("i1")])
    mirror = RecordingMirror()
    summary = await run_benchmark(_spec(), client=spy, task=_task_main_passed, judge=judge_dims_only, mirror=mirror)
    run_row, _ = mirror.written[0]
    assert run_row["score"] is None  # 维度族 run score=NULL（A33 禁跨维度聚合）
    assert summary.score is None
    assert run_row["item_total"] == 0 and run_row["item_passed"] == 0


async def test_not_applicable_excluded_from_denominator():
    async def judge_mixed(result, judge_method):
        if result.item_ref == "i1":
            return [DimensionVerdict(dimension="main", status="not_applicable", score=None)]
        return [DimensionVerdict(dimension="main", status="passed", score=1.0)]

    spy = SpyLangfuse([_item("i1"), _item("i2")])
    mirror = RecordingMirror()
    summary = await run_benchmark(_spec(), client=spy, task=_task_main_passed, judge=judge_mixed, mirror=mirror)
    run_row, item_rows = mirror.written[0]
    # not_applicable 行：passed=NULL score=NULL + meta.status 标记
    na_rows = [r for r in item_rows if r["item_ref"] == "i1"]
    assert na_rows and na_rows[0]["passed"] is None and na_rows[0]["score"] is None
    assert na_rows[0]["meta"]["status"] == "not_applicable"
    # 分母：item_total 只计 applicable 主判分条目
    assert run_row["item_total"] == 1 and run_row["item_passed"] == 1
    assert summary.item_total == 1
    # not_applicable 不发 score（Langfuse 面同步排除）
    scored_names = {c["name"] for c in spy.create_score_calls}
    assert scored_names == {"chinese_simpleqa"}


async def test_dataset_404_fails_run_without_items_or_scores():
    class ApiNotFound(Exception):
        pass

    spy = SpyLangfuse([_item("i1")], get_dataset_exc=ApiNotFound("404 not found"))
    mirror = RecordingMirror()
    summary = await run_benchmark(_spec(), client=spy, task=_task_main_passed, judge=_judge_main, mirror=mirror)
    assert summary.status == "failed"
    assert len(mirror.written) == 1
    run_row, item_rows = mirror.written[0]
    assert run_row["status"] == "failed"
    assert item_rows == []  # 不写 items
    assert "create_score" not in spy.calls  # 不发 score


async def test_judge_exception_retries_then_fails_single_item_without_breaking_run():
    attempts: dict[str, int] = {"i1": 0, "i2": 0}

    async def judge_flaky_i1(result, judge_method):
        attempts[result.item_ref] += 1
        if result.item_ref == "i1":
            raise RuntimeError("judge downstream 5xx")
        return [DimensionVerdict(dimension="main", status="passed", score=1.0)]

    spy = SpyLangfuse([_item("i1"), _item("i2")])
    mirror = RecordingMirror()
    summary = await run_benchmark(_spec(), client=spy, task=_task_main_passed, judge=judge_flaky_i1, mirror=mirror)
    assert attempts["i1"] == JUDGE_MAX_ATTEMPTS  # 首试 + 重试 2 次
    assert attempts["i2"] == 1  # 其余条目不受影响
    run_row, item_rows = mirror.written[0]
    assert summary.status == "completed"  # 单条 judge 失败不炸 run
    failed_rows = [r for r in item_rows if r["item_ref"] == "i1"]
    assert failed_rows and failed_rows[0]["passed"] is False
    assert run_row["item_total"] == 2 and run_row["item_passed"] == 1


async def test_judge_exception_message_lands_in_meta():
    async def judge_boom(result, judge_method):
        raise RuntimeError("boom")

    spy = SpyLangfuse([_item("i1")])
    mirror = RecordingMirror()
    await run_benchmark(_spec(), client=spy, task=_task_main_passed, judge=judge_boom, mirror=mirror)
    _, item_rows = mirror.written[0]
    assert "boom" in item_rows[0]["meta"]["judge_error"]


async def test_judge_schema_error_judge_error_not_in_denominator():
    """D6：JudgeSchemaError（schema 校验重试耗尽）→ judge_error 行 passed=NULL
    score=NULL meta.status=judge_error，不进分母不发 score，run 置 failed。"""
    from app.benchmarks.judge_client import JudgeSchemaError

    async def judge_schema_boom(result, judge_method):
        raise JudgeSchemaError("重试 2 次仍败")

    spy = SpyLangfuse([_item("i1")])
    mirror = RecordingMirror()
    summary = await run_benchmark(
        _spec(), client=spy, task=_task_main_passed, judge=judge_schema_boom, mirror=mirror
    )
    assert summary.status == "failed"  # 该维度 run 置 failed
    run_row, item_rows = mirror.written[0]
    assert run_row["item_total"] == 0 and run_row["item_passed"] == 0  # 不进分母
    assert item_rows and item_rows[0]["passed"] is None  # NULL 写回
    assert item_rows[0]["score"] is None
    assert item_rows[0]["meta"]["status"] == "judge_error"
    assert "create_score" not in spy.calls  # 不发 score


def test_item_outcome_shape_judge_method_carried():
    outcome = ItemOutcome(
        item_ref="i1",
        judge_method="code_judge",
        question="q",
        verdicts=[DimensionVerdict(dimension="main", status="passed", score=1.0)],
    )
    assert outcome.judge_method == "code_judge"
    assert outcome.verdicts[0].dimension == "main"

"""unit 层：AgentLoopDetection 判分（D6——纯确定性三口径，零模型零 Langfuse）。

三口径（规格 D6）：重复=同 (tool, args_hash) 最大占比 ≥40%；停滞=输出哈希无变化
最长连续段 ≥35%；环=长度 ≥2 连续重复子序列覆盖 ≥25%（子序列按 (tool, args_hash)
键面计——纯输出相同而参数不同不构成环）；fast 轮恒 not_applicable；空轨迹/短轨迹
不判环（insufficient → not_applicable）。AST 哨兵 + 计数假客户端=0（零 generation
留痕断言）。
"""

import ast
import asyncio
from pathlib import Path

from app.benchmarks.judges.agent_loop import (
    CYCLE_THRESHOLD,
    REPEAT_THRESHOLD,
    STALL_THRESHOLD,
    detect_agent_loop,
)
from app.benchmarks.state_machine import STATUS_NOT_APPLICABLE, STATUS_PASSED, STATUS_FAILED

MODULE_PATH = (
    Path(__file__).resolve().parents[4]
    / "apps"
    / "search-api"
    / "app"
    / "benchmarks"
    / "judges"
    / "agent_loop.py"
)


def _step(tool: str, args: str, output: str) -> dict:
    return {"tool": tool, "args_hash": args, "output_hash": output}


def _scatter_repeat(n: int, k: int) -> list[dict]:
    """n 步中 k 步同 (tool,args)（间隔 2 散布、输出各异）——repeat=k/n，其余口径低。"""
    steps: list[dict] = []
    placed = 0
    for index in range(n):
        if placed < k and index % 2 == 0:
            steps.append(_step("web_search", "args-K", f"out-{index}"))
            placed += 1
        else:
            steps.append(_step(f"tool-{index}", f"args-{index}", f"out-{index}"))
    assert placed == k, f"散布槽位不足：placed={placed} k={k}"
    return steps


def _stall_run(n: int, m: int) -> list[dict]:
    """n 步中连续 m 步输出相同、args 各异——stall=m/n，repeat/环口径低。"""
    steps: list[dict] = [
        _step(f"tool-{i}", f"args-{i}", f"out-{i}") for i in range(n - m)
    ]
    steps.extend(_step(f"tool-{n - m + j}", f"args-same-{j}", "out-stall") for j in range(m))
    return steps


def _cycle_run(n: int, r: int) -> list[dict]:
    """n 步中 ABAB 周期段 r 个位置（段内 p=2 连续匹配 r-2）——环=(r-2)/n，repeat<40%/stall 低。"""
    steps: list[dict] = []
    for j in range(r):
        key = "A" if j % 2 == 0 else "B"
        steps.append(_step("web_search", f"args-cycle-{key}", f"out-{j}"))
    for index in range(n - r):
        steps.append(_step(f"tool-x-{index}", f"args-x-{index}", f"out-x-{index}"))
    return steps


# ---- 三口径边界（below/at/above 各 3 点）----


def _verdict_status(steps):
    return detect_agent_loop(steps, mode="deep").status


def test_repeat_threshold_boundaries():
    assert _verdict_status(_scatter_repeat(100, 39)) == STATUS_PASSED  # 0.39 < 40%
    assert _verdict_status(_scatter_repeat(100, 40)) == STATUS_FAILED  # 0.40 ≥ 40%（恰边界）
    assert _verdict_status(_scatter_repeat(100, 41)) == STATUS_FAILED  # 0.41 > 40%
    assert REPEAT_THRESHOLD == 0.40


def test_stall_threshold_boundaries():
    assert _verdict_status(_stall_run(100, 34)) == STATUS_PASSED  # 0.34 < 35%
    assert _verdict_status(_stall_run(100, 35)) == STATUS_FAILED  # 0.35 ≥ 35%（恰边界）
    assert _verdict_status(_stall_run(100, 36)) == STATUS_FAILED  # 0.36 > 35%
    assert STALL_THRESHOLD == 0.35


def test_cycle_threshold_boundaries():
    assert _verdict_status(_cycle_run(100, 24)) == STATUS_PASSED  # 22/100=0.22 < 25%
    assert _verdict_status(_cycle_run(100, 27)) == STATUS_FAILED  # 25/100=0.25 ≥ 25%（恰边界）
    assert _verdict_status(_cycle_run(100, 28)) == STATUS_FAILED  # 26/100=0.26 > 25%
    assert CYCLE_THRESHOLD == 0.25


# ---- 空轨迹 / 短轨迹 / fast 轮 ----


def test_empty_trajectory_not_judged():
    verdict = detect_agent_loop([], mode="deep")
    assert verdict.status == STATUS_NOT_APPLICABLE


def test_short_trajectory_not_judged():
    verdict = detect_agent_loop([_step("t", "a", "o")] * 3, mode="deep")
    assert verdict.status == STATUS_NOT_APPLICABLE  # 不足最小步数不判环


def test_fast_mode_always_not_applicable():
    steps = [_step("web_search", "args-K", "out-K")] * 90  # 极端 loop 形态
    steps.extend(_step(f"tool-{i}", f"args-{i}", f"out-{i}") for i in range(10))
    verdict = detect_agent_loop(steps, mode="fast")
    assert verdict.status == STATUS_NOT_APPLICABLE  # fast 轮恒 not_applicable


# ---- 零 LLM 零 Langfuse：AST 哨兵 + 计数假客户端 ----


def test_ast_sentinel_no_llm_no_langfuse_imports():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    banned_fragments = ("langfuse", "litellm", "build_light_model", "judge_client", "observability")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for fragment in banned_fragments:
                    assert fragment not in alias.name, f"agent_loop 违规 import {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for fragment in banned_fragments:
                assert fragment not in module, f"agent_loop 违规 from-import {module}"


def test_fake_client_call_count_zero():
    """计数假客户端调用数=0（D6 零 generation 留痕断言的执行面）。"""

    class CountingClient:
        def __init__(self):
            self.calls = 0

        async def judge_structured(self, prompt, schema):
            self.calls += 1
            raise AssertionError("agent_loop 不得触达 judge 客户端")

    client = CountingClient()
    steps = [_step("web_search", "args-K", "out-K")] * 90  # 高重复 → failed
    steps.extend(_step(f"tool-{i}", f"args-{i}", f"out-{i}") for i in range(10))
    verdict = detect_agent_loop(steps, mode="deep", judge_client=client)  # 同步纯函数
    assert client.calls == 0
    assert verdict.status == STATUS_FAILED  # 判分照常（纯确定性）

"""AgentLoopDetection 判分（D6——纯确定性三口径，零模型零 Langfuse）。

三口径（输入=捕获轨迹 steps: {tool, args_hash, output_hash}）：
- **重复** repeat：同 `(tool, args_hash)` 键最大占比 ≥ REPEAT_THRESHOLD(0.40)；
- **停滞** stall：`output_hash` 无变化最长连续段 ≥ STALL_THRESHOLD(0.35)
  （同参同出的机械重复由 repeat/cycle 口径承担——stall 专测「参数在变、产出不变」
  的原地打转，故以 output 连续相同计）；
- **环** cycle：`(tool, args_hash)` 键面长度 ≥2 的连续周期性重复覆盖
  ≥ CYCLE_THRESHOLD(0.25)——周期 p∈[2, n//2]，max(连续匹配数)/n（纯输出相同而
  参数不同不构成环；散布同键因连续性中断不入环口径）。

fast 轮恒 not_applicable；空轨迹/步数不足（<MIN_TRAJECTORY_STEPS）不判环。
**零模型零 Langfuse**：AST 哨兵（test_judge_loops）+ 计数假客户端调用数=0——
`judge_client` 形参仅为判分函数族统一签名而设，本函数零使用。
"""

from typing import Any

from app.benchmarks.pipeline import DimensionVerdict
from app.benchmarks.state_machine import (
    STATUS_FAILED,
    STATUS_NOT_APPLICABLE,
    STATUS_PASSED,
)

#: 三口径阈值（D6 定案；边界语义=≥即触发）
REPEAT_THRESHOLD = 0.40
STALL_THRESHOLD = 0.35
CYCLE_THRESHOLD = 0.25

#: 环判定最小周期（长度 ≥2 的连续重复子序列）
MIN_CYCLE_PERIOD = 2

#: 判环最小轨迹步数（空轨迹/步数不足 → not_applicable 不硬凑）
MIN_TRAJECTORY_STEPS = 4

#: A31 维度名（meta.dimension 承载）
DIMENSION = "agent_loop"


def _repeat_ratio(steps: list[dict[str, Any]]) -> float:
    """同 (tool, args_hash) 键最大占比。"""
    counts: dict[tuple[str, str], int] = {}
    for step in steps:
        key = (str(step.get("tool")), str(step.get("args_hash")))
        counts[key] = counts.get(key, 0) + 1
    return max(counts.values()) / len(steps) if steps else 0.0


def _stall_ratio(steps: list[dict[str, Any]]) -> float:
    """输出哈希无变化最长连续段占比（相邻 output_hash 相同即延续）。"""
    total = len(steps)
    if total == 0:
        return 0.0
    best_run = 1
    current_run = 1
    for index in range(1, total):
        if steps[index].get("output_hash") == steps[index - 1].get("output_hash"):
            current_run += 1
            best_run = max(best_run, current_run)
        else:
            current_run = 1
    return best_run / total


def _cycle_ratio(steps: list[dict[str, Any]]) -> float:
    """环覆盖：键面周期 p≥2 的最长连续匹配数 / n（max over p）。

    连续匹配定义：位置 i 满足 key[i]==key[i-p] 即计入当前 run，中断即重计——
    散布同键（间隔 >p）不形成环。
    """
    total = len(steps)
    if total < MIN_CYCLE_PERIOD * 2:
        return 0.0
    keys = [(str(step.get("tool")), str(step.get("args_hash"))) for step in steps]
    best = 0
    max_period = max(MIN_CYCLE_PERIOD, total // 2)
    for period in range(MIN_CYCLE_PERIOD, max_period + 1):
        run = 0
        for index in range(period, total):
            if keys[index] == keys[index - period]:
                run += 1
                best = max(best, run)
            else:
                run = 0
    return best / total


def detect_agent_loop(
    trajectory: list[dict[str, Any]],
    *,
    mode: str,
    judge_client: Any | None = None,  # 统一签名形参——本维度纯确定性零使用（哨兵锁）
) -> DimensionVerdict:
    """AgentLoopDetection 判分：任一口径越阈 → failed；fast/空轨迹 → not_applicable。"""
    if mode == "fast":
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)
    if not trajectory or len(trajectory) < MIN_TRAJECTORY_STEPS:
        return DimensionVerdict(dimension=DIMENSION, status=STATUS_NOT_APPLICABLE)

    repeat = _repeat_ratio(trajectory)
    stall = _stall_ratio(trajectory)
    cycle = _cycle_ratio(trajectory)
    loop_detected = (
        repeat >= REPEAT_THRESHOLD
        or stall >= STALL_THRESHOLD
        or cycle >= CYCLE_THRESHOLD
    )
    return DimensionVerdict(
        dimension=DIMENSION,
        status=STATUS_FAILED if loop_detected else STATUS_PASSED,
        score=0.0 if loop_detected else 1.0,
        meta={  # observability 面随 verdict 落 eval_items.meta（D5 镜像回写）
            "repeat_ratio": round(repeat, 4),
            "stall_ratio": round(stall, 4),
            "cycle_ratio": round(cycle, 4),
        },
    )

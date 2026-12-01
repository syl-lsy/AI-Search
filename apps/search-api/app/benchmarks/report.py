"""评测对比报告（D11/A33：禁任何跨维度求和加权——单测锁死，test_benchmarks_report.py）。

结构红线（A33）：报告任何层级**无 total 字段**（递归锁死）+ 常见聚合命名防绕行
（aggregate/sum/overall/grand_total/total_passed）+ `cross_dimension_total` 陷阱
函数恒抛 `AggregationNotAllowedError`（聚合尝试抛错断言面）。单维度内计数合法
（passed/failed/not_applicable 分列——state_machine 三态互斥口径）。
"""

from typing import Any, NoReturn


class AggregationNotAllowedError(Exception):
    """跨维度聚合尝试（A33 红线：维度间不可比，聚合即违规）。"""


def build_compare_report(summaries: list[dict[str, Any]]) -> dict[str, Any]:
    """对比报告（per-run 行 + 单维度内计数 + tokens 口径注）。"""
    return {
        "runs": [dict(summary) for summary in summaries],
        "cost_usd_note": "cost_usd 恒 NULL（tokens 口径，USD 换算通道不可得）",
    }


def cross_dimension_total(*_args: Any, **_kwargs: Any) -> NoReturn:
    """跨维度聚合陷阱函数：任何调用即违规（A33）——恒抛不返回。"""
    raise AggregationNotAllowedError(
        "A33 禁跨维度聚合：维度间不可比，禁止求和/加权/汇总（含 total 字段载体）"
    )

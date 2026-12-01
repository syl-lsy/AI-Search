"""unit 层：评测对比报告结构锁死（D11/A33——禁任何跨维度求和加权，零网络）。

规格 §5.2：无 total 字段断言 + 聚合尝试抛错（A33：报告禁跨维度聚合——维度间
不可比是 completeness None 状态机同一红线）。
"""

import pytest

from app.benchmarks.report import (
    AggregationNotAllowedError,
    build_compare_report,
    cross_dimension_total,
)


def _summary(benchmark: str, *, item_total=10, item_passed=8, score=0.8) -> dict:
    return {
        "benchmark": benchmark,
        "mode": "fast",
        "status": "completed",
        "item_total": item_total,
        "item_passed": item_passed,
        "score": score,
        "dimensions": {
            "main": {"passed": item_passed, "failed": item_total - item_passed},
            "injection": {"passed": 5, "failed": 3, "not_applicable": 2},
        },
    }


def _assert_no_total_key(node, path="root") -> None:
    """递归扫描：报告任何层级不得出现 total 字段（A33 跨维度聚合载体全封）。"""
    if isinstance(node, dict):
        assert "total" not in node, f"报告 {path} 不得含 total 字段（A33 禁跨维度聚合）"
        for key, value in node.items():
            _assert_no_total_key(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _assert_no_total_key(value, f"{path}[{index}]")


def test_report_has_no_total_field_anywhere():
    report = build_compare_report([_summary("chinese_simpleqa"), _summary("kb_golden", score=None)])
    _assert_no_total_key(report)
    assert isinstance(report["runs"], list) and len(report["runs"]) == 2


def test_report_carries_per_dimension_counts_but_no_cross_dimension_sum():
    report = build_compare_report([_summary("chinese_simpleqa")])
    run = report["runs"][0]
    # 单维度内计数合法（passed/failed/not_applicable 分列）
    assert run["dimensions"]["injection"]["passed"] == 5
    assert run["dimensions"]["injection"]["not_applicable"] == 2
    # 跨维度求和载体不得存在：无 aggregate/sum/all_passed 之类键（递归 total 已锁，
    # 此处补锁常见聚合命名防绕行）
    for banned in ("aggregate", "sum", "overall", "grand_total", "total_passed"):
        assert banned not in run
        assert banned not in run["dimensions"]


def test_cross_dimension_aggregation_raises():
    with pytest.raises(AggregationNotAllowedError):
        cross_dimension_total({"main": {"passed": 5}}, {"injection": {"passed": 3}})


def test_cross_dimension_aggregation_error_mentions_a33():
    with pytest.raises(AggregationNotAllowedError, match="A33"):
        cross_dimension_total()


def test_report_cost_usd_note_present():
    """tokens 口径（D11）：报告注明 cost_usd 恒 NULL（USD 换算通道不可得）。"""
    report = build_compare_report([_summary("chinese_simpleqa")])
    assert "cost_usd" in report["cost_usd_note"]
    assert "NULL" in report["cost_usd_note"]


def test_report_empty_summaries():
    report = build_compare_report([])
    _assert_no_total_key(report)
    assert report["runs"] == []

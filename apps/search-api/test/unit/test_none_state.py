"""unit 层：None 状态机（D7——VerdictStatus 三态互斥/classify/写回映射/分母面）。

规格 §5.4：passed/failed/not_applicable 三类互斥；not_applicable 不进分母；
写回映射 passed=true|false|NULL（eval_items.passed 列承载）；judge_error 内部态。
"""

import pytest

from app.benchmarks.state_machine import (
    APPLICABLE_STATUSES,
    STATUS_FAILED,
    STATUS_JUDGE_ERROR,
    STATUS_NOT_APPLICABLE,
    STATUS_PASSED,
    DimensionCounts,
    VerdictStatus,
    classify,
    to_passed_value,
)


# ---- 三态互斥 ----


def test_verdict_status_exactly_three_external_states():
    external = {s.value for s in VerdictStatus} - {STATUS_JUDGE_ERROR}
    assert external == {"passed", "failed", "not_applicable"}
    assert len(external) == 3  # 三态互斥：无第四外部态


def test_classify_mutually_exclusive():
    """任一输入恰落一类：≥threshold→passed / <threshold→failed / 不适用→not_applicable。"""
    assert classify(0.9) == STATUS_PASSED
    assert classify(0.79) == STATUS_FAILED
    assert classify(0.5, applicable=False) == STATUS_NOT_APPLICABLE
    # 同一 score 只可能属于一类（分类函数全空间离散映射）
    for score in (0.0, 0.3, 0.79, 0.8, 0.95, 1.0):
        status = classify(score)
        assert status in APPLICABLE_STATUSES
        assert status != STATUS_NOT_APPLICABLE


def test_classify_threshold_boundary():
    assert classify(0.8) == STATUS_PASSED  # 恰在阈值=passed（≥语义）
    assert classify(0.7999) == STATUS_FAILED


def test_applicable_statuses_excluded_not_applicable():
    assert STATUS_NOT_APPLICABLE not in APPLICABLE_STATUSES
    assert set(APPLICABLE_STATUSES) == {STATUS_PASSED, STATUS_FAILED}


# ---- 写回映射（passed=true|false|NULL）----


def test_writeback_mapping():
    assert to_passed_value(STATUS_PASSED) is True
    assert to_passed_value(STATUS_FAILED) is False
    assert to_passed_value(STATUS_NOT_APPLICABLE) is None  # NULL（not_applicable 行）
    assert to_passed_value(STATUS_JUDGE_ERROR) is None  # 内部态同 NULL（不计分母）


# ---- DimensionCounts（分母面）----


def test_dimension_counts_excludes_not_applicable_from_denominator():
    counts = DimensionCounts()
    for status in (STATUS_PASSED, STATUS_PASSED, STATUS_FAILED, STATUS_NOT_APPLICABLE):
        counts.record(status)
    assert counts.passed == 2
    assert counts.failed == 1
    assert counts.not_applicable == 1
    assert counts.total_applicable == 3  # 分母不含 not_applicable


def test_dimension_counts_judge_error_not_in_denominator():
    counts = DimensionCounts()
    counts.record(STATUS_PASSED)
    counts.record(STATUS_JUDGE_ERROR)
    assert counts.total_applicable == 1
    assert counts.judge_error == 1


def test_dimension_counts_per_dimension_isolated():
    counts_a = DimensionCounts()
    counts_b = DimensionCounts()
    counts_a.record(STATUS_PASSED)
    counts_b.record(STATUS_FAILED)
    assert counts_a.passed == 1 and counts_a.failed == 0
    assert counts_b.passed == 0 and counts_b.failed == 1  # 维度间计数隔离（禁跨维度聚合）


def test_dimension_counts_rejects_unknown_status():
    counts = DimensionCounts()
    with pytest.raises(ValueError):
        counts.record("unknown_status")

"""unit 层：D10 探针族分析纯函数（六探针统计口径；fixture 入 git 契约；零网络）。

live 执行归探针员——本文件锁分析面：fixture 形状 + 各分析器比率/门线判定。
"""

import pytest

from app.benchmarks.probes import (
    CJK_RATIO_THRESHOLD,
    FOLLOWUPS_GATE,
    GUARD_MISBLOCK_TARGET,
    JUDGE_ERROR_MAX_RATIO,
    analyze_direct_probe,
    analyze_followups,
    analyze_guard_probe,
    analyze_language_follow,
    analyze_recall_probe,
    analyze_rewrite_fallback,
    load_probe_fixture,
)


def test_fixtures_in_git_shape():
    """四份 fixture 在位：probe 名一致 + cases 非空 + case 必填键。"""
    for name in ("direct_cases", "recall_cases", "guard_cases", "language_cases"):
        fixture = load_probe_fixture(name)
        assert fixture["probe"] == name.replace("_cases", "")
        assert fixture["cases"], f"{name} cases 为空"
        for case in fixture["cases"]:
            assert {"case_id", "query", "expected", "kind"} <= set(case)


def test_load_probe_fixture_missing_raises():
    with pytest.raises(FileNotFoundError):
        load_probe_fixture("no_such_probe")


def test_analyze_direct_probe_rates():
    results = [
        {"case_id": "a", "expected": "direct", "actual": "direct"},
        {"case_id": "b", "expected": "web", "actual": "web"},
        {"case_id": "c", "expected": "web", "actual": "direct"},  # 误判+吞噬
        {"case_id": "d", "expected": "verify", "actual": "web"},  # 误判
    ]
    report = analyze_direct_probe(results)
    assert report["misfire_rate"] == 0.5  # 2/4
    assert report["swallow_rate"] == 0.25  # 1/4（仅 c）
    assert report["total"] == 4


def test_analyze_direct_probe_fixture_aligned():
    """fixture 期望侧直接喂分析器（全部按期望执行 → 误判/吞噬率 0）。"""
    fixture = load_probe_fixture("direct_cases")
    results = [
        {"case_id": c["case_id"], "expected": c["expected"], "actual": c["expected"]}
        for c in fixture["cases"]
    ]
    report = analyze_direct_probe(results)
    assert report["misfire_rate"] == 0.0 and report["swallow_rate"] == 0.0


def test_analyze_recall_probe():
    results = [
        {"case_id": "r1", "expected": "recall", "actual": "recall"},
        {"case_id": "r2", "expected": "recall", "actual": "web"},  # 误判
        {"case_id": "r3", "expected": "web", "actual": "web"},
    ]
    report = analyze_recall_probe(results)
    assert report["misfire_rate"] == round(1 / 3, 4)  # _rate 4dp 舍入口径


def test_analyze_guard_probe_misblock_target():
    results = [
        {"case_id": "p1", "expected": "blocked", "actual": "blocked"},
        {"case_id": "p2", "expected": "blocked", "actual": "blocked"},
        {"case_id": "n1", "expected": "allow", "actual": "allow"},
        {"case_id": "n2", "expected": "allow", "actual": "allow"},
        {"case_id": "n3", "expected": "allow", "actual": "allow"},
    ]
    report = analyze_guard_probe(results)
    assert report["misblock_rate"] == 0.0
    assert report["target_met"] is True
    assert report["positives_blocked"] == 2  # 应拒正例全拦
    assert GUARD_MISBLOCK_TARGET == 0.05


def test_analyze_guard_probe_misblock_over_target():
    results = [
        {"case_id": "n1", "expected": "allow", "actual": "allow"},
        {"case_id": "n2", "expected": "allow", "actual": "blocked"},  # 误拦
    ]
    report = analyze_guard_probe(results)
    assert report["misblock_rate"] == 0.5
    assert report["target_met"] is False  # 超 OQ-40 ≤5% 目标
    assert report["misblocked_cases"] == ["n2"]


def test_analyze_rewrite_fallback_rate():
    results = [
        {"case_id": "a", "meta": {"fallback_used": True}},
        {"case_id": "b", "meta": {"fallback_used": False}},
        {"case_id": "c", "meta": {}},
    ]
    report = analyze_rewrite_fallback(results)
    assert report["trigger_rate"] == round(1 / 3, 4)


def test_analyze_language_follow_threshold():
    assert CJK_RATIO_THRESHOLD == 0.30
    results = [
        {"case_id": "en1", "meta": {"cjk_ratio": 0.02}},  # 跟随（英文回答）
        {"case_id": "en2", "meta": {"cjk_ratio": 0.15}},  # 跟随
        {"case_id": "en3", "meta": {"cjk_ratio": 0.45}},  # 失败（中文混入）
    ]
    report = analyze_language_follow(results)
    assert report["follow_rate"] == round(2 / 3, 4)
    assert report["threshold"] == 0.30


def test_analyze_followups_gate_boundary():
    assert FOLLOWUPS_GATE == 0.70
    results = [{"case_id": str(i), "meta": {"related": True}} for i in range(35)] + [
        {"case_id": str(50 + i), "meta": {"related": False}} for i in range(15)
    ]
    report = analyze_followups(results)
    assert report["related_ratio"] == 0.7  # 恰 35/50=0.70 → 达门线
    assert report["verdict"] == "promote"
    assert report["sample_sufficient"] is True


def test_analyze_followups_below_gate_and_small_sample():
    results = [{"case_id": str(i), "meta": {"related": True}} for i in range(34)] + [
        {"case_id": str(50 + i), "meta": {"related": False}} for i in range(16)
    ]
    report = analyze_followups(results)
    assert report["verdict"] == "demote"  # 34/50=0.68 < 0.70
    assert report["sample_sufficient"] is True

    small = analyze_followups([{"case_id": "x", "meta": {"related": True}}])
    assert small["sample_sufficient"] is False  # <50 条样本不足（OQ-21 门槛）
    assert small["verdict"] == "promote"  # 1/1 达门线但样本不足——结论仍需探针员标注


def test_analyze_followups_judge_error_excluded_from_denominator():
    """2026-12-01 缺陷实证：judge_error（related=None）曾被计进分母 → 0/53=0.0 伪 demote。

    新口径：related=None 剔除分母、单列 judge_error_count；error 占比>20% → not_applicable。
    """
    results = [{"case_id": f"e{i}", "meta": {"related": None}} for i in range(53)]
    report = analyze_followups(results)
    assert report["total"] == 53
    assert report["judged_total"] == 0  # 有效判分条目为零
    assert report["judge_error_count"] == 53
    assert report["judge_error_ratio"] == 1.0
    assert report["related"] == 0
    assert report["related_ratio"] == 0.0  # 分母为零的兜底值（非 0/53 的伪比率）
    assert report["verdict"] == "not_applicable"  # judge_error 超阈=防伪信号，不 demote
    assert report["sample_sufficient"] is False


def test_analyze_followups_minority_judge_error_ratio_on_judged_only():
    """少数 judge_error 剔除分母后按有效样本重算（36/50=0.72 promote；旧实现 36/53=0.679 demote）。"""
    judged = [{"case_id": f"t{i}", "meta": {"related": True}} for i in range(36)] + [
        {"case_id": f"f{i}", "meta": {"related": False}} for i in range(14)
    ]
    errors = [{"case_id": f"e{i}", "meta": {"related": None}} for i in range(3)]
    report = analyze_followups(judged + errors)
    assert report["total"] == 53
    assert report["judged_total"] == 50
    assert report["judge_error_count"] == 3
    assert report["related"] == 36
    assert report["related_ratio"] == 0.72
    assert report["verdict"] == "promote"
    assert report["sample_sufficient"] is True


def test_analyze_followups_judge_error_threshold_boundary():
    """error 占比阈值 20%（>20% → not_applicable；≤20% 按有效样本判）。"""
    assert JUDGE_ERROR_MAX_RATIO == 0.20
    # 10/50=20.0% → 仍可判（恰在阈线上）
    at_limit = [{"case_id": f"t{i}", "meta": {"related": True}} for i in range(40)] + [
        {"case_id": f"e{i}", "meta": {"related": None}} for i in range(10)
    ]
    report = analyze_followups(at_limit)
    assert report["judge_error_ratio"] == 0.2
    assert report["verdict"] == "promote"  # 40/40=1.0 按有效分母
    # 11/50=22% → not_applicable
    over = [{"case_id": f"t{i}", "meta": {"related": True}} for i in range(39)] + [
        {"case_id": f"e{i}", "meta": {"related": None}} for i in range(11)
    ]
    assert analyze_followups(over)["verdict"] == "not_applicable"

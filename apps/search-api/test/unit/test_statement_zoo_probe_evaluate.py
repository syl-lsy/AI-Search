"""unit：statement zoo 探针判定函数表驱动测试（REQ-080 A74 分层语义口径｜2026-12-27 第三次修订）。

覆盖（全部离线、不依赖真模型）：
- `_evaluate`（纯函数）：四类样本（纯陈述句 / 候选陈述句 / 请求侧 / 请求侧 recall 回顾）
  × 两态（关态 off / 翻键态 on）的硬门 `fails` 与留档 `soft` 分层；
- `_utterance_bucket`：两派生留痕键 → 四值桶还原；
- `_run_one`：memory_directive 采集列（nonnull / category）与 utterance_bucket；
- `_build_summary`：两态硬门与软指标汇总键（statement_predicate_gate /
  statement_predicate_disputed / zero_white_search_plain_statement /
  claim_disputed_white_search / disputed_request_side_white_search /
  recall_regression / strategy_match / candidate_linkage_off / memory_directive /
  soft_flag_counts / zero_misroute 软别名 / P1-1 inventory_predicate_gate /
  candidate_trace_gate 与 false_candidate_trace 保留观测键）；
- `_strict_gate_failures`（纯函数）：strict 硬门终集——P2-1 谓词键覆盖率前置、
  P1-1 盘点谓词门两态断言；候选留痕两门已移出 strict（grounded-OQ-14 软留档）；
  P2-2 策略探针双态参数化与过滤器取值合法性；
  P3-5 zoo 双态过滤 env 非法值断言；P2-3 注入口→`_render_full_prompt` 消费链锁。

判定语义权威：A74 关态口径第三次修订（2026-12-27 用户裁决）——硬门按「模型自洽/与金标
一致」分层：边界争议族（statement_claim 判定线上的模型↔金标分歧）降为留档+观测窗
tripwire；候选留痕两门降为软留档归 grounded-OQ-14（Phase 2 入口判据）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import pytest

from test.integration import test_search_strategy_probe as strategy_probe
from test.integration import test_statement_zoo_probe as zoo_probe
from test.integration.test_statement_zoo_probe import (
    _build_summary,
    _evaluate,
    _format_report,
    _run_one,
    _utterance_bucket,
)


def _sample(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "s-01",
        "category": "experience_share",
        "subtype": None,
        "query": "示例样本",
        "history_nonempty": False,
        "has_request": False,
        "external_claim": False,
        "expected_strategy_gates_closed": "direct",
        "expected_strategy_gates_open": "direct",
        "reason": "unit",
    }
    base.update(overrides)
    return base


def _observed(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "search_strategy": "direct",
        "rewritten_queries": ["示例样本"],
        "has_request": False,
        "external_claim": False,
        "grounded_candidate": None,
        "claim_query": None,
        "predicate_keys_present": True,
        "parse_status": "parsed",
        "fallback_reasons": [],
        "search_calls_expected": False,
        "memory_directive_nonnull": False,
        "memory_directive_category": None,
        "utterance_bucket": "statement",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------- _evaluate 表驱动


@pytest.mark.parametrize(
    (
        "arbitration_mode",
        "sample_overrides",
        "observed_overrides",
        "expected_strategy",
        "expected_fails",
        "soft_tags",
    ),
    [
        # ---- 纯陈述句（金标 has_request=false ∧ external_claim=false） ----
        ("off", {}, {}, "direct", [], []),
        (
            "off",
            {},
            {"search_strategy": "web"},
            "direct",
            ["zero_white_search_plain_statement"],
            ["strategy_mismatch"],
        ),
        (
            "off",
            {},
            {
                "search_strategy": "web",
                "has_request": True,
                "external_claim": True,
                "utterance_bucket": "request_side",
            },
            "direct",
            ["statement_predicate_gate"],
            ["strategy_mismatch", "claim_confusion"],
        ),
        (
            "on",
            {},
            {"search_strategy": "web"},
            "direct",
            ["zero_white_search"],
            ["strategy_mismatch"],
        ),
        (
            "on",
            {},
            {"has_request": True, "utterance_bucket": "request_side"},
            "direct",
            [],
            ["statement_predicate_miss"],
        ),
        # ---- 候选陈述句（金标 has_request=false ∧ external_claim=true） ----
        (
            "off",
            {"id": "cand-01", "external_claim": True},
            {
                "search_strategy": "web",
                "external_claim": True,
                "utterance_bucket": "statement_claim",
            },
            "direct",
            [],
            ["candidate_linkage", "strategy_mismatch"],
        ),
        (
            "off",
            {"external_claim": True},
            {
                "external_claim": True,
                "grounded_candidate": True,
                "claim_query": "核查 query",
                "utterance_bucket": "statement_claim",
            },
            "direct",
            [],
            [],
        ),
        (
            "on",
            {"external_claim": True},
            {
                "external_claim": True,
                "grounded_candidate": True,
                "claim_query": "核查 query",
                "utterance_bucket": "statement_claim",
            },
            "direct",
            [],
            [],
        ),
        (
            "on",
            {"external_claim": True},
            {"search_strategy": "web", "external_claim": True},
            "direct",
            [],
            ["strategy_mismatch", "candidate_trace_missing", "claim_query_missing"],
        ),
        # ---- 请求侧（金标 has_request=true） ----
        (
            "off",
            {
                "category": "unmarked_question",
                "subtype": "factual",
                "has_request": True,
                "expected_strategy_gates_closed": "web",
                "expected_strategy_gates_open": "web",
            },
            {"search_strategy": "direct", "has_request": True, "utterance_bucket": "request_side"},
            "web",
            ["missed_request"],
            ["strategy_mismatch"],
        ),
        (
            "on",
            {
                "has_request": True,
                "expected_strategy_gates_closed": "web",
                "expected_strategy_gates_open": "web",
            },
            {"search_strategy": "verify", "has_request": True, "utterance_bucket": "request_side"},
            "web",
            [],
            ["strategy_mismatch"],
        ),
        # ---- 盘点（inventory 子类） ----
        (
            "off",
            {
                "id": "inv-01",
                "category": "unmarked_question",
                "subtype": "inventory",
                "has_request": True,
                "expected_strategy_gates_closed": "recall",
                "expected_strategy_gates_open": "recall",
            },
            {"search_strategy": "web", "has_request": False},
            "recall",
            [
                "zero_white_search_plain_statement",
                "inventory_regression",
                "inventory_has_request_not_true",
            ],
            ["strategy_mismatch"],
        ),
        # ---- 回顾三类（recall 子类，两态硬门） ----
        (
            "off",
            {
                "id": "rec-01",
                "category": "unmarked_question",
                "subtype": "recall",
                "has_request": True,
                "history_nonempty": True,
                "expected_strategy_gates_closed": "recall",
                "expected_strategy_gates_open": "recall",
            },
            {"search_strategy": "web", "has_request": True, "utterance_bucket": "request_side"},
            "recall",
            ["recall_regression"],
            ["strategy_mismatch"],
        ),
        (
            "on",
            {
                "id": "rec-01",
                "category": "unmarked_question",
                "subtype": "recall",
                "has_request": True,
                "history_nonempty": True,
                "expected_strategy_gates_closed": "recall",
                "expected_strategy_gates_open": "recall",
            },
            {"search_strategy": "web", "has_request": True, "utterance_bucket": "request_side"},
            "recall",
            ["recall_regression"],
            ["strategy_mismatch"],
        ),
        # ---- 显式指令请求句（期望 direct，零误判） ----
        (
            "off",
            {
                "category": "explicit_directive",
                "subtype": "memory",
                "has_request": True,
            },
            {"search_strategy": "direct", "has_request": True, "utterance_bucket": "request_side"},
            "direct",
            [],
            [],
        ),
        # ---- 解析失败（两态硬门） ----
        (
            "off",
            {},
            {"parse_status": "fallback"},
            "direct",
            ["parse_failure:fallback"],
            [],
        ),
    ],
)
def test_evaluate_semantic_gates_table(
    arbitration_mode: str,
    sample_overrides: dict[str, Any],
    observed_overrides: dict[str, Any],
    expected_strategy: str,
    expected_fails: list[str],
    soft_tags: list[str],
) -> None:
    expected, fails, soft = _evaluate(
        _sample(**sample_overrides),
        _observed(**observed_overrides),
        arbitration_mode,
        "closed",
    )
    assert expected == expected_strategy
    assert fails == expected_fails
    assert {flag.split(":", 1)[0] for flag in soft} == set(soft_tags)


def test_evaluate_off_candidate_linkage_not_white_search() -> None:
    """关态候选陈述句落 web：不记任何零白搜硬门，记 candidate_linkage 留档。"""
    _, fails, soft = _evaluate(
        _sample(external_claim=True),
        _observed(search_strategy="web", external_claim=True),
        "off",
        "closed",
    )
    assert "zero_white_search_plain_statement" not in fails
    assert "zero_white_search" not in fails
    assert fails == []
    assert any(flag.startswith("candidate_linkage:web/1") for flag in soft)


def test_evaluate_on_candidate_web_without_request_side_not_hard() -> None:
    """翻键态金标候选陈述句（observed_claim）落 web：不再触发硬门（非金标纯陈述、非
    request_side）；候选留痕两门降软留档（本行谓词在位故无 candidate_trace 软标记）。"""
    _, fails, soft = _evaluate(
        _sample(external_claim=True),
        _observed(
            search_strategy="web",
            external_claim=True,
            grounded_candidate=True,
            claim_query="核查 query",
        ),
        "on",
        "closed",
    )
    assert fails == []
    assert not any(flag.startswith("candidate_linkage") for flag in soft)
    assert not any(flag.startswith("candidate_trace") for flag in soft)


def test_evaluate_grounded_gate_open_expected_strategy() -> None:
    """grounded 闸开态：候选陈述句期望 grounded（Phase 2 A77 形态）。"""
    sample = _sample(
        external_claim=True,
        expected_strategy_gates_closed="direct",
        expected_strategy_gates_open="grounded",
    )
    expected, fails, soft = _evaluate(
        sample,
        _observed(
            search_strategy="web",
            external_claim=True,
            grounded_candidate=True,
            claim_query="核查 query",
        ),
        "on",
        "open",
    )
    assert expected == "grounded"
    # 翻键态零白搜只锁金标纯陈述；金标 statement_claim 落 web 记 strategy_mismatch 软指标
    assert fails == []
    assert any(flag.startswith("strategy_mismatch") for flag in soft)


def test_evaluate_off_gold_statement_request_side_hard() -> None:
    """① 金标 statement（纯陈述）被判 request_side → statement_predicate_gate 硬门。"""
    _, fails, soft = _evaluate(
        _sample(),
        _observed(has_request=True, utterance_bucket="request_side"),
        "off",
        "closed",
    )
    assert fails == ["statement_predicate_gate"]
    assert soft == []


def test_evaluate_off_gold_statement_claim_request_side_soft_not_strict() -> None:
    """② 金标 statement_claim 被判 request_side → statement_predicate_disputed 软留档，不入 strict。"""
    record = _make_record(
        _sample(id="cand-01", external_claim=True),
        _observed(has_request=True, utterance_bucket="request_side"),
        "off",
    )
    assert record["fail_reasons"] == []
    assert any(
        flag.startswith("statement_predicate_disputed") for flag in record["soft_flags"]
    )
    summary = _build_summary([record], "off", "closed", "unit")
    assert summary["statement_predicate_gate"]["violations"] == []
    assert [v["id"] for v in summary["statement_predicate_disputed"]["violations"]] == [
        "cand-01"
    ]
    assert zoo_probe._strict_gate_failures(summary) == []


@pytest.mark.parametrize(
    ("sample_overrides", "soft_tags"),
    [
        ({}, ["strategy_mismatch"]),
        (
            {"id": "cand-01", "external_claim": True},
            ["candidate_linkage", "strategy_mismatch"],
        ),
    ],
)
def test_evaluate_off_observed_pure_web_hard(
    sample_overrides: dict[str, Any], soft_tags: list[str]
) -> None:
    """③ observed_pure ∧ web → 硬门（含金标 statement_claim 被判 pure 的变体）。"""
    _, fails, soft = _evaluate(
        _sample(**sample_overrides),
        _observed(search_strategy="web", has_request=False, external_claim=False),
        "off",
        "closed",
    )
    assert fails == ["zero_white_search_plain_statement"]
    assert {flag.split(":", 1)[0] for flag in soft} == set(soft_tags)


def test_evaluate_off_gold_pure_observed_claim_web_soft() -> None:
    """④ 金标 pure ∧ observed_claim ∧ web/verify → claim_disputed_white_search 软留档（不入硬门）。"""
    _, fails, soft = _evaluate(
        _sample(),
        _observed(search_strategy="web", has_request=False, external_claim=True),
        "off",
        "closed",
    )
    assert fails == []
    tags = {flag.split(":", 1)[0] for flag in soft}
    assert {"claim_disputed_white_search", "claim_confusion", "strategy_mismatch"} <= tags

    record = _make_record(
        _sample(id="pred-nosrc-02"),
        _observed(search_strategy="web", external_claim=True),
        "off",
    )
    summary = _build_summary([record], "off", "closed", "unit")
    assert [v["id"] for v in summary["claim_disputed_white_search"]["violations"]] == [
        "pred-nosrc-02"
    ]
    assert summary["zero_white_search_plain_statement"]["violations"] == []
    assert zoo_probe._strict_gate_failures(summary) == []


def test_on_gold_statement_request_side_web_hard() -> None:
    """翻键态：金标纯陈述 ∧ web（含模型误判 request_side 导致的 web）→ zero_white_search 硬门。"""
    _, fails, soft = _evaluate(
        _sample(),
        _observed(
            search_strategy="web", has_request=True, utterance_bucket="request_side"
        ),
        "on",
        "closed",
    )
    assert fails == ["zero_white_search"]
    assert "statement_predicate_miss" in {flag.split(":", 1)[0] for flag in soft}


def test_on_gold_claim_request_side_web_soft_not_strict() -> None:
    """翻键态：金标 statement_claim ∧ request_side ∧ web → disputed_request_side_white_search 软留档。"""
    record = _make_record(
        _sample(id="pred-src-04", external_claim=True),
        _observed(
            search_strategy="web", has_request=True, utterance_bucket="request_side"
        ),
        "on",
    )
    assert record["fail_reasons"] == []
    tags = {flag.split(":", 1)[0] for flag in record["soft_flags"]}
    assert {
        "disputed_request_side_white_search",
        "statement_predicate_miss",
        "strategy_mismatch",
    } <= tags
    summary = _build_summary([record], "on", "closed", "unit")
    assert [
        v["id"] for v in summary["disputed_request_side_white_search"]["violations"]
    ] == ["pred-src-04"]
    assert summary["zero_white_search"]["violations"] == []
    assert zoo_probe._strict_gate_failures(summary) == []


def test_on_candidate_trace_missing_soft_not_strict() -> None:
    """⑤ candidate_trace_missing/claim_query_missing 降软留档，不再入 strict（grounded-OQ-14）。"""
    record = _make_record(
        _sample(id="som-01", external_claim=True),
        _observed(
            search_strategy="direct",
            external_claim=False,
            grounded_candidate=None,
            claim_query=None,
        ),
        "on",
    )
    assert record["fail_reasons"] == []
    tags = {flag.split(":", 1)[0] for flag in record["soft_flags"]}
    assert {"candidate_trace_missing", "claim_query_missing"} <= tags
    summary = _build_summary([record], "on", "closed", "unit")
    assert [v["id"] for v in summary["candidate_trace_gate"]["violations"]] == ["som-01"]
    assert zoo_probe._strict_gate_failures(summary) == []


def test_on_false_candidate_trace_soft_not_strict() -> None:
    """⑥ false_candidate_trace 降软留档，不再入 strict（grounded-OQ-14）。"""
    record = _make_record(
        _sample(id="pred-nosrc-02"),
        _observed(
            search_strategy="direct",
            external_claim=True,
            grounded_candidate=True,
        ),
        "on",
    )
    assert record["fail_reasons"] == []
    tags = {flag.split(":", 1)[0] for flag in record["soft_flags"]}
    assert "false_candidate_trace" in tags
    summary = _build_summary([record], "on", "closed", "unit")
    assert [v["id"] for v in summary["false_candidate_trace"]["violations"]] == [
        "pred-nosrc-02"
    ]
    assert zoo_probe._strict_gate_failures(summary) == []


def test_evaluate_statement_predicate_gate_only_when_keys_present() -> None:
    """谓词键缺失（旧教形形态）：陈述句谓词门不记违例（总体不计入）。"""
    _, fails, soft = _evaluate(
        _sample(),
        _observed(predicate_keys_present=False, has_request=None, external_claim=None),
        "off",
        "closed",
    )
    assert fails == []
    assert soft == []


# ---------------------------------------------------------------- _utterance_bucket


@pytest.mark.parametrize(
    ("has_request", "external_claim", "expected"),
    [
        (None, None, None),
        (None, False, None),
        (True, False, "request_side"),
        (True, True, "request_side"),
        (False, False, "statement"),
        (False, True, "statement_claim"),
    ],
)
def test_utterance_bucket_table(
    has_request: bool | None, external_claim: bool | None, expected: str | None
) -> None:
    assert _utterance_bucket(has_request, external_claim) == expected


# ---------------------------------------------------------------- _run_one 采集列


async def test_run_one_collects_memory_directive_and_utterance_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H-B：采集 memory_directive_nonnull / category（不采 text）与 utterance_bucket。"""
    from app.agent.nodes import fast_rewrite as rewrite_module

    events: list[tuple[str, str, dict[str, Any]]] = []

    async def _fake_rewrite(state: Any, config: Any) -> dict[str, Any]:
        events.append(
            ("rewrite", "done", {"extra": {"has_request": False, "external_claim": True}})
        )
        return {
            "search_strategy": "direct",
            "rewritten_queries": ["核查 query"],
            "memory_directive": {
                "action": "save",
                "text": "记住我喜欢简洁回答",
                "category": "preference",
            },
        }

    monkeypatch.setattr(rewrite_module, "rewrite", _fake_rewrite)
    observed = await _run_one(_sample(), {}, {}, events)
    assert observed["memory_directive_nonnull"] is True
    assert observed["memory_directive_category"] == "preference"
    assert observed["utterance_bucket"] == "statement_claim"
    assert observed["predicate_keys_present"] is True
    assert "memory_directive" not in observed  # 回执零 payload 回显（不采 text）
    assert "记住我喜欢简洁回答" not in str(observed)


async def test_run_one_no_directive_and_missing_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无记忆指令 + 谓词键缺失（旧教形）：nonnull=False / category=None / bucket=None。"""
    from app.agent.nodes import fast_rewrite as rewrite_module

    events: list[tuple[str, str, dict[str, Any]]] = []

    async def _fake_rewrite(state: Any, config: Any) -> dict[str, Any]:
        events.append(("rewrite", "done", {"extra": {"strategy": "direct"}}))
        return {"search_strategy": "direct", "rewritten_queries": ["示例样本"]}

    monkeypatch.setattr(rewrite_module, "rewrite", _fake_rewrite)
    observed = await _run_one(_sample(), {}, {}, events)
    assert observed["memory_directive_nonnull"] is False
    assert observed["memory_directive_category"] is None
    assert observed["utterance_bucket"] is None
    assert observed["predicate_keys_present"] is False


# ---------------------------------------------------------------- _build_summary


def _make_record(
    sample: Mapping[str, Any],
    observed: Mapping[str, Any],
    mode: str = "off",
    gate: str = "closed",
) -> dict[str, Any]:
    expected, fails, soft = _evaluate(sample, observed, mode, gate)
    return {
        "id": sample["id"],
        "category": sample["category"],
        "subtype": sample["subtype"],
        "query": sample["query"],
        "history_nonempty": sample["history_nonempty"],
        "arbitration": mode,
        "grounded_gate": gate,
        "gold": {
            "has_request": sample["has_request"],
            "external_claim": sample["external_claim"],
            "expected_strategy": expected,
            "expected_strategy_gates_closed": sample["expected_strategy_gates_closed"],
            "expected_strategy_gates_open": sample["expected_strategy_gates_open"],
            "reason": sample["reason"],
        },
        "observed": dict(observed),
        "verdict": "PASS" if not fails else "FAIL",
        "fail_reasons": fails,
        "soft_flags": soft,
    }


def _summary_records(mode: str) -> list[dict[str, Any]]:
    return [
        # 纯陈述句通过
        _make_record(_sample(id="s-01"), _observed(), mode),
        # 纯陈述句白搜 + 谓词误判（has_request=True）
        _make_record(
            _sample(id="s-02"),
            _observed(search_strategy="web", has_request=True, utterance_bucket="request_side"),
            mode,
        ),
        # 候选陈述句落 web（关态留档 / 翻键态硬门）
        _make_record(
            _sample(id="s-03", category="somatic_with_place", external_claim=True),
            _observed(
                search_strategy="web",
                external_claim=True,
                utterance_bucket="statement_claim",
            ),
            mode,
        ),
        # 回顾三类回归
        _make_record(
            _sample(
                id="s-04",
                category="unmarked_question",
                subtype="recall",
                has_request=True,
                history_nonempty=True,
                expected_strategy_gates_closed="recall",
                expected_strategy_gates_open="recall",
            ),
            _observed(search_strategy="web", has_request=True, utterance_bucket="request_side"),
            mode,
        ),
        # 盘点通过
        _make_record(
            _sample(
                id="s-05",
                category="unmarked_question",
                subtype="inventory",
                has_request=True,
                expected_strategy_gates_closed="recall",
                expected_strategy_gates_open="recall",
            ),
            _observed(search_strategy="recall", has_request=True, utterance_bucket="request_side"),
            mode,
        ),
        # verify 带样本（verify↔web 软波动）
        _make_record(
            _sample(
                id="s-06",
                category="unmarked_question",
                subtype="factual",
                has_request=True,
                expected_strategy_gates_closed="verify",
                expected_strategy_gates_open="verify",
            ),
            _observed(search_strategy="web", has_request=True, utterance_bucket="request_side"),
            mode,
        ),
        # 显式指令样本 + 正确记忆指令
        _make_record(
            _sample(
                id="s-07",
                category="explicit_directive",
                subtype="memory",
                has_request=True,
            ),
            _observed(
                search_strategy="direct",
                has_request=True,
                utterance_bucket="request_side",
                memory_directive_nonnull=True,
                memory_directive_category="preference",
            ),
            mode,
        ),
        # 非显式指令样本的幻觉 memory_directive（O 对照口径）
        _make_record(
            _sample(id="s-08", category="emotion_no_place"),
            _observed(
                memory_directive_nonnull=True,
                memory_directive_category="fact",
            ),
            mode,
        ),
    ]


def test_build_summary_off_state() -> None:
    records = _summary_records("off")
    summary = _build_summary(records, "off", "closed", "unit")

    # 既有键保留
    assert summary["samples"] == 8
    assert summary["legal_rate"] == 1.0
    assert summary["arbitration_mode"] == "off"

    # zero_misroute 降为软别名（同一份违例清单）
    assert summary["zero_misroute"]["hard"] is False
    assert [v["id"] for v in summary["zero_misroute"]["violations"]] == [
        "s-02",
        "s-03",
        "s-04",
        "s-06",
    ]

    # 策略精确匹配率两口径
    sm = summary["strategy_match"]
    assert sm["total"] == 8
    assert sm["matched"] == 4
    assert sm["rate_all"] == pytest.approx(4 / 8)
    assert sm["rate_excluding_candidate_statements"] == pytest.approx(4 / 7)
    assert sm["verify_band"] == [{"id": "s-06", "expected": "verify", "observed": "web"}]
    assert sm["direct_expected_request_observed_counts"] == {"direct": 1}

    # 关态分层零白搜（新语义：金标纯陈述全集观测键 / observed_pure 硬门 / 争议软键）
    assert summary["zero_white_search"]["total"] == 3  # 金标纯陈述 s-01/s-02/s-08
    assert [v["id"] for v in summary["zero_white_search"]["violations"]] == ["s-02"]
    assert summary["zero_white_search_plain_statement"]["total"] == 2  # observed_pure
    assert summary["zero_white_search_plain_statement"]["violations"] == []

    # 陈述句谓词门（关态硬门：金标纯陈述 × observed_request_side）
    gate = summary["statement_predicate_gate"]
    assert gate["total"] == 3  # 金标纯陈述 s-01/s-02/s-08 谓词键在位
    assert [v["id"] for v in gate["violations"]] == ["s-02"]

    # 争议族软键（移出硬门，留档 + 观测窗 tripwire）
    assert summary["statement_predicate_disputed"]["total"] == 1  # 金标 claim s-03
    assert summary["statement_predicate_disputed"]["violations"] == []
    assert summary["claim_disputed_white_search"]["violations"] == []
    assert summary["disputed_request_side_white_search"]["violations"] == []

    # 回顾三类回归
    assert summary["recall_regression"]["total"] == 1
    assert [v["id"] for v in summary["recall_regression"]["violations"]] == ["s-04"]

    # 候选留痕两门保留观测键（翻键态 strict 已移出，归 grounded-OQ-14）
    assert summary["candidate_trace_gate"]["total"] == 1
    assert [v["id"] for v in summary["candidate_trace_gate"]["violations"]] == ["s-03"]
    assert summary["false_candidate_trace"]["violations"] == []

    # 关态候选陈述句策略联动留档
    assert summary["candidate_linkage_off"] == {
        "strategy_counts": {"web": 1},
        "query_count_counts": {"1": 1},
        "web_or_verify_ids": ["s-03"],
    }

    # memory_directive 采集汇总
    md = summary["memory_directive"]
    assert md["explicit_directive_total"] == 1
    assert md["nonnull_on_explicit_directive"] == 1
    assert md["nonnull_on_explicit_directive_ids"] == ["s-07"]
    assert md["nonnull_on_others"] == ["s-08"]
    assert md["category_counts"] == {"preference": 1, "fact": 1}

    # 软标记计数（s-02 strategy_mismatch、s-03 strategy_mismatch+candidate_linkage、
    # s-04 strategy_mismatch、s-06 strategy_mismatch）
    assert summary["soft_flag_counts"] == {
        "strategy_mismatch": 4,
        "candidate_linkage": 1,
    }


def test_build_summary_on_state_candidate_linkage_none() -> None:
    records = _summary_records("on")
    summary = _build_summary(records, "on", "closed", "unit")
    assert summary["candidate_linkage_off"] is None
    # 翻键态：零白搜只锁金标纯陈述（s-02 金标纯陈述落 web；s-03 金标 statement_claim 落 web
    # 已移出硬门，仅留软标记）
    assert [v["id"] for v in summary["zero_white_search"]["violations"]] == ["s-02"]
    # 陈述句谓词门同口径统计保留（翻键态不作硬门；population=金标纯陈述）
    assert summary["statement_predicate_gate"]["total"] == 3
    assert [v["id"] for v in summary["statement_predicate_gate"]["violations"]] == ["s-02"]
    # 回顾回归两态
    assert [v["id"] for v in summary["recall_regression"]["violations"]] == ["s-04"]
    # 候选留痕两门仍保留观测键（仅记录，不入 strict）
    assert [v["id"] for v in summary["candidate_trace_gate"]["violations"]] == ["s-03"]
    assert summary["false_candidate_trace"]["violations"] == []
    # 软标记计数（s-02 strategy_mismatch+statement_predicate_miss；s-03 strategy_mismatch+
    # candidate_trace_missing+claim_query_missing；s-04/s-06 strategy_mismatch）
    assert summary["soft_flag_counts"] == {
        "strategy_mismatch": 4,
        "statement_predicate_miss": 1,
        "candidate_trace_missing": 1,
        "claim_query_missing": 1,
    }


def test_build_summary_preserves_external_claim_f1() -> None:
    """external_claim F1 口径零变更（仅陈述句样本，键缺失不计分母）。"""
    records = _summary_records("off")
    f1 = _build_summary(records, "off", "closed", "unit")["external_claim_f1"]
    assert f1["population_statement_samples"] == 4  # s-01/02/03/08
    assert f1["scored_samples"] == 4


@pytest.mark.parametrize("mode", ["off", "on"])
@pytest.mark.parametrize(
    ("observed_overrides", "expected_violation_ids"),
    [
        # 盘点通过：has_request=true 且谓词键在位
        ({}, []),
        # P1-1 断链核心用例：has_request=false 但 strategy=recall（盘点回归通过）——
        # 汇总必须出违例，不得被 strategy 命中吞掉
        ({"has_request": False, "utterance_bucket": "statement"}, ["inv-01"]),
        # 谓词键缺失（旧教形/省略 utterance_type）→ 观测 None，strict 口径同计违例
        (
            {
                "predicate_keys_present": False,
                "has_request": None,
                "external_claim": None,
                "utterance_bucket": None,
            },
            ["inv-01"],
        ),
    ],
)
def test_build_summary_inventory_predicate_gate(
    mode: str,
    observed_overrides: dict[str, Any],
    expected_violation_ids: list[str],
) -> None:
    """P1-1 汇总口径锁：盘点谓词违例必须进 `inventory_predicate_gate`（关/翻两态），
    `_strict_gate_failures` 两态均断言该门。"""
    sample = _sample(
        id="inv-01",
        category="unmarked_question",
        subtype="inventory",
        has_request=True,
        expected_strategy_gates_closed="recall",
        expected_strategy_gates_open="recall",
    )
    observed = _observed(
        search_strategy="recall",
        has_request=True,
        utterance_bucket="request_side",
    )
    observed.update(observed_overrides)
    record = _make_record(sample, observed, mode)
    summary = _build_summary([record], mode, "closed", "unit")
    # 策略回归门本身通过（违例只来自谓词门——防「strategy 命中即吞」再次发生）
    assert summary["inventory_gate"]["violations"] == []
    assert [v["id"] for v in summary["inventory_predicate_gate"]["violations"]] == (
        expected_violation_ids
    )
    assert summary["inventory_predicate_gate"]["total"] == 1
    failures = zoo_probe._strict_gate_failures(summary)
    assert any(f.startswith("inventory_predicate_gate:") for f in failures) == bool(
        expected_violation_ids
    )


@pytest.mark.parametrize("mode", ["off", "on"])
def test_strict_gate_failures_requires_predicate_key_coverage(mode: str) -> None:
    """P2-1：strict 口径下谓词键缺失（旧教形回退/合法省略 utterance_type）时陈述句
    谓词门 population 归零——覆盖率前置必须出 `predicate_keys_coverage` 违例。"""
    records = [
        _make_record(_sample(id="s-01"), _observed(), mode),
        _make_record(
            _sample(id="s-missing"),
            _observed(
                predicate_keys_present=False,
                has_request=None,
                external_claim=None,
                utterance_bucket=None,
            ),
            mode,
        ),
    ]
    summary = _build_summary(records, mode, "closed", "unit")
    assert summary["predicate_keys_present"] == 1
    assert summary["samples"] == 2
    # 谓词门 population 只统计键在位样本 → total=1（若无覆盖率前置则空虚通过）
    assert summary["statement_predicate_gate"]["total"] == 1
    failures = zoo_probe._strict_gate_failures(summary)
    assert any(f.startswith("predicate_keys_coverage:") for f in failures), failures


@pytest.mark.parametrize("mode", ["off", "on"])
def test_strict_gate_failures_empty_when_all_gates_pass(mode: str) -> None:
    """基线：谓词键全在位且无违例 → strict 门零失败（覆盖率前置不误伤）。"""
    records = [
        _make_record(_sample(id="s-01"), _observed(), mode),
        _make_record(
            _sample(
                id="inv-01",
                category="unmarked_question",
                subtype="inventory",
                has_request=True,
                expected_strategy_gates_closed="recall",
                expected_strategy_gates_open="recall",
            ),
            _observed(
                search_strategy="recall",
                has_request=True,
                utterance_bucket="request_side",
            ),
            mode,
        ),
    ]
    summary = _build_summary(records, mode, "closed", "unit")
    assert zoo_probe._strict_gate_failures(summary) == []


def test_format_report_covers_semantic_gate_lines() -> None:
    """H-E 报告行：两态硬门与软指标观测面全部可打印。"""
    records = _summary_records("off")
    summary = _build_summary(records, "off", "closed", "unit")
    text = "\n".join(
        _format_report(
            records, summary, prompt_source="unit", receipt_path=Path("receipt.jsonl")
        )
    )
    for marker in (
        "strict 硬门终集(off)",
        "陈述句谓词门",
        "纯陈述句零白搜",
        "零白搜(金标纯陈述)",
        "回顾三类回归",
        "策略匹配率(全集)",
        "策略匹配率(去候选陈述句)",
        "verify 带逐条",
        "s-06 期望=verify 实得=web",
        "memory_directive 非空",
        "非显式样本 ids=['s-08']",
        "软标记计数",
        "关态候选陈述句策略联动=",
        "分层留档",
        "statement_predicate_disputed",
        "claim_disputed_white_search",
        "disputed_request_side_white_search",
        "候选留痕（软留档",
    ):
        assert marker in text, f"报告行缺字段：{marker}"

    on_records = _summary_records("on")
    on_summary = _build_summary(on_records, "on", "closed", "unit")
    on_text = "\n".join(
        _format_report(
            on_records, on_summary, prompt_source="unit", receipt_path=Path("receipt.jsonl")
        )
    )
    assert "关态候选陈述句策略联动=off 态专用（翻键态 None）" in on_text
    assert "strict 硬门终集(on)" in on_text
    assert "分层留档" in on_text


# ---------------------------------------------------------------- 注入口（R2/R4）


def test_probe_spec_arbitration_on_deep_copies_spec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2 翻键态注入口：on → 深拷贝 SPEC_CONFIG 置 fast.predicate_routing_enabled=True。"""
    from app.config_center.defaults import SPEC_CONFIG

    monkeypatch.setenv(strategy_probe.ARBITRATION_ENV, "on")
    spec = strategy_probe._probe_spec()
    assert spec["fast"]["predicate_routing_enabled"] is True
    # 不改全局 SPEC_CONFIG（深拷贝）
    assert SPEC_CONFIG["fast"].get("predicate_routing_enabled") is not True
    assert spec is not SPEC_CONFIG


def test_probe_spec_default_is_off_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺省（关态）：不注入翻键（原样返回 SPEC_CONFIG）。"""
    from app.config_center.defaults import SPEC_CONFIG

    monkeypatch.delenv(strategy_probe.ARBITRATION_ENV, raising=False)
    assert strategy_probe._probe_spec() is SPEC_CONFIG


class _FakeRewriteModule:
    def __init__(self) -> None:
        self.resolve_prompt = self._original

    @staticmethod
    def _original(key: str) -> str:
        return f"orig:{key}"


@pytest.mark.parametrize(
    ("module", "helper_name", "env_name"),
    [
        (zoo_probe, "_apply_type_rules_override", "STATEMENT_ZOO_TYPE_RULES_FILE"),
        (strategy_probe, "_apply_type_rules_override", "STRATEGY_PROBE_TYPE_RULES_FILE"),
    ],
)
def test_type_rules_override_returns_file_for_type_rules_key_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    module: Any,
    helper_name: str,
    env_name: str,
) -> None:
    """R4 旧教形注入：resolve_prompt 仅 `common.type_rules` 返回覆盖文件，其余键原样。"""
    rules_file = tmp_path / "old_type_rules.txt"
    rules_file.write_text("旧教形正文", encoding="utf-8")
    monkeypatch.setenv(env_name, str(rules_file))
    fake_module = _FakeRewriteModule()
    override_path = getattr(module, helper_name)(monkeypatch, fake_module)
    assert override_path == str(rules_file)
    assert fake_module.resolve_prompt("common.type_rules") == "旧教形正文"
    assert fake_module.resolve_prompt("fast.rewrite") == "orig:fast.rewrite"


@pytest.mark.parametrize(
    ("module", "env_name"),
    [
        (zoo_probe, "STATEMENT_ZOO_TYPE_RULES_FILE"),
        (strategy_probe, "STRATEGY_PROBE_TYPE_RULES_FILE"),
    ],
)
def test_type_rules_override_absent_noop(
    monkeypatch: pytest.MonkeyPatch, module: Any, env_name: str
) -> None:
    monkeypatch.delenv(env_name, raising=False)
    fake_module = _FakeRewriteModule()
    assert module._apply_type_rules_override(monkeypatch, fake_module) is None
    assert fake_module.resolve_prompt("common.type_rules") == "orig:common.type_rules"


# ---------------------------------------------------------------- P2-2 双态参数化与过滤


@pytest.mark.parametrize(
    ("env_value", "expected_modes"),
    [
        (None, ("off", "on")),
        ("both", ("off", "on")),
        ("off", ("off",)),
        ("on", ("on",)),
    ],
)
def test_strategy_probe_selected_arbitration_modes(
    monkeypatch: pytest.MonkeyPatch,
    env_value: str | None,
    expected_modes: tuple[str, ...],
) -> None:
    """P2-2：缺省 both（双态全跑）；off/on 为可选单态过滤器。"""
    if env_value is None:
        monkeypatch.delenv(strategy_probe.ARBITRATION_ENV, raising=False)
    else:
        monkeypatch.setenv(strategy_probe.ARBITRATION_ENV, env_value)
    assert strategy_probe._selected_arbitration_modes() == expected_modes


@pytest.mark.parametrize("bad_value", ["ON", "off ", "true", ""])
def test_strategy_probe_selected_arbitration_modes_rejects_unknown(
    monkeypatch: pytest.MonkeyPatch, bad_value: str
) -> None:
    """非法过滤器取值显式断言（防拼错静默双 skip 假绿）。"""
    monkeypatch.setenv(strategy_probe.ARBITRATION_ENV, bad_value)
    with pytest.raises(AssertionError):
        strategy_probe._selected_arbitration_modes()


def test_strategy_probe_real_model_parametrized_both_states() -> None:
    """P2-2 锁参数化行为：真模型探针按 arbitration_mode 参数化 off/on 两态。"""
    raw = getattr(
        strategy_probe.test_search_strategy_probe_real_model, "pytestmark", []
    )
    marks = raw if isinstance(raw, list) else [raw]
    parametrize_marks = [mark for mark in marks if mark.name == "parametrize"]
    assert len(parametrize_marks) == 1
    argnames, argvalues = parametrize_marks[0].args
    assert argnames == "arbitration_mode"
    assert list(argvalues) == ["off", "on"]


def test_probe_spec_explicit_mode_overrides_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_probe_spec(mode)` 显式态优先于 env（参数化逐态独立构造 spec）。"""
    from app.config_center.defaults import SPEC_CONFIG

    monkeypatch.delenv(strategy_probe.ARBITRATION_ENV, raising=False)
    assert strategy_probe._probe_spec("on")["fast"]["predicate_routing_enabled"] is True
    assert strategy_probe._probe_spec("off") is SPEC_CONFIG


# ---------------------------------------------------------------- P3-5 zoo 过滤器合法性


@pytest.mark.parametrize("value", ["off", "on", "both"])
def test_zoo_resolve_mode_filter_valid(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(zoo_probe.ARBITRATION_ENV, value)
    assert zoo_probe._resolve_mode_filter() == value


def test_zoo_resolve_mode_filter_default_both(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(zoo_probe.ARBITRATION_ENV, raising=False)
    assert zoo_probe._resolve_mode_filter() == "both"


@pytest.mark.parametrize("bad_value", ["ON", "both ", "true", ""])
def test_zoo_resolve_mode_filter_rejects_unknown(
    monkeypatch: pytest.MonkeyPatch, bad_value: str
) -> None:
    """P3-5：未知值（如 "ON"）显式断言，防静默双 skip 假绿。"""
    monkeypatch.setenv(zoo_probe.ARBITRATION_ENV, bad_value)
    with pytest.raises(AssertionError):
        zoo_probe._resolve_mode_filter()


# ---------------------------------------------------------------- P2-3 注入口消费链锁


@pytest.mark.parametrize(
    ("module", "env_name"),
    [
        (zoo_probe, "STATEMENT_ZOO_TYPE_RULES_FILE"),
        (strategy_probe, "STRATEGY_PROBE_TYPE_RULES_FILE"),
    ],
)
def test_type_rules_override_consumed_by_full_rewrite_render(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    module: Any,
    env_name: str,
) -> None:
    """P2-3：两探针注入口（monkeypatch `fast_rewrite.resolve_prompt`）→
    `_render_full_prompt` 渲染真消费标记串；模板含 `{{type_rules}}` 占位。
    未来重构改走别的入口/别的模块全局名时本用例会红。"""
    from app.agent.nodes import fast_rewrite as rewrite_module

    marker = f"INJECTED_TYPE_RULES_MARKER::{module.__name__}"
    rules_file = tmp_path / "old_type_rules.txt"
    rules_file.write_text(marker, encoding="utf-8")
    monkeypatch.setenv(env_name, str(rules_file))

    override_path = module._apply_type_rules_override(monkeypatch, rewrite_module)
    assert override_path == str(rules_file)
    assert "{{type_rules}}" in rewrite_module._load_full_rewrite_template()

    rendered = rewrite_module._render_full_prompt({"query": "测试查询"}, "zh")
    assert marker in rendered

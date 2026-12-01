"""unit 层：state errors[] → 安全诊断聚合投影（D4，api.md §2.5 errors 形状预备，零网络）。

归一规则（规格 D4 定案）：
- 轮内诊断条目两种形态映射——`{stage, reason}` → `code=reason`；
  `{code, detail}` → `code` + `detail.stage`；
- 白名单只透传 `code` / `stage` 两键：detail/url/source/kind/dropped 一律不出
  （deep_supplement.py 条目带完整 URL——防泄漏的关键面）；
- code 正则守卫 `^[a-z0-9_]{1,64}$`，不合置 `unknown`；
- 同 `(code, stage)` 聚合计数；上限 ≤50 项（超出截断，首现序）；无诊断不带键。
"""

from datetime import UTC, datetime

from app.schemas.turn import TurnDetail
from app.services.turn_diagnostics import (
    MAX_DIAGNOSTIC_ENTRIES,
    aggregate_diagnostics,
    rebuild_errors,
)


# ---- aggregate_diagnostics：归一规则 ----


def test_normalize_stage_reason_form():
    """形态一 `{stage, reason}` → `code=reason`（fuse_rerank/kb_search/fast_rewrite 等主形态）。"""
    assert aggregate_diagnostics([{"stage": "search", "reason": "rerank_fallback"}]) == [
        {"code": "rerank_fallback", "stage": "search", "count": 1}
    ]


def test_normalize_code_detail_form():
    """形态二 `{code, detail}` → `code` + `detail.stage`（kb_gate._gate_error 主形态）。"""
    entries = [
        {"code": "hitl_no_hit", "detail": {"stage": "plan", "subqueries": ["q1"]}}
    ]
    assert aggregate_diagnostics(entries) == [
        {"code": "hitl_no_hit", "stage": "plan", "count": 1}
    ]


def test_whitelist_two_keys_only():
    """白名单只透传 code/stage：source（含完整 URL）/detail/kind/dropped 一律不出。"""
    entries = [
        {
            "stage": "search",
            "reason": "source_failure",
            "source": {"url": "https://secret.example.com/page", "title": "泄漏面"},
            "kind": "web",
            "dropped": True,
        },
        {"code": "hitl_no_hit", "detail": {"stage": "plan", "secret_key": "x"}},
    ]
    for item in aggregate_diagnostics(entries):
        assert set(item) == {"code", "stage", "count"}
        assert "https://secret.example.com" not in str(item)
    aggregated = aggregate_diagnostics(entries)
    assert aggregated[0] == {"code": "source_failure", "stage": "search", "count": 1}
    assert aggregated[1] == {"code": "hitl_no_hit", "stage": "plan", "count": 1}


def test_code_regex_guard_to_unknown():
    """code 正则守卫 `^[a-z0-9_]{1,64}$`：大写/连字符/空/超 64 全部置 unknown。"""
    entries = [
        {"stage": "search", "reason": "URL-Rejected!"},
        {"stage": "search", "reason": ""},
        {"stage": "search", "reason": "x" * 65},
        {"stage": "plan", "reason": "x" * 64},  # 恰 64 合法
        {"code": "BadCode", "detail": {}},
    ]
    aggregated = aggregate_diagnostics(entries)
    # 三条非法 search 条目同 (unknown, search) 聚合为 count=3；大写 code（形态二）
    # 守卫置 unknown、detail 无 stage → stage=None
    assert aggregated == [
        {"code": "unknown", "stage": "search", "count": 3},
        {"code": "x" * 64, "stage": "plan", "count": 1},
        {"code": "unknown", "stage": None, "count": 1},
    ]


def test_missing_stage_becomes_null_key():
    """形态一缺 stage / 形态二 detail 无 stage → stage=None（键恒在，值可空）。"""
    aggregated = aggregate_diagnostics(
        [{"reason": "llm_call_failed"}, {"code": "hitl_no_hit", "detail": {}}]
    )
    assert aggregated == [
        {"code": "llm_call_failed", "stage": None, "count": 1},
        {"code": "hitl_no_hit", "stage": None, "count": 1},
    ]


def test_aggregate_counts_by_code_stage_pair():
    """同 (code, stage) 聚合计数；同 code 不同 stage 分条。"""
    entries = [
        {"stage": "search", "reason": "source_failure"},
        {"stage": "search", "reason": "source_failure"},
        {"stage": "read", "reason": "source_failure"},
        {"code": "hitl_no_hit", "detail": {"stage": "plan"}},
    ]
    assert aggregate_diagnostics(entries) == [
        {"code": "source_failure", "stage": "search", "count": 2},
        {"code": "source_failure", "stage": "read", "count": 1},
        {"code": "hitl_no_hit", "stage": "plan", "count": 1},
    ]


def test_cap_fifty_first_occurrence_order():
    """≤50 项截断（超出截断，按首现序保留前 50）。"""
    entries = [{"stage": "search", "reason": f"code_{i:03d}"} for i in range(60)]
    aggregated = aggregate_diagnostics(entries)
    assert len(aggregated) == MAX_DIAGNOSTIC_ENTRIES == 50
    assert aggregated[0]["code"] == "code_000"
    assert aggregated[-1]["code"] == "code_049"


def test_empty_and_malformed_inputs():
    """空/None/非 list/非 dict 条目 → 空聚合或跳过畸形条目（无诊断不带键的空态）。"""
    assert aggregate_diagnostics([]) == []
    assert aggregate_diagnostics(None) == []
    assert aggregate_diagnostics("not-a-list") == []
    # 缺 code/reason 的条目 → code 守卫置 unknown（不炸、不静默丢）
    assert aggregate_diagnostics([None, "junk", 42, {"stage": "s"}]) == [
        {"code": "unknown", "stage": "s", "count": 1}
    ]


# ---- rebuild_errors：REST 读侧防御性重建 ----


def test_rebuild_passthrough_valid_payload():
    diagnostics = [
        {"code": "source_failure", "stage": "search", "count": 3},
        {"code": "hitl_no_hit", "stage": None, "count": 1},
    ]
    assert rebuild_errors(diagnostics) == diagnostics


def test_rebuild_guards_payload():
    """重建面同样守卫：非法 code→unknown、count 非法剔除、白名单外键剔除。"""
    diagnostics = [
        {"code": "Bad Code!", "stage": "search", "count": 2},
        {"code": "ok_code", "stage": "read", "count": 0},  # count<1 剔除
        {"code": "ok_code2", "stage": "read", "count": "3"},  # count 非 int 剔除
        {"code": "ok_code3", "stage": "read", "count": 1, "url": "https://x"},
        "junk",
    ]
    assert rebuild_errors(diagnostics) == [
        {"code": "unknown", "stage": "search", "count": 2},
        {"code": "ok_code3", "stage": "read", "count": 1},
    ]


def test_rebuild_empty_and_malformed():
    assert rebuild_errors(None) == []
    assert rebuild_errors([]) == []
    assert rebuild_errors("junk") == []
    assert rebuild_errors({"not": "a list"}) == []


# ---- TurnDetail errors 可选键（键可省口径，serializer 弹 None）----


def _detail(**kw) -> TurnDetail:
    base = dict(
        turn_id="0f0e0d0c-0b0a-4949-8f8f-112233445566",
        thread_id="aaabbbcc-0011-4222-8333-445566778899",
        mode="fast",
        status="completed",
        query="测试问题",
        created_at=datetime(2026, 11, 30, tzinfo=UTC),
    )
    base.update(kw)
    return TurnDetail(**base)


def test_turn_detail_errors_key_omitted_when_none():
    dumped = _detail().model_dump()
    assert "errors" not in dumped, "无诊断轮 errors 键必须省略（不置 null/空数组）"


def test_turn_detail_errors_carries_entries():
    entries = [{"code": "rerank_fallback", "stage": "search", "count": 1}]
    dumped = _detail(errors=entries).model_dump()
    assert dumped["errors"] == entries

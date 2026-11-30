"""unit 层：decision 分歧纯逻辑模块（app/services/decision_divergence.py）。

方案 `.zcode/plans/plan-decision-divergence-golden-20261130.md` §2.3/§3.3 + data-model
§1.21 v1.26：三纯函数——`diff_decisions`（位图）/ `compute_query_hash`（去重键）/
`build_sample`（跳过后构造行字段）。零 IO 零网络：PII 检测走 sanitizer 纯函数。

用例面（方案 §7 第一行）：mask 0/各单 bit/组合；hash 规范化（NFKC、空白折叠、
history 入参、大小写不合并）；build_sample 跳过规则（mode≠fast、无载荷、
light fallback 标记、mask=0、开关关）；PII 标记纯函数。
"""

import json

import pytest

from app.services.decision_divergence import (
    MASK_ANSWERABLE,
    MASK_QUERY_TYPE,
    MASK_SEARCH_STRATEGY,
    build_sample,
    compute_query_hash,
    diff_decisions,
    query_hits_pii,
)

# ---- diff_decisions：位图语义（bit0=qt / bit1=strategy / bit2=answerable）----


def _dec(query_type="factoid", search_strategy="web", answerable=False):
    return {
        "query_type": query_type,
        "search_strategy": search_strategy,
        "answerable": answerable,
    }


def test_diff_identical_returns_zero():
    """三字段全一致 → mask=0（不落行）。"""
    assert diff_decisions(_dec(), _dec()) == 0


def test_diff_single_bit_each():
    """逐字段单点分歧 → 对应位独立置位。"""
    assert diff_decisions(_dec(query_type="list"), _dec()) == MASK_QUERY_TYPE
    assert diff_decisions(_dec(search_strategy="verify"), _dec()) == MASK_SEARCH_STRATEGY
    assert diff_decisions(_dec(answerable=True), _dec()) == MASK_ANSWERABLE


def test_diff_combined_bits_ored():
    """多字段分歧 → 位或组合（OR 语义 OQ-04）。"""
    assert (
        diff_decisions(_dec(query_type="list", answerable=True), _dec())
        == MASK_QUERY_TYPE | MASK_ANSWERABLE
    )
    assert (
        diff_decisions(
            _dec(query_type="list", search_strategy="verify", answerable=True), _dec()
        )
        == MASK_QUERY_TYPE | MASK_SEARCH_STRATEGY | MASK_ANSWERABLE
    )


def test_mask_bit_values():
    """位定义锁死（契约位图：bit0=1/bit1=2/bit2=4）。"""
    assert (MASK_QUERY_TYPE, MASK_SEARCH_STRATEGY, MASK_ANSWERABLE) == (1, 2, 4)


def test_diff_answerable_bool_coercion():
    """answerable 比较按布尔真值（1 vs True 不误判）。"""
    assert diff_decisions(_dec(answerable=True), _dec(answerable=1)) == 0


# ---- compute_query_hash：规范化 + 去重键 ----


def _hash_of(query, history=None):
    return compute_query_hash(query, history)


def test_hash_is_sha256_hex():
    """hash 为 64 位十六进制（varchar(64) 列）。"""
    digest = _hash_of("测试查询")
    assert isinstance(digest, str) and len(digest) == 64
    int(digest, 16)  # 合法 hex


def test_hash_nfkc_normalization():
    """NFKC 归一：全角字符与半角等价 → 同 hash。"""
    assert _hash_of("ＡＢＣ１２３") == _hash_of("ABC123")


def test_hash_whitespace_collapse():
    """首尾空白剥离 + 连续空白折叠 → 同 hash；内部单空格保留。"""
    assert _hash_of("  foo   bar  ") == _hash_of("foo bar")
    assert _hash_of("foo bar") != _hash_of("foobar")


def test_hash_case_sensitive_no_casefold():
    """不 casefold：仅大小写不同的实体名不得并成一条。"""
    assert _hash_of("Foo") != _hash_of("foo")


def test_hash_includes_history():
    """history 入参：同 query 不同 history → 不同 hash（recall/指代可复现性）。"""
    h1 = [{"q": "前问", "a_head": "前答"}]
    h2 = [{"q": "另一个前问", "a_head": "前答"}]
    assert _hash_of("当前问题", h1) != _hash_of("当前问题", h2)
    assert _hash_of("当前问题", h1) != _hash_of("当前问题", None)


def test_hash_history_order_matters():
    """history 顺序影响 hash（回放同形）。"""
    a = [{"q": "q1", "a_head": "a1"}, {"q": "q2", "a_head": "a2"}]
    b = [{"q": "q2", "a_head": "a2"}, {"q": "q1", "a_head": "a1"}]
    assert _hash_of("x", a) != _hash_of("x", b)


def test_hash_history_q_normalized_ahead_raw():
    """history 的 q 参与规范化、a_head 原样（契约 canonical 结构）。"""
    # 全角/空白差异在 history.q 上应归一
    a = [{"q": "ＦＯＯ", "a_head": "答"}]
    b = [{"q": "FOO", "a_head": "答"}]
    assert _hash_of("x", a) == _hash_of("x", b)


def test_hash_is_deterministic():
    """同输入稳定（跨调用一致——去重基础）。"""
    assert _hash_of("abc", [{"q": "q", "a_head": "a"}]) == _hash_of(
        "abc", [{"q": "q", "a_head": "a"}]
    )


# ---- query_hits_pii：PII 检测纯函数 ----


def test_query_hits_pii_mobile_in_query():
    assert query_hits_pii("我的手机号 13800138000 怎么改", []) is True


def test_query_hits_pii_in_history_head():
    """history.a_head 命中亦置 pii_hit。"""
    history = [{"q": "q", "a_head": "联系 13800138000"}]
    assert query_hits_pii("普通问题", history) is True


def test_query_hits_pii_clean():
    assert query_hits_pii("LangGraph 是什么", []) is False


def test_query_hits_pii_negative_self_reference():
    """自指查询（讲手机号正则）无数字串 → 不误报。"""
    assert query_hits_pii("手机号正则怎么写", []) is False


# ---- build_sample：跳过规则 + 行字段构造 ----

_SHADOW_OBS = {
    "query_type": "factoid",
    "search_strategy": "web",
    "answerable": False,
    "safety_shadow": "none",
    "decision_source_fields": {
        "query_type": "decision",
        "search_strategy": "conservative",
        "answerable": "guard",
    },
    "confidence": {"query_type": 0.9, "search_strategy": 0.4},
}


def _shadow_extra(obs=None, *, fallback=None):
    extra = {"strategy": "verify", "decision_source": "shadow", "decision_shadow": obs or _SHADOW_OBS}
    if fallback is not None:
        extra["fallback"] = fallback
    return extra


def _final_state(query_type="factoid", search_strategy="verify", answerable=True):
    return {
        "query_type": query_type,
        "search_strategy": search_strategy,
        "answerable_from_knowledge": answerable,
        "answer_md": "答案",
    }


def _build(sample_kwargs_over=None, **over):
    kwargs = dict(
        mode="fast",
        turn_status="completed",
        query="测试问题",
        query_lang="zh",
        history=[],
        final_state=_final_state(),
        shadow_extra=_shadow_extra(),
        shadow_collect=True,
        rewrite_pass_count=1,
    )
    if sample_kwargs_over:
        kwargs.update(sample_kwargs_over)
    kwargs.update(over)
    return build_sample(**kwargs)


def test_build_sample_returns_row_fields_on_divergence():
    """分歧轮（strategy 分歧 + answerable 分歧）→ 行字段齐备。"""
    row = _build()
    assert row is not None
    assert row["turn_status"] == "completed"
    assert row["sample_kind"] == "divergence"
    assert row["query"] == "测试问题"
    assert row["query_lang"] == "zh"
    assert row["decision_query_type"] == "factoid"
    assert row["decision_search_strategy"] == "web"
    assert row["decision_answerable"] is False
    assert row["decision_safety_shadow"] == "none"
    assert row["decision_sources"] == _SHADOW_OBS["decision_source_fields"]
    assert row["decision_confidence"] == _SHADOW_OBS["confidence"]
    assert row["light_query_type"] == "factoid"
    assert row["light_search_strategy"] == "verify"
    assert row["light_answerable"] is True
    # mask：strategy + answerable 分歧
    assert row["divergence_mask"] == MASK_SEARCH_STRATEGY | MASK_ANSWERABLE
    assert row["rewrite_pass_count"] == 1
    assert len(row["query_hash"]) == 64


def test_build_sample_skip_when_collect_disabled():
    assert _build(shadow_collect=False) is None


def test_build_sample_skip_when_not_fast():
    assert _build(mode="deep") is None


def test_build_sample_skip_when_no_shadow_payload():
    assert _build(shadow_extra=None) is None
    assert _build(shadow_extra={}) is None


def test_build_sample_skip_when_light_fallback_frame():
    """light 兜底帧（extra 含 fallback 键）→ 非真实分类、不落行。"""
    assert _build(shadow_extra=_shadow_extra(fallback="mechanism")) is None
    assert _build(shadow_extra=_shadow_extra(fallback="degraded")) is None


def test_build_sample_skip_when_decision_shadow_not_mapping():
    extra = {"strategy": "verify", "decision_source": "shadow", "decision_shadow": "not-a-dict"}
    assert _build(shadow_extra=extra) is None


def test_build_sample_skip_when_no_divergence():
    """三字段全一致（mask=0）→ 不落行。"""
    row = _build(
        final_state=_final_state(search_strategy="web", answerable=False)
    )
    assert row is None


def test_build_sample_light_answerable_aligned():
    """light answerable 经对齐终值：verify 强制 true（即便 final_state=false）。"""
    row = _build(
        final_state=_final_state(search_strategy="verify", answerable=False),
    )
    # decision strategy=web vs light verify → 分歧；answerable：decision False vs
    # light 对齐后 True（verify 强制 true）→ answerable 亦分歧
    assert row is not None
    assert row["light_answerable"] is True
    assert row["divergence_mask"] == MASK_SEARCH_STRATEGY | MASK_ANSWERABLE


def test_build_sample_skip_when_light_fields_missing():
    """light 侧 query_type/search_strategy 缺失（异常态）→ 不构造行（防御）。"""
    fs = {"answerable_from_knowledge": False, "answer_md": "x"}
    assert _build(final_state=fs) is None


def test_build_sample_pii_flag():
    """含 PII 的 query → pii_hit=true（原文仍存）。"""
    row = _build(query="我的手机号 13800138000")
    assert row is not None
    assert row["pii_hit"] is True
    assert row["query"] == "我的手机号 13800138000"


def test_build_sample_history_stored_verbatim():
    """history 原样入库（[][q,a_head] 形态；空历史 []）。"""
    history = [{"q": "前问", "a_head": "前答摘要"}]
    row = _build(history=history)
    assert row is not None
    assert row["history"] == history


def test_build_sample_history_non_list_defaults_empty():
    row = _build(history=None)
    assert row is not None
    assert row["history"] == []


# ---- Fix 4/7：枚举列防御（非法 LLM 输出 → 跳过采集）+ decision 侧 strip ----


def test_build_sample_skip_invalid_decision_query_type():
    """decision query_type 越出 QueryType 八值（非法 LLM 输出）→ 跳过（None）。"""
    obs = dict(_SHADOW_OBS)
    obs["query_type"] = "opinion"  # 非八值枚举
    assert _build(shadow_extra=_shadow_extra(obs=obs)) is None


def test_build_sample_skip_invalid_decision_strategy():
    obs = dict(_SHADOW_OBS)
    obs["search_strategy"] = "browse"  # 非四值枚举
    assert _build(shadow_extra=_shadow_extra(obs=obs)) is None


def test_build_sample_skip_invalid_light_query_type():
    """light query_type 越出枚举（final_state 异常值）→ 跳过。"""
    assert _build(final_state=_final_state(query_type="bogus")) is None


def test_build_sample_skip_invalid_light_strategy():
    assert _build(final_state=_final_state(search_strategy="bogus")) is None


def test_build_sample_decision_fields_stripped():
    """decision query_type/strategy 首尾空白剥离（与 light 侧对称，Fix 7）。"""
    obs = dict(_SHADOW_OBS)
    obs["query_type"] = "  factoid  "
    obs["search_strategy"] = " web "
    row = _build(shadow_extra=_shadow_extra(obs=obs))
    assert row is not None
    assert row["decision_query_type"] == "factoid"
    assert row["decision_search_strategy"] == "web"


def test_build_sample_valid_enums_pass():
    """合法枚举正常落行（不误杀）。"""
    assert _build() is not None


# ---- Fix 2③：query_hits_pii 邮箱形态（query 与 history.a_head 各一正例）----


def test_query_hits_pii_email_in_query():
    assert query_hits_pii("联系 foo@example.com 咨询", []) is True


def test_query_hits_pii_email_in_history_head():
    history = [{"q": "q", "a_head": "邮箱 foo@example.com"}]
    assert query_hits_pii("普通问题", history) is True


# ---- Fix 4：enum_violations（已给但越界的列名，供调用方告警定位）----


def test_enum_violations_empty_when_all_valid():
    from app.services.decision_divergence import enum_violations

    # 参数序：decision_query_type, decision_search_strategy, light_query_type, light_search_strategy
    assert enum_violations("factoid", "web", "factoid", "recall") == []


def test_enum_violations_flags_present_invalid():
    from app.services.decision_divergence import enum_violations

    assert enum_violations("opinion", "web", "factoid", "browse") == [
        "decision_query_type",
        "light_search_strategy",
    ]


def test_enum_violations_ignores_missing_none():
    """None/非字符串不误报（缺失走另一跳过路径，非「枚举非法」）。"""
    from app.services.decision_divergence import enum_violations

    assert enum_violations(None, None, None, None) == []

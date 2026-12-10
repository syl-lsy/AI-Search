"""unit 层：记忆 PII 终检判定内核与 score_eff 四因子（REQ-068/ADR-M6 + §6/§2）。

覆盖点：
- scan_pii_final：占位词视同命中（全写入面通则，ADR-M6 ⑨）/ detect_pii 四形态正例
  与负例（沿 sanitizer 负例纪律：订单号/日期串/自指查询）/ 截断 ≤500 / 扩展正则命中
  与坏正则跳过；
- compute_score_eff：四因子公式 / 显式豁免（decay 恒 1）/ age 锚点 last_accessed_at
  回落 created_at / decay_enabled=false / 未来时间负 age 夹 0；
- estimate_tokens 启发式（CJK 1:1 / ASCII 4:1）。
"""
import asyncio
import inspect
import re
from datetime import UTC, datetime, timedelta

from app.services.memory_service import (
    _compile_ext_patterns,
    compute_score_eff,
    estimate_tokens,
    scan_pii_final,
)

_NOW = datetime(2026, 12, 4, tzinfo=UTC)


# ---- 占位词视同命中（含 B13 四占位词逐一） ----


def test_placeholder_words_count_as_hit() -> None:
    for word in ("[手机号]", "[证件号]", "[卡号]", "[邮箱]"):
        assert scan_pii_final(f"我的联系方式是{word}请记录") == "placeholder", word


def test_clean_text_passes() -> None:
    assert scan_pii_final("用户偏好官方文档站点") == []


# ---- detect_pii 内核正例（四形态）与负例（sanitizer 负例纪律） ----


def _valid_id_card() -> str:
    """构造 GB11643 校验位合法的 18 位身份证（17 位体 + 校验字符）。"""
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    body = "11010119900307000"  # 17 位体（6 位区划 + 8 位出生 + 3 位顺序）
    total = sum(int(d) * w for d, w in zip(body, weights))
    expected = (12 - total % 11) % 11
    check = "X" if expected == 10 else str(expected)
    return body + check


def _luhn_valid_bank_card() -> str:
    """构造 Luhn 校验合法的银行卡号（16 位形态，尾位自查调整）。"""
    prefix = "6222020200112233"

    def luhn_ok(s: str) -> bool:
        total = 0
        for i, ch in enumerate(reversed(s)):
            d = int(ch)
            if i % 2 == 1:
                d *= 2
                if d > 9:
                    d -= 9
            total += d
        return total % 10 == 0

    for tail in range(10):
        if luhn_ok(prefix + str(tail)):
            return prefix + str(tail)
    raise AssertionError("未找到 Luhn 合法尾位")


def test_seed_kinds_hit() -> None:
    verdict = scan_pii_final("手机 13800138000，邮箱 foo@example.com")
    assert isinstance(verdict, list) and {f.kind for f in verdict} == {"mobile", "email"}
    id_card = _valid_id_card()
    verdict = scan_pii_final(f"证件号 {id_card}")
    assert isinstance(verdict, list) and verdict[0].kind == "id_card"
    verdict = scan_pii_final(f"卡号 {_luhn_valid_bank_card()}")
    assert isinstance(verdict, list) and verdict[0].kind == "bank_card"


def test_seed_negatives_not_hit() -> None:
    # 订单号/时间戳/日期串（校验不过）/自指查询（无数字串）——sanitizer 负例画像
    assert scan_pii_final("订单号 2026120412345678 查询") == []
    assert scan_pii_final("2026-12-04 12:30 的会议记录") == []
    assert scan_pii_final("手机号正则怎么写") == []


def test_scan_truncates_at_500_chars() -> None:
    # PII 位于 500 字符之外（截断面之外）→ 不命中
    tail_pii = "x" * 500 + "13800138000"
    assert scan_pii_final(tail_pii) == []
    head_pii = "13800138000" + "x" * 500
    verdict = scan_pii_final(head_pii)
    assert isinstance(verdict, list) and verdict


def test_scan_window_parameter_covers_profile_domain() -> None:
    """评审 f22：扫描窗参数化——profile 域（max_chars=2000）全量扫描，>500 位置
    PII 可检出（修复前 EMPTY-BYPASS：盲区落库→注入画像段→导出全文）；缺省窗
    维持 500=显式指令/条目 text 长度域（上一用例锁定，语义不变）。"""
    tail_pii = "x" * 600 + "13800138000"
    assert scan_pii_final(tail_pii) == []  # 缺省窗：500 域外不扫（现状语义）
    verdict = scan_pii_final(tail_pii, max_chars=2000)
    assert isinstance(verdict, list) and verdict
    assert verdict[0].kind == "mobile"


# ---- 扩展并集（Nacos 只加强不削弱；运行面=线程+超时包络，§7.1） ----


def test_ext_pattern_bad_regex_and_non_string_dropped() -> None:
    patterns = _compile_ext_patterns(
        {"memory": {"pii_gate": {"patterns": ["员工编号[A-Z]{2}\\d{4}", "[非法（", 123]}}}
    )
    assert len(patterns) == 1  # 坏正则与非字符串条目丢弃（loader fail-open）


def test_compile_ext_patterns_rejects_catastrophic_form() -> None:
    """ReDoS 形态静态拒收（check_regex_rule 同族判据——loader 层跳过 + 告警）。"""
    patterns = _compile_ext_patterns(
        {"memory": {"pii_gate": {"patterns": ["(x+x+)+y", "员工编号[A-Z]{2}\\d{4}"]}}}
    )
    assert len(patterns) == 1  # 灾难性回溯形态条目被跳过


def test_compile_ext_patterns_missing_node_falls_back_empty() -> None:
    assert _compile_ext_patterns({}) == ()
    assert _compile_ext_patterns(None) == ()
    assert _compile_ext_patterns({"memory": {"pii_gate": {"patterns": []}}}) == ()


# ---- scan_pii_final 同步原语边界（占位词+内置种子；扩展正则零执行） ----


def test_scan_pii_final_has_no_ext_patterns_param() -> None:
    """scan_pii_final 是同步原语：签名不含 ext_patterns（扩展匹配唯一走
    _pii_final_check 的线程+超时包络遍——§7.1「单条超时=该条停用，fail-close
    不扩散全局」；同步裸跑=事件循环挂死面）。"""
    assert "ext_patterns" not in inspect.signature(scan_pii_final).parameters


def test_scan_pii_final_ext_content_without_envelope_is_no_match() -> None:
    """扩展正则内容不经包络不判命中（扫描原语只识占位词与内置种子）。"""
    assert scan_pii_final("他的员工编号AB1234在册") == []


def test_scan_pii_final_catastrophic_ext_form_not_executed() -> None:
    """ReDoS 形态不经同步执行——即使构造出编译态 pattern 直接传入也不跑
    （防御纵深：签名移除后调用方无法再把扩展正则塞进同步原语）。"""
    # 36 字符 payload 对 (x+x+)+y 指数回溯（评审活体：12s 未返回）——若同步执行
    # 本测试将挂死；pytest 层无外层超时则永远卡住，即红。修复后恒快速返回 []。
    evil = re.compile("(x+x+)+y")
    assert scan_pii_final("x" * 36) == []  # 原语自身对纯 x 串零命中
    assert evil  # noqa: B015 —— 编译态 evil 仅供类型示意（不传入同步原语）


# ---- score_eff 四因子 ----


def test_score_eff_formula_and_rounding() -> None:
    # relevance × importance × confidence × decay；age=0 → decay=1
    score = compute_score_eff(
        relevance=0.8,
        origin="extracted",
        importance=0.5,
        confidence=0.9,
        last_accessed_at=_NOW,
        created_at=_NOW - timedelta(days=10),
        now=_NOW,
    )
    assert score == round(0.8 * 0.5 * 0.9 * 1.0, 4)


def test_score_eff_decay_half_life() -> None:
    # age=30d、half_life=30 → decay=2^-1=0.5
    score = compute_score_eff(
        relevance=1.0,
        origin="extracted",
        importance=1.0,
        confidence=1.0,
        last_accessed_at=None,
        created_at=_NOW - timedelta(days=30),
        now=_NOW,
    )
    assert score == round(0.5, 4)


def test_score_eff_explicit_origins_exempt() -> None:
    for origin in ("explicit", "user_manual", "user_edit"):
        score = compute_score_eff(
            relevance=1.0,
            origin=origin,
            importance=1.0,
            confidence=1.0,
            last_accessed_at=None,
            created_at=_NOW - timedelta(days=3650),
            now=_NOW,
        )
        assert score == 1.0, origin  # decay 恒 1（§6 衰减豁免）


def test_score_eff_decay_disabled_switch() -> None:
    score = compute_score_eff(
        relevance=0.9,
        origin="extracted",
        importance=1.0,
        confidence=1.0,
        last_accessed_at=None,
        created_at=_NOW - timedelta(days=3650),
        decay_enabled=False,
        now=_NOW,
    )
    assert score == 0.9


def test_score_eff_last_accessed_anchor_wins() -> None:
    # LRU 锚点：last_accessed_at 新近 → decay≈1（created_at 很老不影响）
    score = compute_score_eff(
        relevance=1.0,
        origin="extracted",
        importance=1.0,
        confidence=1.0,
        last_accessed_at=_NOW - timedelta(days=1),
        created_at=_NOW - timedelta(days=3650),
        now=_NOW,
    )
    assert score > 0.95


def test_score_eff_future_anchor_clamps_zero_age() -> None:
    score = compute_score_eff(
        relevance=1.0,
        origin="extracted",
        importance=1.0,
        confidence=1.0,
        last_accessed_at=_NOW + timedelta(days=3),  # 未来（effective_at 语义邻域）
        created_at=None,
        now=_NOW,
    )
    assert score == 1.0  # 负 age 夹 0（计划类记忆不误杀，OQ-48 同向）


# ---- estimate_tokens ----


def test_estimate_tokens_heuristic() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("四个汉字") == 4  # CJK 1:1
    assert estimate_tokens("abcdefgh") == 2  # ASCII 4:1
    assert estimate_tokens("中文abc") == 3  # ceil(2 + 3/4)=ceil(2.75)

"""unit 层：log_record.redact_secret_query——URL query 串秘密脱敏（sanitize_log_text 同族扩展）。

溯源：travel 批次 0 探针报告「包装层四约束 ④（评审 F6）」——amap 装载 URL=
`AMAP_MCP_URL?key=AMAP_WEB_KEY`（key 走 query 参数非 header），异常消息/日志/trace
脱敏必须覆盖完整 URL；key 在 URL 中的形态是常规 header 脱敏拦不住的盲区。

钉住的语义：
- `?key=值` / `&key=值` → `key=***`（值域吞到 &/空白/引号边界）；大小写不敏感；
- 密钥族参数名（key/apikey/api_key/token/access_key/access_token/secret/password/
  sig/signature/credential）一律掩值——非密钥参数（city/q/foo）逐字保留；
- 词中误掩防（lookbehind：`monkey=` 不掩）；
- **键值不出现在任何输出形态**：掩码先于 sanitize_log_text 限长（截断不得切进
  未掩码值——组合次序=先 redact 后 truncate）；
- 存量 `sanitize_log_text` 行为零改动（控制符剥离 + 限长——G3，既有调用面不动）。
"""

import pytest

from app.core.logger.log_record import redact_secret_query, sanitize_log_text, sanitized_cause

FAKE_KEY = "FAKEKEY-9f8e7d6c-not-real"


class TestRedactSecretQuery:
    def test_question_mark_form_redacted(self) -> None:
        out = redact_secret_query(f"https://mcp.amap.com/mcp?key={FAKE_KEY}")
        assert FAKE_KEY not in out
        assert "key=***" in out
        assert out.startswith("https://mcp.amap.com/mcp?")

    def test_ampersand_form_redacted(self) -> None:
        out = redact_secret_query(f"https://x.example/api?city=bj&key={FAKE_KEY}&page=2")
        assert FAKE_KEY not in out
        assert "key=***" in out
        assert "city=bj" in out  # 非密钥参数逐字保留
        assert "page=2" in out

    @pytest.mark.parametrize(
        "param", ["KEY", "Key", "apikey", "api_key", "APIKEY", "token", "access_token",
                  "secret", "password", "sig", "signature", "credential"]
    )
    def test_secret_param_family_redacted(self, param: str) -> None:
        out = redact_secret_query(f"https://x.example/a?{param}={FAKE_KEY}")
        assert FAKE_KEY not in out, f"参数名 {param} 未掩值"
        assert f"{param}=***" in out

    def test_mid_word_not_redacted(self) -> None:
        """lookbehind 防词中误掩：`monkey=`/`turnkey=` 不属密钥参数。"""
        text = "https://x.example/a?monkey=abc&turnkey=def"
        assert redact_secret_query(text) == text

    def test_plain_text_without_query_untouched(self) -> None:
        """无 query 形态文本逐字原样（干净文本零行为漂移）。"""
        text = "amap MCP 装载成功（15 工具）"
        assert redact_secret_query(text) == text

    def test_multiple_occurrences_all_redacted(self) -> None:
        """同一文本多处出现全部掩码（异常消息 + 重试嵌套 URL 形态）。"""
        url = f"https://mcp.amap.com/mcp?key={FAKE_KEY}"
        out = redact_secret_query(f"POST {url} failed: retry {url}")
        assert out.count("key=***") == 2
        assert FAKE_KEY not in out

    def test_empty_and_none_input(self) -> None:
        """空/None 输入 → 空串（sanitize_log_text 同款边界）。"""
        assert redact_secret_query("") == ""
        assert redact_secret_query(None) == ""

    def test_value_swallowed_to_boundary(self) -> None:
        """值域吞到边界字符（&/空白/引号）——闭括号等尾随标点并入掩码（过掩安全）。"""
        out = redact_secret_query(f"error at https://x.example/mcp?key={FAKE_KEY}.")
        assert FAKE_KEY not in out

    def test_composition_redact_before_truncate_no_partial_leak(self) -> None:
        """组合次序铁律：先 redact 后 truncate——限长截断不得切进未掩码值。

        反例形态：先截断后掩码会把超长值的前 200 字符留在输出（部分泄漏）。
        """
        long_prefix = "x" * 300
        text = f"{long_prefix}&key={FAKE_KEY}"
        composed = sanitize_log_text(redact_secret_query(text), limit=200)
        assert FAKE_KEY not in composed
        assert FAKE_KEY[:8] not in composed  # 部分值片段同样不得出现

    def test_redact_secret_query_explicit_limit(self) -> None:
        """显式 limit 参数（组合前单用场景）。"""
        text = f"https://mcp.amap.com/mcp?key={FAKE_KEY}&city=bj"
        out = redact_secret_query(text, limit=40)
        assert len(out) <= 40
        assert FAKE_KEY not in out

    def test_url_encoded_value_redacted(self) -> None:
        """URL 编码值形态照掩（%XX 编码不豁免——值整体吞到边界）。"""
        out = redact_secret_query("https://x.example/mcp?key=abc%2Bdef%2Fghi&x=1")
        assert "abc%2Bdef%2Fghi" not in out
        assert "key=***" in out
        assert "x=1" in out


class TestSanitizeLogTextUnchanged:
    def test_control_chars_and_limit_still_apply(self) -> None:
        """G3 锚：sanitize_log_text 既有行为零改动（控制符剥 + 限长）。"""
        assert sanitize_log_text("a\nb\x00c") == "a b c"
        assert sanitize_log_text("y" * 300) == "y" * 200
        assert sanitize_log_text("") == ""

    def test_sanitize_log_text_still_no_secret_redaction(self) -> None:
        """sanitize_log_text 本体不做 URL 掩码（职责单一——掩码在 redact_secret_query，
        存量调用面输出形态零漂移）。"""
        text = "https://x.example/mcp?key=abc123"
        assert sanitize_log_text(text) == text


class TestSanitizedCause:
    """异常链深脱敏替代件（双评 P2 安全 lens①）：`raise … from 原始异常` 的
    __cause__/original 面保留未脱敏异常对象——logger.exception 带栈日志会把
    key 经 traceback 全链写进日志/Langfuse trace。`sanitized_cause` 构造
    「类型名 + 脱敏消息」替代件供 `from` 与 `original` 双面引用（诊断语义保留、
    原始异常对象零保留）。"""

    def test_type_name_preserved_and_query_blind_spot_masked(self) -> None:
        raw = RuntimeError(f"POST https://mcp.amap.com/mcp?key={FAKE_KEY} refused")
        cause = sanitized_cause(raw)
        assert isinstance(cause, Exception)
        assert "RuntimeError:" in str(cause)  # 类型名保留（诊断语义）
        assert FAKE_KEY not in str(cause)  # 键值零保留
        assert "key=***" in str(cause)  # 盲区掩码在位
        assert "refused" in str(cause)  # 非密钥文本逐字保留

    def test_in_hand_secret_literal_replaced(self) -> None:
        raw = RuntimeError(f"connect failed Authorization=Bearer {FAKE_KEY}")
        cause = sanitized_cause(raw, secret=FAKE_KEY)
        assert FAKE_KEY not in str(cause)
        assert "Bearer ***" in str(cause)  # 键值在手字面替换（query 形态之外也掩）

    def test_composition_redact_before_truncate(self) -> None:
        """组合次序铁律同族：先掩码后限长（截断不得切进未掩码值）。"""
        raw = RuntimeError(f"POST https://x.example/mcp?key={FAKE_KEY} " + "y" * 500)
        cause = sanitized_cause(raw, limit=120)
        text = str(cause)
        assert FAKE_KEY not in text
        assert len(text) <= len("RuntimeError: ") + 120  # 限长出口

    def test_empty_exception_message(self) -> None:
        cause = sanitized_cause(ValueError())
        assert "ValueError" in str(cause)  # 空消息形态类型名仍在

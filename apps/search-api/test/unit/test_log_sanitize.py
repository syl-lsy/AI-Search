"""unit：日志面净化小工具 sanitize_log_text（app/core/logger/log_record.py，M7 终审
finding #13 清偿——P3）。

契约锚点（docs/m7-final-review-findings-20261224.md #13）：kind 与 stderr/异常摘要
（LLM/沙箱脚本可控，可含换行与控制符）直接拼进 AgentLog/WARN 文本可伪造运维日志行
（内部诊断面，零用户回显）——拼日志前剥控制符 + 限长，压成单行截断。

边界（finding 原文「只治日志不治产物」）：本工具只服务日志文本面——产物文件名净化
归 file_gen_collect.sanitize_file_gen_summary、回喂包裹归 external_content/neutralize
（各自域单一事实源，本工具不替代）。
"""

import pytest

from app.core.logger import sanitize_log_text


def test_control_chars_replaced_with_space_single_line() -> None:
    """换行/回车/制表/Cc 区控制字符一律替换空格——落日志恒单行（防伪造日志行）。"""
    assert sanitize_log_text("line1\nline2") == "line1 line2"
    assert sanitize_log_text("a\r\nb") == "a  b"
    assert sanitize_log_text("a\tb") == "a b"
    assert "\n" not in sanitize_log_text("x\ny\rz\x00w\x1b[31mred")
    assert sanitize_log_text("x\x1b[31mred") == "x [31mred"


def test_del_and_c1_range_stripped() -> None:
    """DEL（\\x7f）与 C1 区（\\x80-\\x9f，Unicode Cc 余部）同域剥除。"""
    cleaned = sanitize_log_text("a\x7fb\x85c\u009dd")
    assert cleaned == "a b c d"


def test_truncates_to_limit() -> None:
    """限长截断：超 limit 尾段丢弃（硬截断，无省略号标记——沿节点 [:200] 旧形态）。"""
    assert sanitize_log_text("a" * 300, limit=200) == "a" * 200
    assert sanitize_log_text("ab", limit=1) == "a"


def test_clean_short_text_byte_for_byte() -> None:
    """干净短文本逐字节原样（存量日志面零行为漂移——总闸开=现状逐字节的日志侧基础）。"""
    assert sanitize_log_text("file_gen 尝试失败（script_error）") == (
        "file_gen 尝试失败（script_error）"
    )
    assert sanitize_log_text("") == ""


def test_none_and_non_str_inputs_coerced() -> None:
    """None/非字符串入参 str() 收敛（异常对象/数值防御——调用面统一传 str(exc) 但
    工具自身不炸）。"""
    assert sanitize_log_text(None) == ""
    assert sanitize_log_text(0) == ""
    assert sanitize_log_text(123, limit=10) == "123"


def test_default_limit_is_200() -> None:
    """缺省 limit=200（沿 fast_file_gen._FEEDBACK_MAX_CHARS 日志面既有 [:200] 口径）。"""
    assert len(sanitize_log_text("x" * 500)) == 200


@pytest.mark.parametrize("raw", ["ok", "Multi-line\njoined", "\t\tindented"])
def test_never_contains_control_chars(raw: str) -> None:
    cleaned = sanitize_log_text(raw, limit=1000)
    assert all(not (ord(ch) < 32 or ord(ch) == 127) for ch in cleaned)

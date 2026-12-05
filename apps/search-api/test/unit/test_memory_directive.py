"""MemoryDirective schema 单测（M5 批次 2b——显式「记住…」载体形态，红先行）。

契约锚：memory-api.md §3.1——`memory_directive` 可空（null，绝大多数轮次）；action
P0 只有 "save"；category 缺省 fact；text ≤500 字符（超长该字段作废并 WARN，不影响
query 改写主输出）。字符串兼容 = 灰度安全（Nacos 运行态旧提示词 v1.57 期字符串形态
+ 新代码 = 指令仍承接——沿 search_strategy v1.20 缺省灰度先例）。
"""

import pytest
from pydantic import ValidationError

from app.agent.state import MemoryDirective, coerce_memory_directive


class TestObjectForm:
    def test_full_object(self) -> None:
        d = MemoryDirective.model_validate(
            {"action": "save", "text": "用户主力技术栈是 Vue3 + FastAPI", "category": "fact"}
        )
        assert d.action == "save"
        assert d.text == "用户主力技术栈是 Vue3 + FastAPI"
        assert d.category == "fact"

    def test_defaults(self) -> None:
        """action 缺省 save、category 缺省 fact（契约逐字）。"""
        d = MemoryDirective.model_validate({"text": "偏好官方文档源"})
        assert d.action == "save"
        assert d.category == "fact"

    def test_category_seven_values(self) -> None:
        for category in ("style", "source", "language", "region", "interest", "fact", "other"):
            assert MemoryDirective.model_validate(
                {"text": "x", "category": category}
            ).category == category

    def test_invalid_category_rejected(self) -> None:
        with pytest.raises(ValidationError):
            MemoryDirective.model_validate({"text": "x", "category": "finance"})

    def test_empty_text_rejected(self) -> None:
        with pytest.raises(ValidationError):
            MemoryDirective.model_validate({"text": ""})

    def test_blank_text_rejected(self) -> None:
        with pytest.raises(ValidationError):
            MemoryDirective.model_validate({"text": "   "})

    def test_over_500_text_accepted_at_schema(self) -> None:
        """P1①（双评审修复轮，红翻绿改档）：schema 面不设 500 上限——超长指令由
        memory_service.save_explicit 长度门作废并 WARN（skipped_long），schema 拒收
        会把整个结构化输出拖入修复回喂/机制兜底、伤及 query 改写主输出（违反
        memory-api.md §3.1「超长该字段作废并 WARN，不影响 query 改写主输出」）。"""
        d = MemoryDirective.model_validate({"text": "记" * 600})
        assert d.text == "记" * 600
        assert len(d.text) == 600

    def test_non_save_action_rejected(self) -> None:
        """P0 只有 save（forget 留 P1/P2——MDQ-5，契约 §9 占位）。"""
        with pytest.raises(ValidationError):
            MemoryDirective.model_validate({"action": "forget", "text": "x"})

    def test_text_stripped(self) -> None:
        d = MemoryDirective.model_validate({"text": "  偏好官方文档源  "})
        assert d.text == "偏好官方文档源"


class TestLegacyStringCoercion:
    """旧提示词字符串形态兼容（灰度安全——Nacos 运行态旧值 + 新代码零回归）。"""

    def test_string_coerced_to_save_directive(self) -> None:
        coerced = coerce_memory_directive("记住：偏好官方文档源")
        d = MemoryDirective.model_validate(coerced)
        assert d.action == "save"
        assert d.text == "记住：偏好官方文档源"
        assert d.category == "fact"

    def test_blank_string_coerced_to_none(self) -> None:
        """空白串视同无指令（零产出——非错误路径）。"""
        assert coerce_memory_directive("   ") is None

    def test_none_passthrough(self) -> None:
        assert coerce_memory_directive(None) is None

    def test_dict_passthrough(self) -> None:
        payload = {"action": "save", "text": "x", "category": "style"}
        assert coerce_memory_directive(payload) is payload

    def test_other_types_passthrough_for_pydantic_reject(self) -> None:
        """非 str/dict/None 原样透传——交 pydantic 拒收进修复回喂（不静默吞）。"""
        assert coerce_memory_directive(42) == 42
        with pytest.raises(ValidationError):
            MemoryDirective.model_validate(coerce_memory_directive(42))

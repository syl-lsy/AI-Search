"""include_raw 结构化输出形态适配（B23/OQ-49，api.md §7.2 v1.54）。

背景：deep planner / reflect 走 `chain.ainvoke` + `with_structured_output`（非流式）。
结构化输出默认**丢弃原始 AIMessage**，reasoning 无处可取——V1.54 判决为节点内提取
reasoning 全文并以单条 thinking delta 发射（`signals.emit_thinking`）。取原始消息的
唯一稳定形态是 `include_raw=True`：

    {"raw": AIMessage, "parsed": T | None, "parsing_error": Exception | None}

R47 探针（`scripts/probe_b23_thinking_low.py` A 段）实证：GLM/qwen 两腿该形态下
`raw.content` 含 `{type:"reasoning", reasoning}` 块（ReasoningChatModel
`_create_chat_result` 覆写产出），`additional_kwargs.reasoning_content` 为空；
`parsed` 解析不受 include_raw 影响。

本模块把「解析对象 + reasoning 全文」的拆解收口为单点，两个节点共用；解析失败
（parsed=None）视同结构化输出校验失败抛 `OutputParserException`（进既有修复回喂
路径——与 pydantic `ValidationError` 族同构处理）。非 include_raw 形态（单测注入的
裸业务对象/字典）原样透传、reasoning 空串（旧假体零破坏）。
"""

from collections.abc import Mapping
from typing import Any

from langchain_core.exceptions import OutputParserException

from app.utils.reasoning_chat_model import extract_reasoning_text

__all__ = ["unwrap_structured"]


def unwrap_structured(result: Any) -> tuple[Any, str]:
    """include_raw 结果 → (解析对象, reasoning 全文)；格式外形态原样透传。"""
    if isinstance(result, Mapping) and "parsed" in result and "raw" in result:
        raw = result.get("raw")
        reasoning = extract_reasoning_text(raw) if raw is not None else ""
        parsed = result.get("parsed")
        if parsed is None:
            raise OutputParserException(
                f"结构化输出解析失败：{result.get('parsing_error')!r}"
            )
        return parsed, reasoning
    return result, ""

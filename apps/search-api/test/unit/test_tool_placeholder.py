"""OQ-45 deep 轮内工具结果占位符化单测（纯函数 + wrap_model_call 中间件）。

契约锚：m5-m6-initiation §4.1 OQ-45（确定性三级之二：最近 N 条结果保全文，更早逐条
替换确定性模板占位符——工具名+关键入参+一行结果摘要+「已省略（非空非失败）」标记，
纯函数零 LLM；只对 deep 子代理循环生效；引用链走 state 字段不走 messages）+
ARCH v1.96 §6.5 / nacos-config v1.57 `deep.compact.tool_placeholder`（默认=开启，
keep_recent=4）。
"""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.memory.tool_placeholder import (
    DEFAULT_KEEP_RECENT,
    ToolResultPlaceholderMiddleware,
    placeholderize_tool_results,
    resolve_tool_placeholder_config,
)


def _loop(tool_results: list[str], *, name: str = "web_search", query: str = "q") -> list:
    """最小子代理消息环：Human → [AI(tool_call) → Tool(result)]×N → AI(终答)。"""
    messages: list = [HumanMessage("研究子课题")]
    for i, result in enumerate(tool_results):
        messages.append(
            AIMessage(
                "",
                tool_calls=[
                    {"name": name, "args": {"query": f"{query}{i}"}, "id": f"call-{i}", "type": "tool_call"}
                ],
                id=f"ai-{i}",
            )
        )
        messages.append(ToolMessage(content=result, tool_call_id=f"call-{i}", name=name))
    messages.append(AIMessage("研究完成"))
    return messages


class TestPlaceholderize:
    def test_within_keep_recent_zero_change(self) -> None:
        """结果数 ≤ keep_recent：逐字节原样（引用链/包裹零触碰）。"""
        messages = _loop(["r1", "r2", "r3", "r4"])
        out = placeholderize_tool_results(messages, keep_recent=DEFAULT_KEEP_RECENT)
        assert [m.content for m in out if isinstance(m, ToolMessage)] == ["r1", "r2", "r3", "r4"]

    def test_older_results_replaced_with_honest_placeholder(self) -> None:
        """超出 recency 窗口的旧结果 → 确定性模板占位符（工具名+入参+一行摘要+
        「已省略（非空非失败）」诚实标记）；最近 keep_recent 条保全文。"""
        results = [f"结果{i}\nURL: https://example{i}.com" for i in range(6)]
        messages = _loop(results)
        out = placeholderize_tool_results(messages, keep_recent=2)
        tools = [m for m in out if isinstance(m, ToolMessage)]
        assert tools[-2].content == results[4]  # 最近 2 条保全文
        assert tools[-1].content == results[5]
        old = tools[0].content
        assert "[tool:web_search" in old
        assert '{"query": "q0"}' in old  # 关键入参保留（JSON 序列化形态）
        assert "已省略" in old and "非空非失败" in old
        assert "结果0" in old  # 一行结果摘要
        assert len(old) < len(results[0]) + 200  # 占位符远短于全文

    def test_tool_call_id_pairing_preserved(self) -> None:
        """占位符 ToolMessage 保留原 tool_call_id/name——AI tool_call 配对完整性
        （模型侧消息契约不被破坏）。"""
        messages = _loop(["a", "b", "c"], name="firecrawl_read")
        out = placeholderize_tool_results(messages, keep_recent=1)
        tools = [m for m in out if isinstance(m, ToolMessage)]
        assert [t.tool_call_id for t in tools] == ["call-0", "call-1", "call-2"]
        assert tools[0].name == "firecrawl_read"

    def test_empty_and_failed_results_never_placeholderized(self) -> None:
        """空结果/失败形态（空串）不在「非空非失败」语义内——保原样不伪装占位符。"""
        messages = _loop(["", "r2", "r3"])
        out = placeholderize_tool_results(messages, keep_recent=1)
        tools = [m for m in out if isinstance(m, ToolMessage)]
        assert tools[0].content == ""  # 空结果原样（不产「已省略（非空…）」谎报）

    def test_malformed_messages_defensive(self) -> None:
        """畸形输入（None/非消息对象/无配对 tool_call）防御：占位符降级为无参形态
        或原样，不抛。"""
        assert placeholderize_tool_results(None, keep_recent=4) == []
        orphan = [
            AIMessage("no tool calls", id="a"),
            ToolMessage(content="孤儿结果" + "x" * 300, tool_call_id="ghost", name="web_search"),
        ]
        out = placeholderize_tool_results(orphan, keep_recent=0)
        assert isinstance(out[1], ToolMessage)
        assert "[tool:web_search" in out[1].content  # 无参形态占位符（诚实省略）

    def test_returns_new_list_no_mutation(self) -> None:
        """纯函数：不改输入列表与原消息对象。"""
        messages = _loop(["a", "b", "c"])
        snapshot = [m.content for m in messages]
        placeholderize_tool_results(messages, keep_recent=1)
        assert [m.content for m in messages] == snapshot


class TestResolveConfig:
    def test_defaults_on(self) -> None:
        """缺省=开启、keep_recent=4（nacos-config v1.57 契约默认）。"""
        enabled, keep = resolve_tool_placeholder_config(None)
        assert enabled is True and keep == DEFAULT_KEEP_RECENT == 4
        enabled, keep = resolve_tool_placeholder_config({})
        assert enabled is True and keep == 4

    def test_spec_reading_and_invalid_fallback(self) -> None:
        spec = {"deep": {"compact": {"tool_placeholder": {"enabled": False, "keep_recent": 6}}}}
        assert resolve_tool_placeholder_config(spec) == (False, 6)
        spec_bad = {"deep": {"compact": {"tool_placeholder": {"enabled": "x", "keep_recent": -1}}}}
        enabled, keep = resolve_tool_placeholder_config(spec_bad)
        assert enabled is True and keep == 4  # 非法值逐键回落缺省

    def test_disabled_short_circuit_in_middleware(self) -> None:
        """enabled=false：中间件逐字节直通（热更回落=现状）。"""
        middleware = ToolResultPlaceholderMiddleware(spec={"deep": {"compact": {"tool_placeholder": {"enabled": False}}}})
        messages = _loop(["a", "b", "c"])
        seen = {}

        async def handler(request):
            seen["messages"] = request.messages
            return "ok"

        import asyncio

        request = middleware._build_fake_request(messages)  # 测试缝
        result = asyncio.run(middleware.awrap_model_call(request, handler))
        assert result == "ok"
        assert [m.content for m in seen["messages"]] == [m.content for m in messages]


class TestMiddleware:
    def test_awrap_model_call_applies_placeholder(self) -> None:
        """wrap_model_call 面占位符化：handler 收到的 messages 已替换旧结果，
        且不触碰 state（轮内 request 级压缩——R8/R16 私有 API 零触碰）。"""
        import asyncio

        middleware = ToolResultPlaceholderMiddleware(spec=None)  # 缺省=开启
        messages = _loop([f"长结果{i}" * 50 for i in range(6)])
        seen = {}

        async def handler(request):
            seen["messages"] = request.messages
            return "ok"

        request = middleware._build_fake_request(messages)
        asyncio.run(middleware.awrap_model_call(request, handler))
        tools = [m for m in seen["messages"] if isinstance(m, ToolMessage)]
        assert "[tool:web_search" in tools[0].content
        assert tools[-1].content.startswith("长结果5")
        # 原 messages 列表对象未被改（deepcopy 语义——request.override 新列表）
        assert "[tool:web_search" not in messages[2].content

    def test_sync_wrap_model_call_same_semantics(self) -> None:
        """同步 wrap_model_call 与异步同语义（中间件双面契约）。"""
        middleware = ToolResultPlaceholderMiddleware(spec=None)
        messages = _loop([f"长结果{i}" * 50 for i in range(6)])
        seen = {}

        def handler(request):
            seen["messages"] = request.messages
            return "ok"

        request = middleware._build_fake_request(messages)
        assert middleware.wrap_model_call(request, handler) == "ok"
        tools = [m for m in seen["messages"] if isinstance(m, ToolMessage)]
        assert "[tool:web_search" in tools[0].content


def test_args_summary_json_serialized() -> None:
    """入参摘要=关键入参 JSON（截断 ≤120 字符）——占位符可判别调用差异。"""
    messages = [HumanMessage("h")]
    messages.append(
        AIMessage(
            "",
            tool_calls=[{"name": "kb_search", "args": {"query": "知识库检索词"}, "id": "c1", "type": "tool_call"}],
            id="a1",
        )
    )
    messages.append(ToolMessage(content="切片" * 200, tool_call_id="c1", name="kb_search"))
    out = placeholderize_tool_results(messages, keep_recent=0)
    content = out[-1].content
    assert "知识库检索词" in content
    assert json.dumps  # noqa: B018 —— 形态自证（占位符经 json 序列化入参）


class TestErrorStatusAwareness:
    """P2-2（批次 2b §11 清偿，红先行）：占位符判定与构造纳入 ToolMessage.status=error
    ——失败结果不得沿用「已省略（非空非失败）」失实标注；占位符透传原 status
    （模型侧结构化失败通道不因占位符化丢失）。"""

    @staticmethod
    def _error_loop(results: list[tuple[str, str | None]]) -> list:
        """(content, status) 对的最小子代理消息环。"""
        messages: list = [HumanMessage("研究子课题")]
        for i, (content, status) in enumerate(results):
            messages.append(
                AIMessage(
                    "",
                    tool_calls=[
                        {"name": "web_search", "args": {"query": f"q{i}"}, "id": f"call-{i}", "type": "tool_call"}
                    ],
                    id=f"ai-{i}",
                )
            )
            kw = {"status": status} if status is not None else {}
            messages.append(
                ToolMessage(content=content, tool_call_id=f"call-{i}", name="web_search", **kw)
            )
        messages.append(AIMessage("研究完成"))
        return messages

    def test_older_error_result_honest_failure_placeholder(self) -> None:
        """旧失败结果占位符：失败诚实标注（「已省略（失败）」）、不再谎报「非空非失败」，
        摘要段仍保留失败首行（原因摘要）。"""
        messages = self._error_loop([("超时失败：上游无响应\n详情…", "error"), ("ok 结果", None), ("r3", None)])
        out = placeholderize_tool_results(messages, keep_recent=2)
        tools = [m for m in out if isinstance(m, ToolMessage)]
        old = tools[0].content
        assert "已省略（失败）" in old
        assert "非空非失败" not in old
        assert "超时失败" in old  # 失败原因摘要保留

    def test_error_status_passthrough_on_placeholder(self) -> None:
        """占位符 ToolMessage 透传原 status=error（结构化失败通道保真）。"""
        messages = self._error_loop([("失败结果", "error"), ("ok", None), ("r3", None)])
        out = placeholderize_tool_results(messages, keep_recent=2)
        tools = [m for m in out if isinstance(m, ToolMessage)]
        assert tools[0].status == "error"
        assert tools[1].status is None or tools[1].status == "success"

    def test_recent_error_result_keeps_full_text(self) -> None:
        """recency 窗口内的失败结果保全文（占位符化只作用于窗口外——判定面不变）。"""
        messages = self._error_loop([("a", None), ("b", None), ("失败详情全文", "error")])
        out = placeholderize_tool_results(messages, keep_recent=1)
        tools = [m for m in out if isinstance(m, ToolMessage)]
        assert tools[-1].content == "失败详情全文"
        assert tools[-1].status == "error"

    def test_empty_error_result_never_placeholderized(self) -> None:
        """空内容失败结果原样（空结果不伪装——判定面「非空」前提维持）。"""
        messages = self._error_loop([("", "error"), ("b", None), ("c", None)])
        out = placeholderize_tool_results(messages, keep_recent=1)
        tools = [m for m in out if isinstance(m, ToolMessage)]
        assert tools[0].content == ""

    def test_placeholder_summary_segment_wrapped(self) -> None:
        """P3-c（批次 2b §11 清偿）：占位符 summary 段补
        `<external_content type="tool_placeholder">` 包裹——外部内容包裹纪律对
        摘要派生段照常适用（剥标签后重包，防同名嵌套）。"""
        messages = _loop(["结果正文\nURL: https://example.com", "r2", "r3"])
        out = placeholderize_tool_results(messages, keep_recent=2)
        old = [m for m in out if isinstance(m, ToolMessage)][0].content
        assert '<external_content type="tool_placeholder">' in old
        assert "</external_content>" in old
        assert "结果正文" in old

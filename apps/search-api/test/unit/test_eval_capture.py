"""unit 层：eval_capture 捕获缝（D5——contextvar + sink.record + 工具步骤三键，零网络）。

锁死面（规格 §5.2）：
- API 进程 contextvar=None **零行为**：默认 None / wrap_tools_registry(reg, None)
  恒返回原对象（回归断言——生产零感知的字节级前提）；
- record 载荷形状：(turn_id, final_state) 二元组；
- 工具步骤三键：tool / args_hash / output_hash（canonical hash 确定性）；
- 代理异常路径：output_hash=None 留痕后原样上抛（失败轮的循环行为检测输入）。
"""

import pytest

from app.services.eval_capture import (
    BufferCaptureSink,
    canonical_hash,
    current_capture_sink,
    current_tool_override,
    reset_capture_sink,
    reset_tool_override,
    set_capture_sink,
    set_tool_override,
    wrap_tools_registry,
)


def test_contextvar_default_none():
    """API 进程回归断言：未设置的全新上下文里 sink 恒 None（零行为前提）。"""
    assert current_capture_sink() is None


def test_set_reset_roundtrip():
    sink = BufferCaptureSink()
    token = set_capture_sink(sink)
    try:
        assert current_capture_sink() is sink
    finally:
        reset_capture_sink(token)
    assert current_capture_sink() is None


def test_wrap_tools_registry_none_returns_same_object():
    """contextvar=None（API 进程）→ 不包代理、原对象直通（逐字节不变的结构保证）。"""
    sentinel = object()
    assert wrap_tools_registry(sentinel, None) is sentinel


def test_canonical_hash_deterministic_over_key_order():
    a = canonical_hash({"b": 1, "a": [2, {"c": "中文"}]})
    b = canonical_hash({"a": [2, {"c": "中文"}], "b": 1})
    assert a == b
    assert len(a) == 64  # sha256 hexdigest
    assert canonical_hash({"x": 1}) != a


def test_buffer_sink_record_payload_shape():
    sink = BufferCaptureSink()
    final_state = {"answer_md": "答案", "errors": [{"stage": "search", "reason": "x"}]}
    sink.record("turn-1", final_state)
    assert sink.records == [("turn-1", final_state)]


def test_buffer_sink_tool_step_three_keys():
    sink = BufferCaptureSink()
    sink.record_tool_step("web_search", "a" * 64, "b" * 64)
    sink.record_tool_step("url_read", "c" * 64, None)  # 失败步骤 output_hash=None
    assert sink.tool_steps == [
        {"tool": "web_search", "args_hash": "a" * 64, "output_hash": "b" * 64},
        {"tool": "url_read", "args_hash": "c" * 64, "output_hash": None},
    ]


class _FakeRegistry:
    def __init__(self):
        self.search_calls: list[tuple] = []
        self.read_calls: list[tuple] = []

    async def search(self, query, source, *, time_range=None, top_k=5):
        self.search_calls.append((query, source))
        return [{"title": "t", "snippet": "s"}]

    async def read(self, url, source, *, clock=None):
        self.read_calls.append((url, source))
        if url == "https://fail.example.com":
            raise RuntimeError("read boom")
        return "正文"

    def resolve(self, mcp_payload, query_lang):
        return "chain"

    @property
    def breakers(self):
        return {"breaker-map"}


async def test_proxy_records_search_and_read_tool_steps():
    sink = BufferCaptureSink()
    inner = _FakeRegistry()
    proxy = wrap_tools_registry(inner, sink)
    assert proxy is not inner

    out = await proxy.search("问题", "bocha", time_range="day", top_k=3)
    assert out == [{"title": "t", "snippet": "s"}]
    assert inner.search_calls == [("问题", "bocha")]  # 委托真 registry

    text = await proxy.read("https://ok.example.com", "firecrawl")
    assert text == "正文"

    steps = sink.tool_steps
    assert [s["tool"] for s in steps] == ["web_search", "url_read"]
    for step in steps:
        assert len(step["args_hash"]) == 64
        assert len(step["output_hash"]) == 64
    # args_hash 键序无关且含查询/来源（确定性 hash 面）
    assert steps[0]["args_hash"] == canonical_hash(
        {"query": "问题", "source": "bocha", "time_range": "day", "top_k": 3}
    )


async def test_proxy_delegates_unknown_attributes():
    sink = BufferCaptureSink()
    proxy = wrap_tools_registry(_FakeRegistry(), sink)
    assert proxy.resolve({}, "zh") == "chain"  # __getattr__ 直通
    assert proxy.breakers == {"breaker-map"}


async def test_proxy_failure_records_null_output_hash_and_reraises():
    sink = BufferCaptureSink()
    proxy = wrap_tools_registry(_FakeRegistry(), sink)
    with pytest.raises(RuntimeError, match="read boom"):
        await proxy.read("https://fail.example.com", "crawl4ai")
    step = sink.tool_steps[-1]
    assert step["tool"] == "url_read"
    assert step["output_hash"] is None
    assert len(step["args_hash"]) == 64


# ---- 探针工具面覆盖注入缝（s4/D10）——默认 None 零行为 ----


def test_tool_override_default_none():
    """API 进程回归断言：未设置的全新上下文里覆盖恒 None（零行为前提）。"""
    assert current_tool_override() is None


def test_tool_override_set_reset_roundtrip():
    override = {"search_chain": "stub-chain", "kb_retriever": "stub-retriever"}
    token = set_tool_override(override)
    try:
        assert current_tool_override() is override
    finally:
        reset_tool_override(token)
    assert current_tool_override() is None


def test_turn_runner_consumes_override_and_sink_sentinel():
    """接线哨兵：turn_service 源码含 configurable 覆盖展开与 sink 捕获（s1+s4 双缝）。"""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[4]
        / "apps"
        / "search-api"
        / "app"
        / "services"
        / "turn_service.py"
    ).read_text(encoding="utf-8")
    assert "current_capture_sink" in source  # s1 sink 捕获缝
    assert "current_tool_override" in source  # s4 override 注入缝
    assert "**(current_tool_override() or {})" in source  # configurable 展开面

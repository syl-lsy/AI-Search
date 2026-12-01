"""unit 层：deep 模式 web_search 调用次数硬帽（2026-12-01 用户裁决——成本护栏）。

实测单轮 deep web_search 18~29 次 ≈28 Tavily credits/轮，成本过高且质量增益有限。
定案：Agent Spec `deep.max_search_calls`（缺省 5）为**每子代理独立预算**。

钉住的语义（逐条对应测试）：
a. 键缺省：spec 无键 → 行为 = 5 次帽生效（缺省回落即裁决值，零 Nacos 发布生效）；
b. 键覆盖：spec 设 3 → 前 3 次真实外呼，第 4 次返回系统注（不抛异常不打断）；
c. 预算行：子代理系统提示词追加预算行（N 从 spec 读——「最多 N 次 web_search」形态）；
d. 超限文案：固定系统注逐字断言 + 零 payload 回显（调用参数不出现在返回里）；
e. kb_only 桩化不计入：R36 桩拦下的调用本来就没外呼，不消耗预算；
f. 计数器作用域 = 每 SubAgent 各自闭包（并行公平，互不挤占）；
g. 首次触帽记 AgentLog warning（node/mode/预算值），此后不重复刷屏；
h. 三源 parity（defaults / scripts/nacos_init.py / validator）——见
   test_config_center.py::TestNacosInitScriptParity 与 test_config_center_validator.py
   的 max_search_calls 用例。
"""

from typing import Any

import pytest

from app.agent.nodes import deep_research
from app.agent.tools.registry import ReadChain, SearchChain, ToolRegistry

#: 超限系统注终稿（固定文案零插值零 payload 回显——R36 桩注先例形态）
_EXPECTED_EXHAUSTED_NOTE = "（系统注：本轮搜索预算已用尽，请基于已有检索结果综合。）"


class _CountingRegistry(ToolRegistry):
    """registry 假体：记录物理 search 调用（零网络）。"""

    def __init__(self) -> None:
        super().__init__()
        self.search_calls: list[tuple[str, str]] = []

    async def search(
        self, query: str, source: str, *, time_range: str | None = None, top_k: int = 5,
        retry_sink: dict[str, int] | None = None,
    ) -> list[dict[str, Any]]:
        self.search_calls.append((query, source))
        return [
            {
                "url": "https://a.dev/1",
                "title": "来源 A1",
                "snippet": "摘要 A1",
                "score": 0.9,
                "origin": "tavily",
            }
        ]

    async def read(self, url: str, source: str, *, clock: Any = None) -> str:
        return f"# 正文 {url}"


@pytest.fixture()
def quiet_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    """图内信号静默（add_candidates 发 sources 批次——get_stream_writer 需 runnable
    上下文，单测面直接置空；沿 test_deep_research._kb_tool 先例）。"""
    monkeypatch.setattr(deep_research, "emit_sources", lambda *a, **kw: None)
    monkeypatch.setattr(deep_research, "emit_stage", lambda *a, **kw: None)


def _deps(
    deep: dict[str, Any] | None = None, *, tool_scope: str | None = None
) -> tuple["deep_research._Deps", _CountingRegistry]:  # type: ignore[name-defined]
    registry = _CountingRegistry()
    spec: dict[str, Any] = {"deep": dict(deep or {})}
    deps = deep_research._Deps(
        registry=registry,
        search_chain=SearchChain(sources=["tavily"], backup=None, degraded=False, detail="tavily"),
        read_chain=ReadChain(sources=["firecrawl"], backup=None, degraded=False, detail="firecrawl"),
        spec=spec,
        recorder=deep_research._Recorder(subtopics=["课题A"]),
        user_id="00000000-0000-4000-8000-000000000001",
        thread_id="th-1",
        turn_id="t-1",
        tool_scope=tool_scope,
    )
    return deps, registry


def _tools(deps: "deep_research._Deps") -> dict[str, Any]:  # type: ignore[name-defined]
    return {t.name: t for t in deep_research._build_contract_tools(deps)}


# ---- a. 键缺省：spec 无键 → 5 次帽生效 ----


async def test_missing_key_applies_default_budget_of_five(quiet_signals: None) -> None:
    """spec 无 max_search_calls → 缺省 5 次帽生效（零 Nacos 发布即达裁决态）。"""
    deps, registry = _deps({"max_subagents": 1})
    tools = _tools(deps)
    for index in range(5):
        await tools["web_search"].ainvoke({"query": f"检索-{index}"})
    assert len(registry.search_calls) == 5
    result = await tools["web_search"].ainvoke({"query": "第六次"})
    assert result == _EXPECTED_EXHAUSTED_NOTE
    assert len(registry.search_calls) == 5  # 超限零物理外呼


# ---- b. 键覆盖：spec 设 3 → 第 4 次返回系统注 ----


async def test_spec_override_budget_caps_at_three(quiet_signals: None) -> None:
    """spec 设 max_search_calls=3 → 前 3 次真实外呼，第 4 次返回系统注（不抛异常）。"""
    deps, registry = _deps({"max_search_calls": 3})
    tools = _tools(deps)
    for index in range(3):
        await tools["web_search"].ainvoke({"query": f"检索-{index}"})
    assert len(registry.search_calls) == 3
    fourth = await tools["web_search"].ainvoke({"query": "第四次"})
    assert fourth == _EXPECTED_EXHAUSTED_NOTE
    assert len(registry.search_calls) == 3


# ---- c. 预算行：子代理系统提示词含「最多 N 次」形态 ----


def test_subagent_prompt_carries_budget_line(quiet_signals: None) -> None:
    """子代理系统提示词追加预算行——N 从 spec 读（设 3 → 「最多 3 次」）。"""
    deps, _ = _deps({"max_search_calls": 3})
    spec = deep_research.subagent_spec("课题A", index=0, model=object(), deps=deps)
    prompt = spec["system_prompt"]
    assert "搜索预算" in prompt
    assert "最多 3 次" in prompt
    assert "web_search" in prompt


def test_subagent_prompt_budget_line_defaults_to_five(quiet_signals: None) -> None:
    """键缺省时预算行回落缺省值 5（提示词与工具帽同源，不允许两处漂移）。"""
    deps, _ = _deps({"max_subagents": 1})
    spec = deep_research.subagent_spec("课题A", index=0, model=object(), deps=deps)
    assert "最多 5 次" in spec["system_prompt"]


# ---- d. 超限文案：固定系统注逐字 + 零 payload 回显 ----


async def test_exhausted_note_is_fixed_text_without_payload_echo(quiet_signals: None) -> None:
    """超限返回固定系统注：逐字断言 + 调用参数零回显（零插值零 payload）。"""
    deps, _ = _deps({"max_search_calls": 1})
    tools = _tools(deps)
    await tools["web_search"].ainvoke({"query": "第一次"})
    marker = "PAYLOAD-ECHO-MARKER-极度机密检索词"
    result = await tools["web_search"].ainvoke({"query": marker})
    assert result == _EXPECTED_EXHAUSTED_NOTE
    assert marker not in result
    assert deep_research._SEARCH_BUDGET_EXHAUSTED_NOTE == _EXPECTED_EXHAUSTED_NOTE


# ---- e. kb_only 桩化不计入预算 ----


async def test_kb_only_stub_calls_do_not_consume_budget(quiet_signals: None) -> None:
    """kb_only 作用域下 web_search 桩化调用 N 次后不消耗预算（桩本来就没外呼）。"""
    deps, registry = _deps({"max_search_calls": 2}, tool_scope="kb_only")
    tools = _tools(deps)
    for _ in range(6):
        stub = await tools["web_search"].ainvoke({"query": "桩化检索"})
        assert stub == deep_research._STUB_WEB_NOTE_KB_ONLY
    assert registry.search_calls == []
    # 作用域解除（同一闭包工具实例）→ 预算仍为满额 2 次
    deps.tool_scope = None
    for index in range(2):
        await tools["web_search"].ainvoke({"query": f"live-{index}"})
    assert len(registry.search_calls) == 2
    assert await tools["web_search"].ainvoke({"query": "第三次"}) == _EXPECTED_EXHAUSTED_NOTE


# ---- f. 计数器作用域 = 每 SubAgent 各自闭包（并行公平） ----


async def test_budget_counter_is_per_subagent_closure(quiet_signals: None) -> None:
    """同一 deps 上两次装配（= 两个 SubAgent spec）各自独立计数，互不挤占。"""
    deps, registry = _deps({"max_search_calls": 1})
    tools_a = _tools(deps)
    tools_b = _tools(deps)
    await tools_a["web_search"].ainvoke({"query": "子代理A"})
    await tools_b["web_search"].ainvoke({"query": "子代理B"})
    assert len(registry.search_calls) == 2  # 两个子代理各有 1 次预算
    assert await tools_a["web_search"].ainvoke({"query": "A 超限"}) == _EXPECTED_EXHAUSTED_NOTE
    assert len(registry.search_calls) == 2


# ---- g. 首次触帽 AgentLog warning 一次（零 payload、不刷屏） ----


async def test_budget_hit_logs_warning_once(
    quiet_signals: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首次触帽记 AgentLog warning（graph/node/预算值），后续触帽不重复刷屏。"""
    records: list[Any] = []

    class _SpyAgentLog:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.warnings = 0
            records.append(self)

        def warning(self) -> None:
            self.warnings += 1

    monkeypatch.setattr(deep_research, "AgentLog", _SpyAgentLog)
    deps, registry = _deps({"max_search_calls": 1})
    tools = _tools(deps)
    await tools["web_search"].ainvoke({"query": "唯一一次"})
    for _ in range(3):
        await tools["web_search"].ainvoke({"query": "超限重复"})

    assert len(registry.search_calls) == 1
    budget_logs = [r for r in records if "预算" in str(r.kwargs.get("message", ""))]
    assert len(budget_logs) == 1  # 只记一次
    assert budget_logs[0].warnings == 1
    assert budget_logs[0].kwargs.get("graph") == "deep"
    assert budget_logs[0].kwargs.get("node") == "research"
    assert "预算=1 次" in str(budget_logs[0].kwargs.get("message", ""))  # 预算值在告警里
    assert "超限重复" not in str(budget_logs[0].kwargs.get("message", ""))  # 零 payload


# ---- 空链 / 空 query 路径不消耗预算（防御：非外呼即不计） ----


async def test_guidance_paths_do_not_consume_budget(
    quiet_signals: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """registry 缺席/链空/空 query 返回引导文本——零外呼不消耗预算。"""
    deps, registry = _deps({"max_search_calls": 1})
    tools = _tools(deps)
    assert await tools["web_search"].ainvoke({"query": "   "}) == (
        "（系统注：query 不能为空，请给出检索词。）"
    )
    deps.registry = None
    assert await tools["web_search"].ainvoke({"query": "检索"}) == deep_research._SEARCH_EMPTY_GUIDANCE
    deps.registry = registry
    await tools["web_search"].ainvoke({"query": "真实一次"})  # 预算仍为满额 1 次
    assert len(registry.search_calls) == 1
    assert await tools["web_search"].ainvoke({"query": "再试"}) == _EXPECTED_EXHAUSTED_NOTE

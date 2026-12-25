"""unit 层：REQ-078 实时时间锚四渲染点注入与 G3 双形态锁。

钉住的语义：
- **四渲染点恒传键纯拼接**（fast rewrite 瘦身 / fast rewrite 全职责 / fast synthesis /
  deep planner / deep writer）：`time_block` 恒随变量映射传入；
- **G3 双形态锁（机制锁）**：
  ① 模板含 `{{time_block}}` 占位符 → 渲染产物含时间锚行（`【系统注入·当前时间】…`）；
  ② 无占位符形态模板（由新模板删去占位行派生，非真实旧 Nacos 模板快照）→ 渲染产物
     不含该行，且其余文本与该派生模板逐字节渲染结果完全一致（render_prompt 对多传
     变量无害——锁的是「无占位符即零行为」渲染机制）。
  **局限**：派生品只剔除了占位行，不能证明与新模板其余文本增量（L2 判据/L3 引导/
  type_rules 钉注）的兼容性——真实旧版 Nacos 模板差异由发布灰度（先代码后 prompts）
  保证，本文件不补 git show 历史快照用例。
"""

from datetime import datetime
from typing import Any

import pytest

from app.agent.nodes import deep_planner, deep_writer, fast_rewrite, synthesis
from app.agent.prompts import load_builtin_prompt, render_prompt

_ANCHOR_MARK = "【系统注入·当前时间】"


def _strip_time_block(template: str) -> str:
    """由含占位模板派生「无占位符形态」模板（逐行剔除占位行）——机制锁输入。

    注意：这是新模板的派生品、不是真实旧版快照（只证「无占位符即零行为」渲染机制，
    不覆盖新模板其余文本增量的兼容性；见模块 docstring 局限说明）。"""
    legacy = "\n".join(
        line for line in template.splitlines() if line.strip() != "{{time_block}}"
    )
    assert "{{time_block}}" not in legacy
    return legacy


def _fixed_time_block(monkeypatch: pytest.MonkeyPatch) -> str:
    """渲染点内 render_time_block 注入固定时钟输出（确定性断言面）。"""
    from app.agent.context import time_anchor

    fixed = datetime(2026, 12, 24, 21, 30)
    block = time_anchor.render_time_block(lambda: fixed)
    for module in (fast_rewrite, synthesis, deep_planner, deep_writer):
        monkeypatch.setattr(module, "render_time_block", lambda: block)
    return block


# ---- fast_rewrite：瘦身路径（_render_prompt）----


def test_fast_rewrite_slim_prompt_carries_time_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """瘦身模板含 {{time_block}} → 渲染产物含时间锚行。"""
    block = _fixed_time_block(monkeypatch)

    prompt = fast_rewrite._render_prompt({"query": "今天是几号"}, "zh")

    assert block in prompt
    assert prompt.count(_ANCHOR_MARK) == 1


def test_fast_rewrite_slim_legacy_template_zero_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3 旧模板（无 {{time_block}}）：产物不含时间锚行，其余与 legacy 渲染逐字节一致。"""
    _fixed_time_block(monkeypatch)
    legacy = _strip_time_block(load_builtin_prompt("fast.rewrite"))
    original = fast_rewrite.resolve_prompt
    monkeypatch.setattr(
        fast_rewrite,
        "resolve_prompt",
        lambda key: legacy if key == "fast.rewrite" else original(key),
    )

    out = fast_rewrite._render_prompt({"query": "q"}, "zh")

    assert _ANCHOR_MARK not in out
    expected = render_prompt(
        legacy,
        {
            "type_rules": original("common.type_rules"),
            "query_lang": "zh",
            "memory_hints": "",
            "history": "",
            "query": "q",
            "vision_note": "",
        },
    )
    assert out == expected


# ---- fast_rewrite：全职责路径（_render_full_prompt）----


def test_fast_rewrite_full_prompt_carries_time_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全职责模板（rewrite_full.txt）含 {{time_block}} → 渲染产物含时间锚行。"""
    block = _fixed_time_block(monkeypatch)
    fast_rewrite._load_full_rewrite_template.cache_clear()

    prompt = fast_rewrite._render_full_prompt({"query": "今天是几号"}, "zh")

    assert block in prompt


def test_fast_rewrite_full_legacy_template_zero_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：rewrite_full 旧模板（无占位符）→ 无时间锚行，其余逐字节一致。"""
    _fixed_time_block(monkeypatch)
    legacy = _strip_time_block(fast_rewrite._load_full_rewrite_template())
    monkeypatch.setattr(fast_rewrite, "_load_full_rewrite_template", lambda: legacy)
    original = fast_rewrite.resolve_prompt

    out = fast_rewrite._render_full_prompt({"query": "q"}, "zh")

    assert _ANCHOR_MARK not in out
    expected = render_prompt(
        legacy,
        {
            "type_rules": original("common.type_rules"),
            "query_lang": "zh",
            "memory_hints": "",
            "history": "",
            "query": "q",
            "vision_note": "",
        },
    )
    assert out == expected


# ---- deep_planner._render_prompt ----


def test_deep_planner_prompt_carries_time_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    block = _fixed_time_block(monkeypatch)

    prompt = deep_planner._render_prompt({"query": "最近发布的新版本"}, 3)

    assert block in prompt


def test_deep_planner_legacy_template_zero_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_time_block(monkeypatch)
    legacy = _strip_time_block(load_builtin_prompt("deep.planner"))
    original = deep_planner.resolve_prompt
    monkeypatch.setattr(
        deep_planner,
        "resolve_prompt",
        lambda key: legacy if key == "deep.planner" else original(key),
    )

    out = deep_planner._render_prompt({"query": "q"}, 3)

    assert _ANCHOR_MARK not in out
    expected = render_prompt(
        legacy,
        {
            "type_rules": original("common.type_rules"),
            "max_subagents": "3",
            "memory_hints": "",
            "history": "",
            "query": "q",
            "vision_note": "",
        },
    )
    assert out == expected


# ---- synthesis（fast.synthesis 渲染内联）----


class _FakeChunk:
    def __init__(self, content: Any) -> None:
        self.content = content


class _FakeModel:
    def __init__(self) -> None:
        self.prompts: list[list[Any]] = []

    def astream(self, messages: list[Any], config: Any = None, **kw: Any) -> Any:
        self.prompts.append(list(messages))

        async def gen():
            yield _FakeChunk("答案")

        return gen()


def _install_synthesis(monkeypatch: pytest.MonkeyPatch) -> _FakeModel:
    model = _FakeModel()
    monkeypatch.setattr(synthesis, "build_chat_model", lambda alias, **kw: model)
    monkeypatch.setattr(synthesis, "emit_stage", lambda key, status, **kw: None)
    monkeypatch.setattr(synthesis, "emit_thinking_reset", lambda stage_key: None)
    return model


def _synthesis_state() -> dict[str, Any]:
    return {
        "query": "今天是几号",
        "fused": [
            {"url": "https://a/1", "title": "t", "snippet": "片段", "score": 0.9, "origin": "tavily"}
        ],
        "answerable_from_knowledge": False,
        "query_lang": "zh",
        "spec": {
            "fast": {
                "max_answer_chars": 3000,
                "retry": {
                    "max_attempts": 1,
                    "initial_interval_s": 0.01,
                    "backoff_factor": 2.0,
                    "jitter": False,
                },
            }
        },
        "errors": [],
        "chat_model_key": "qwen",
    }


def _synthesis_config() -> dict[str, Any]:
    return {
        "configurable": {
            "model_mapping": {
                "chat": {"options": {"qwen": "chat-standard"}, "default": "qwen"}
            }
        }
    }


async def test_synthesis_prompt_carries_time_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    block = _fixed_time_block(monkeypatch)
    model = _install_synthesis(monkeypatch)

    await synthesis.synthesis(_synthesis_state(), _synthesis_config())

    prompt_text = model.prompts[0][0].content
    assert block in prompt_text


async def test_synthesis_legacy_template_zero_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_time_block(monkeypatch)
    legacy = _strip_time_block(load_builtin_prompt("fast.synthesis"))
    original = synthesis.resolve_prompt
    monkeypatch.setattr(
        synthesis,
        "resolve_prompt",
        lambda key: legacy if key == "fast.synthesis" else original(key),
    )
    model = _install_synthesis(monkeypatch)

    await synthesis.synthesis(_synthesis_state(), _synthesis_config())

    prompt_text = model.prompts[0][0].content
    assert _ANCHOR_MARK not in prompt_text
    assert "{{time_block}}" not in prompt_text
    assert "今天是几号" in prompt_text  # 其余渲染面不变


# ---- deep_writer（deep.report_writer 渲染内联）----


class _FakeStreamModel:
    def __init__(self) -> None:
        self.prompts: list[Any] = []

    def astream(self, prompt: Any, config: Any = None, **kw: Any) -> Any:
        self.prompts.append(prompt)

        async def gen():
            yield _FakeChunk("## 报告\n正文[1]。")

        return gen()


def _install_writer(monkeypatch: pytest.MonkeyPatch) -> _FakeStreamModel:
    model = _FakeStreamModel()
    monkeypatch.setattr(deep_writer, "build_chat_model", lambda alias, **kw: model)
    monkeypatch.setattr(deep_writer, "emit_stage", lambda key, status, **kw: None)
    return model


def _writer_state() -> dict[str, Any]:
    return {
        "query": "最近一年有什么进展",
        "mode": "deep",
        "query_lang": "zh",
        "spec": {"deep": {"fuse_top_n": 10, "llm_timeout_s": 5}},
        "chat_model_key": "qwen",
        "outline": [{"section": "进展", "intent": "梳理进展"}],
        "subagent_reports": [],
        "collected_sources": [],
    }


async def test_deep_writer_prompt_carries_time_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    block = _fixed_time_block(monkeypatch)
    model = _install_writer(monkeypatch)

    await deep_writer.writer(_writer_state(), {"configurable": {"thread_id": "t"}})

    prompt = model.prompts[0]
    assert isinstance(prompt, str)
    assert block in prompt


async def test_deep_writer_legacy_template_zero_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_time_block(monkeypatch)
    legacy = _strip_time_block(load_builtin_prompt("deep.report_writer"))
    original = deep_writer.resolve_prompt
    monkeypatch.setattr(
        deep_writer,
        "resolve_prompt",
        lambda key: legacy if key == "deep.report_writer" else original(key),
    )
    model = _install_writer(monkeypatch)

    await deep_writer.writer(_writer_state(), {"configurable": {"thread_id": "t"}})

    prompt = model.prompts[0]
    assert isinstance(prompt, str)
    assert _ANCHOR_MARK not in prompt
    assert "{{time_block}}" not in prompt
    assert "第 1 节「进展」" in prompt  # 其余渲染面不变（outline sections_hint 注入）


# ---- 纯拼接静态断言（恒传键不 await 不 IO——沿 vision_note F8 先例）----


def test_render_sites_pass_time_block_key() -> None:
    """四渲染点源码均显式携带 time_block 键（恒传键面哨兵）。"""
    import inspect

    for func in (
        fast_rewrite._render_prompt,
        fast_rewrite._render_full_prompt,
        deep_planner._render_prompt,
    ):
        assert '"time_block"' in inspect.getsource(func), f"{func.__name__} 缺 time_block 键"
    assert '"time_block"' in inspect.getsource(synthesis.synthesis)
    assert '"time_block"' in inspect.getsource(deep_writer.writer)


# ---- L2 判例：纯时间题 direct（light 全职责路径，结构化输出 fixture mock）----


class _StrChain:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.prompts: list[str] = []

    async def ainvoke(self, prompt: Any, config: Any = None) -> Any:
        self.prompts.append(str(prompt))
        return self.script.pop(0)


class _StructuredModel:
    def __init__(self, chain: _StrChain) -> None:
        self._chain = chain

    def with_structured_output(self, schema: Any, *, method: str | None = None, **kw: Any) -> _StrChain:
        return self._chain


async def test_rewrite_full_path_pure_calendar_direct_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L2 判例（kill switch 缺省 → light 全职责路径）：纯时间推算题「今天是几号」
    输出 direct 并被承接（strategy=direct、answerable 强制 false——对齐纪律）；
    同一 prompt 携带时间锚（模型凭此推算），且含纯日历判据段。"""
    block = _fixed_time_block(monkeypatch)
    chain = _StrChain(
        [
            {
                "queries": ["今天是几号"],
                "query_type": "factoid",
                "answerable_from_knowledge": False,
                "search_strategy": "direct",
                "time_range": None,
                "memory_directive": None,
            }
        ]
    )
    monkeypatch.setattr(
        fast_rewrite, "build_light_model", lambda m: _StructuredModel(chain)
    )
    emitted: list[tuple[str, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        fast_rewrite,
        "emit_stage",
        lambda key, status, **kw: emitted.append((key, status, kw)),
    )
    spec = {
        "fast": {
            "type_query_map": {
                "factoid": [1, 2],
                "list": [2, 3],
                "comparison": [2, 4],
                "multi_facet": [3, 4],
                "temporal": [2, 3],
                "how_to": [1, 2],
                "other": [2, 3],
            },
            "llm_timeout_s": 30,
            "tool_timeout_s": 10,
            "turn_timeout_s": 60,
            "retry": {
                "max_attempts": 2,
                "initial_interval_s": 0.01,
                "backoff_factor": 2.0,
                "jitter": False,
            },
        }
    }
    config = {
        "configurable": {
            "thread_id": "th-1",
            "turn_id": "t-1",
            "model_mapping": {"light": "qwen3.5-4b-ollama"},
        }
    }

    update = await fast_rewrite.rewrite(
        {"query": "今天是几号", "query_lang": "zh", "spec": spec}, config
    )

    assert update["search_strategy"] == "direct"
    assert update["answerable_from_knowledge"] is False
    assert emitted[-1][2]["extra"]["strategy"] == "direct"
    prompt = chain.prompts[0]
    assert block in prompt
    assert "纯日历/时间推算" in prompt

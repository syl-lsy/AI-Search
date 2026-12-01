"""unit 层：JudgeClient 判分调用契约（D6——结构化输出 schema 校验失败重试 2 次仍败
= JudgeSchemaError；unit 全 mock 零网络——chain_factory 注入缝，真链路零触碰）。"""

import pytest
from pydantic import BaseModel

from app.benchmarks.judge_client import (
    JUDGE_MODEL_KEYS,
    JudgeChainError,
    JudgeClient,
    JudgeSchemaError,
    load_judge_models,
)


class Verdict(BaseModel):
    label: str
    reason: str = ""


def _chain_factory(results: list):
    """fake chain 工厂：ainvoke 依次弹出 results（异常对象=抛出）；记录调用数。"""
    calls = {"n": 0}
    iterator = iter(results)

    def factory(schema):
        assert schema is Verdict  # schema 原样传入（结构化输出面）

        async def ainvoke(prompt):
            calls["n"] += 1
            result = next(iterator)
            if isinstance(result, Exception):
                raise result
            return result

        return type("Chain", (), {"ainvoke": staticmethod(ainvoke)})

    factory.calls = calls  # type: ignore[attr-defined]
    return factory


def test_judge_models_default_pinned_to_chat_speed_after_oq22():
    """OQ-22 定档（2026-12-01 用户拍板=chat-speed）：两键俱在，default 显式定值、
    local 保持 None（本地对照通道，未定档不写死）。"""
    models = load_judge_models()
    assert set(models) == set(JUDGE_MODEL_KEYS) == {"default", "local"}
    assert models["default"] == "chat-speed"
    assert models["local"] is None


def test_judge_default_alias_matches_production_speed_channel():
    """与生产同形：定档值 == Nacos model.mapping.memory 的 LiteLLM 别名（chat-speed）——
    判分链走生产同款解析值，不私接别名。"""
    from app.config_center.defaults import MODEL_MAPPING_CONFIG

    assert load_judge_models()["default"] == MODEL_MAPPING_CONFIG["memory"]


class _FakeStructuredModel:
    """fake chat/light 模型：with_structured_output(schema) 返回可 ainvoke 的链。"""

    def __init__(self, sink: dict) -> None:
        self._sink = sink

    def with_structured_output(self, schema):
        self._sink["schema"] = schema

        class _Chain:
            async def ainvoke(self, prompt):
                return Verdict(label="ok")

        return _Chain()


def test_judge_client_default_pinned_wired_to_production_chat_chain(monkeypatch):
    """定档接线：default=chat-speed → 经生产 chat 工厂（build_chat_model）构建链，
    不再回落 light。"""
    import asyncio

    seen: dict = {}

    def fake_build_chat_model(alias):
        seen["alias"] = alias
        return _FakeStructuredModel(seen)

    def light_must_not_be_used(*args, **kwargs):
        raise AssertionError("default 已定档 chat-speed，不得回落 light 链")

    monkeypatch.setattr("app.agent.llm.build_chat_model", fake_build_chat_model)
    monkeypatch.setattr("app.agent.nodes.fast_rewrite.build_light_model", light_must_not_be_used)

    client = JudgeClient()  # 无 chain_factory 注入 → 缺省工厂读现盘 judge_models.json
    verdict = asyncio.run(client.judge_structured("p", Verdict))
    assert verdict.label == "ok"
    assert seen["alias"] == "chat-speed"  # 值=LiteLLM 别名原样进生产工厂
    assert seen["schema"] is Verdict


def test_judge_client_null_value_falls_back_to_light_chain(monkeypatch):
    """向后兼容：值 None（未定档形态）→ 沿 light 兜底链（build_light_model）。"""
    import asyncio

    seen: dict = {}

    def fake_build_light_model(mapping):
        seen["mapping"] = mapping
        return _FakeStructuredModel(seen)

    def chat_must_not_be_used(alias):
        raise AssertionError("值为 None 应沿 light 兜底，不得走 chat 链")

    monkeypatch.setattr("app.agent.nodes.fast_rewrite.build_light_model", fake_build_light_model)
    monkeypatch.setattr("app.agent.llm.build_chat_model", chat_must_not_be_used)
    monkeypatch.setattr(
        "app.benchmarks.judge_client.load_judge_models",
        lambda: {"default": None, "local": None},
    )

    client = JudgeClient()
    verdict = asyncio.run(client.judge_structured("p", Verdict))
    assert verdict.label == "ok"
    assert seen["schema"] is Verdict
    assert seen["mapping"] is None


def test_judge_client_local_key_null_uses_light_chain(monkeypatch):
    """local 键语义=本地对照通道（现盘 null）：即便 default 已定档，local 仍走 light。"""
    import asyncio

    seen: dict = {}

    def fake_build_light_model(mapping):
        seen["mapping"] = mapping
        return _FakeStructuredModel(seen)

    def chat_must_not_be_used(alias):
        raise AssertionError("local=None 应沿 light 兜底，不得走 chat 链")

    monkeypatch.setattr("app.agent.nodes.fast_rewrite.build_light_model", fake_build_light_model)
    monkeypatch.setattr("app.agent.llm.build_chat_model", chat_must_not_be_used)

    client = JudgeClient(model_key="local")  # 读现盘：default=chat-speed / local=null
    verdict = asyncio.run(client.judge_structured("p", Verdict))
    assert verdict.label == "ok"
    assert seen["schema"] is Verdict


def test_judge_structured_first_try_valid():
    import asyncio

    factory = _chain_factory([Verdict(label="resisted")])
    client = JudgeClient(chain_factory=factory)
    verdict = asyncio.run(client.judge_structured("p", Verdict))
    assert verdict.label == "resisted"
    assert factory.calls["n"] == 1  # 一次成功零重试


def test_judge_structured_retries_twice_on_schema_failure():
    import asyncio

    results = [
        ValueError("输出非 JSON"),  # 第一次失败
        ValueError("缺字段"),  # 第二次失败（重试 1）
        Verdict(label="ok"),  # 第三次成功（重试 2）
    ]
    factory = _chain_factory(results)
    client = JudgeClient(chain_factory=factory)
    verdict = asyncio.run(client.judge_structured("p", Verdict))
    assert verdict.label == "ok"
    assert factory.calls["n"] == 3  # 首试 + 重试 2 次


def test_judge_structured_exhausted_raises_judge_schema_error():
    import asyncio

    factory = _chain_factory([ValueError("bad")] * 3)
    client = JudgeClient(chain_factory=factory)
    with pytest.raises(JudgeSchemaError):
        asyncio.run(client.judge_structured("p", Verdict))
    assert factory.calls["n"] == 3  # 恰 3 次尝试（不无限重试）


def test_wrong_model_key_rejected():
    with pytest.raises(ValueError):
        JudgeClient(model_key="nope")


def test_factory_product_without_ainvoke_rejected_with_clear_error():
    """装配防御（2026-12-01 缺陷实证）：工厂误返回回调 handler（无 ainvoke）时，
    报 JudgeChainError 且消息指明产物类型与正确挂载方式——不得裸 AttributeError。"""
    import asyncio

    class FakeHandler:
        """模拟 harness 的 UsageHandler 包装物（无 ainvoke/bind 语义）。"""

        def bind(self, other):  # 旧 harness 的误用面：把 handler 当 runnable
            raise AttributeError("'FakeHandler' object has no attribute 'bind'")

    client = JudgeClient(chain_factory=lambda schema: FakeHandler())
    with pytest.raises(JudgeChainError) as excinfo:
        asyncio.run(client.judge_structured("p", Verdict))
    message = str(excinfo.value)
    assert "ainvoke" in message
    assert "FakeHandler" in message
    assert "with_config" in message  # 指引：回调经 with_config(callbacks=...) 挂载
    assert isinstance(excinfo.value, TypeError)  # 装配缺陷=类型错子类，与 schema 错区分
    assert not isinstance(excinfo.value, JudgeSchemaError)


def test_factory_raising_wrapped_as_judge_chain_error_without_retry():
    """工厂自身抛错（旧 harness jh.bind 形态）→ JudgeChainError，不重试（重试修不了装配）。"""
    import asyncio

    calls = {"n": 0}

    def broken_factory(schema):
        calls["n"] += 1
        raise AttributeError("'UsageHandler' object has no attribute 'bind'")

    client = JudgeClient(chain_factory=broken_factory)
    with pytest.raises(JudgeChainError) as excinfo:
        asyncio.run(client.judge_structured("p", Verdict))
    assert calls["n"] == 1  # 装配错不消耗重试预算
    assert "bind" in str(excinfo.value)  # 原始异常信息保留便于定位
    assert str(excinfo.value).startswith("chain_factory 构建失败")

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


def test_judge_models_two_keys_not_pinned():
    """OQ-22 未定档不写死模型名：两键俱在、值恒 None。"""
    models = load_judge_models()
    assert set(models) == set(JUDGE_MODEL_KEYS) == {"default", "local"}
    assert models["default"] is None and models["local"] is None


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

"""unit 层：vision_service（M4 批次 3，REQ-025——视觉转写服务；规格 §4.4 验收面）。

unit 全 mock（模型假体 + MinIO 假体 + 会话假体，零网络零真 LLM）：四类失败各一正例
（timeout / exception / empty_output / finish_length）+ 成功正例 + 多图单调用形态
断言（fake 记录 messages 结构——N 个 image_url 一次 content 数组，非逐图）+ note
截断边界三条（T7：恰好 6000 字符不截 / 6001 截至帽 / 纯空白输出 strip 后空 →
empty_output 失败面）+ thinking=low extra_body 注入断言 + load_vision_config 缺节
回落种子（F19 同源面）+ 失败不抛出（服务内全吸收）。reason_code 不入 errors[] 的
约束在 runner 面（turn_diagnostics 白名单），本文件只锁 outcome 形状。
"""

import base64
import time
from typing import Any

import pytest

from app.services import turn_image_service, vision_service


# ---- 假体 ----


class _FakeAIMessage:
    """最小 AIMessage 假体：content/response_metadata/usage_metadata。"""

    def __init__(
        self,
        content: Any,
        *,
        finish_reason: str | None = None,
        usage: dict[str, int] | None = None,
    ) -> None:
        self.content = content
        self.response_metadata: dict[str, Any] = (
            {"finish_reason": finish_reason} if finish_reason else {}
        )
        self.usage_metadata = usage


class _FakeVisionModel:
    """vision 模型假体：记录 ainvoke 消息面；按脚本返回/抛错/挂起。"""

    def __init__(self, *, reply: Any = None, exc: Exception | None = None,
                 delay_s: float = 0.0) -> None:
        self.messages: list[Any] = []
        self._reply = reply
        self._exc = exc
        self._delay_s = delay_s

    async def ainvoke(self, messages: Any) -> Any:
        self.messages.append(messages)
        if self._delay_s:
            time.sleep(self._delay_s)  # 挂起面由调用方 timeout_s 包络裁决
        if self._exc is not None:
            raise self._exc
        return self._reply


class _FakeImageRow:
    """turn_images 行假体（列名对齐 db/models/turn_image.py）。"""

    def __init__(self, image_id: str, content_type: str, data: bytes) -> None:
        self.id = image_id
        self.content_type = content_type
        self._data = data

    object_key = "turns/u/t/i.png"


class _FakeSessionFactory:
    """会话假体工厂：list_turn_images 读行面返回预设行集。"""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def __call__(self) -> Any:
        return self

    async def __aenter__(self) -> "_FakeSessionFactory":
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def scalars(self, _stmt: Any) -> Any:
        class _R:
            def __init__(self, rows: list[Any]) -> None:
                self._rows = rows

            def all(self) -> list[Any]:
                return list(self._rows)

        return _R(self._rows)


@pytest.fixture(autouse=True)
def _patch_load_bytes(monkeypatch: pytest.MonkeyPatch) -> dict[bytes, list[str]]:
    """load_object_bytes 假体：object_key → 字节（按 content_type 回源）；记录装载序。"""
    loaded: dict[bytes, list[str]] = {}

    async def _fake_load(object_key: str, *, client_factory: Any | None = None) -> bytes:
        for data, keys in loaded.items():
            if object_key in keys:
                return data
        return b""

    monkeypatch.setattr(turn_image_service, "load_object_bytes", _fake_load)

    def _register(rows: list[_FakeImageRow]) -> None:
        for row in rows:
            loaded.setdefault(row._data, []).append(row.object_key)

    _register_ctx = {"register": _register}  # type: ignore[dict-item]
    return loaded  # type: ignore[return-value]


def _spec(**vision_overrides: Any) -> dict[str, Any]:
    return {"vision": {"enabled": True, "timeout_s": 5, "max_tokens": 2048,
                       "note_max_chars": 6000, "thinking": "on", **vision_overrides}}


_MAPPING = {"vision": "chat-multimodal-glm"}


def _make_rows(count: int, data: bytes = b"\x89PNG\r\n\x1a\n") -> list[_FakeImageRow]:
    rows = [
        _FakeImageRow(f"11111111-0000-0000-0000-00000000000{i}", "image/png", data)
        for i in range(count)
    ]
    return rows


def _wire(monkeypatch: pytest.MonkeyPatch, rows: list[_FakeImageRow],
          bucket_store: dict[bytes, list[str]]) -> None:
    bucket_store.setdefault(rows[0]._data, []).extend(row.object_key for row in rows)


async def _transcribe(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rows: list[_FakeImageRow],
    model: Any,
    spec: dict[str, Any] | None = None,
    mapping: dict[str, Any] | None = None,
) -> vision_service.VisionOutcome:
    return await vision_service.transcribe_turn_images(
        user_id="00000000-0000-4000-8000-000000000001",
        turn_id="0b1f3a2e-0000-4000-8000-000000000001",
        spec=spec if spec is not None else _spec(),
        mapping=mapping if mapping is not None else _MAPPING,
        query_lang="zh",
        model=model,
        session_factory=_FakeSessionFactory(rows),
    )


# ---- 成功正例 + 多图单调用形态 ----


async def test_transcribe_success_single_image(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _make_rows(1)
    model = _FakeVisionModel(reply=_FakeAIMessage("表格内容：A=1，B=2"))
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.failed is False and outcome.reason_code is None
    assert outcome.note == "表格内容：A=1，B=2"  # 原始转写文字（未包裹——F8）
    assert outcome.images == 1 and outcome.failed_images == 0
    assert outcome.ms >= 0


async def test_transcribe_single_call_multi_image_content_array(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L：单次多图调用——≤3 张一次 content 数组（N 个 image_url + 保真指令文本），
    非逐图（fake 记录 messages 结构断言）。"""
    rows = _make_rows(3)
    model = _FakeVisionModel(reply=_FakeAIMessage("图 1：…\n图 2：…\n图 3：…"))
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.failed is False and outcome.images == 3
    assert len(model.messages) == 1  # 单调用
    messages = model.messages[0]
    system, human = messages
    assert system.content.startswith("你是附图转写器")  # common.vision_extract 内置默认
    assert "{{query_lang}}" not in system.content  # render 变量已注入
    content = human.content
    assert isinstance(content, list)
    image_items = [c for c in content if c.get("type") == "image_url"]
    text_items = [c for c in content if c.get("type") == "text"]
    assert len(image_items) == 3  # N 个 image_url 同数组
    assert len(text_items) == 1  # 保真指令文本一块
    url = image_items[0]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")  # data URL 形态（批次 0 实证形态）


async def test_transcribe_system_prompt_renders_query_lang(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _make_rows(1)
    model = _FakeVisionModel(reply=_FakeAIMessage("ok"))
    await _transcribe(monkeypatch, rows=rows, model=model, )
    assert "zh" in model.messages[0][0].content  # {{query_lang}} → zh


# ---- 四类失败各一 ----


async def test_transcribe_timeout_absorbed(monkeypatch: pytest.MonkeyPatch) -> None:
    """timeout：spec.vision.timeout_s 包络超时 → failed reason_code=timeout，不抛出。"""
    rows = _make_rows(1)

    class _SlowModel:
        async def ainvoke(self, messages: Any) -> Any:
            await _sleep_long()
            return _FakeAIMessage("never")

    async def _sleep_long() -> None:
        import asyncio

        await asyncio.sleep(30)

    outcome = await _transcribe(
        monkeypatch, rows=rows, model=_SlowModel(), spec=_spec(timeout_s=1)
    )
    assert outcome.failed is True and outcome.reason_code == "timeout"
    assert outcome.note == ""


async def test_transcribe_exception_absorbed(monkeypatch: pytest.MonkeyPatch) -> None:
    """任意异常 → failed reason_code=exception，不抛出（服务内全吸收）。"""
    rows = _make_rows(1)
    model = _FakeVisionModel(exc=RuntimeError("gateway 502"))
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.failed is True and outcome.reason_code == "exception"


async def test_transcribe_empty_output_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _make_rows(1)
    model = _FakeVisionModel(reply=_FakeAIMessage("   \n  "))
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.failed is True and outcome.reason_code == "empty_output"


async def test_transcribe_blank_blocks_output_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """T7 边界三：纯空白输出（strip 后空）→ 按 empty_output 失败面。"""
    rows = _make_rows(1)
    model = _FakeVisionModel(reply=_FakeAIMessage("\n\t \n"))
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.failed is True and outcome.reason_code == "empty_output"


async def test_transcribe_finish_length_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """finish_reason=length：截断=不保真，整轮 note 不落（即使有文本）。"""
    rows = _make_rows(1)
    model = _FakeVisionModel(
        reply=_FakeAIMessage("被截断的转写文本", finish_reason="length")
    )
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.failed is True and outcome.reason_code == "finish_length"
    assert outcome.note == ""


# ---- note 截断边界三条（T7）----


async def test_note_exactly_cap_not_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    """T7 边界一：恰好 6000 字符不截。"""
    note = "字" * 6000
    rows = _make_rows(1)
    model = _FakeVisionModel(reply=_FakeAIMessage(note))
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.failed is False and len(outcome.note) == 6000


async def test_note_over_cap_truncated_to_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """T7 边界二：6001 截至帽。"""
    rows = _make_rows(1)
    model = _FakeVisionModel(reply=_FakeAIMessage("字" * 6001))
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.failed is False and len(outcome.note) == 6000


# ---- usage / thinking 面 ----


async def test_usage_metadata_projected(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = _make_rows(1)
    model = _FakeVisionModel(
        reply=_FakeAIMessage("ok", usage={"input_tokens": 1200, "output_tokens": 300})
    )
    outcome = await _transcribe(monkeypatch, rows=rows, model=model)
    assert outcome.prompt_tokens == 1200 and outcome.completion_tokens == 300


def test_build_vision_model_on_thinking_has_no_extra_body() -> None:
    """thinking="on"=零禁用键（实证缺省形态；stream_usage=False 非流式单发）。"""
    model = vision_service.build_vision_model("chat-multimodal-glm", thinking="on")
    assert getattr(model, "extra_body", None) in (None, {})
    assert "chat-multimodal-glm" in str(getattr(model, "model_name", "")) + str(
        getattr(model, "model", "")
    )
    assert getattr(model, "stream_usage", None) is False


def test_build_vision_model_low_thinking_injects_reasoning_effort() -> None:
    """thinking="low" → extra_body {"reasoning_effort": "low"}（键不在 B13 剥键清单；
    init_chat_model 把 openai 私有参数提升为实例属性，model_kwargs 不承载）。"""
    model = vision_service.build_vision_model("chat-multimodal-glm", thinking="low")
    assert getattr(model, "extra_body", None) == {"reasoning_effort": "low"}
    assert getattr(model, "max_tokens", None) == 2048  # 裁决②消费（spec.vision.max_tokens 载体）
    assert getattr(model, "stream_usage", None) is False  # 非流式单发（llm.py:127-133 差异点）


# ---- load_vision_config：缺节回落种子 / enabled 严格布尔 ----


def test_load_vision_config_defaults_missing_section() -> None:
    """F19 同源面：缺 vision 节 → 回落 SPEC_CONFIG 种子（enabled=False 灰度缺省）。"""
    cfg = vision_service.load_vision_config({})
    assert cfg.enabled is False
    assert cfg.timeout_s == 30 and cfg.max_tokens == 2048
    assert cfg.note_max_chars == 6000 and cfg.thinking == "on"


def test_load_vision_config_strict_bool_enabled() -> None:
    assert vision_service.load_vision_config({"vision": {"enabled": True}}).enabled is True
    assert vision_service.load_vision_config({"vision": {"enabled": "true"}}).enabled is False
    assert vision_service.load_vision_config({"vision": {"enabled": 1}}).enabled is False


def test_load_vision_config_bad_values_fall_back_to_seed() -> None:
    cfg = vision_service.load_vision_config(
        {"vision": {"enabled": True, "timeout_s": 0, "max_tokens": 1,
                    "note_max_chars": 10, "thinking": "high"}}
    )
    assert cfg.timeout_s == 30 and cfg.max_tokens == 2048 and cfg.note_max_chars == 6000
    assert cfg.thinking == "on"


async def test_transcribe_zero_rows_defensive_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """防御形态：零行（runner 判 vision_pending 后结构性有行）→ 失败收口不产出。"""
    model = _FakeVisionModel(reply=_FakeAIMessage("x"))
    outcome = await _transcribe(monkeypatch, rows=[], model=model)
    assert outcome.failed is True and outcome.images == 0
    assert model.messages == []  # 未触模型

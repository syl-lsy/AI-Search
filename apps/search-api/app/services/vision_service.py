"""视觉转写服务（M4 批次 3，REQ-025——TurnRunner 图外前置步骤消费件）。

职责（规格 `.zcode/tmp/m4-b3-multimodal-spec-20261201.md` §1/§4.4）：读 turn_images
行 → load 原图字节 → 重编 base64 data URL → **单次多图调用**（≤3 张一次 content
数组，非逐图——L）视觉模型全量保真转写 → note 提取/截断/失败归因。

失败语义（**服务内全吸收、不抛出**——runner 侧按无图轮继续）：
- 四类失败归 `vision_failed` 诊断码（超时 / 任意异常 / 空输出 / finish_reason=length
  ——截断=不保真，整轮 note 不落）；失败返回 `VisionOutcome(note="", failed=True,
  reason_code=...)`；`reason_code` **不入 errors[]**（T12 残留修正：errors[] 白名单
  只透传 code/stage/count 三键，reason_code 走 AgentLog/Langfuse 观测通道），
  `vision_failed` code 恒一不按 reason 分裂 code；
- 模型通道（B）：`model.mapping.vision` 别名（validator min_length=1 兜底）+
  `spec.vision.thinking`——`"on"`=零禁用键（llm.py:121 口径）；`"low"`=extra_body
  `{"reasoning_effort":"low"}`（键名不在 B13 剥键清单，llm.py:49-50 实证）；
  构造 kwargs 同 llm.py:127-133（litellm_settings.base_url/api_key、
  **stream_usage=False——非流式单发**），自持模型构造不动共享 `build_chat_model`
  签名（零波及既有调用点）；
- 包络：`asyncio.timeout(spec.vision.timeout_s)`（T18：契约 v1.55 键名 timeout_s
  逐字），位于轮级 asyncio.timeout 之外自持包络（A——失败不抛出）。

注入边界（F8）：outcome.note=**原始转写文字（未包裹）**——注入链（注入过滤 →
转义 → `<external_content>` 包裹）由 runner 前置步骤经 `app/agent/vision_note.py`
消费 outcome 后执行；本服务零过滤零转义零包裹。

观测：prompt_tokens/completion_tokens（usage_metadata）/ms/张数入 outcome——
failed_images/prompt_tokens/completion_tokens 不进 timing.vision 载体（api.md
§2.5 v1.49 三键逐字 {image_count,note_chars,ms}），usage 走 Langfuse generation
观测通道。
"""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.agent.prompts import render_prompt, resolve_prompt
from app.config_center.defaults import SPEC_CONFIG
from app.core.config import litellm_settings
from app.core.logger import AgentLog
from app.db.session import get_session_factory
from app.services import turn_image_service

__all__ = [
    "VisionConfig",
    "VisionOutcome",
    "build_vision_model",
    "load_vision_config",
    "transcribe_turn_images",
]

#: spec.vision 缺键回落源（种子单一事实源；缺节回落整节——F19 缺节合法）
_VISION_SEED: dict[str, Any] = dict(SPEC_CONFIG.get("vision") or {})

#: 多模态 user content 首块保真指令文本（逐图分节与 prompt 纪律互补；图中原文保留）
_FAITHFUL_INSTRUCTION = (
    "以下是本轮用户提问随附的全部图片（按提交顺序编号），请按系统指令全量保真转写，"
    "每张图独立成节（图 1、图 2……），逐表逐轴逐标记值忠实转写，不臆造、不遗漏。"
)

_VISION_MODEL_PROVIDER = "openai_reasoning"


@dataclass(frozen=True)
class VisionOutcome:
    """单轮转写产物（frozen dataclass；note=原始转写文字未包裹——F8）。"""

    note: str
    failed: bool
    reason_code: str | None  # timeout|exception|empty_output|finish_length|disabled
    ms: int
    images: int
    failed_images: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


@dataclass(frozen=True)
class VisionConfig:
    """spec.vision 运行配置（缺键回落种子值——validator 之外的运行面第二道防线）。"""

    enabled: bool
    timeout_s: int
    max_tokens: int
    note_max_chars: int
    thinking: str


def load_vision_config(spec: Mapping[str, Any] | None) -> VisionConfig:
    """spec.vision 节 → VisionConfig（缺节/缺键回落 SPEC_CONFIG 种子——F19 缺节合法，
    G3 灰度键缺省关；enabled 非严格 true 一律按关——kill switch 纪律镜像
    load_safety_config 的严格布尔判定）。"""
    section = spec.get("vision") if isinstance(spec, Mapping) else None
    section = section if isinstance(section, Mapping) else {}
    return VisionConfig(
        enabled=section.get("enabled") is True,
        timeout_s=_int_or(section.get("timeout_s"), _VISION_SEED.get("timeout_s"), 30, 1),
        max_tokens=_int_or(section.get("max_tokens"), _VISION_SEED.get("max_tokens"), 2048, 256),
        note_max_chars=_int_or(section.get("note_max_chars"), _VISION_SEED.get("note_max_chars"), 6000, 200),
        thinking=_thinking_or(section.get("thinking")),
    )


def _int_or(value: Any, seed: Any, default: int, floor: int) -> int:
    """整数闸：非数/越下限回落种子值再回落缺省（guard 不抛，沿 llm_timeout_s 先例）。"""
    for candidate in (value, seed, default):
        if isinstance(candidate, bool) or not isinstance(candidate, int):
            continue
        if candidate >= floor:
            return candidate
    return default


def _thinking_or(value: Any) -> str:
    return value if value in ("on", "low") else str(_VISION_SEED.get("thinking") or "on")


def build_vision_model(alias: str, *, thinking: str = "on", max_tokens: int = 2048) -> Any:
    """vision 模型实例（自持构造——llm.build_chat_model 同形 kwargs，零签名波及）。

    `stream_usage=False`：非流式单发（ainvoke），usage 自响应 usage_metadata 读取，
    不走流式尾帧（llm.py:127-133 形态差异点，其余逐形一致）。
    `max_tokens`：裁决②单次转写调用输出帽（spec.vision.max_tokens 热更键消费）。
    `thinking="low"` → extra_body `{"reasoning_effort": "low"}`（键名不在 B13 剥键
    清单——llm.py:49-50 实证）；`"on"` → 零禁用键注入（=实证缺省形态）。
    """
    import app.utils.reasoning_chat_model  # noqa: F401 —— 注册副作用（幂等）
    from langchain.chat_models import init_chat_model
    from pydantic import SecretStr

    kwargs: dict[str, Any] = {
        "model": alias,
        "model_provider": _VISION_MODEL_PROVIDER,
        "base_url": str(litellm_settings.base_url),
        "api_key": SecretStr(litellm_settings.api_key.get_secret_value()),
        "stream_usage": False,
        "max_tokens": int(max_tokens),
    }
    if thinking == "low":
        kwargs["extra_body"] = {"reasoning_effort": "low"}
    return init_chat_model(**kwargs)


def _extract_text(message: Any) -> str:
    """AIMessage text 块拼接（reasoning/thinking 块不进 note——与 _extract_deltas
    同口径：仅 str content 与 text 块参与）。"""
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def _finish_reason(message: Any) -> str | None:
    """finish_reason 读取（openai 兼容面：response_metadata 优先，additional_kwargs
    兜底——R8 ReasoningChatModel 私有演进面防御）。"""
    metadata = getattr(message, "response_metadata", None)
    if isinstance(metadata, Mapping) and metadata.get("finish_reason"):
        return str(metadata["finish_reason"])
    kwargs = getattr(message, "additional_kwargs", None)
    if isinstance(kwargs, Mapping) and kwargs.get("finish_reason"):
        return str(kwargs["finish_reason"])
    return None


def _usage_of(message: Any) -> tuple[int | None, int | None]:
    """usage_metadata → (prompt_tokens, completion_tokens)（langchain 标准形态；
    缺失返回 (None, None)——观测面缺省不伪造）。"""
    usage = getattr(message, "usage_metadata", None)
    if not isinstance(usage, Mapping):
        return None, None
    prompt = usage.get("input_tokens")
    completion = usage.get("output_tokens")
    return (
        int(prompt) if isinstance(prompt, int) else None,
        int(completion) if isinstance(completion, int) else None,
    )


async def transcribe_turn_images(
    *,
    user_id: str,
    turn_id: str,
    spec: Mapping[str, Any],
    mapping: Mapping[str, Any],
    query_lang: str = "en",
    model: Any | None = None,
    session_factory: Any | None = None,
    client_factory: Any | None = None,
) -> VisionOutcome:
    """该轮附图 → 全量保真转写 note（服务内全吸收、不抛出；§4.4 判定序）。

    `model`/`session_factory`/`client_factory` 注入面供单测假体直构（生产缺省走
    `build_vision_model` / `get_session_factory` / MinIO 缺省工厂）。
    """
    cfg = load_vision_config(spec)
    started = time.monotonic()
    factory = session_factory if session_factory is not None else get_session_factory()
    async with factory() as session:
        rows = await turn_image_service.list_turn_images(session, turn_id)
    if not rows:
        # 防御形态（runner 判 vision_pending 后结构性有行）：零行按失败收口不产出
        return VisionOutcome(
            note="", failed=True, reason_code="empty_output",
            ms=0, images=0,
        )
    alias = str(mapping.get("vision") or "") if isinstance(mapping, Mapping) else ""
    if not alias:  # validator min_length=1 兜底之外的第二道防线
        AgentLog(
            message="vision 转写跳过：model.mapping.vision 别名缺失",
            graph="vision",
        ).warning()
        return VisionOutcome(
            note="", failed=True, reason_code="exception",
            ms=0, images=len(rows),
        )
    chat_model = (
        model
        if model is not None
        else build_vision_model(alias, thinking=cfg.thinking, max_tokens=cfg.max_tokens)
    )
    # 装载原图字节 → 重编 base64 data URL（content_type 回源行值——存储时经魔数判定）
    data_urls: list[str] = []
    failed_images = 0
    for row in rows:
        try:
            data = await turn_image_service.load_object_bytes(
                row.object_key, client_factory=client_factory
            )
        except Exception as exc:  # noqa: BLE001 —— 单图装载失败计数，不整体失败
            failed_images += 1
            AgentLog(
                message=(
                    f"附图对象装载失败（计入 failed_images）："
                    f"image={row.id} {type(exc).__name__}"
                ),
                graph="vision",
            ).warning()
            continue
        data_urls.append(f"data:{row.content_type};base64,{base64.b64encode(data).decode()}")
    if not data_urls:
        return VisionOutcome(
            note="", failed=True, reason_code="exception",
            ms=int((time.monotonic() - started) * 1000), images=len(rows),
            failed_images=failed_images,
        )
    messages: list[Any] = _build_messages(cfg, query_lang, data_urls)
    try:
        async with asyncio.timeout(cfg.timeout_s):
            response = await chat_model.ainvoke(messages)
    except TimeoutError:
        return VisionOutcome(
            note="", failed=True, reason_code="timeout",
            ms=int((time.monotonic() - started) * 1000), images=len(data_urls),
            failed_images=failed_images,
        )
    except Exception as exc:  # noqa: BLE001 —— 任意异常全吸收（失败不抛出，A）
        AgentLog(
            message=f"vision 转写调用失败：{type(exc).__name__}（reason_code=exception）",
            graph="vision",
        ).warning()
        return VisionOutcome(
            note="", failed=True, reason_code="exception",
            ms=int((time.monotonic() - started) * 1000), images=len(data_urls),
            failed_images=failed_images,
        )
    prompt_tokens, completion_tokens = _usage_of(response)
    ms = int((time.monotonic() - started) * 1000)
    if _finish_reason(response) == "length":
        # 截断=不保真（裁决②全量保真），整轮 note 不落
        return VisionOutcome(
            note="", failed=True, reason_code="finish_length",
            ms=ms, images=len(data_urls), failed_images=failed_images,
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
        )
    note = _extract_text(response).strip()
    if not note:
        # 空输出/纯空白输出 → empty_output 失败面（T7 边界三条之一）
        return VisionOutcome(
            note="", failed=True, reason_code="empty_output",
            ms=ms, images=len(data_urls), failed_images=failed_images,
            prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
        )
    if len(note) > cfg.note_max_chars:
        note = note[: cfg.note_max_chars]  # note 硬帽截断（裁决②）
    return VisionOutcome(
        note=note, failed=False, reason_code=None,
        ms=ms, images=len(data_urls), failed_images=failed_images,
        prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
    )


def _build_messages(cfg: VisionConfig, query_lang: str, data_urls: list[str]) -> list[Any]:
    """单次多图调用消息面（L）：system=common.vision_extract（render 变量恒传
    query_lang）；user=多模态 content 数组（保真指令文本 + N 个 image_url）。

    import 局部化：unit 全 mock 面不触 langchain 消息类之外的重量导入路径。
    """
    from langchain_core.messages import HumanMessage, SystemMessage

    system_text = render_prompt(
        resolve_prompt("common.vision_extract"), {"query_lang": query_lang}
    )
    # 元素类型并集对齐 HumanMessage.content 形参（str | list[str | dict] | None）：
    # list 不变性下 list[dict[str, Any]] 不可赋给 list[str | dict[Any, Any]]（pyright reportArgumentType）
    content: list[str | dict[str, Any]] = [{"type": "text", "text": _FAITHFUL_INSTRUCTION}]
    content.extend(
        {"type": "image_url", "image_url": {"url": url}} for url in data_urls
    )
    return [
        SystemMessage(content=system_text),
        HumanMessage(content=content),
    ]

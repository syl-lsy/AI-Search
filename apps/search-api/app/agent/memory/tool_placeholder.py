"""OQ-45 deep 轮内工具结果占位符化（确定性三级压缩之二——纯函数 + wrap_model_call 中间件）。

契约锚：立项文档 §4.1 OQ-45（2026-12-03 用户认可）/ ARCH v1.96 §6.5「deep 轮内工具
结果占位符化」/ nacos-config v1.57 `deep.compact.tool_placeholder`（enabled 缺省
**true**〔契约默认=开启〕、keep_recent 缺省 4）。

**确定性模板**（零 LLM）：最近 keep_recent 条工具结果保全文（recency 窗口），更早的
逐条替换为 `[tool:{name} {args} → {一行结果摘要}…（约 {n} 字符；已省略，非空非失败）]`
——诚实标注「已省略（非空非失败）」防模型误读为失败重试或编造省略内容；空结果不伪装
（不产「非空」谎报）。

**结构性安全（契约关键约束）**：引用链走 state 字段不走 messages——deep 的 sources/
ref_no 账本在 `_Recorder`/DeepState，消息侧占位符化**结构性不可能破坏 [n]↔sources
一致性**；占位符仅改 LLM 视野（wrap_model_call request 级），**持久 state 零触碰**
（子代理终态 messages 不经此处修改——R8/R16 上游私有状态 API 零依赖）。

**生效面**：只对 deep research 子代理工具循环装配（`deep_research.subagent_spec`
middleware 尾插）；fast 线程级通道维持 ADR-M3 契约不动；enabled=false 热更回落=
逐字节现状（handler 原样直通）。

版本锁定护栏（R8/R16 同级）注：中间件仅实现 langchain.agents.middleware 公共基类
`AgentMiddleware` 的 `wrap_model_call/awrap_model_call` 钩子与 `ModelRequest.override`
公共构造器（langchain 官方 context_editing 中间件同款形态），零上游私有 API。
"""

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from copy import deepcopy
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

try:  # langchain agents middleware（deepagents 同栈；0.7.32 依赖链自带）
    from langchain.agents.middleware.types import AgentMiddleware, ModelRequest
except ImportError:  # pragma: no cover —— 上游私有演进面护栏（R8/R16）：缺失即显式失败
    raise ImportError(
        "langchain.agents.middleware.types 不可导入——deepagents/langchain 版本漂移，"
        "须先跑版本锁定护栏（R8/R16）再调整本导入"
    )

__all__ = [
    "DEFAULT_KEEP_RECENT",
    "PLACEHOLDER_OMITTED_MARK",
    "ToolResultPlaceholderMiddleware",
    "placeholderize_tool_results",
    "resolve_tool_placeholder_config",
]

#: recency 窗口缺省（nacos-config v1.57 契约默认）
DEFAULT_KEEP_RECENT = 4

#: 入参摘要上限（字符）
_ARGS_SUMMARY_MAX = 120
#: 结果一行摘要上限（字符）
_HEADLINE_MAX = 80
#: 诚实省略标记（契约模板逐字成分——防模型误读为失败）
PLACEHOLDER_OMITTED_MARK = "已省略（非空非失败）"
#: 失败结果诚实省略标记（批次 2b P2-2：status=error 甄别——失败不谎报「非空非失败」）
PLACEHOLDER_FAILED_MARK = "已省略（失败）"
#: 占位符摘要段包裹类型（批次 2b P3-c：外部内容包裹纪律——摘要段自外部工具结果派生，
#: 以独立 type 标注来源形态，与 ARCH §6.4.3 包裹隔离同构）
PLACEHOLDER_WRAP_TYPE = "tool_placeholder"


def resolve_tool_placeholder_config(spec: Any) -> tuple[bool, int]:
    """`spec.deep.compact.tool_placeholder` 解析 → (enabled, keep_recent)。

    缺省=开启 + 4（契约默认）；enabled 非布尔/keep_recent 非正整数逐键回落缺省
    （validator 拒收之外的消费面防线——kb_route 同款回落口径）。
    """
    enabled, keep_recent = True, DEFAULT_KEEP_RECENT
    deep = spec.get("deep") if isinstance(spec, Mapping) else None
    compact = deep.get("compact") if isinstance(deep, Mapping) else None
    section = compact.get("tool_placeholder") if isinstance(compact, Mapping) else None
    if isinstance(section, Mapping):
        if isinstance(section.get("enabled"), bool):
            enabled = section["enabled"]
        value = section.get("keep_recent")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            keep_recent = value
    return enabled, keep_recent


def _args_by_call_id(messages: Sequence[Any]) -> dict[Any, str]:
    """tool_call_id → 入参 JSON 摘要映射（扫 AIMessage.tool_calls——ToolMessage 自身
    不携带调用参数；缺失/畸形防御跳过）。"""
    mapping: dict[Any, str] = {}
    for message in messages:
        if not isinstance(message, AIMessage):
            continue
        for call in getattr(message, "tool_calls", None) or []:
            if not isinstance(call, Mapping) or call.get("id") is None:
                continue
            args = call.get("args")
            try:
                text = json.dumps(args, ensure_ascii=False) if args is not None else ""
            except (TypeError, ValueError):
                text = str(args)
            text = text.strip()
            if len(text) > _ARGS_SUMMARY_MAX:
                text = text[:_ARGS_SUMMARY_MAX] + "…"
            mapping[call["id"]] = text
    return mapping


def _strip_external_content_tags(text: str) -> str:
    """结果摘要段剥 `<external_content ...>` 包裹标记（占位符一行摘要取正文——
    标记实体化形态可能含转义实体，一并折叠）。"""
    out: list[str] = []
    depth = 0
    index = 0
    while index < len(text):
        if text.startswith("<external_content", index):
            end = text.find(">", index)
            if end >= 0:
                index = end + 1
                depth += 1
                continue
        if depth and text.startswith("</external_content>", index):
            end = text.find(">", index)
            if end >= 0:
                index = end + 1
                depth -= 1
                continue
        if not depth:
            out.append(text[index])
        index += 1
    return "".join(out).strip()


def _headline(content: str) -> str:
    """结果一行摘要：首行、剥包裹标记、≤80 字符（超长省略号截断）。"""
    first_line = content.strip().splitlines()[0].strip() if content.strip() else ""
    first_line = _strip_external_content_tags(first_line)
    if len(first_line) > _HEADLINE_MAX:
        first_line = first_line[:_HEADLINE_MAX] + "…"
    return first_line


def placeholderize_tool_results(
    messages: Any, *, keep_recent: int = DEFAULT_KEEP_RECENT
) -> list[BaseMessage]:
    """子代理消息序列 → 占位符化副本（纯函数：输入零变更、返回新列表）。

    规则：以 **ToolMessage** 为结果单位倒序计数——最近 keep_recent 条保全文，更早的
    非空结果替换为同 `tool_call_id`/`name` 的占位符 ToolMessage（AI tool_call 配对
    完整性保持——模型侧消息契约不破坏）；空结果原样（不伪装「非空」）；无配对
    tool_call 的孤儿结果降级为无入参占位符。
    """
    if not isinstance(messages, (list, tuple)):
        return []
    try:
        keep = int(keep_recent)
    except (TypeError, ValueError):
        keep = DEFAULT_KEEP_RECENT
    keep = max(0, keep)
    tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
    if len(tool_messages) <= keep:
        return list(messages)
    args_map = _args_by_call_id(messages)
    # keep=0 边界：全部结果进占位符面（[:-0] 空切片陷阱——显式分支）
    older = tool_messages if keep == 0 else tool_messages[:-keep]
    # P2-2（批次 2b）：判定面维持「非空」前提（空结果不伪装——含空失败结果），
    # **构造面纳入 status=error 甄别**：失败结果占位符改用失败诚实标注（不谎报
    # 「非空非失败」）+ 原 status 透传（模型侧结构化失败通道不因占位符化丢失）。
    placeholder_ids = {id(m) for m in older if str(m.content or "").strip()}
    out: list[BaseMessage] = []
    for message in messages:
        if id(message) not in placeholder_ids:
            out.append(message)
            continue
        args = args_map.get(message.tool_call_id, "")
        content = str(message.content or "")
        summary = _headline(content)
        args_segment = f" {args}" if args else ""
        # P3-c（批次 2b）：摘要段补 <external_content type="tool_placeholder"> 包裹
        # （摘要自外部工具结果派生——包裹纪律照常适用；剥标签后重包防同名嵌套）
        summary_segment = (
            f' → <external_content type="{PLACEHOLDER_WRAP_TYPE}">{summary}</external_content>'
            if summary
            else ""
        )
        is_error = getattr(message, "status", None) == "error"
        omitted_mark = PLACEHOLDER_FAILED_MARK if is_error else PLACEHOLDER_OMITTED_MARK
        placeholder = (
            f"[tool:{message.name or 'tool'}{args_segment}{summary_segment}"
            f"（约 {len(content)} 字符；{omitted_mark}）]"
        )
        placeholder_message = ToolMessage(
            content=placeholder,
            tool_call_id=message.tool_call_id,
            name=message.name,
        )
        if is_error:
            # P2-2：原 status 透传（ToolMessage.status 默认 None——仅 error 覆写，
            # 非 error 占位符维持缺省形态零变化）
            placeholder_message.status = "error"
        out.append(placeholder_message)
    return out


@dataclass
class _Config:
    enabled: bool
    keep_recent: int


class ToolResultPlaceholderMiddleware(AgentMiddleware):
    """deep research 子代理中间件（OQ-45 二级）：wrap_model_call 面占位符化。

    - 构造注入 Agent Spec 快照（OQ-11 轮内快照同源——`resolve_tool_placeholder_config`）；
    - enabled=false：handler 原样直通（热更回落=逐字节现状）；
    - enabled=true：deepcopy 消息 → 纯函数占位符化 → `request.override(messages=…)`
      （langchain 官方公共构造器——context_editing 中间件同款形态；**持久 state 零
      触碰**——压缩只改 LLM 视野，子代理终态/引用链不受影响）。
    """

    def __init__(self, *, spec: Any = None) -> None:
        enabled, keep_recent = resolve_tool_placeholder_config(spec)
        self._config = _Config(enabled=enabled, keep_recent=keep_recent)

    # ---- 测试缝（ModelRequest 构造依赖运行时上下文——单测以最小 request 假体直构）----
    def _build_fake_request(self, messages: Sequence[BaseMessage]) -> Any:
        return ModelRequest(model=None, messages=list(messages))  # type: ignore[arg-type]

    def wrap_model_call(
        self,
        request: Any,
        handler: Callable[[Any], Any],
    ) -> Any:
        if not self._config.enabled or not request.messages:
            return handler(request)
        edited = placeholderize_tool_results(
            deepcopy(list(request.messages)), keep_recent=self._config.keep_recent
        )
        return handler(request.override(messages=edited))

    async def awrap_model_call(
        self,
        request: Any,
        handler: Callable[[Any], Awaitable[Any]],
    ) -> Any:
        if not self._config.enabled or not request.messages:
            return await handler(request)
        edited = placeholderize_tool_results(
            deepcopy(list(request.messages)), keep_recent=self._config.keep_recent
        )
        return await handler(request.override(messages=edited))

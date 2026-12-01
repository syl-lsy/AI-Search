"""评测轮捕获缝（D5/OQ-39：判分输入=现场轮抓 state 为主的承载机制）。

三个组件：
- **contextvar sink**：评测进程在跑轮前 `set_capture_sink(sink)`；TurnRunner 在
  astream 循环结束后、finish 分发前调 `sink.record(turn_id, final_state)`；图执行
  窗口内工具步骤经 registry 代理进 `sink.record_tool_step(tool, args_hash,
  output_hash)`。**API 进程 contextvar=None 零行为**（默认 None；包装函数对 None
  恒返回原对象——生产零感知的回归断言在 test_eval_capture.py）；
- **BufferCaptureSink**：评测进程内缓冲实现（record 载荷=(turn_id, final_state)
  二元组；工具步骤三键 tool/args_hash/output_hash），供 capture.assemble_judging_input
  装配判分输入；
- **wrap_tools_registry**：sink 激活时返回 duck-typing 代理（search/read 记录工具
  步骤后委托真 registry，未知属性 `__getattr__` 直通）；None → 原对象直通。
  分层注：本模块在 app/services（规格 D5 钉定路径），TurnRunner（services）注入
  configurable 的 usage_collector 同款先例——代理经 TurnRunner 组装进
  configurable["tools_registry"]，agent 层零 import 本模块（依赖方向铁律不破）。

hash 口径：args_hash/output_hash = sha256(canonical json)（sort_keys + ensure_ascii
=False，键序无关确定性）——AgentLoopDetection 三口径（同 (tool, args_hash) 占比/
输出哈希停滞/重复子序列）的消费面。
"""

import contextvars
import hashlib
import json
from collections.abc import Mapping
from typing import Any, Protocol


class EvalCaptureSink(Protocol):
    """捕获 sink 协议（评测进程侧实现；TurnRunner 只按此协议调用）。"""

    def record(self, turn_id: str, final_state: Mapping[str, Any]) -> None:
        """轮终态捕获（astream 循环结束后、finish 分发前，TurnRunner 调用）。"""

    def record_tool_step(self, tool: str, args_hash: str, output_hash: str | None) -> None:
        """工具步骤捕获（图执行窗口内；失败步骤 output_hash=None 留痕）。"""


_CAPTURE_SINK: contextvars.ContextVar[EvalCaptureSink | None] = contextvars.ContextVar(
    "eval_capture_sink", default=None
)

#: 探针工具面覆盖（s4/D10 注入缝：评测进程内可从外部装配桩 search_chain/
#: tools_registry/kb_retriever——TurnRunner configurable 组装处消费；默认 None
#: 零行为，API 进程恒 None）
_TOOL_OVERRIDE: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "eval_tool_override", default=None
)


def current_tool_override() -> dict[str, Any] | None:
    """当前上下文工具面覆盖（None=零行为；仅探针评测进程设置）。"""
    return _TOOL_OVERRIDE.get()


def set_tool_override(override: dict[str, Any]) -> contextvars.Token[dict[str, Any] | None]:
    """探针注入缝：装配桩面（键=search_chain/tools_registry/kb_retriever）。"""
    return _TOOL_OVERRIDE.set(override)


def reset_tool_override(token: contextvars.Token[dict[str, Any] | None]) -> None:
    _TOOL_OVERRIDE.reset(token)


def current_capture_sink() -> EvalCaptureSink | None:
    """当前上下文捕获 sink（API 进程恒 None——生产零感知）。"""
    return _CAPTURE_SINK.get()


def set_capture_sink(sink: EvalCaptureSink) -> contextvars.Token[EvalCaptureSink | None]:
    """评测进程跑轮前设置（返回 token 供 finally 复位，防上下文泄漏串轮）。"""
    return _CAPTURE_SINK.set(sink)


def reset_capture_sink(token: contextvars.Token[EvalCaptureSink | None]) -> None:
    _CAPTURE_SINK.reset(token)


def canonical_hash(value: Any) -> str:
    """sha256(canonical json)：sort_keys + ensure_ascii=False——键序无关确定性。"""
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class BufferCaptureSink:
    """评测进程内缓冲 sink：record 载荷 (turn_id, final_state)；工具步骤三键字典。"""

    def __init__(self) -> None:
        self.records: list[tuple[str, Mapping[str, Any]]] = []
        self.tool_steps: list[dict[str, Any]] = []

    def record(self, turn_id: str, final_state: Mapping[str, Any]) -> None:
        self.records.append((turn_id, final_state))

    def record_tool_step(self, tool: str, args_hash: str, output_hash: str | None) -> None:
        self.tool_steps.append(
            {"tool": tool, "args_hash": args_hash, "output_hash": output_hash}
        )


class _CaptureRegistryProxy:
    """duck-typing 代理：search/read 记录工具步骤后委托真 registry；其余属性直通。

    仅经 TurnRunner 组装（sink 激活时）注入 configurable["tools_registry"]——
    API 进程 sink=None 恒不实例化（wrap_tools_registry None 直通分支）。
    """

    def __init__(self, inner: Any, sink: EvalCaptureSink) -> None:
        self._inner = inner
        self._sink = sink

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def search(self, query: str, source: str, **kwargs: Any) -> Any:
        # args_hash 只收调用语义面（query/source/time_range/top_k）；retry_sink（可变
        # 计数器）与 clock（时钟 callable）属运行时管道，不进 hash
        hashable_args = {
            key: value
            for key, value in (("query", query), ("source", source), *kwargs.items())
            if key not in ("retry_sink", "clock")
        }
        args_hash = canonical_hash(hashable_args)
        try:
            output = await self._inner.search(query, source, **kwargs)
        except Exception:
            self._sink.record_tool_step("web_search", args_hash, None)
            raise
        self._sink.record_tool_step("web_search", args_hash, canonical_hash(output))
        return output

    async def read(self, url: str, source: str, **kwargs: Any) -> Any:
        args_hash = canonical_hash({"url": url, "source": source})
        try:
            output = await self._inner.read(url, source, **kwargs)
        except Exception:
            self._sink.record_tool_step("url_read", args_hash, None)
            raise
        self._sink.record_tool_step("url_read", args_hash, canonical_hash(output))
        return output


def wrap_tools_registry(registry: Any, sink: EvalCaptureSink | None) -> Any:
    """sink 激活 → 代理（记录工具步骤后委托）；None → **原对象直通**（API 进程零包装）。"""
    if sink is None:
        return registry
    return _CaptureRegistryProxy(registry, sink)

"""HITL 手动重选（manual reselect）共享面——`hitl_scope_override` 读取/留痕/诊断
（api.md v1.46 §2.1/§2.4/§7.2；HITL 重选插队工单）。

职责边界（纯函数零 IO 零 LLM——路由器与节点共用；TurnRunner 捕获/注入面归
turn_service.py，不经本模块）：

- `override_scope_of` / `override_reselect_of`：state 键安全读取（严格三值/非空
  判定——畸形值一律回落 None=现状路径，G3 语义与 hitl_gate_armed 缺省读法同族）；
- `override_fallback_errors`：kb_only ∧ KB 不可用（kb_available=false 双通道全关）
  → errors[] 诊断条（非降级不置 degraded——沿 fuse_rerank kb_only_fallback_web /
  kb_gate hitl_gate_error 既有通道语义；**router 无 state 写面**，由节点
  rewrite/planner 调用并入 update）；
- `emit_override_trace`：留痕帧第二帧（fast=stage(rewrite,done) / deep=
  stage(plan,done)——同 key 多次出现合法 §7.2），载荷 `{gate:'override', scope,
  origin:'manual_reselect', reselect_of?}`——**gate 第三值，不带 verdict/subqueries/
  gate_ms**（门判定被跳过未跑，不伪造门数据）；`reselect_of` 键可省（v1.12 images
  先例：请求携带 hitl_reselect_of 才携带）；kb_gate_verdict 不置值。

契约锚点：
- 载体/形态（api.md §7.2 v1.46 override 轮形态行）；弹窗率等评测分母不含 override
  轮（scripts/analyze_hitl_shadow.py probe 源过滤 gate='override'；db 源结构性排除
  ——override 轮无 turn_approvals 行）；
- 注入点（定案）：fast=`search_fanout` 在 B12 recall 判定与 `hitl_gate_armed` 之前
  分流（web_search.py:71-80）；deep=`deep_route_after_planner` 在
  `deep_hitl_gate_armed` 之前（kb_gate.py:709）——override 生效不依赖
  hitl.enabled/deep_enabled/shadow 任何运行态；
- G3：请求不带 `hitl_scope_override` 时本模块全部函数零输出（scope=None/errors=[]
  /零发射）——门行为逐字节现状，存量测试零改动通过；
- signals.py:47「路由节点零信号」纪律：本模块的发射函数只在**节点**（rewrite/
  planner）调用，路由器（search_fanout/deep_route_after_planner）只分流不发帧。
"""

from collections.abc import Mapping
from typing import Any

from app.agent.graphs.signals import emit_stage
from app.rag.retrieval import kb_available

__all__ = [
    "HITL_OVERRIDE_VALUES",
    "emit_override_trace",
    "override_fallback_errors",
    "override_reselect_of",
    "override_scope_of",
]

#: override 三值枚举（api.md §2.1 v1.46——custom 不是 override 值：弹窗 custom 选项
#: 的实际范围经范围三值传递，契约面不给 custom 留位）
HITL_OVERRIDE_VALUES: tuple[str, ...] = ("kb_only", "web_only", "both")

#: errors[] 诊断码（kb_only override ∧ KB 不可用回落 web——api.md §2.1 v1.46；
#: detail 只带 scope/reason 固定类别，零敏感原文）
OVERRIDE_FALLBACK_WEB_CODE = "hitl_override_fallback_web"


def _spec_of(state: Mapping[str, Any]) -> Mapping[str, Any] | None:
    spec = state.get("spec") if isinstance(state, Mapping) else None
    return spec if isinstance(spec, Mapping) else None


def override_scope_of(state: Mapping[str, Any]) -> str | None:
    """state `hitl_scope_override` 严格三值读取（畸形/缺席 → None=现状路径）。"""
    if not isinstance(state, Mapping):
        return None
    value = state.get("hitl_scope_override")
    return value if value in HITL_OVERRIDE_VALUES else None


def override_reselect_of(state: Mapping[str, Any]) -> str | None:
    """state `hitl_reselect_of` 读取（DTO 已校验 uuid 形态；空/缺席 → None=键可省）。"""
    if not isinstance(state, Mapping):
        return None
    value = state.get("hitl_reselect_of")
    return str(value) if value else None


def override_fallback_errors(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """kb_only override ∧ KB 不可用 → 诊断条（非降级；其余范围/KB 可用 → 空表）。"""
    scope = override_scope_of(state)
    if scope != "kb_only":
        return []
    if kb_available(_spec_of(state)):
        return []
    return [
        {
            "code": OVERRIDE_FALLBACK_WEB_CODE,
            "detail": {"scope": scope, "reason": "kb_unavailable"},
        }
    ]


def emit_override_trace(state: Mapping[str, Any], stage_key: str) -> None:
    """留痕帧第二帧（节点面调用——路由器零信号纪律）：override 缺席零发射（G3）。

    - 载体：fast=rewrite / deep=plan 的 done 帧（调用方在自 done 帧之后调用——
      api.md §7.2「自 done 帧后追加第二帧，同 key 多次出现合法」）；
    - 载荷：`{gate:'override', scope, origin:'manual_reselect'[, reselect_of]}`——
      不带 verdict/subqueries/gate_ms（门未跑不伪造门数据）；reselect_of 键可省
      （请求携带 hitl_reselect_of 才携带，v1.12 images 键可省先例）。
    """
    scope = override_scope_of(state)
    if scope is None:
        return
    hitl: dict[str, Any] = {
        "gate": "override",
        "scope": scope,
        "origin": "manual_reselect",
    }
    reselect_of = override_reselect_of(state)
    if reselect_of:
        hitl["reselect_of"] = reselect_of
    emit_stage(stage_key, "done", extra={"hitl": hitl})

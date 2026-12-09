"""unit 层：HITL 手动重选（manual reselect / hitl_scope_override，api.md v1.46）。

契约锚点（见各用例 docstring）：
- 请求体（api.md §2.1/§2.4 v1.46）：`hitl_scope_override` 三值枚举（custom 非法
  400001；缺省缺键零改动 G3）；`hitl_reselect_of` uuid 形态（非法 400001；**仅与
  override 同发合法**——单独携带 400001，审计串联无载体静默丢弃不可接受）；
- fast 绕门直跑（api.md §2.1 v1.46）：`search_fanout` 在 B12 recall 判定与
  `hitl_gate_armed` 判定**之前**分流——**6 格矩阵 = 三范围（kb_only/web_only/both）
  × 门三态（enabled=false / enabled+enforce / enabled+shadow），override 在场时门
  状态不参与判定（enabled=false × override 仍按 override 直跑）**；
- kb_only 且 KB 不可用（kb_available=false）→ 回落 web Send（fallback 决策）；
- B12 recall 静默吞检索陷阱：override 轮同 query 重问不被 recall 归类直达 synthesis；
- deep 绕门直跑：`deep_route_after_planner` 在 `deep_hitl_gate_armed` 判定之前分流
  （planner 照常跑——本函数是 planner 出边，planner 已执行）；
- 纠错回边抑制（kb_route.py:99-100/:159-160——定案落点）：override 轮
  `resolve_kb_route` 一律 ROUTE_FALLBACK → `kb_supply_verdict` 经 route 检查恒
  True——kb_only override 轮不被强制转双源；
- 工具桩化（deep R36 同构）：`resolve_tool_scope` 首位读 override
  （kb_only/web_only 同值；both/缺席 → None 零桩化；既有 approval_choice 面不回归）；
- 留痕帧（api.md §7.2 v1.46 override 轮形态）：`{gate:'override', scope, origin:
  'manual_reselect', reselect_of?}`——gate 第三值，**不带 verdict/subqueries/gate_ms**
  （门未跑不伪造门数据）；载体沿 v1.39：fast=stage(rewrite,done)/deep=stage(plan,done)
  第二帧（同 key 多次出现合法）；kb_gate_verdict 不置值；
- kb_only ∧ KB 不可用 → errors[] `hitl_override_fallback_web` 诊断条（非降级不置
  degraded，沿 fuse_rerank kb_only_fallback_web 先例）；
- G3：override 缺席=现状逐字节（单 done 帧、零 extra.hitl、零 errors、门分支照常）。
"""

import uuid
from copy import deepcopy
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.nodes.deep_research import resolve_tool_scope
from app.agent.nodes.kb_gate import deep_route_after_planner
from app.agent.nodes.kb_route import kb_supply_verdict, resolve_kb_route
from app.agent.nodes.web_search import search_fanout
from app.schemas.thread import ThreadCreate
from app.schemas.turn import TurnCreate


# ---- ① 请求体 DTO（api.md §2.1 v1.46）----


def test_dto_scope_override_three_values_and_defaults() -> None:
    """三值枚举合法；custom 非法值（400001）；缺省缺键=None（G3 零改动）。"""
    for value in ("kb_only", "web_only", "both"):
        payload = ThreadCreate(query="q", mode="fast", hitl_scope_override=value)
        assert payload.hitl_scope_override == value
    with pytest.raises(ValidationError):
        ThreadCreate(query="q", mode="fast", hitl_scope_override="custom")  # custom 不是 override 值
    with pytest.raises(ValidationError):
        ThreadCreate(query="q", mode="fast", hitl_scope_override="kb")  # 非法枚举
    assert ThreadCreate(query="q", mode="fast").hitl_scope_override is None


def test_dto_reselect_of_uuid_and_cross_field_rule() -> None:
    """hitl_reselect_of：uuid 形态合法（coerce）；非法形态 400001；单独携带（无
    override）400001——审计串联键无 extra.hitl 载体即静默丢弃，契约禁之。"""
    src = str(uuid.uuid4())
    payload = ThreadCreate(
        query="q", mode="fast", hitl_scope_override="kb_only", hitl_reselect_of=src
    )
    assert str(payload.hitl_reselect_of) == src
    with pytest.raises(ValidationError):
        ThreadCreate(query="q", mode="fast", hitl_reselect_of="not-a-uuid")
    with pytest.raises(ValidationError):
        ThreadCreate(query="q", mode="fast", hitl_reselect_of=src)  # 单独携带


def test_dto_turn_create_inherits_override_shape() -> None:
    """追问端点同构（§2.4 请求体同 2.1——TurnCreate 继承零新面）。"""
    payload = TurnCreate(query="q", mode="fast", hitl_scope_override="web_only")
    assert payload.hitl_scope_override == "web_only"
    with pytest.raises(ValidationError):
        TurnCreate(query="q", mode="fast", hitl_scope_override="custom")


# ---- ③ fast 绕门直跑：search_fanout 6 格矩阵 ----


def _spec(*, hitl_enabled: bool, shadow: bool = False, kb_on: bool = True) -> dict[str, Any]:
    return {
        "kb": {
            "es_enabled": kb_on,
            "embedding_enabled": kb_on,
        },
        "hitl": {
            "enabled": hitl_enabled,
            "deep_enabled": False,
            "shadow": shadow,
            "skip_query_types": ["navigational", "temporal"],
        },
    }


def _state(spec: dict[str, Any], **extra: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "spec": spec,
        "rewritten_queries": ["q1", "q2"],
        "query_type": "factoid",
        "query_lang": "zh",
        "time_range": None,
        "user_id": "u1",
        "correction_round": 0,
        "search_strategy": "web",
    }
    state.update(extra)
    return state


@pytest.mark.parametrize("scope", ["kb_only", "web_only", "both"])
@pytest.mark.parametrize("gate", ["disabled", "enforce", "shadow"])
def test_search_fanout_override_matrix_bypasses_gate(scope: str, gate: str) -> None:
    """6 格矩阵（三范围 × 门三态）：override 在场=门状态不参与判定——enforce 态
    不进 kb_gate（门判定跳过零弹窗）、disabled 态不落现状 hybrid（范围直跑）、
    shadow 态不落现状 hybrid（观测态不被 override 轮借用）。"""
    spec = _spec(
        hitl_enabled=gate != "disabled",
        shadow=gate == "shadow",
    )
    sends = search_fanout(_state(spec, hitl_scope_override=scope))
    nodes = [s.node for s in sends]
    if scope == "kb_only":
        assert nodes == ["kb_search", "kb_search"]
    elif scope == "web_only":
        assert nodes == ["web_search", "web_search"]
    else:
        assert nodes == ["web_search", "web_search", "kb_search", "kb_search"]


def test_search_fanout_absent_g3_unchanged() -> None:
    """G3 控制（override 缺席）：enforce+KB 可用=现状门分支 kb_gate；recall 判定
    照旧直达 synthesis（B12 既有语义零变化）。"""
    spec = _spec(hitl_enabled=True)
    assert search_fanout(_state(spec)) == "kb_gate"
    assert search_fanout(_state(spec, search_strategy="recall")) == "synthesis"


def test_search_fanout_override_beats_recall_classification() -> None:
    """B12 静默吞检索陷阱（定案）：override 轮同 query 重问 rewrite 判 recall 也
    必须按范围扇出——分流先于 recall 判定。"""
    spec = _spec(hitl_enabled=True)
    sends = search_fanout(
        _state(spec, hitl_scope_override="web_only", search_strategy="recall")
    )
    assert [s.node for s in sends] == ["web_search", "web_search"]


def test_search_fanout_kb_only_kb_unavailable_falls_back_web() -> None:
    """kb_only ∧ KB 不可用（双通道全关）→ 回落 web Send（api.md §2.1 v1.46；
    诊断条由节点面 errors[] 承载——router 无 state 写面）。"""
    spec = _spec(hitl_enabled=False, kb_on=False)
    sends = search_fanout(_state(spec, hitl_scope_override="kb_only"))
    assert [s.node for s in sends] == ["web_search", "web_search"]


def test_search_fanout_kb_only_single_channel_still_kb() -> None:
    """kb_available=∨（单通道即「可用」）：es-only 形态 kb_only override 照常仅 kb。"""
    spec = _spec(hitl_enabled=False)
    spec["kb"]["embedding_enabled"] = False
    sends = search_fanout(_state(spec, hitl_scope_override="kb_only"))
    assert [s.node for s in sends] == ["kb_search", "kb_search"]


def test_search_fanout_override_empty_queries_merge_dedupe() -> None:
    """override 轮空 queries（防御）→ merge_dedupe 不悬挂（现状空 queries 同款）。"""
    sends = search_fanout(
        _state(_spec(hitl_enabled=False), hitl_scope_override="kb_only", rewritten_queries=[])
    )
    assert sends == "merge_dedupe"


# ---- ③ deep 绕门直跑：deep_route_after_planner ----


def _deep_spec(*, deep_enabled: bool, kb_on: bool = True) -> dict[str, Any]:
    return {
        "kb": {"es_enabled": kb_on, "embedding_enabled": kb_on},
        "hitl": {"enabled": False, "deep_enabled": deep_enabled, "shadow": False},
    }


def test_deep_route_after_planner_override_bypasses_gate() -> None:
    """deep：override 在场=armed 判定之前分流直达 research（门判定跳过）；
    deep_enabled=false × override 同样直跑（生效不依赖灰度键）。"""
    armed = _deep_spec(deep_enabled=True)
    assert deep_route_after_planner(_state(armed, hitl_scope_override="kb_only")) == "research"
    off = _deep_spec(deep_enabled=False)
    assert deep_route_after_planner(_state(off, hitl_scope_override="web_only")) == "research"


def test_deep_route_after_planner_absent_g3_unchanged() -> None:
    """G3 控制（override 缺席）：armed=kb_gate 现状分支；disarmed=research 现状。"""
    armed = _deep_spec(deep_enabled=True)
    assert deep_route_after_planner(_state(armed)) == "kb_gate"
    off = _deep_spec(deep_enabled=False)
    assert deep_route_after_planner(_state(off)) == "research"


def test_override_bypasses_zones_judgement_fast() -> None:
    """P3-17：`hitl_scope_override` × `hitl.zones` 交互锁死——override 轮在
    `hitl_gate_armed` 之前分流（`search_fanout`），zones 三段判定（含阶梯/pure 直答）
    整轮不执行、按 override 范围直跑（与 B22 重选工单语义一致，api.md §2.1 v1.46）。"""
    spec = _spec(hitl_enabled=True)
    spec["hitl"]["zones"] = {"enabled": True, "pure_kb_min": 0.95, "gray_min": 0.80}
    sends = search_fanout(_state(spec, hitl_scope_override="both"))
    assert [s.node for s in sends] == [
        "web_search",
        "web_search",
        "kb_search",
        "kb_search",
    ]
    # 对照组：override 缺席同 spec 仍进门（zones 判定在门内执行）
    assert search_fanout(_state(spec)) == "kb_gate"


def test_override_bypasses_zones_judgement_deep() -> None:
    """P3-17（deep 同构）：override 在场 → `deep_route_after_planner` 直达 research
    （zones 判定不执行）；缺席且 armed → kb_gate。"""
    spec = _deep_spec(deep_enabled=True)
    spec["hitl"]["zones"] = {"enabled": True, "pure_kb_min": 0.95, "gray_min": 0.80}
    assert (
        deep_route_after_planner(_state(spec, hitl_scope_override="kb_only"))
        == "research"
    )
    assert deep_route_after_planner(_state(spec)) == "kb_gate"


# ---- ③ 纠错回边抑制（kb_route.py:99-100/:159-160 定案落点）----


def test_kb_route_override_suppresses_correction_edge() -> None:
    """override 轮 resolve_kb_route 一律 hybrid（插在轮帽判定 :99-100 同层）→
    kb_supply_verdict 经 route 检查（:159-160）恒 True——kb_first 输出在 kb_only
    override 轮不触发纠错回边（不被强制转双源）。absent 控制=现状回边照常触发。"""
    spec = {
        "kb": {
            "es_enabled": True,
            "embedding_enabled": False,
            "route": {
                "default": "hybrid",
                "correction_enabled": True,
                "min_kb_sources": 2,
                "min_top1_score": 0.012,
            },
        }
    }
    state = {
        "kb_route": "kb_first",
        "correction_round": 0,
        "fused": [],  # 零 KB 命中——现状判据下必判不足
        "spec": spec,
        "hitl_scope_override": "kb_only",
    }
    assert resolve_kb_route(state, spec) == "hybrid"
    assert kb_supply_verdict(state) is True
    absent = {k: v for k, v in state.items() if k != "hitl_scope_override"}
    assert kb_supply_verdict(absent) is False  # G3 控制：现状不足→纠错回边


# ---- ③ deep 工具桩化：resolve_tool_scope 读 override ----


def test_resolve_tool_scope_reads_override_first() -> None:
    """override 首位（R36 同构值域）：kb_only/web_only 同值（KB 可用态）；both=两者
    不桩化；缺席 None（G3）；既有 approval_choice 审批面零回归；override 优先于门
    no_hit。"""
    spec_kb_on = {"kb": {"es_enabled": True, "embedding_enabled": True}}
    assert resolve_tool_scope({"hitl_scope_override": "kb_only", "spec": spec_kb_on}) == "kb_only"
    assert resolve_tool_scope({"hitl_scope_override": "web_only"}) == "web_only"
    assert resolve_tool_scope({"hitl_scope_override": "both"}) is None
    assert resolve_tool_scope({}) is None
    assert resolve_tool_scope({"approval_choice": "kb_only"}) == "kb_only"  # 既有面控制
    assert (
        resolve_tool_scope(
            {
                "hitl_scope_override": "kb_only",
                "kb_gate_action": "web_only",
                "spec": spec_kb_on,
            }
        )
        == "kb_only"
    )


def test_resolve_tool_scope_kb_only_kb_unavailable_unstubs_web() -> None:
    """deep 对称回落（api.md §2.1 v1.46 回落语义两模式同构——评审修复轮 finding 2）：
    kb_only ∧ KB 不可用（双通道全关）→ None（web_search/firecrawl_read 不桩化、
    supplement 网络补搜放行——research 真实 web 供给，与 fast 回落 web 扇出对称；
    kb_search 真实通道自然空供给）；KB 可用（含 es 单通道）→ kb_only 桩化照常；
    web_only 与 KB 可用性无关（本来就只跑 web）。"""
    spec_off = {"kb": {"es_enabled": False, "embedding_enabled": False}}
    assert resolve_tool_scope({"hitl_scope_override": "kb_only", "spec": spec_off}) is None
    spec_es_only = {"kb": {"es_enabled": True, "embedding_enabled": False}}
    assert (
        resolve_tool_scope({"hitl_scope_override": "kb_only", "spec": spec_es_only})
        == "kb_only"
    )
    assert (
        resolve_tool_scope({"hitl_scope_override": "web_only", "spec": spec_off})
        == "web_only"
    )


# ---- ④ 留痕帧与诊断条（节点面）----

_REWRITE_SPEC: dict[str, Any] = {
    "fast": {
        "type_query_map": {"factoid": [1, 2]},
        "llm_timeout_s": 30,
        "tool_timeout_s": 10,
        "turn_timeout_s": 60,
        "retry": {"max_attempts": 1, "initial_interval_s": 0.01, "backoff_factor": 2.0, "jitter": False},
    },
    "kb": {"es_enabled": True, "embedding_enabled": True},
}

_REWRITE_STATE: dict[str, Any] = {
    "query": "pgvector 和 Milvus 怎么选？",
    "query_lang": "zh",
    "history": [],
    "spec": _REWRITE_SPEC,
}

_OK_OUTPUT: dict[str, Any] = {
    "queries": ["q1", "q2"],
    "query_type": "factoid",
    "answerable_from_knowledge": False,
    "time_range": None,
    "memory_directive": None,
}


class _FakeChain:
    async def ainvoke(self, prompt: Any, config: Any = None) -> Any:
        return dict(_OK_OUTPUT)


class _FakeModel:
    def __init__(self, chain: _FakeChain) -> None:
        self._chain = chain

    def with_structured_output(self, schema: Any, *, method: str | None = None, **kw: Any) -> _FakeChain:
        return self._chain


def _install_rewrite(
    monkeypatch: pytest.MonkeyPatch, *, spec: dict[str, Any] | None = None
) -> list[tuple[str, str, dict[str, Any]]]:
    from app.agent.nodes import fast_rewrite, hitl_override

    monkeypatch.setattr(fast_rewrite, "build_light_model", lambda m: _FakeModel(_FakeChain()))
    emitted: list[tuple[str, str, dict[str, Any]]] = []

    def _record(key: str, status: str, **kw: Any) -> None:
        emitted.append((key, status, kw))

    monkeypatch.setattr(fast_rewrite, "emit_stage", _record)
    # 留痕帧经 hitl_override.emit_stage 绑定发射（patch 使用点——monkeypatch 面约定）
    monkeypatch.setattr(hitl_override, "emit_stage", _record)
    return emitted


async def test_rewrite_override_emits_trace_second_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fast 留痕（api.md §7.2 v1.46）：rewrite 自 done 帧后追加第二帧
    extra.hitl={gate:'override',scope,origin:'manual_reselect',reselect_of}；
    kb_gate_verdict 不置值；KB 可用零 errors。"""
    from app.agent.nodes.fast_rewrite import rewrite

    emitted = _install_rewrite(monkeypatch)
    src = str(uuid.uuid4())
    state = {
        **_REWRITE_STATE,
        "hitl_scope_override": "kb_only",
        "hitl_reselect_of": src,
    }
    update = await rewrite(state, {"configurable": {"model_mapping": {"light": "qwen"}}})
    assert len(emitted) == 2
    key, status, kw = emitted[1]
    assert (key, status) == ("rewrite", "done")
    assert kw["extra"]["hitl"] == {
        "gate": "override",
        "scope": "kb_only",
        "origin": "manual_reselect",
        "reselect_of": src,
    }
    assert "kb_gate_verdict" not in update
    assert update.get("errors") is None  # KB 可用：零诊断条


async def test_rewrite_override_kb_unavailable_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """kb_only ∧ KB 不可用 → update errors[] hitl_override_fallback_web（非降级——
    degraded_reason/现 errors 通道语义零触碰）；trace 帧照发。"""
    from app.agent.nodes.fast_rewrite import rewrite

    emitted = _install_rewrite(monkeypatch)
    spec = deepcopy(_REWRITE_SPEC)
    spec["kb"]["es_enabled"] = False
    spec["kb"]["embedding_enabled"] = False
    state = {**_REWRITE_STATE, "spec": spec, "hitl_scope_override": "kb_only"}
    update = await rewrite(state, {"configurable": {"model_mapping": {"light": "qwen"}}})
    codes = [e.get("code") for e in (update.get("errors") or [])]
    assert "hitl_override_fallback_web" in codes
    assert len(emitted) == 2 and emitted[1][2]["extra"]["hitl"]["gate"] == "override"


async def test_rewrite_override_web_only_kb_unavailable_zero_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """web_only 轮 KB 不可用与 fallback 无关（本来就只跑 web）——零诊断条。"""
    from app.agent.nodes.fast_rewrite import rewrite

    emitted = _install_rewrite(monkeypatch)
    spec = deepcopy(_REWRITE_SPEC)
    spec["kb"]["es_enabled"] = False
    spec["kb"]["embedding_enabled"] = False
    state = {**_REWRITE_STATE, "spec": spec, "hitl_scope_override": "web_only"}
    update = await rewrite(state, {"configurable": {"model_mapping": {"light": "qwen"}}})
    assert update.get("errors") is None
    assert len(emitted) == 2


async def test_rewrite_absent_g3_single_frame_no_hitl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3 控制（override 缺席）：单 done 帧、extra 无 hitl 键、update 零 errors
    零 kb_gate_verdict（现状逐字节）。"""
    from app.agent.nodes.fast_rewrite import rewrite

    emitted = _install_rewrite(monkeypatch)
    update = await rewrite(dict(_REWRITE_STATE), {"configurable": {"model_mapping": {"light": "qwen"}}})
    assert len(emitted) == 1
    assert "hitl" not in (emitted[0][2].get("extra") or {})
    assert update.get("errors") is None
    assert "kb_gate_verdict" not in update


_PLANNER_SPEC: dict[str, Any] = {
    "deep": {
        "max_subagents": 3,
        "llm_timeout_s": 60,
        "turn_timeout_s": 300,
        "retry": {"max_attempts": 1, "initial_interval_s": 0.01, "backoff_factor": 2.0, "jitter": False},
    },
    "kb": {"es_enabled": True, "embedding_enabled": True},
}

_PLANNER_STATE: dict[str, Any] = {
    "query": "深度调研两库对比",
    "query_lang": "zh",
    "history": [],
    "spec": _PLANNER_SPEC,
}

_PLANNER_OK: dict[str, Any] = {
    "subtopics": ["s1", "s2"],
    "outline": [{"section": "背景", "intent": "i"}],
    "query_type": "comparison",
    "time_range": None,
    "memory_directive": None,
}


def _install_planner(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, dict[str, Any]]]:
    from app.agent.nodes import deep_planner, hitl_override

    monkeypatch.setattr(deep_planner, "build_chat_model", lambda alias, **kw: _FakeModel(_FakeChainP(_OK_OUTPUT)))
    emitted: list[tuple[str, str, dict[str, Any]]] = []

    def _record(key: str, status: str, **kw: Any) -> None:
        emitted.append((key, status, kw))

    monkeypatch.setattr(deep_planner, "emit_stage", _record)
    # 留痕帧经 hitl_override.emit_stage 绑定发射（patch 使用点——monkeypatch 面约定）
    monkeypatch.setattr(hitl_override, "emit_stage", _record)
    return emitted


class _FakeChainP:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    async def ainvoke(self, prompt: Any, config: Any = None) -> Any:
        return dict(self._payload)


async def test_planner_override_emits_trace_second_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deep 留痕（api.md §7.2 v1.46 载体 plan 帧）：planner 自 done 帧后追加第二帧
    extra.hitl；kb_gate_verdict 不置值。"""
    from app.agent.nodes.deep_planner import planner

    emitted = _install_planner(monkeypatch)
    src = str(uuid.uuid4())
    state = {**_PLANNER_STATE, "hitl_scope_override": "both", "hitl_reselect_of": src}
    update = await planner(state, {"configurable": {"model_mapping": {"deep": "qwen"}}})
    assert len(emitted) == 2
    key, status, kw = emitted[1]
    assert (key, status) == ("plan", "done")
    assert kw["extra"]["hitl"] == {
        "gate": "override",
        "scope": "both",
        "origin": "manual_reselect",
        "reselect_of": src,
    }
    assert "kb_gate_verdict" not in update


async def test_planner_absent_g3_single_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    """G3 控制（override 缺席）：单 plan done 帧（现状逐字节）。"""
    from app.agent.nodes.deep_planner import planner

    emitted = _install_planner(monkeypatch)
    await planner(dict(_PLANNER_STATE), {"configurable": {"model_mapping": {"deep": "qwen"}}})
    assert len(emitted) == 1

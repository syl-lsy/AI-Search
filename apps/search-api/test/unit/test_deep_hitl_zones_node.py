"""unit 层：deep 门三段置信带路由（REQ-073/A59 批次 3——deep 同构 fast 语义 +
2026-12-09 修复轮用户裁决）。

契约锚点（修复轮裁决覆盖方案原文）：
- G3：deep 侧 zones 缺节/enabled=false → 判定树退化现状二值逐字节（审计 payload
  无 zones 键、action/verdict/payload 与存量一致）；
- 阶梯只在灰带跑（用户裁决①）：low 带不进阶梯、直接弹窗；
- 轮级聚合保守化（用户裁决②）：全部子课题 pure 才直答，任一非 pure → 弹窗；
- shadow（zones 开）：行为一律现状 hybrid、分区/阶梯真跑只记反事实——verdict/
  payload/previews 按首轮结果（评审 P1-2）；反事实只落审计 zones；
- enforce（zones 开）：pure→action=pure_kb + approval_choice=kb_only 直送 research
  （deep 无 candidates 注入通道/无图片消费面——零写入零描述符挂接）；
  gray→await / low→await / 全空→web_only（现状 no_hit）；弹窗轮恢复载荷带
  `zones` 快照（评审 P1-3）；
- 阶梯 step1 片段级字面命中升 pure；step2 加宽（deep 探针同形：per_query_top_k
  ×mult + rerank 截取放宽）升级/降级维持/失败语义（失败=升弹窗，不降格不判无）。

deep 侧行为差异（与本批任务书一致）：pure 轮**不**发 search running 帧（deep
search 事件面归 research/supplement 节点自持——fast 专属）、**不**写 candidates、
**不**调 attach_image_descriptors。
"""

from typing import Any

import pytest

from app.agent.nodes import kb_gate as kb_gate_module
from app.agent.nodes.deep_research import resolve_tool_scope
from app.agent.nodes.kb_gate import (
    deep_kb_gate,
    deep_route_after_gate,
)


# ---- 假体（与 test_deep_hitl_gate 同构——纯本地使用）----


def _row(
    chunk_id: str,
    *,
    channel: str,
    score: float,
    title: str = "",
    content: str = "内容",
    query_index: int = 0,
) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "kb_doc_id": f"d{chunk_id}",
        "content": content,
        "score": score,
        "heading_path": [f"文档{chunk_id}", title] if title else [f"文档{chunk_id}"],
        "node_id": None,
        "channel": channel,
        "search_query_index": query_index,
    }


class _FakeRetriever:
    """按调用序返回预设行集；记录每次 bm25 的 k（step2 扩档参数断言源）。"""

    def __init__(
        self,
        *,
        per_query_bm25: list[list[dict[str, Any]]] | None = None,
        per_query_vec: list[list[dict[str, Any]]] | None = None,
        widen_bm25: list[list[dict[str, Any]]] | None = None,
        widen_vec: list[list[dict[str, Any]]] | None = None,
    ) -> None:
        self.per_query_bm25 = per_query_bm25 or []
        self.per_query_vec = per_query_vec or []
        self.widen_bm25 = widen_bm25
        self.widen_vec = widen_vec
        self.bm25_calls = 0
        self.vec_calls = 0
        self.bm25_ks: list[int] = []
        self.vec_ks: list[int] = []

    async def bm25_search(self, query: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        idx = self.bm25_calls
        self.bm25_calls += 1
        self.bm25_ks.append(k)
        if self.widen_bm25 is not None and idx >= len(self.per_query_bm25):
            widx = idx - len(self.per_query_bm25)
            return list(self.widen_bm25[widx]) if widx < len(self.widen_bm25) else []
        return list(self.per_query_bm25[idx]) if idx < len(self.per_query_bm25) else []

    async def vector_search(self, query_text: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        idx = self.vec_calls
        self.vec_calls += 1
        self.vec_ks.append(k)
        if self.widen_vec is not None and idx >= len(self.per_query_vec):
            return []
        return list(self.per_query_vec[idx]) if idx < len(self.per_query_vec) else []

    async def literal_exists_batch(
        self, terms_per_query: Any, *, user_id: Any = None
    ) -> list[bool]:
        """专名字面验证假体（P2-2 deep 加宽轮 boost 面依赖 vet=present）。"""
        return [True] * len(list(terms_per_query))


class _FakeRerank:
    def __init__(self, scores_by_call: list[list[float]] | None = None) -> None:
        self.scores_by_call = scores_by_call or []
        self.calls = 0

    async def __call__(
        self, query: str, documents: list[str], *, model_alias: str, timeout_s: float
    ) -> list[float | None]:
        scores = (
            self.scores_by_call[self.calls]
            if self.calls < len(self.scores_by_call)
            else [0.5] * len(documents)
        )
        self.calls += 1
        assert len(documents) == len(scores)
        return list(scores)


class _SeqRerank:
    """首轮给定分，后续调用抛异常（step2 失败面）。"""

    def __init__(self, first: float) -> None:
        self.first = first
        self.calls = 0

    async def __call__(
        self, query: str, documents: list[str], *, model_alias: str, timeout_s: float
    ) -> list[float | None]:
        self.calls += 1
        if self.calls == 1:
            return [self.first] * len(documents)
        raise RuntimeError("widen rerank 失败")


def _spec(
    *,
    zones: dict[str, Any] | None,
    shadow: bool = False,
    noise_floor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    hitl: dict[str, Any] = {
        "enabled": False,
        "deep_enabled": True,
        "shadow": shadow,
        "no_hit_action": "web",
        "skip_query_types": ["navigational", "temporal"],
        "preview_count": 3,
        "preview_chars": 200,
        "timeout_s": 120,
        "on_timeout": "hybrid",
        "note_max_chars": 500,
        "noise_floor": noise_floor
        or {"enabled": False, "vector_sim_min": 0.0, "rerank_top1_min": 0.0},
    }
    if zones is not None:
        hitl["zones"] = zones
    return {
        "kb": {
            "per_query_top_k": 30,
            "rrf_k": 60,
            "kb_fuse_top_k": 20,
            "type_weights": {"factoid": [0.7, 0.3]},
            "es_enabled": True,
            "embedding_enabled": True,
        },
        "hitl": hitl,
    }


def _state(spec: dict[str, Any], subtopics: list[str]) -> dict[str, Any]:
    return {
        "spec": spec,
        "subtopics": subtopics,
        "outline": [{"section": "S1", "intent": "直接回答"}],
        "query_type": "factoid",
        "query_lang": "zh",
        "time_range": None,
        "user_id": "u1",
        "mode": "deep",
    }


def _config(retriever: _FakeRetriever) -> dict[str, Any]:
    return {"configurable": {"kb_retriever": retriever, "model_mapping": {"rerank": "r"}}}


def _zones(
    *, enabled: bool = True, pure: float = 0.95, gray: float = 0.80, ladder: Any = None
) -> dict[str, Any]:
    if ladder is None:
        ladder = {"enabled": True, "widen_top_k_mult": 2, "widen_rerank_cap": 20}
    return {"enabled": enabled, "pure_kb_min": pure, "gray_min": gray, "ladder": ladder}


def _hit_retriever() -> _FakeRetriever:
    return _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.7)]],
    )


async def _noop_attach(candidates, **kw):
    return None


def _strip_ms(update: dict[str, Any]) -> dict[str, Any]:
    copy = dict(update)
    copy.pop("kb_gate_ms", None)
    audit = dict(copy.get("kb_gate_audit") or {})
    audit.pop("gate_ms", None)
    copy["kb_gate_audit"] = audit
    return copy


# ---- G3：zones 缺节 / enabled=false → 审计无 zones 键、存量形态逐字节 ----


async def test_deep_zones_off_audit_has_no_zones_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """zones 缺节：deep 判定树退化现状二值（has_hit→await）、审计 payload 无 zones。"""
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(_state(_spec(zones=None), ["子课题一"]), _config(_hit_retriever()))
    assert update["kb_gate_action"] == "await"
    assert "zones" not in update["kb_gate_audit"]
    assert all("zone" not in s and "zone_src" not in s for s in update["kb_gate_subqueries"])


async def test_deep_zones_enabled_false_audit_has_no_zones_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_spec(zones=_zones(enabled=False)), ["子课题一"]), _config(_hit_retriever())
    )
    assert update["kb_gate_action"] == "await"
    assert "zones" not in update["kb_gate_audit"]


async def test_deep_g3_zones_absent_equals_disabled_byte_identical(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：zones 缺节 与 zones.enabled=false 的 deep 节点产出逐字节等价（gate_ms 除外）。"""
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    absent = await deep_kb_gate(_state(_spec(zones=None), ["子课题一"]), _config(_hit_retriever()))
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    disabled = await deep_kb_gate(
        _state(_spec(zones=_zones(enabled=False)), ["子课题一"]), _config(_hit_retriever())
    )
    assert _strip_ms(absent) == _strip_ms(disabled)


# ---- shadow：行为现状 hybrid、分区/阶梯只落痕 ----


async def test_deep_zones_shadow_pure_stays_hybrid_with_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """shadow + zones + 分数 pure 带：行为一律 hybrid（research 照跑、零 awaiting、
    零 approval_choice），审计 zones zone=pure、SSE 帧 subqueries 不带 zone。"""
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    stages: list[dict[str, Any]] = []
    monkeypatch.setattr(
        kb_gate_module, "emit_stage", lambda *a, **kw: stages.append({"args": a, **kw})
    )

    update = await deep_kb_gate(
        _state(_spec(zones=_zones(), shadow=True), ["子课题一"]), _config(_hit_retriever())
    )
    assert update["kb_gate_action"] == "hybrid"
    assert "approval_choice" not in update
    audit = update["kb_gate_audit"]
    assert audit["zones"]["enabled"] is True
    assert audit["zones"]["zone"] == "pure"
    assert audit["zones"]["zone_before"] == "pure"
    assert audit["subqueries"][0]["zone"] == "pure"
    assert deep_route_after_gate(update) == "research"
    # SSE 判定帧（plan done）不带 zone（落痕只进审计）
    frames = [f for f in stages if f["args"][:2] == ("plan", "done")]
    assert frames
    for s in frames[0]["extra"]["hitl"]["subqueries"]:
        assert "zone" not in s


async def test_deep_zones_shadow_ladder_counterfactual_not_leaked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-3（deep 同构）：shadow + 灰带阶梯降格（反事实全空）→ verdict/payload/previews
    一律按首轮结果；反事实只落审计 zones（与 zones 关闭形态逐字节相等）。"""

    def _fresh() -> _FakeRetriever:
        return _FakeRetriever(
            per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
            per_query_vec=[[_row("x", channel="vector", score=0.7)]],
            widen_bm25=[[_row("y", channel="bm25", score=9.0)]],
            widen_vec=[[]],
        )

    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    floor = {"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.40}
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85]]))
    base = await deep_kb_gate(
        _state(_spec(zones=None, shadow=True, noise_floor=floor), ["子课题一"]),
        _config(_fresh()),
    )
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.3]])
    )
    zoned = await deep_kb_gate(
        _state(_spec(zones=_zones(), shadow=True, noise_floor=floor), ["子课题一"]),
        _config(_fresh()),
    )
    assert zoned["kb_gate_action"] == "hybrid"
    assert zoned["kb_gate_verdict"] == base["kb_gate_verdict"] == "has_hit"
    assert zoned["kb_gate_payload"] == base["kb_gate_payload"]
    assert zoned["kb_gate_previews"] == base["kb_gate_previews"]
    assert zoned["kb_gate_subqueries"] == base["kb_gate_subqueries"]
    assert zoned["kb_gate_audit"]["zones"]["ladder"]["step2"] == "dropped"
    assert zoned["kb_gate_audit"]["zones"]["zone"] == "no_hit"
    assert zoned["kb_gate_audit"]["zones"]["zone_before"] == "gray"


# ---- enforce：pure → 直送 research（零 candidates/零描述符/零 search 帧）----


async def test_deep_zones_enforce_pure_routes_research_without_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enforce + pure 带：action=pure_kb、approval_choice=kb_only、**无 candidates 写
    入**、**不调 attach_image_descriptors**、**不发 search 帧**（deep 专属差异）、
    路由非 await 即 research、审计 zone=pure。"""
    attach_calls: list[Any] = []

    async def _attach_spy(candidates, **kw):
        attach_calls.append((list(candidates), kw))

    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _attach_spy)
    stages: list[dict[str, Any]] = []
    monkeypatch.setattr(
        kb_gate_module, "emit_stage", lambda *a, **kw: stages.append({"args": a, **kw})
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))

    update = await deep_kb_gate(
        _state(_spec(zones=_zones()), ["子课题一"]), _config(_hit_retriever())
    )
    assert update["kb_gate_action"] == "pure_kb"
    assert update["approval_choice"] == "kb_only"
    assert "candidates" not in update  # deep 无 candidates 注入通道
    assert attach_calls == []  # 无图片消费面（fast 专用，既有裁决）
    assert deep_route_after_gate(update) == "research"
    # R36 既有机制表达：approval_choice=kb_only → research 子代理 web 工具桩化
    state = _state(_spec(zones=_zones()), ["子课题一"])
    assert resolve_tool_scope({**state, **update}) == "kb_only"
    # 无 search 帧（deep search 事件面归 research/supplement 自持——零孤儿帧）
    assert not [f for f in stages if f["args"][:1] == ("search",)]
    assert update["kb_gate_audit"]["zones"]["zone"] == "pure"
    # preview 供审计行 traceability
    assert update["kb_gate_previews"]


# ---- enforce：gray → await ----


async def test_deep_zones_enforce_gray_routes_await(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85]]))

    update = await deep_kb_gate(
        _state(_spec(zones=_zones(ladder={"enabled": False})), ["子课题一"]),
        _config(_hit_retriever()),
    )
    assert update["kb_gate_action"] == "await"
    assert update["kb_gate_audit"]["zones"]["zone"] == "gray"
    # 阶段 2 恢复载荷形态保持（planner 键在位）+ P1-4 zones 快照
    assert update["kb_gate_payload"]["planner"]["subtopics"] == ["子课题一"]
    assert update["kb_gate_payload"]["zones"]["zone"] == "gray"
    assert deep_route_after_gate(update) == "approval_wait"


# ---- enforce：low + ladder off → await ----


async def test_deep_zones_enforce_low_with_ladder_off_routes_await(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.5]]))

    update = await deep_kb_gate(
        _state(_spec(zones=_zones(ladder={"enabled": False})), ["子课题一"]),
        _config(_hit_retriever()),
    )
    assert update["kb_gate_action"] == "await"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["ladder"] == {"step1": "off", "step2": "off"}
    assert audit["zones"]["zone"] == "low"


# ---- 阶梯只在灰带跑（用户裁决①）：low 带不进阶梯、直接弹窗 ----

async def test_deep_zones_enforce_low_band_bypasses_ladder_direct_popup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1（deep 同构）：low 带子课题不进阶梯——零扩档检索、直接弹窗；
    审计 ladder=off/off、恢复载荷带 zones 快照（P1-4）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="DeepSeek-R1 评测")]],
        per_query_vec=[[_row("x", channel="vector", score=0.6, content="DeepSeek-R1 评测")]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0)]],
        widen_vec=[[]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.5]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_spec(zones=_zones()), ["DeepSeek-R1 是什么"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "await"
    assert retriever.bm25_ks == [30]  # 零 step2 扩档检索
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "low"
    assert audit["zones"]["ladder"] == {"step1": "off", "step2": "off"}
    assert update["kb_gate_payload"]["zones"]["zone"] == "low"


# ---- enforce：gray + step1 字面命中 → pure ----


async def test_deep_zones_enforce_gray_step1_literal_hit_upgrades_pure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deep 同构（REQ-074 修复轮 P2-3）：step1 升格加向量前提——字面命中 +
    向量 0.75 ≥ 0.70 确认 → 升 pure（「现状保持」臂）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("x", channel="bm25", score=10.0, content="DeepSeek-R1 是推理模型")]
        ],
        per_query_vec=[
            [_row("x", channel="vector", score=0.75, content="DeepSeek-R1 是推理模型")]
        ],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_spec(zones=_zones()), ["DeepSeek-R1 是什么"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "pure_kb"
    assert update["approval_choice"] == "kb_only"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "pure"
    assert audit["zones"]["ladder"]["step1"] == "hit"
    assert audit["subqueries"][0]["zone_src"] == "literal"


# ---- enforce：gray + step2 加宽升级 → pure（扩档参数同步放宽）----


async def test_deep_zones_enforce_gray_step2_widen_upgrades_pure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰带 → step2 扩档 rerank 0.96 ≥ pure 且**向量腿 0.85 ≥ 0.70 双轴命中** →
    升 pure（v1.65：扩档升格须 rerank 与向量两路证据；deep 同构）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="无关")]],
        # 第 1 行=首轮向量（0.6 < 0.70 → base gray），第 2 行=step2 扩档向量
        per_query_vec=[
            [_row("x", channel="vector", score=0.6, content="无关")],
            [_row("y", channel="vector", score=0.85, content="扩档命中")],
        ],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="扩档命中")]],
        widen_vec=[[]],
    )
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.96]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(_state(_spec(zones=_zones()), ["子课题一"]), _config(retriever))
    assert update["kb_gate_action"] == "pure_kb"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "pure"
    assert audit["zones"]["ladder"]["step2"] == "upgraded"
    assert audit["subqueries"][0]["zone_src"] == "widen"
    assert isinstance(audit["zones"]["ladder_ms"], int)  # P2-8
    # deep 探针加宽同形：per_query_top_k 30 × 2 = 60（两腿各一次扩档调用）
    assert retriever.bm25_ks == [30, 60]
    assert retriever.vec_ks == [30, 60]


# ---- P2-2 deep 侧同修：加宽轮 literal_boost 生效 ----


def _boost_spec() -> dict[str, Any]:
    spec = _spec(zones=_zones())
    spec["kb"]["literal_boost"] = {"enabled": True, "action": "demote"}
    spec["hitl"]["literal_vet"] = {"enabled": True, "stoplist": []}
    return spec


async def test_deep_widen_pass_literal_boost_demote_applies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-2 deep 同修：加宽轮共享 literal task outcome → demote 生效，扩档预览序从
    RRF 序 [n, a, z] 反转为 [a, n, z]（deep 与 fast 同一 boost 口径）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="A200 概要")]],
        per_query_vec=[
            [_row("x", channel="vector", score=0.60, content="A200 概要")],
            [_row("z", channel="vector", score=0.85, content="无关")],
        ],
        widen_bm25=[
            [
                _row("n", channel="bm25", score=12.0, content="完全无关的正文", title="其他"),
                _row("a", channel="bm25", score=9.0, content="A200 机身采用银灰色金属", title="A200"),
            ]
        ],
    )
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.96, 0.96, 0.96]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_boost_spec(), ["A200 是什么样的？"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "pure_kb"
    assert update["approval_choice"] == "kb_only"
    assert retriever.bm25_calls == 2
    assert [p["chunk_id"] for p in update["kb_gate_previews"]] == ["a", "n", "z"]


# ---- enforce：gray + step2 降格拆分（2026-12-09 用户裁决，deep 同构）----


async def test_deep_zones_gray_step2_between_floor_and_gray_stays_gray_popup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰带 step2 新 top1 落 `[noise_floor, gray_min)` → 维持 gray → 弹窗（deep 同构）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="无关")]],
        per_query_vec=[[_row("x", channel="vector", score=0.6, content="无关")]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="无关")]],
        widen_vec=[[]],
    )
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.60]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    spec = _spec(
        zones=_zones(),
        noise_floor={"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.40},
    )
    update = await deep_kb_gate(_state(spec, ["子课题一"]), _config(retriever))
    assert update["kb_gate_action"] == "await"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "gray"
    assert audit["zones"]["ladder"]["step2"] == "stayed"
    assert audit["subqueries"][0]["zone_src"] == "widen"
    assert deep_route_after_gate(update) == "approval_wait"


async def test_deep_zones_gray_step2_below_floor_drops_web_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰带 step2 新 top1 `< noise_floor` → 降格视同空 → 全空 → web（deep 同构，下界锁死）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="无关")]],
        per_query_vec=[[_row("x", channel="vector", score=0.6, content="无关")]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="无关")]],
        widen_vec=[[]],
    )
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.30]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    spec = _spec(
        zones=_zones(),
        noise_floor={"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.40},
    )
    update = await deep_kb_gate(_state(spec, ["子课题一"]), _config(retriever))
    assert update["kb_gate_action"] == "web_only"
    assert update["kb_gate_verdict"] == "no_hit"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "no_hit"
    assert audit["zones"]["ladder"]["step2"] == "dropped"
    assert deep_route_after_gate(update) == "research"


# ---- enforce：gray + step2 降格 → 全空 → web_only ----


async def test_deep_zones_enforce_gray_step2_drop_web_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="无关")]],
        per_query_vec=[[_row("x", channel="vector", score=0.6, content="无关")]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="无关")]],
        widen_vec=[[]],
    )
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.3]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    spec = _spec(
        zones=_zones(),
        noise_floor={"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.4},
    )
    update = await deep_kb_gate(_state(spec, ["子课题一"]), _config(retriever))
    assert update["kb_gate_action"] == "web_only"
    assert update["kb_gate_verdict"] == "no_hit"
    assert [e["code"] for e in update["errors"]] == ["hitl_no_hit"]
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "no_hit"
    assert audit["zones"]["ladder"]["step2"] == "dropped"
    # 现状 no_hit 路由语义不变：research 同一执行继续
    assert deep_route_after_gate(update) == "research"


# ---- enforce：gray + step2 失败 → 维持 gray → await（不降格不判无）----


async def test_deep_zones_enforce_gray_step2_failure_keeps_gray_await(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.6)]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0)]],
        widen_vec=[[]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _SeqRerank(0.85))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(_state(_spec(zones=_zones()), ["子课题一"]), _config(retriever))
    assert update["kb_gate_action"] == "await"
    assert update["kb_gate_audit"]["zones"]["ladder"]["step2"] == "failed"
    assert update["kb_gate_audit"]["zones"]["zone"] == "gray"


# ---- enforce：阶梯前全空（floor 下）→ 现状 no_hit 语义 ----


async def test_deep_zones_enforce_floor_empty_stays_web_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """floor 下全空（zones 开）：round=no_hit → web_only + hitl_no_hit（现状语义）。"""
    retriever = _FakeRetriever(per_query_bm25=[[]], per_query_vec=[[]])
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([]))
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_spec(zones=_zones()), ["冷门子课题"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "web_only"
    assert update["kb_gate_verdict"] == "no_hit"
    assert [e["code"] for e in update["errors"]] == ["hitl_no_hit"]
    assert update["kb_gate_audit"]["zones"]["zone"] == "no_hit"
    assert update["kb_gate_audit"]["zones"]["zone_before"] == "no_hit"


# ---- 轮级聚合保守化（用户裁决②）：全部 pure 才直答，任一非 pure 即弹窗 ----


async def test_deep_zones_enforce_multi_subtopic_all_pure_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("x", channel="bm25", score=10.0)],
            [_row("y", channel="bm25", score=9.0)],
        ],
        per_query_vec=[
            [_row("x", channel="vector", score=0.7)],
            [_row("y", channel="vector", score=0.9)],
        ],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96], [0.96]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_spec(zones=_zones()), ["子课题一", "子课题二"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "pure_kb"
    assert update["kb_gate_audit"]["zones"]["zone"] == "pure"


async def test_deep_zones_enforce_multi_subtopic_mixed_pops_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保守聚合（deep 同构）：一 pure + 一 low → 整轮弹窗（不再一通全通）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("x", channel="bm25", score=10.0)],
            [_row("y", channel="bm25", score=9.0)],
        ],
        per_query_vec=[
            [_row("x", channel="vector", score=0.7)],
            [_row("y", channel="vector", score=0.9)],
        ],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96], [0.5]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_spec(zones=_zones()), ["子课题一", "子课题二"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "await"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "low"
    assert sorted(s.get("zone") for s in audit["subqueries"]) == ["low", "pure"]


# ---- v1.65 双轴（deep 同构）：pure = rerank 够 ∧ 向量够 ----


async def test_deep_zones_dual_axis_pure_hit_requires_vector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deep 同构：rerank 0.96 ≥ 0.95 且向量 0.82 ≥ 0.70 → pure 直送 research；
    审计 zones 带消费值 vector_pure_min=0.70。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.82)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_spec(zones=_zones()), ["子课题一"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "pure_kb"
    assert update["approval_choice"] == "kb_only"
    assert "candidates" not in update
    assert deep_route_after_gate(update) == "research"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "pure"
    assert audit["zones"]["vector_pure_min"] == pytest.approx(0.70)


async def test_deep_zones_vector_below_gate_demotes_pure_to_gray_popup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deep 同构核心新语义：rerank 0.96 达 pure 线但向量 0.55 < 0.70 → gray 弹窗
    （await + approval_wait，不直送 research）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.55)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await deep_kb_gate(
        _state(_spec(zones=_zones(ladder={"enabled": False})), ["子课题一"]),
        _config(retriever),
    )
    assert update["kb_gate_action"] == "await"
    assert "approval_choice" not in update
    assert deep_route_after_gate(update) == "approval_wait"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "gray"
    assert update["kb_gate_payload"]["zones"]["zone"] == "gray"


# ---- G3：shadow 期 zones 开与不开行为面逐字节，仅审计增 zones ----


async def test_deep_g3_shadow_zones_behavior_byte_identical_only_audit_adds_zones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    base = await deep_kb_gate(
        _state(_spec(zones=None, shadow=True), ["子课题一"]), _config(_hit_retriever())
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    zoned = await deep_kb_gate(
        _state(_spec(zones=_zones(), shadow=True), ["子课题一"]), _config(_hit_retriever())
    )
    assert base["kb_gate_action"] == zoned["kb_gate_action"] == "hybrid"
    assert base["kb_gate_verdict"] == zoned["kb_gate_verdict"] == "has_hit"
    assert base["kb_gate_subqueries"] == zoned["kb_gate_subqueries"]
    assert _strip_ms(base)["kb_gate_payload"] == _strip_ms(zoned)["kb_gate_payload"]
    base_audit = _strip_ms(base)["kb_gate_audit"]
    zoned_audit = _strip_ms(zoned)["kb_gate_audit"]
    assert "zones" not in base_audit
    assert zoned_audit.pop("zones")["enabled"] is True
    base_audit.pop("subqueries")
    zoned_audit.pop("subqueries")
    assert base_audit == zoned_audit

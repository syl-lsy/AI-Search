"""unit 层：kb_gate 门三段置信带路由行为（REQ-073/A59，批次 1 落痕 + 批次 2 接线 +
2026-12-09 修复轮用户裁决）。

契约锚点（2026-12-09 修复轮用户裁决覆盖方案原文）：
- G3：zones 缺节/enabled=false → 判定树退化现状二值逐字节（审计 payload 无 zones 键）；
- **阶梯只在灰带跑（用户裁决①）**：`[gray_min, pure_kb_min)` 子问题进升级阶梯；
  low 带（`[noise_floor, gray_min)`）不进阶梯、直接弹窗（安全审计 P1：低带无分数
  前提的字面升格=fail-open，不得发生）；
- **轮级聚合保守化（用户裁决②）**：pure 直答仅当全部子问题 zone=pure；任一非 pure
  → 整轮弹窗（不再一通全通）；
- shadow（zones 开）：行为一律现状 hybrid、分区/阶梯真跑只记反事实——**verdict/
  all_empty/previews/payload 一律按首轮结果**（阶梯反事实只落审计 zones，评审 P1-2）；
- enforce（zones 开）：pure→pure_kb 直答（candidates+approval_choice+search running）/
  gray→await / low→await / no_hit→web_only；弹窗轮恢复载荷带可选 `zones` 快照
  （评审 P1-3，阶段 2 按键读取，schema_version=1 不变）；
- 阶梯 step1 片段级字面命中（rerank 后 preview 子集、ASCII 词边界、consume
  `hitl.literal_vet.stoplist`）；step2 加宽升级/降级/维持/失败语义（zone-OQ-09：
  失败=升弹窗，不降格不判无）；阶梯总包络 3s 常量（P2-7）；
- 描述符挂接先于写 candidates（pure 分支，与 await 同助手）。
"""

from typing import Any

import pytest

from app.agent.nodes import kb_gate as kb_gate_module
from app.agent.nodes.kb_gate import kb_gate


# ---- 假体 ----


def _row(
    chunk_id: str,
    *,
    channel: str,
    score: float,
    title: str = "",
    content: str = "内容",
    doc_id: str = "d1",
) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "kb_doc_id": doc_id,
        "content": content,
        "score": score,
        "heading_path": [f"文档{chunk_id}", title] if title else [f"文档{chunk_id}"],
        "node_id": None,
        "channel": channel,
    }


class _FakeRetriever:
    def __init__(
        self,
        *,
        per_query_bm25: list[list[dict[str, Any]]] | None = None,
        per_query_vec: list[list[dict[str, Any]]] | None = None,
        widen_bm25: list[list[dict[str, Any]]] | None = None,
        literal_present: bool = True,
    ) -> None:
        self.per_query_bm25 = per_query_bm25 or []
        self.per_query_vec = per_query_vec or []
        self.widen_bm25 = widen_bm25
        self.literal_present = literal_present
        self.bm25_calls = 0
        self.vec_calls = 0
        self.literal_calls = 0

    async def bm25_search(self, query: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        idx = self.bm25_calls
        self.bm25_calls += 1
        # 首轮 per_query 与 step2 加宽共享同一检索假体；加宽调用（第 2 轮）走 widen_bm25
        if self.widen_bm25 is not None and idx >= len(self.per_query_bm25):
            widx = idx - len(self.per_query_bm25)
            return list(self.widen_bm25[widx]) if widx < len(self.widen_bm25) else []
        return list(self.per_query_bm25[idx]) if idx < len(self.per_query_bm25) else []

    async def vector_search(self, query_text: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        idx = self.vec_calls
        self.vec_calls += 1
        if self.widen_bm25 is not None and idx >= len(self.per_query_vec):
            return []
        return list(self.per_query_vec[idx]) if idx < len(self.per_query_vec) else []

    async def literal_exists_batch(
        self, terms_per_query: Any, *, user_id: Any = None
    ) -> list[bool]:
        """专名字面验证假体（REQ-071 A 段；P2-2 加宽轮 boost 面依赖 vet=present）。"""
        self.literal_calls += 1
        return [self.literal_present] * len(list(terms_per_query))


class _FakeRerank:
    def __init__(self, scores_by_call: list[list[float]]) -> None:
        self.scores_by_call = scores_by_call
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


class _FailingRerank:
    async def __call__(
        self, query: str, documents: list[str], *, model_alias: str, timeout_s: float
    ) -> list[float | None]:
        raise RuntimeError("rerank 网关 500")


def _spec(
    *,
    zones: dict[str, Any] | None,
    shadow: bool = False,
    noise_floor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    hitl: dict[str, Any] = {
        "enabled": True,
        "deep_enabled": False,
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


def _state(spec: dict[str, Any], queries: list[str]) -> dict[str, Any]:
    return {
        "spec": spec,
        "rewritten_queries": queries,
        "query_type": "factoid",
        "query_lang": "zh",
        "time_range": None,
        "user_id": "u1",
        "correction_round": 0,
    }


def _config(retriever: _FakeRetriever) -> dict[str, Any]:
    return {"configurable": {"kb_retriever": retriever, "model_mapping": {"rerank": "r"}}}


def _zones(
    *, enabled: bool = True, pure: float = 0.95, gray: float = 0.80, ladder: Any = None
) -> dict[str, Any]:
    if ladder is None:
        ladder = {"enabled": True, "widen_top_k_mult": 2, "widen_rerank_cap": 20}
    return {"enabled": enabled, "pure_kb_min": pure, "gray_min": gray, "ladder": ladder}


async def _noop_attach(candidates, **kw):
    return None


# ---- G3：zones 缺节/enabled=false → 审计无 zones 键 ----


async def test_zones_off_audit_has_no_zones_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """zones 缺节：判定树退化现状二值、审计 payload 无 zones 键（存量审计行逐字节）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.7)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(_state(_spec(zones=None), ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "await"  # 现状二值 has_hit
    assert "zones" not in update["kb_gate_audit"]
    # SSE 帧 subqueries 不带 zone 键
    assert all("zone" not in s and "zone_src" not in s for s in update["kb_gate_subqueries"])


async def test_zones_enabled_false_audit_has_no_zones_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.7)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.5]]))
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_spec(zones=_zones(enabled=False)), ["q"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "await"
    assert "zones" not in update["kb_gate_audit"]


# ---- shadow：行为现状 hybrid，分区/阶梯只落痕 ----

async def test_zones_shadow_pure_stays_hybrid_with_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """shadow + zones 开 + 分数 pure 带：行为一律 hybrid（零弹窗零直达），审计 zones
    zone=pure、无 candidates、SSE subqueries 不带 zone。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.7)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    stages: list[dict[str, Any]] = []
    monkeypatch.setattr(
        kb_gate_module, "emit_stage", lambda *a, **kw: stages.append({"args": a, **kw})
    )

    update = await kb_gate(
        _state(_spec(zones=_zones(), shadow=True), ["q"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "hybrid"  # shadow 行为现状
    assert "candidates" not in update
    audit = update["kb_gate_audit"]
    assert audit["zones"]["enabled"] is True
    assert audit["zones"]["zone"] == "pure"
    assert audit["zones"]["zone_before"] == "pure"
    # 审计 subqueries 带 zone（仅审计面）
    assert audit["subqueries"][0]["zone"] == "pure"
    # SSE 帧不带 zone（落痕只进审计）
    rewrite_frames = [f for f in stages if f["args"][:2] == ("rewrite", "done")]
    assert rewrite_frames
    for s in rewrite_frames[0]["extra"]["hitl"]["subqueries"]:
        assert "zone" not in s


async def test_zones_shadow_ladder_counterfactual_not_leaked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-3（评审 P1-2）：shadow 期灰带阶梯降格（反事实全空）**不得**改写
    verdict/all_empty/payload/previews——这些一律按首轮结果；阶梯结果只落审计 zones。
    与 zones 关闭形态逐字节相等（除审计 zones/subqueries zone 键）。"""

    def _fresh_retriever() -> _FakeRetriever:
        return _FakeRetriever(
            per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
            per_query_vec=[[_row("x", channel="vector", score=0.7)]],
            widen_bm25=[[_row("y", channel="bm25", score=9.0)]],
        )

    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    floor = {"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.40}
    # zones 关闭形态（基线）
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85]]))
    base = await kb_gate(
        _state(_spec(zones=None, shadow=True, noise_floor=floor), ["q"]),
        _config(_fresh_retriever()),
    )
    # zones 开 + 灰带 0.85 → step2 扩档 0.3 < noise_floor 0.4 降格（反事实全空）
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.3]])
    )
    zoned = await kb_gate(
        _state(_spec(zones=_zones(), shadow=True, noise_floor=floor), ["q"]),
        _config(_fresh_retriever()),
    )

    assert zoned["kb_gate_action"] == "hybrid"
    assert zoned["kb_gate_verdict"] == base["kb_gate_verdict"] == "has_hit"
    assert zoned["kb_gate_payload"] == base["kb_gate_payload"]  # 载荷逐字节（首轮候选）
    assert zoned["kb_gate_previews"] == base["kb_gate_previews"]
    assert zoned["kb_gate_subqueries"] == base["kb_gate_subqueries"]
    # 反事实只落审计 zones
    assert zoned["kb_gate_audit"]["zones"]["ladder"]["step2"] == "dropped"
    assert zoned["kb_gate_audit"]["zones"]["zone"] == "no_hit"  # 反事实轮级
    assert zoned["kb_gate_audit"]["zones"]["zone_before"] == "gray"


# ---- enforce：pure → pure_kb 直答 ----

async def test_zones_enforce_pure_routes_pure_kb_with_descriptors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enforce + zones 开 + pure 带：action=pure_kb、写 candidates（过描述符挂接）、
    置 approval_choice=kb_only、emit stage(search,running)、审计 zone=pure。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="命中正文")]],
        per_query_vec=[[_row("x", channel="vector", score=0.7, content="命中正文")]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    attach_calls: list[Any] = []

    async def _fake_attach(candidates, **kw):
        attach_calls.append((list(candidates), kw))

    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _fake_attach)
    stages: list[dict[str, Any]] = []
    monkeypatch.setattr(
        kb_gate_module, "emit_stage", lambda *a, **kw: stages.append({"args": a, **kw})
    )

    update = await kb_gate(_state(_spec(zones=_zones()), ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "pure_kb"
    assert update["approval_choice"] == "kb_only"
    assert [c["chunk_id"] for c in update["candidates"]] == ["x"]
    assert attach_calls and [c["chunk_id"] for c in attach_calls[0][0]] == ["x"]
    # search running 帧
    assert any(f["args"] == ("search", "running") and f.get("label") == "检索知识库" for f in stages)
    # 审计 zone=pure
    assert update["kb_gate_audit"]["zones"]["zone"] == "pure"


async def test_zones_enforce_pure_frame_order_rewrite_before_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-5（评审 P1-4）：pure 轮帧序须与 api.md §7.4 v1.60 一致——
    `stage(rewrite,done)`（判定帧）**先于** `stage(search,running)`；
    旧实现 search running 先发与契约相反。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.7)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    stages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        kb_gate_module,
        "emit_stage",
        lambda *a, **kw: stages.append((str(a[0]), str(a[1]))),
    )

    await kb_gate(_state(_spec(zones=_zones()), ["q"]), _config(retriever))
    assert ("rewrite", "done") in stages and ("search", "running") in stages
    assert stages.index(("rewrite", "done")) < stages.index(("search", "running"))


# ---- enforce：gray → await ----


async def test_zones_enforce_gray_routes_await(monkeypatch: pytest.MonkeyPatch) -> None:
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.7)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_spec(zones=_zones(ladder={"enabled": False})), ["q"]),
        _config(retriever),
    )
    assert update["kb_gate_action"] == "await"
    assert update["kb_gate_audit"]["zones"]["zone"] == "gray"
    # P1-4：弹窗轮恢复载荷带 zones 快照（enforce 期标定不再断档）
    assert update["kb_gate_payload"]["zones"]["enabled"] is True
    assert update["kb_gate_payload"]["zones"]["zone"] == "gray"


# ---- enforce：low + ladder off → await（直接弹窗） ----


async def test_zones_enforce_low_with_ladder_off_routes_await(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.7)]],
    )
    # ladder off：不再走 step2；base low（0.5 < gray）
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.5]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_spec(zones=_zones(ladder={"enabled": False})), ["q"]),
        _config(retriever),
    )
    assert update["kb_gate_action"] == "await"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["ladder"] == {"step1": "off", "step2": "off"}
    assert audit["zones"]["zone"] == "low"


# ---- 阶梯只在灰带跑（用户裁决①）：low 带不进阶梯、直接弹窗 ----


async def test_zones_enforce_low_band_bypasses_ladder_direct_popup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1 阶梯带位修正：low 带（0.5 < gray 0.8）子问题**不进阶梯**——零 step1
    零 step2（零扩档检索调用）、直接弹窗；审计 ladder=off/off（阶梯未执行）。
    安全审计 P1：低带无分数前提的字面升格=空前提 fail-open，不得发生。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="DeepSeek-R1 评测")]],
        per_query_vec=[[_row("x", channel="vector", score=0.6, content="DeepSeek-R1 评测")]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.5]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_spec(zones=_zones()), ["DeepSeek-R1 是什么"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "await"  # 直接弹窗
    assert retriever.bm25_calls == 1  # 零 step2 扩档检索
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "low"
    assert audit["zones"]["ladder"] == {"step1": "off", "step2": "off"}
    assert audit["subqueries"][0]["zone_src"] == "base"
    # P1-4：弹窗轮恢复载荷带 zones 快照（阶段 2 按键读取，schema_version 不变）
    assert update["kb_gate_payload"]["zones"]["enabled"] is True
    assert update["kb_gate_payload"]["zones"]["zone"] == "low"


# ---- enforce：gray + step1 字面命中 → pure（阶梯只在灰带跑） ----


async def test_zones_enforce_gray_step1_literal_hit_upgrades_pure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰带（0.85）+ step1 片段级字面命中 + **向量腿确认（0.75 ≥ 0.70）** → 升 pure
    （REQ-074 修复轮 P2-3：step1 升格加向量前提后，「现状保持」臂）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("x", channel="bm25", score=10.0, content="DeepSeek-R1 是推理模型")]
        ],
        per_query_vec=[
            [_row("x", channel="vector", score=0.75, content="DeepSeek-R1 是推理模型")]
        ],
    )
    # 仅首轮一次 rerank（step1 命中且向量确认即升格，无 step2 调用）
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_spec(zones=_zones()), ["DeepSeek-R1 是什么"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "pure_kb"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "pure"
    assert audit["zones"]["ladder"] == {"step1": "hit", "step2": "skipped"}
    assert audit["subqueries"][0]["zone_src"] == "literal"


async def test_zones_enforce_gray_step1_literal_hit_vector_blocked_falls_to_step2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-3 节点级：灰带（0.85）+ 字面命中但向量腿 0.60 < 0.70 → **不升格**，
    审计 step1=`vector_blocked`、走 step2 扩档（扩档零向量 → rerank 0.96 仍 gray
    → stayed → 弹窗）。Q067 类活体标本（KB 无答案被字面误升 pure 直答）的锁面。"""
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("x", channel="bm25", score=10.0, content="DeepSeek-R1 是推理模型")]
        ],
        per_query_vec=[
            [_row("x", channel="vector", score=0.60, content="DeepSeek-R1 是推理模型")]
        ],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="扩档命中")]],
    )
    # 首轮 0.85（gray），step2 扩档 0.96（rerank 达 pure 线但扩档零向量 → gray）
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.96]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_spec(zones=_zones()), ["DeepSeek-R1 是什么"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "await"  # 不直答（向量前提挡下）
    assert retriever.bm25_calls == 2  # step2 真跑
    audit = update["kb_gate_audit"]
    assert audit["zones"]["ladder"]["step1"] == "vector_blocked"
    assert audit["zones"]["ladder"]["step2"] == "stayed"
    assert audit["zones"]["zone"] == "gray"
    assert audit["subqueries"][0]["zone_src"] == "widen"


async def test_zones_step1_matches_preview_subset_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-2（评审 P1-1）：step1 命中面=**rerank 后 preview 子集**（preview_count=3），
    不再拼全部 Top K——专名只出现在第 4 条融合条目（未进 rerank 子集）→ step1 miss。"""
    retriever = _FakeRetriever(
        per_query_bm25=[
            [
                _row("x1", channel="bm25", score=10.0, content="无关一"),
                _row("x2", channel="bm25", score=9.0, content="无关二"),
                _row("x3", channel="bm25", score=8.0, content="无关三"),
                _row("x4", channel="bm25", score=7.0, content="DeepSeek-R1 只在此条"),
            ]
        ],
        per_query_vec=[[]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="无关")]],
    )
    # 首轮 rerank 只对 preview 子集（3 条）调；step2 扩档单独一次
    monkeypatch.setattr(
        kb_gate_module,
        "rerank_via_gateway",
        _FakeRerank([[0.85, 0.85, 0.85], [0.85]]),
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_spec(zones=_zones()), ["DeepSeek-R1 是什么"]), _config(retriever)
    )
    audit = update["kb_gate_audit"]
    assert audit["zones"]["ladder"]["step1"] == "miss"  # 命中面已收窄到 preview
    assert audit["zones"]["ladder"]["step2"] == "stayed"


async def test_zones_step1_stoplist_applies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-9：step1 接 `hitl.literal_vet.stoplist`（与 _run_literal_vet 同源读取）——
    停用词后的灰带子问题 step1 miss、走 step2；扩档后仍 gray 维持弹窗。"""
    spec = _spec(zones=_zones())
    spec["hitl"]["literal_vet"] = {"enabled": False, "stoplist": ["Redis"]}

    def _gray_retriever() -> _FakeRetriever:
        return _FakeRetriever(
            per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="Redis 缓存")]],
            per_query_vec=[[_row("x", channel="vector", score=0.6, content="Redis 缓存")]],
            widen_bm25=[[_row("y", channel="bm25", score=9.0, content="无关")]],
        )

    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.85]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(_state(spec, ["Redis 是什么"]), _config(_gray_retriever()))
    audit = update["kb_gate_audit"]
    assert audit["zones"]["ladder"]["step1"] == "miss"  # Redis 被停用词挡掉
    assert audit["zones"]["ladder"]["step2"] == "stayed"  # 走 step2 扩档后仍 gray
    assert audit["zones"]["zone"] == "gray"


# ---- enforce：gray + step2 加宽升级 → pure（候选换扩档条目） ----


async def test_zones_enforce_gray_step2_widen_upgrades_pure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰带（0.85）；step2 加宽后 rerank 0.96 ≥ pure 且**向量腿 0.85 ≥ 0.70 双轴
    命中** → 升 pure、zone_src=widen（v1.65：扩档升格须 rerank 与向量两路证据）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="无关")]],
        # 第 1 行=首轮向量（0.6 < 0.70 → base gray），第 2 行=step2 扩档向量
        per_query_vec=[
            [_row("x", channel="vector", score=0.6, content="无关")],
            [_row("y", channel="vector", score=0.85, content="扩档命中")],
        ],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="扩档命中")]],
    )
    # 首轮 0.85（gray），step2 0.96（pure）
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.96]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(_state(_spec(zones=_zones()), ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "pure_kb"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "pure"
    assert audit["zones"]["ladder"]["step2"] == "upgraded"
    assert audit["subqueries"][0]["zone_src"] == "widen"
    # P2-8：阶梯耗时单列 ladder_ms（gate_ms 维持阶梯前结算；R57 验证面挂此键）
    assert isinstance(audit["zones"]["ladder_ms"], int)
    assert audit["zones"]["ladder_ms"] >= 0
    # 候选换扩档条目（chunk y）
    assert [c["chunk_id"] for c in update["candidates"]] == ["y"]


# ---- enforce：gray + step2 降格拆分（2026-12-09 用户裁决）----
#
# step2 加宽后新 top1 的出路由「< gray_min 一律降格视同空」拆为两段：
#   `< noise_floor.rerank_top1_min` → 降格视同空（轮级全空→web 直达）；
#   `[noise_floor, gray_min)` → 维持 gray → 弹窗（扩档已给 KB 第二次机会，
#   仍高于地板=还有概率，问用户）。
# noise_floor 关闭/阈值 0.0 → 无「地板之下」概念 → 低分一律维持 gray 弹窗。


async def test_zones_gray_step2_between_floor_and_gray_stays_gray_popup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰带 step2 新 top1 落 `[noise_floor, gray_min)` → **维持 gray → 弹窗**
    （旧「<gray_min 一律降格视同空」被用户裁决拆开取代）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="无关")]],
        per_query_vec=[[_row("x", channel="vector", score=0.6, content="无关")]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="无关")]],
    )
    # 首轮 0.85（gray），step2 0.60（≥ noise_floor 0.40 且 < gray 0.80）
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.60]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    spec = _spec(
        zones=_zones(),
        noise_floor={"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.40},
    )
    update = await kb_gate(_state(spec, ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "await"  # 中间带 → 弹窗（非 web 直达）
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "gray"
    assert audit["zones"]["ladder"]["step2"] == "stayed"
    assert audit["subqueries"][0]["zone_src"] == "widen"
    # 维持 gray 时答案候选换扩档条目（弹窗载荷用 enriched）
    assert [c["chunk_id"] for c in update["kb_gate_payload"]["kb_candidates"]] == ["y"]


async def test_zones_gray_step2_below_floor_drops_web_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰带 step2 新 top1 `< noise_floor`（地板之下）→ 降格视同空 → 全空 → web。
    （拆分的下界分支——锁死。）"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="无关")]],
        per_query_vec=[[_row("x", channel="vector", score=0.6, content="无关")]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="无关")]],
    )
    # 首轮 0.85（gray），step2 0.30 < noise_floor 0.40
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.30]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    spec = _spec(
        zones=_zones(),
        noise_floor={"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.40},
    )
    update = await kb_gate(_state(spec, ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "web_only"
    assert update["kb_gate_verdict"] == "no_hit"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "no_hit"
    assert audit["zones"]["ladder"]["step2"] == "dropped"
    assert audit["subqueries"][0]["zone_src"] == "widen_drop"


# ---- enforce：gray + step2 降格 → no_hit → web ----


async def test_zones_enforce_gray_step2_drop_web_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰带（0.85）；step2 加宽后 top1 0.3 < noise_floor 0.4 → 降格视同空 → 全空 → no_hit web。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="无关")]],
        per_query_vec=[[_row("x", channel="vector", score=0.6, content="无关")]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0, content="无关")]],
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
    update = await kb_gate(_state(spec, ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "web_only"
    assert update["kb_gate_verdict"] == "no_hit"
    # 诊断条 code + subqueries top_k_count 形态（top1_vector_sim 等观测键随在场携带）
    assert [e["code"] for e in update["errors"]] == ["hitl_no_hit"]
    assert update["errors"][0]["detail"]["subqueries"][0]["top_k_count"] == 1
    assert "zones" in update["kb_gate_audit"]
    assert update["kb_gate_audit"]["zones"]["ladder"]["step2"] == "dropped"


# ---- enforce：gray + step2 失败 → 维持 gray → 弹窗（不降格不判无） ----


async def test_zones_enforce_gray_step2_failure_keeps_gray_await(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """step2 抛异常 → 该子问题维持 gray → 弹窗（zone-OQ-09：失败=升弹窗，不降格不判无）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.6)]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0)]],
    )
    class _SeqRerank:
        def __init__(self) -> None:
            self.calls = 0

        async def __call__(self, query, documents, *, model_alias, timeout_s):
            self.calls += 1
            if self.calls == 1:
                return [0.85] * len(documents)
            raise RuntimeError("widen rerank 失败")

    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _SeqRerank())
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(_state(_spec(zones=_zones()), ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "await"  # 不降格、不判无→弹窗
    assert update["kb_gate_audit"]["zones"]["ladder"]["step2"] == "failed"
    assert update["kb_gate_audit"]["zones"]["zone"] == "gray"


async def test_zones_ladder_total_envelope_timeout_keeps_gray(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-7：阶梯总包络（`LADDER_TIMEOUT_S` 常量）超时 → 各灰带子问题维持 gray
    （→ 弹窗；不降格不判无），审计 ladder.step2=failed。"""
    import asyncio

    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.6)]],
        widen_bm25=[[_row("y", channel="bm25", score=9.0)]],
    )

    class _SlowRerank:
        def __init__(self) -> None:
            self.calls = 0

        async def __call__(self, query, documents, *, model_alias, timeout_s):
            self.calls += 1
            if self.calls == 1:
                return [0.85] * len(documents)
            await asyncio.sleep(5)  # 超出缩小的包络
            return [0.96] * len(documents)

    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _SlowRerank())
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "LADDER_TIMEOUT_S", 0.01)

    update = await kb_gate(_state(_spec(zones=_zones()), ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "await"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "gray"
    assert audit["zones"]["ladder"]["step2"] == "failed"


# ---- 轮级聚合保守化（用户裁决②）：全部 pure 才直答，任一非 pure 即弹窗 ----


async def test_zones_enforce_multi_subquery_all_pure_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两子问题均 pure → 轮级 pure → pure_kb 直答（保守聚合的唯一放行形态）。"""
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

    update = await kb_gate(_state(_spec(zones=_zones()), ["q1", "q2"]), _config(retriever))
    assert update["kb_gate_action"] == "pure_kb"
    assert update["kb_gate_audit"]["zones"]["zone"] == "pure"


async def test_zones_enforce_multi_subquery_mixed_pops_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保守聚合（用户裁决②，评审 P1）：一 pure + 一 low → **整轮弹窗**（不再一通全通）；
    审计各子题 zone 原值在位。"""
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
    # 0.96 pure + 0.5 low（low 不进阶梯——ladder 开启也不升级）
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96], [0.5]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(_state(_spec(zones=_zones()), ["q1", "q2"]), _config(retriever))
    assert update["kb_gate_action"] == "await"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "low"
    sub_zones = sorted(s.get("zone") for s in audit["subqueries"])
    assert sub_zones == ["low", "pure"]


async def test_zones_enforce_pure_plus_empty_pops_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """保守聚合：pure + 空子问题 → 弹窗（KB 覆盖不全不经系统静默直答）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)], []],
        per_query_vec=[[_row("x", channel="vector", score=0.7)], []],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(_state(_spec(zones=_zones()), ["q1", "q2"]), _config(retriever))
    assert update["kb_gate_action"] == "await"
    assert update["kb_gate_audit"]["zones"]["zone"] == "low"


# ---- 弹窗载荷/预览用 enriched（降格视同空口径统一） ----


async def test_zones_enforce_popup_excludes_downgraded_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-6：混合轮（一子问题阶梯降格、一子问题维持 gray）→ 弹窗载荷与预览**只含
    未降格子问题**的候选（降格视同空口径统一）；审计 zone_src 记录 widen_drop。"""
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("x", channel="bm25", score=10.0)],
            [_row("y", channel="bm25", score=9.0)],
        ],
        per_query_vec=[
            [_row("x", channel="vector", score=0.6)],
            [_row("y", channel="vector", score=0.8)],
        ],
        widen_bm25=[
            [_row("x2", channel="bm25", score=9.0)],
            [_row("y2", channel="bm25", score=8.0)],
        ],
    )
    # 首轮均 0.85（gray）；step2 序：x 降格 0.2（< noise_floor 0.4）、y 维持 0.85
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.85], [0.2], [0.85]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    spec = _spec(
        zones=_zones(),
        noise_floor={"enabled": True, "vector_sim_min": 0.0, "rerank_top1_min": 0.4},
    )
    update = await kb_gate(_state(spec, ["q1", "q2"]), _config(retriever))
    assert update["kb_gate_action"] == "await"
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "gray"
    srcs = sorted(s["zone_src"] for s in audit["subqueries"])
    assert srcs == ["widen", "widen_drop"]
    # 载荷/预览不含降格子问题候选（x/x2 不出现）
    payload_ids = {c["chunk_id"] for c in update["kb_gate_payload"]["kb_candidates"]}
    preview_ids = {p["chunk_id"] for p in update["kb_gate_previews"]}
    assert payload_ids and not payload_ids & {"x", "x2"}
    assert preview_ids and not preview_ids & {"x", "x2"}


# ---- P2-2 加宽轮 literal_boost 生效（fast 门；deep 同构共源）+ P3-7 排序口径一致 ----
#
# 现态缺陷：两处 _widen_pass 传 literal_vet=None → retrieve_top_k_single_query 的
# boost 前置判 outcome=None 不生效——W3 只在首轮生效，加宽结果在 upgraded/stayed
# 时整体替换子问题候选，首轮判过的专名卡无标记回流。修法=把共享 literal task 的
# 该子问题 index outcome 传入加宽轮（await 幂等）。


def _boost_spec(*, action: str = "demote", zones: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = _spec(zones=zones)
    spec["kb"]["literal_boost"] = {"enabled": True, "action": action}
    spec["hitl"]["literal_vet"] = {"enabled": True, "stoplist": []}
    return spec


def _boost_retriever() -> _FakeRetriever:
    """首轮单卡灰带（x）；加宽轮两卡 n（miss，RRF rank1）/ a（A200 命中，rank2）——
    demote 后序反转为 [a, n]（可证加宽轮 boost 生效）；加宽向量 0.85 双轴确认。"""
    return _FakeRetriever(
        # 首轮卡 x 含专名（drop 档下保底不空——否则基轮判空不进阶梯）
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="A200 概要介绍")]],
        per_query_vec=[
            [_row("x", channel="vector", score=0.60, content="无关正文")],
            # 加宽向量腿独立 chunk z（RRF 序 [n, a, z]：type_weights 0.7/0.3 下
            # a 的 bm25 腿分高于 z 的向量腿——a 不在首位，demote 可证）
            [_row("z", channel="vector", score=0.85, content="无关正文")],
        ],
        widen_bm25=[
            [
                _row("n", channel="bm25", score=12.0, content="完全无关的正文", title="其他"),
                _row("a", channel="bm25", score=9.0, content="A200 机身采用银灰色金属", title="A200"),
            ]
        ],
    )


async def test_widen_pass_literal_boost_demote_applies(monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-2：加宽轮 miss 卡带 boost 标记参与 demote——扩档预览序从 RRF 序
    [n, a, z] 反转为 [a, n, z]（命中卡前置），不再出现「首轮判过、加宽轮回流
    无标记」。"""
    retriever = _boost_retriever()
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.96, 0.96, 0.96]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_boost_spec(action="demote", zones=_zones()), ["A200 是什么样的？"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "pure_kb"  # 扩档双轴升格（加宽轮跑了两趟检索）
    assert retriever.bm25_calls == 2
    assert [p["chunk_id"] for p in update["kb_gate_previews"]] == ["a", "n", "z"]


async def test_widen_pass_literal_boost_drop_applies(monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-2 drop 档同面：加宽轮 miss 卡被剔除（候选只剩 a），不占来源。"""
    retriever = _boost_retriever()
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.96]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_boost_spec(action="drop", zones=_zones()), ["A200 是什么样的？"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "pure_kb"
    assert [c["chunk_id"] for c in update["candidates"]] == ["a"]


async def test_widen_pass_boost_disabled_g3_no_reorder(monkeypatch: pytest.MonkeyPatch) -> None:
    """G3 缺省锁死：literal_boost.enabled=false（缺省）→ 加宽轮零重排（RRF 原序
    [n, a, z] 保持）——P2-2 修复不引入缺省态行为变化。"""
    spec = _spec(zones=_zones())
    spec["kb"]["literal_boost"] = {"enabled": False, "action": "demote"}
    spec["hitl"]["literal_vet"] = {"enabled": True, "stoplist": []}
    retriever = _boost_retriever()
    monkeypatch.setattr(
        kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85], [0.96, 0.96, 0.96]])
    )
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(spec, ["A200 是什么样的？"]), _config(retriever)
    )
    assert [p["chunk_id"] for p in update["kb_gate_previews"]] == ["n", "a", "z"]


# ---- P3-8：demote 内部标记键在 gate payload 装配出口剥离（持久化载荷净化）----


async def test_gate_payload_strips_internal_literal_boost_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P3-8：demote 打的 `literal_boost:"demote"` 内部诊断键不得随幸存卡进
    gate_payload.kb_candidates（落库载荷净化）；门内行为面不变（await 判定链照常，
    剥离只在装配出口——preview/step1 消费面零影响）。"""
    spec = _spec(zones=None)
    spec["kb"]["literal_boost"] = {"enabled": True, "action": "demote"}
    spec["hitl"]["literal_vet"] = {"enabled": True, "stoplist": []}
    retriever = _FakeRetriever(
        per_query_bm25=[
            [
                _row("n", channel="bm25", score=12.0, content="完全无关的正文"),
                _row("a", channel="bm25", score=9.0, content="A200 机身采用银灰色金属"),
            ]
        ],
        per_query_vec=[[]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9, 0.9]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(spec, ["A200 是什么样的？"]), _config(retriever)
    )
    assert update["kb_gate_action"] == "await"  # 行为面不变
    candidates = update["kb_gate_payload"]["kb_candidates"]
    assert [c["chunk_id"] for c in candidates] == ["n", "a"]  # 载荷序=融合分序
    assert all("literal_boost" not in c for c in candidates)  # 内部键已剥离


async def test_g3_p2_3_zones_off_with_literal_hit_zero_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-3 G3 锁死：zones 缺节 与 enabled=false 在「字面命中预览 + 向量不足」形态
    下仍逐字节等价（gate_ms 除外）——step1 向量前提只作用于 zones.enabled 路径，
    阶梯不进入、审计无 zones 键、action 仍为二值 await。"""

    def _fresh() -> _FakeRetriever:
        return _FakeRetriever(
            per_query_bm25=[
                [_row("x", channel="bm25", score=10.0, content="DeepSeek-R1 是推理模型")]
            ],
            per_query_vec=[
                [_row("x", channel="vector", score=0.6, content="DeepSeek-R1 是推理模型")]
            ],
        )

    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    absent = await kb_gate(
        _state(_spec(zones=None), ["DeepSeek-R1 是什么"]), _config(_fresh())
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.85]]))
    disabled = await kb_gate(
        _state(_spec(zones=_zones(enabled=False)), ["DeepSeek-R1 是什么"]),
        _config(_fresh()),
    )
    assert absent["kb_gate_action"] == "await"
    assert _strip_ms(absent) == _strip_ms(disabled)
    assert "zones" not in absent["kb_gate_audit"]


# ---- G3：zones 缺节 vs enabled=false 逐字节等价（gate_ms 除外） ----


def _strip_ms(update: dict[str, Any]) -> dict[str, Any]:
    """剥离时间量（gate_ms 及其审计内副本）后的比较形态。"""
    copy = dict(update)
    copy.pop("kb_gate_ms", None)
    audit = dict(copy.get("kb_gate_audit") or {})
    audit.pop("gate_ms", None)
    copy["kb_gate_audit"] = audit
    return copy


async def test_g3_zones_absent_equals_disabled_byte_identical(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：zones 缺节 与 zones.enabled=false 的节点产出逐字节等价（gate_ms 除外）——
    判定树退化现状二值、审计无 zones 键。"""

    def _fresh():
        return _FakeRetriever(
            per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
            per_query_vec=[[_row("x", channel="vector", score=0.7)]],
        )

    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    absent = await kb_gate(_state(_spec(zones=None), ["q"]), _config(_fresh()))
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    disabled = await kb_gate(
        _state(_spec(zones=_zones(enabled=False)), ["q"]), _config(_fresh())
    )
    assert _strip_ms(absent) == _strip_ms(disabled)


# ---- v1.65 双轴（rerank 带 × 向量门）----
#
# pure = rerank ≥ pure_kb_min **∧** vector_sim ≥ zones.vector_pure_min（严格 AND）；
# rerank 达 pure 线但向量门不足 → gray 弹窗。分区仍按 noise_floor→empty、gray_min→
# low 的既有带位（低带 fail-open 守卫不变）；双轴只给 pure 加必要门。审计
# `zones.vector_pure_min`（判定时消费值）。


async def test_zones_dual_axis_pure_hit_requires_vector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """双轴命中：rerank 0.96 ≥ 0.95 且向量 0.82 ≥ 0.70 → pure 直答（照旧过
    attach_image_descriptors）；审计 zones 带消费值 vector_pure_min=0.70。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0, content="命中正文")]],
        per_query_vec=[[_row("x", channel="vector", score=0.82, content="命中正文")]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    attach_calls: list[Any] = []

    async def _fake_attach(candidates, **kw):
        attach_calls.append((list(candidates), kw))

    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _fake_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(_state(_spec(zones=_zones()), ["q"]), _config(retriever))
    assert update["kb_gate_action"] == "pure_kb"
    assert [c["chunk_id"] for c in update["candidates"]] == ["x"]
    assert attach_calls and [c["chunk_id"] for c in attach_calls[0][0]] == ["x"]
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "pure"
    assert audit["zones"]["vector_pure_min"] == pytest.approx(0.70)


async def test_zones_vector_below_gate_demotes_pure_to_gray_popup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """**核心新语义**：rerank 0.96 达 pure 线但向量 0.55 < 0.70 → gray 弹窗
    （不直答、零 candidates 注入路径，await 载荷带 zones 快照）。"""
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
        per_query_vec=[[_row("x", channel="vector", score=0.55)]],
    )
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    update = await kb_gate(
        _state(_spec(zones=_zones(ladder={"enabled": False})), ["q"]),
        _config(retriever),
    )
    assert update["kb_gate_action"] == "await"  # 弹窗而非直答
    assert "candidates" not in update
    audit = update["kb_gate_audit"]
    assert audit["zones"]["zone"] == "gray"
    assert audit["zones"]["zone_before"] == "gray"
    assert update["kb_gate_payload"]["zones"]["zone"] == "gray"


async def test_zones_vector_pure_min_absent_defaults_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """zones 节未显式配 vector_pure_min → 运行面取种子缺省 0.70（不做缺键退单轴）。"""
    zones_no_key = {
        "enabled": True,
        "pure_kb_min": 0.95,
        "gray_min": 0.80,
        "ladder": {"enabled": False},  # 隔离向量门判据（阶梯关）
    }
    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    # 0.72 ≥ 缺省 0.70 → pure
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    hit = await kb_gate(
        _state(_spec(zones=zones_no_key), ["q"]),
        _config(
            _FakeRetriever(
                per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
                per_query_vec=[[_row("x", channel="vector", score=0.72)]],
            )
        ),
    )
    assert hit["kb_gate_action"] == "pure_kb"
    assert hit["kb_gate_audit"]["zones"]["vector_pure_min"] == pytest.approx(0.70)

    # 0.68 < 缺省 0.70 → gray（缺键不退回单轴直答）
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.96]]))
    miss = await kb_gate(
        _state(_spec(zones=zones_no_key), ["q"]),
        _config(
            _FakeRetriever(
                per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
                per_query_vec=[[_row("x", channel="vector", score=0.68)]],
            )
        ),
    )
    assert miss["kb_gate_action"] == "await"
    assert miss["kb_gate_audit"]["zones"]["zone"] == "gray"


async def test_g3_shadow_zones_behavior_byte_identical_only_audit_adds_zones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：shadow 期 zones 开与不开——行为/判定帧/事件逐字节一致（action=hybrid、
    subqueries 同）；审计差异仅在新增 zones 键。"""

    def _fresh():
        return _FakeRetriever(
            per_query_bm25=[[_row("x", channel="bm25", score=10.0)]],
            per_query_vec=[[_row("x", channel="vector", score=0.7)]],
        )

    monkeypatch.setattr(kb_gate_module, "attach_image_descriptors", _noop_attach)
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)

    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    base = await kb_gate(_state(_spec(zones=None, shadow=True), ["q"]), _config(_fresh()))
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    zoned = await kb_gate(
        _state(_spec(zones=_zones(), shadow=True), ["q"]), _config(_fresh())
    )
    # 行为/事件面逐字节（action=hybrid；subqueries 无 zone）
    assert base["kb_gate_action"] == zoned["kb_gate_action"] == "hybrid"
    assert base["kb_gate_verdict"] == zoned["kb_gate_verdict"] == "has_hit"
    assert base["kb_gate_subqueries"] == zoned["kb_gate_subqueries"]
    # 审计差异仅在 zones 键（其余逐字节）
    base_audit = _strip_ms(base)["kb_gate_audit"]
    zoned_audit = _strip_ms(zoned)["kb_gate_audit"]
    assert "zones" not in base_audit
    assert zoned_audit.pop("zones")["enabled"] is True
    # zoned 审计 subqueries 带 zone_src（区别于 base），故剥离后比较其余键
    base_audit.pop("subqueries")
    zoned_audit.pop("subqueries")
    assert base_audit == zoned_audit

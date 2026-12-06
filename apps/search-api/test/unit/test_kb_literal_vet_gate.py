"""unit 层：门判定器专名字面验证腿并入判定树（REQ-071 批 1 A 段）。

契约锚点：
- plan §3.1(c)：`hitl.literal_vet.enabled=true` 时，子问题探测到的专名 term **全部**
  在语料字面缺席（absent）→ 该子问题视同空（与 noise_floor **OR** 关系——任一路径
  判空即空）；全部子问题空 → verdict=no_hit（enforce→web_only 直达 / shadow→只改
  verdict 留痕 action 仍 hybrid）；探测零 term / 通道失败 / 超时 → unknown **永不判空**；
- api.md §7.2 v1.53：`extra.hitl.subqueries[]` 条目可选键 `literal_vet?`
  （present|absent|unknown）/`term_count?`（int，不落 term 原文）；
- data-model §1.20 v1.32：审计形态 `gate_payload.literal_vet?={enabled}`——enabled=false
  时整个键省略（键可省口径，不置 null）；verdict 枚举零变更；存量不回填；
- **G3（缺省=现状逐字节）**：`hitl.literal_vet` 子节缺失或 enabled=false 时节点返回
  dict 与改动前逐字节一致（基线 `test/fixtures/kb_gate_g3_baseline.json` 为改动前
  实跑捕获，gate_ms 非确定性字段比对前归零）。
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from app.agent.nodes import kb_gate as kb_gate_module
from app.agent.nodes.kb_literal_vet import LiteralVetOutcome
from app.agent.nodes.kb_gate import _literal_vet_params, _run_literal_vet, deep_kb_gate, kb_gate

_BASELINE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "kb_gate_g3_baseline.json"

# ---- 假体（与 test_b22_vector_leg_audit 同构 + 字面验证面）----


def _row(
    chunk_id: str,
    *,
    channel: str,
    score: float,
    title: str,
    content: str = "内容",
) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "kb_doc_id": f"d{chunk_id}",
        "content": content,
        "score": score,
        "heading_path": [f"文档{chunk_id}", title],
        "node_id": None,
        "channel": channel,
        "search_query_index": 0,
    }


class _FakeRetriever:
    """双通道假体 + 字面验证批假体（记录每次调用的逐子问题 term 表）。"""

    def __init__(
        self,
        *,
        per_query_bm25: list[list[dict[str, Any]]] | None = None,
        per_query_vec: list[list[dict[str, Any]]] | None = None,
        literal_flags: list[bool | None] | None = None,
        literal_exc: BaseException | None = None,
    ) -> None:
        self.per_query_bm25 = per_query_bm25 or []
        self.per_query_vec = per_query_vec or []
        self.bm25_calls = 0
        self.vec_calls = 0
        self._literal_flags = literal_flags
        self._literal_exc = literal_exc
        self.literal_calls: list[list[tuple[str, ...]]] = []

    async def bm25_search(self, query: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        idx = self.bm25_calls
        self.bm25_calls += 1
        return list(self.per_query_bm25[idx]) if idx < len(self.per_query_bm25) else []

    async def vector_search(self, query_text: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        idx = self.vec_calls
        self.vec_calls += 1
        return list(self.per_query_vec[idx]) if idx < len(self.per_query_vec) else []

    async def literal_exists_batch(
        self, per_query_terms: list[tuple[str, ...]], *, user_id: Any
    ) -> list[bool | None]:
        self.literal_calls.append([tuple(terms) for terms in per_query_terms])
        if self._literal_exc is not None:
            raise self._literal_exc
        if self._literal_flags is None:
            raise AssertionError("本用例未预期字面验证调用")
        return list(self._literal_flags)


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
        return list(scores)


def _hitl_spec(**overrides: Any) -> dict[str, Any]:
    hitl: dict[str, Any] = {
        "enabled": True,
        "deep_enabled": False,
        "shadow": False,
        "no_hit_action": "web",
        "skip_query_types": ["navigational", "temporal"],
        "preview_count": 3,
        "preview_chars": 200,
        "timeout_s": 120,
        "on_timeout": "hybrid",
        "note_max_chars": 500,
        "noise_floor": {"enabled": False, "vector_sim_min": 0.0, "rerank_top1_min": 0.0},
    }
    hitl.update(overrides)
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


def _gate_state(spec: dict[str, Any], queries: list[str], **extra: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "spec": spec,
        "rewritten_queries": queries,
        "query_type": "factoid",
        "query_lang": "zh",
        "time_range": None,
        "user_id": "u1",
        "correction_round": 0,
    }
    state.update(extra)
    return state


def _deep_gate_state(spec: dict[str, Any], subtopics: list[str]) -> dict[str, Any]:
    return {
        "spec": spec,
        "subtopics": subtopics,
        "outline": [{"section": "结论", "intent": "总结"}],
        "query_type": "multi_facet",
        "query_lang": "zh",
        "time_range": None,
        "user_id": "u1",
    }


def _config(retriever: _FakeRetriever) -> dict[str, Any]:
    return {"configurable": {"kb_retriever": retriever, "model_mapping": {"rerank": "qwen3-rerank"}}}


def _normalized(update: dict[str, Any]) -> dict[str, Any]:
    """gate_ms/gate_ms 审计键为实测耗时（非确定性）——比对前归零，其余逐字节。"""
    out = json.loads(json.dumps(update, allow_nan=False))
    out["kb_gate_ms"] = 0
    audit = out.get("kb_gate_audit")
    if isinstance(audit, dict):
        audit["gate_ms"] = 0
    return out


# ---- ① G3：缺省/关闭 = 改动前逐字节 ----


@pytest.mark.parametrize(
    "case_name", ["fast_enforce_has_hit", "fast_enforce_no_hit", "fast_shadow_has_hit"]
)
async def test_g3_literal_vet_absent_key_matches_pre_change_baseline(
    monkeypatch: pytest.MonkeyPatch, case_name: str
) -> None:
    """`hitl.literal_vet` 子节缺失 → 节点返回 dict 与改动前基线**逐字节一致**
    （基线为改动前实跑捕获；判定/事件/审计面零漂移）。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    baseline = json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))[case_name]

    if case_name == "fast_enforce_has_hit":
        monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
        retriever = _FakeRetriever(
            per_query_bm25=[[_row("geo", channel="bm25", score=9.0, title="Redis GEO 面试题")], []],
            per_query_vec=[[_row("geo", channel="vector", score=0.49, title="Redis GEO 面试题")], []],
        )
        update = await kb_gate(
            _gate_state(_hitl_spec(), ["AI-Geo 是什么", "AI-Geo 的定义"]), _config(retriever)
        )
    elif case_name == "fast_enforce_no_hit":
        monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([]))
        retriever = _FakeRetriever(per_query_bm25=[[]], per_query_vec=[[]])
        update = await kb_gate(_gate_state(_hitl_spec(), ["AI-Geo 是什么"]), _config(retriever))
    else:
        monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.7]]))
        retriever = _FakeRetriever(
            per_query_bm25=[[_row("x", channel="bm25", score=8.0, title="命中X")]],
            per_query_vec=[[_row("x", channel="vector", score=0.66, title="命中X")]],
        )
        update = await kb_gate(
            _gate_state(_hitl_spec(shadow=True), ["问题一"]), _config(retriever)
        )

    assert retriever.literal_calls == []  # 子节缺失 = 零字面验证调用
    assert _normalized(update) == baseline


async def test_g3_deep_literal_vet_absent_key_matches_pre_change_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deep 门同构 G3：子节缺失 → 与改动前基线逐字节一致。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    baseline = json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))["deep_enforce_no_hit"]
    retriever = _FakeRetriever(per_query_bm25=[[], []], per_query_vec=[[], []])
    spec = _hitl_spec(deep_enabled=True)

    update = await deep_kb_gate(_deep_gate_state(spec, ["AI-Geo 的定义", "AI-Geo 的应用"]), _config(retriever))

    assert retriever.literal_calls == []
    assert _normalized(update) == baseline


@pytest.mark.parametrize(
    "case_name", ["fast_enforce_has_hit", "fast_enforce_no_hit", "fast_shadow_has_hit"]
)
async def test_g3_literal_vet_enabled_false_matches_pre_change_baseline(
    monkeypatch: pytest.MonkeyPatch, case_name: str
) -> None:
    """显式 `literal_vet={"enabled": false}` 与子节缺失**同形**（逐字节对基线）——
    G3 灰度键缺省语义；且零字面验证调用。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    baseline = json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))[case_name]

    if case_name == "fast_enforce_has_hit":
        monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
        retriever = _FakeRetriever(
            per_query_bm25=[[_row("geo", channel="bm25", score=9.0, title="Redis GEO 面试题")], []],
            per_query_vec=[[_row("geo", channel="vector", score=0.49, title="Redis GEO 面试题")], []],
        )
        state = _gate_state(
            _hitl_spec(literal_vet={"enabled": False, "stoplist": []}),
            ["AI-Geo 是什么", "AI-Geo 的定义"],
        )
    elif case_name == "fast_enforce_no_hit":
        monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([]))
        retriever = _FakeRetriever(per_query_bm25=[[]], per_query_vec=[[]])
        state = _gate_state(
            _hitl_spec(literal_vet={"enabled": False, "stoplist": []}), ["AI-Geo 是什么"]
        )
    else:
        monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.7]]))
        retriever = _FakeRetriever(
            per_query_bm25=[[_row("x", channel="bm25", score=8.0, title="命中X")]],
            per_query_vec=[[_row("x", channel="vector", score=0.66, title="命中X")]],
        )
        state = _gate_state(
            _hitl_spec(shadow=True, literal_vet={"enabled": False, "stoplist": []}), ["问题一"]
        )

    update = await kb_gate(state, _config(retriever))

    assert retriever.literal_calls == []
    assert _normalized(update) == baseline


# ---- ② 三态语义与判定树并入 ----


async def test_enabled_all_absent_enforce_web_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AI-Geo 事故形态（enforce）：KB 有检索命中但语料零字面专名 → 全部子问题
    absent → 该子问题视同空 → verdict=no_hit → web_only 直达（KB 候选不进
    candidates）；hits_summary 落 literal_vet/term_count、审计落 literal_vet.{enabled}。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("geo", channel="bm25", score=9.0, title="Redis GEO 面试题")], []],
        per_query_vec=[[_row("geo", channel="vector", score=0.49, title="Redis GEO 面试题")], []],
        literal_flags=[False, None],
    )
    spec = _hitl_spec(literal_vet={"enabled": True, "stoplist": []})

    update = await kb_gate(_gate_state(spec, ["AI-Geo 是什么", "普通问题"]), _config(retriever))

    assert update["kb_gate_action"] == "web_only"
    assert update["kb_gate_verdict"] == "no_hit"
    assert update["kb_gate_payload"] is None
    entries = update["kb_gate_subqueries"]
    assert entries[0]["top_k_count"] == 0  # 有检索命中仍视同空（absent）
    assert entries[0]["literal_vet"] == "absent"
    assert entries[0]["term_count"] == 1
    assert entries[1]["literal_vet"] == "unknown"  # 零 term 子问题不判空
    assert entries[1]["term_count"] == 0
    # 诊断 detail 同 hits_summary 形态（含两个新键）
    assert update["errors"][0]["code"] == "hitl_no_hit"
    assert update["errors"][0]["detail"]["subqueries"] == entries
    # 审计形态新增键（键名/值域与 data-model §1.20 一致）
    assert update["kb_gate_audit"]["literal_vet"] == {"enabled": True}
    assert update["kb_gate_audit"]["subqueries"] == entries


async def test_enabled_one_absent_one_present_keeps_has_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OR 语义的对照面：一个子问题 absent 判空、另一子问题 present 有值 →
    has_hit 照常（enforce=await），absent 子问题条目/预览不进载荷。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9], [0.8]]))
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("miss", channel="bm25", score=9.0, title="无关命中")],
            [_row("hit", channel="bm25", score=8.0, title="A200 参数")],
        ],
        per_query_vec=[
            [_row("miss", channel="vector", score=0.6, title="无关命中")],
            [_row("hit", channel="vector", score=0.7, title="A200 参数")],
        ],
        literal_flags=[False, True],
    )
    spec = _hitl_spec(literal_vet={"enabled": True})

    update = await kb_gate(
        _gate_state(spec, ["LangOrbit 是什么", "A200 参数"]), _config(retriever)
    )

    assert update["kb_gate_action"] == "await"
    assert update["kb_gate_verdict"] == "has_hit"
    assert [s["literal_vet"] for s in update["kb_gate_subqueries"]] == ["absent", "present"]
    chunk_ids = [c["chunk_id"] for c in update["kb_gate_payload"]["kb_candidates"]]
    assert chunk_ids == ["hit"]  # absent 子问题条目已清空
    assert [p["chunk_id"] for p in update["kb_gate_previews"]] == ["hit"]
    assert "kb_low_relevance" not in json.dumps(update)  # 无越权诊断码（本批不加码）


async def test_enabled_shadow_only_records_and_keeps_hybrid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """shadow 态边界（plan §3.1(d)）：literal absent 只改 verdict 留痕，action 仍
    hybrid（KB 照常供给）、零 hitl_no_hit 诊断。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("geo", channel="bm25", score=9.0, title="Redis GEO")]],
        per_query_vec=[[_row("geo", channel="vector", score=0.49, title="Redis GEO")]],
        literal_flags=[False],
    )
    spec = _hitl_spec(shadow=True, literal_vet={"enabled": True})

    update = await kb_gate(_gate_state(spec, ["AI-Geo 是什么"]), _config(retriever))

    assert update["kb_gate_action"] == "hybrid"
    assert update["kb_gate_verdict"] == "no_hit"
    assert "errors" not in update
    assert update["kb_gate_subqueries"][0]["literal_vet"] == "absent"
    assert update["kb_gate_audit"]["gate"] == "shadow"


async def test_enabled_zero_terms_unknown_never_suppresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """零 term → unknown，**永不判空**：命中照常 has_hit/await，且零 term 子问题
    不进 SQL（字面批假体不被调用时 literal_flags 未消费）。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=8.0, title="命中X")]],
        per_query_vec=[[_row("x", channel="vector", score=0.7, title="命中X")]],
        literal_flags=None,
    )
    spec = _hitl_spec(literal_vet={"enabled": True})

    update = await kb_gate(_gate_state(spec, ["如何设计检索系统"]), _config(retriever))

    assert update["kb_gate_action"] == "await"
    assert update["kb_gate_verdict"] == "has_hit"
    assert update["kb_gate_subqueries"][0]["literal_vet"] == "unknown"
    assert update["kb_gate_subqueries"][0]["term_count"] == 0
    assert retriever.literal_calls == []


@pytest.mark.parametrize("exc", [RuntimeError("pg down"), TimeoutError("1s 到点")])
async def test_enabled_checker_failure_or_timeout_is_unknown(
    monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    """通道失败/超时 → unknown（不判空）：命中照常 has_hit，action 不变，entry 带
    literal_vet=unknown/term_count=探测数（失败不伪造 present/absent）。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=8.0, title="命中X")]],
        per_query_vec=[[_row("x", channel="vector", score=0.7, title="命中X")]],
        literal_exc=exc,
    )
    spec = _hitl_spec(literal_vet={"enabled": True})

    update = await kb_gate(_gate_state(spec, ["AI-Geo 是什么"]), _config(retriever))

    assert update["kb_gate_action"] == "await"
    assert update["kb_gate_verdict"] == "has_hit"
    entry = update["kb_gate_subqueries"][0]
    assert entry["literal_vet"] == "unknown"
    assert entry["term_count"] == 1


async def test_enabled_noise_floor_and_literal_vet_are_or(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """与 noise_floor 的 **OR** 关系：子问题 A 被地板判空（两腿激活且均低于阈值）、
    子问题 B 字面 absent（但有检索命中）→ 全部子问题空 → no_hit/web_only。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.3], [0.9]]))
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("a", channel="bm25", score=9.0, title="命中A")],
            [_row("b", channel="bm25", score=8.0, title="命中B")],
        ],
        per_query_vec=[
            [_row("a", channel="vector", score=0.2, title="命中A")],
            [_row("b", channel="vector", score=0.8, title="命中B")],
        ],
        literal_flags=[None, False],
    )
    spec = _hitl_spec(
        literal_vet={"enabled": True},
        noise_floor={"enabled": True, "vector_sim_min": 0.42, "rerank_top1_min": 0.5},
    )

    update = await kb_gate(
        _gate_state(spec, ["普通问题甲", "AI-Geo 是什么"]), _config(retriever)
    )

    assert update["kb_gate_verdict"] == "no_hit"
    assert update["kb_gate_action"] == "web_only"
    first, second = update["kb_gate_subqueries"]
    assert first["top_k_count"] == 0 and first["literal_vet"] == "unknown"
    assert second["top_k_count"] == 0 and second["literal_vet"] == "absent"


# ---- ③ 只探测子问题自身文本（OQ-2：原问题 term 不并入子问题）----


async def test_enabled_probes_each_subquery_text_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """逐子问题独立探测：子问题 2 的 term 表不含子问题 1 的专名（改写丢名时只让
    该子问题变 unknown，不扩大压制面）。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9], [0.9]]))
    retriever = _FakeRetriever(
        per_query_bm25=[
            [_row("x", channel="bm25", score=8.0, title="命中X")],
            [_row("y", channel="bm25", score=8.0, title="命中Y")],
        ],
        per_query_vec=[
            [_row("x", channel="vector", score=0.7, title="命中X")],
            [_row("y", channel="vector", score=0.7, title="命中Y")],
        ],
        literal_flags=[True, False],
    )
    spec = _hitl_spec(literal_vet={"enabled": True})

    await kb_gate(
        _gate_state(spec, ["AI-Geo 是什么", "LangOrbit 的架构"]), _config(retriever)
    )

    assert retriever.literal_calls == [[("ai-geo",), ("langorbit",)]]


# ---- ④ 配置安全读取（_literal_vet_params / _run_literal_vet）----


def test_literal_vet_params_strict_bool_and_stoplist_guard() -> None:
    """严格布尔（字符串/number 形态→false——kill switch 防形态漂移）；stoplist
    元素非 str/长度越界运行面丢弃；子节缺失/非 Mapping→(False, ())。"""
    assert _literal_vet_params(None) == (False, ())
    assert _literal_vet_params({}) == (False, ())
    assert _literal_vet_params({"enabled": "true"}) == (False, ())
    assert _literal_vet_params({"enabled": True}) == (True, ())
    assert _literal_vet_params(
        {"enabled": True, "stoplist": ["Fine-Tuning", "", "x", 123, "ok-term"]}
    ) == (True, ("Fine-Tuning", "ok-term"))
    assert _literal_vet_params({"enabled": True, "stoplist": "not-a-list"}) == (True, ())


async def test_run_literal_vet_disabled_returns_none_placeholders() -> None:
    """enabled=false → 逐子问题 None（管线据此省略观测键——G3 键可省）。"""
    retriever = _FakeRetriever(literal_flags=None)
    outcomes = await _run_literal_vet(
        {"enabled": False}, ["AI-Geo 是什么", "x"], retriever=retriever, user_id="u1"
    )
    assert outcomes == [None, None]
    assert retriever.literal_calls == []


async def test_run_literal_vet_maps_flags_to_three_states() -> None:
    """批结果映射：True→present、False→absent、None（零 term）→unknown；term_count
    取该子问题探测数。"""
    retriever = _FakeRetriever(literal_flags=[True, False, None])
    outcomes = await _run_literal_vet(
        {"enabled": True}, ["A200 参数", "AI-Geo 是什么", "普通问题"],
        retriever=retriever, user_id="u1",
    )
    assert outcomes == [
        LiteralVetOutcome("present", 1),
        LiteralVetOutcome("absent", 1),
        LiteralVetOutcome("unknown", 0),
    ]


async def test_run_literal_vet_length_mismatch_defensive_unknown() -> None:
    """批结果长度/类型不符（防御形态）→ 全部 unknown（不猜测、不判空）。"""
    retriever = _FakeRetriever(literal_flags=[True])
    outcomes = await _run_literal_vet(
        {"enabled": True}, ["A200", "AI-Geo"], retriever=retriever, user_id="u1"
    )
    assert outcomes == [LiteralVetOutcome("unknown", 1), LiteralVetOutcome("unknown", 1)]


async def test_run_literal_vet_rethrows_cancellation() -> None:
    """取消信号穿透（不吞进 unknown）：TurnCanceledSignal 原样上抛。"""
    from app.agent.guards import TurnCanceledSignal

    retriever = _FakeRetriever(literal_exc=TurnCanceledSignal("user"))
    with pytest.raises(TurnCanceledSignal):
        await _run_literal_vet(
            {"enabled": True}, ["A200"], retriever=retriever, user_id="u1"
        )


# ---- ⑥ 门段并行化（P2-3 修复轮：字面验证与检索扇出同窗）----


class _OverlapRetriever:
    """并发探针假体：字面腿等待期间检查检索腿是否已开跑（确定性事件交叉）。"""

    def __init__(self) -> None:
        self.retrieval_started = asyncio.Event()
        self.overlapped = False
        self.bm25_calls = 0

    async def bm25_search(self, query: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        self.bm25_calls += 1
        self.retrieval_started.set()
        return [_row("hit", channel="bm25", score=9.0, title="A200 参数")]

    async def vector_search(self, query_text: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        return []

    async def literal_exists_batch(
        self, per_query_terms: list[tuple[str, ...]], *, user_id: Any
    ) -> list[bool | None]:
        # 让出事件循环给检索腿；若实现仍是串行（先 await 字面完再检索），
        # retrieval_started 永不置位 → overlapped=False（红）
        await asyncio.sleep(0.05)
        self.overlapped = self.retrieval_started.is_set()
        return [True] * len(per_query_terms)


def _overlap_spec(**overrides: Any) -> dict[str, Any]:
    spec = _hitl_spec(literal_vet={"enabled": True, "stoplist": []}, **overrides)
    spec["kb"]["embedding_enabled"] = False  # 单 BM25 腿即可（向量腿非本用例断言面）
    return spec


async def test_fast_gate_literal_vet_runs_concurrently_with_retrieval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fast 门：字面验证腿与检索扇出并行（门段 wall 不再无条件叠字面步）。

    串行实现在 `_run_literal_vet` 返回前不启动检索 → 探针 overlapped=False。
    """
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
    retriever = _OverlapRetriever()

    update = await kb_gate(
        _gate_state(_overlap_spec(), ["A200 参数"]), _config(retriever)
    )

    assert retriever.overlapped is True, "字面腿与检索腿未并发（仍串行）"
    assert update["kb_gate_subqueries"][0]["literal_vet"] == "present"


async def test_deep_gate_literal_vet_runs_concurrently_with_retrieval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deep 门同构：字面验证腿与检索扇出并行。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
    retriever = _OverlapRetriever()

    update = await deep_kb_gate(
        _deep_gate_state(_overlap_spec(deep_enabled=True), ["A200 参数"]), _config(retriever)
    )

    assert retriever.overlapped is True, "deep 门字面腿与检索腿未并发（仍串行）"
    assert update["kb_gate_subqueries"][0]["literal_vet"] == "present"


# ---- ⑤ deep 门接线 ----


async def test_deep_gate_enabled_absent_web_direct_with_observability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """deep 门同构：absent → 子课题视同空 → no_hit/web_only；hits_summary 与审计
    （mode=deep + literal_vet 键）同形落痕。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.78]]))
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("z", channel="bm25", score=9.0, title="无关命中")]],
        per_query_vec=[[_row("z", channel="vector", score=0.55, title="无关命中")]],
        literal_flags=[False],
    )
    spec = _hitl_spec(deep_enabled=True, literal_vet={"enabled": True})

    update = await deep_kb_gate(_deep_gate_state(spec, ["AI-Geo 的应用"]), _config(retriever))

    assert update["kb_gate_action"] == "web_only"
    assert update["kb_gate_verdict"] == "no_hit"
    assert update["kb_gate_subqueries"][0]["literal_vet"] == "absent"
    assert update["kb_gate_audit"]["mode"] == "deep"
    assert update["kb_gate_audit"]["literal_vet"] == {"enabled": True}


async def test_literal_vet_observability_keys_do_not_leak_terms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """观测键不落 term 原文（data-model §1.20：term_count int）：subqueries 条目
    键集恰为契约面，值为状态枚举/int，绝不出现 term 字符串。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.9]]))
    retriever = _FakeRetriever(
        per_query_bm25=[[_row("x", channel="bm25", score=8.0, title="命中X")]],
        per_query_vec=[[_row("x", channel="vector", score=0.7, title="命中X")]],
        literal_flags=[True],
    )
    spec = _hitl_spec(literal_vet={"enabled": True})

    update = await kb_gate(_gate_state(spec, ["AI-Geo 是什么"]), _config(retriever))

    entry = update["kb_gate_subqueries"][0]
    assert set(entry) == {
        "query_index",
        "top_k_count",
        "top1_score",
        "top1_vector_sim",
        "literal_vet",
        "term_count",
    }
    assert entry["literal_vet"] == "present"
    assert isinstance(entry["term_count"], int) and entry["term_count"] == 1
    assert "ai-geo" not in json.dumps(entry)
    assert "aigeo" not in json.dumps(entry)

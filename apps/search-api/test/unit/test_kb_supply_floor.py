"""unit 层：KB 供给硬底线 + rerank 分挂载（REQ-071 / A57 批 2 B 段）。

契约锚点（只读核对，本文件零契约变更）：
- plan §3.2：rerank 成功后先 `[:top_n]` 截断、后过滤；仅 KB 卡受控（web 卡不受影响）；
  `action=drop` 剔除（不进 fused/不进 sources），`action=flag` 不剔除 + errors[]
  `kb_low_relevance`（`{code, stage:"search", count}`，count=低于阈值 KB 卡数，**不置
  degraded**）；**regrank 未跑/失败/单条无分不过滤**（「检索失败不是零命中」原则）；
- api.md v1.53：诊断码 `kb_low_relevance` 仅 flag 档出现；sources 事件与 §2.5
  `sources[]` 零字段变更（`rerank_score` 仅库内不暴露）；**契约无 `extra.supply_floor`
  键——flag 档唯一留痕是 errors[] 诊断码**；
- data-model.md v1.32 §1.5：`sources.rerank_score numeric(6,4) null`，web/KB 行均写，
  rerank 未跑/失败/单条无分=null；`score` 列不动（KB 行=RFF 序数分）。
- **G3（缺省=现状逐字节）**：`kb.supply_floor` 子节缺失或 `enabled=false` 或
  `min_rerank_score=0` 时，节点行为面（供给序 / sources 批次 / errors / degraded）
  与改动前基线逐字节一致——基线 `test/fixtures/kb_supply_floor_g3_baseline.json` 为
  改动前实跑捕获（source_id 归一、批次条目剔除内部传输键 rerank_score 后比对——
  该键由 TurnRunner 在发布前剥离，事件 payload 零变化）。

**rerank_score 挂载不改变排序**：先按原 `_rerank_order` 谓词重排、再挂分；用例以
「挂载前后全序逐项相等 + 分值与输入 index 对位」双向钉死。
"""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from app.agent.graphs.fast import route_after_fuse
from app.agent.nodes import fuse_rerank as fuse_module
from app.agent.nodes.fuse_rerank import fuse_rerank
from app.services.turn_diagnostics import aggregate_diagnostics

_BASELINE_PATH = (
    Path(__file__).resolve().parents[1] / "fixtures" / "kb_supply_floor_g3_baseline.json"
)

_ABSENT = "__absent__"


# ---- 假体/夹具 ----


def _cand(url: str, *, origin: list[str] | str = "tavily", score: float = 0.9) -> dict[str, Any]:
    return {
        "url": url,
        "title": f"t:{url}",
        "snippet": "s",
        "score": score,
        "origin": origin,
    }


def _kb_card(chunk_id: str, *, score: float = 0.02) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "kb_doc_id": f"doc-{chunk_id}",
        "title": "第一章",
        "content": f"KB 正文 {chunk_id}",
        "snippet": f"KB 正文 {chunk_id}",
        "score": score,
        "origin": "kb",
        "heading_path": ["示例文档", "第一章"],
    }


def _spec(
    top_n: int = 10, *, supply_floor: dict[str, Any] | None = None, **kb_extra: Any
) -> dict[str, Any]:
    kb: dict[str, Any] = {"rerank_timeout_s": 2, **kb_extra}
    if supply_floor is not None:
        kb["supply_floor"] = supply_floor
    return {"fast": {"fuse_top_n": top_n}, "kb": kb}


def _config() -> dict[str, Any]:
    return {"configurable": {"model_mapping": {"rerank": "qwen3-rerank"}}}


def _project(update: dict[str, Any], batches: list[dict[str, Any]], calls: list[list[str]]) -> dict[str, Any]:
    """节点行为面投影（G3 比对基准：供给序/分值/sources 批次/errors/degraded）。

    批次条目剔除 `source_id`（uuid 非确定性）与内部传输键 `rerank_score`
    （TurnRunner 发布前剥离，SSE/turn_events payload 零变化）。
    """
    return {
        "rerank_documents": calls[0] if calls else None,
        "fused_identity": [
            str(item.get("chunk_id") or item.get("url") or "")
            for item in update.get("fused") or []
        ],
        "fused_scores": [item.get("score") for item in update.get("fused") or []],
        "sources_batch": [
            {k: v for k, v in item.items() if k not in ("source_id", "rerank_score")}
            for item in (batches[0]["batch"] if batches else [])
        ],
        "sources_total": batches[0]["total"] if batches else None,
        "errors": update.get("errors"),
        "degraded": update.get("degraded", _ABSENT),
    }


async def _run_scenario(
    monkeypatch: pytest.MonkeyPatch, scenario: dict[str, Any]
) -> dict[str, Any]:
    calls: list[list[str]] = []

    async def _fake(
        query: str, documents: list[str], *, model_alias: str, timeout_s: float
    ) -> list[float]:
        calls.append(list(documents))
        if scenario.get("rerank_error"):
            raise RuntimeError("rerank 网关不可用")
        return list(scenario.get("rerank_scores") or [])

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(
        fuse_module,
        "emit_sources",
        lambda batch, total: batches.append({"batch": batch, "total": total}),
    )
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)
    state = deepcopy(scenario["state"])
    update = await fuse_rerank(state, _config())
    return _project(update, batches, calls)


@pytest.fixture(autouse=True)
def _rerank_signals(monkeypatch: pytest.MonkeyPatch) -> list[list[float | None]]:
    """内部信号 emit_rerank_scores 捕获（REQ-071；节点外无 stream writer）。

    节点直调测试须堵住内部信号出口；用例按需经参数注入断言分值与 fused 序对位。
    """
    signals: list[list[float | None]] = []
    monkeypatch.setattr(
        fuse_module, "emit_rerank_scores", lambda scores: signals.append(list(scores)), raising=False
    )
    return signals


def _scenarios() -> dict[str, dict[str, Any]]:
    """G3 反例矩阵（改动前捕获基线；缺省/关闭/阈值 0 三形态均须逐字节一致）。"""
    mixed = [
        _cand("https://web.example/low", score=0.9),
        _kb_card("kb-2", score=0.03),
        _cand("https://web.example/mid", score=0.7),
    ]
    return {
        "web_only_passthrough": {
            "state": {
                "fused": [_cand(f"https://web.example/{i}", score=0.9 - i * 0.01) for i in range(3)],
                "query": "q",
                "spec": _spec(top_n=2),
            },
            "rerank_scores": [],
        },
        "kb_hit_rerank_success": {
            "state": {"fused": mixed, "query": "q", "spec": _spec(top_n=2)},
            "rerank_scores": [0.2, 0.95, 0.5],
        },
        "kb_hit_rerank_failure": {
            "state": {"fused": mixed, "query": "q", "spec": _spec(top_n=2)},
            "rerank_error": True,
        },
        "kb_only_zero_supply_correction": {
            "state": {
                "fused": [],
                "query": "q",
                "spec": _spec(es_enabled=True, route={"default": "hybrid", "correction_enabled": True}),
                "kb_route": "kb_only",
            },
            "rerank_scores": [],
        },
        "empty_candidates": {
            "state": {"fused": [], "query": "q", "spec": _spec()},
            "rerank_scores": [],
        },
        "supply_floor_enabled_false_explicit": {
            "state": {
                "fused": mixed,
                "query": "q",
                "spec": _spec(
                    supply_floor={"enabled": False, "min_rerank_score": 0.9, "action": "drop"}
                ),
            },
            "rerank_scores": [0.2, 0.1, 0.5],
        },
        "supply_floor_min_zero_enabled": {
            "state": {
                "fused": mixed,
                "query": "q",
                "spec": _spec(
                    supply_floor={"enabled": True, "min_rerank_score": 0.0, "action": "drop"}
                ),
            },
            "rerank_scores": [0.2, 0.1, 0.5],
        },
    }


# ---- G3：缺省/关闭/阈值 0 = 改动前逐字节 ----

_G3_CASES = sorted(_scenarios())


@pytest.mark.parametrize("case_name", _G3_CASES)
async def test_g3_supply_floor_off_matches_pre_change_baseline(
    monkeypatch: pytest.MonkeyPatch, case_name: str
) -> None:
    """`kb.supply_floor` 缺席 / enabled=false / min=0 → 行为面与改动前基线逐字节一致。"""
    baseline = json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))
    assert case_name in baseline, f"基线缺场景 {case_name}——请用改动前代码重新捕获"
    result = await _run_scenario(monkeypatch, _scenarios()[case_name])
    assert result == json.loads(json.dumps(baseline[case_name], ensure_ascii=False))


# ---- rerank 分挂载：不改变排序 ----

async def test_rerank_score_mount_preserves_full_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """挂载 rerank_score 前后全序逐项一致（含同分/None 分稳定性）。"""
    from app.agent.nodes.fuse_rerank import _rerank_order

    candidates = [
        _cand("https://web.example/a", score=0.9),
        _kb_card("kb-b"),
        _cand("https://web.example/c", score=0.7),
        _kb_card("kb-d"),
    ]
    scores: list[float | None] = [0.4, 0.9, 0.9, None]
    expected = [item.get("chunk_id") or item.get("url") for item in _rerank_order(scores, candidates)]

    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    seen: list[list[str]] = []

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float | None]:
        seen.append(list(documents))
        return list(scores)

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank({"fused": candidates, "query": "q", "spec": _spec()}, _config())

    assert [item.get("chunk_id") or item.get("url") for item in update["fused"]] == expected
    # 分值按输入 index 对位挂载（None 分保持 None——不是「不相关」的证据）
    by_identity = {
        item.get("chunk_id") or item.get("url"): item.get("rerank_score")
        for item in update["fused"]
    }
    assert by_identity == {
        "https://web.example/a": 0.4,
        "kb-b": 0.9,
        "https://web.example/c": 0.9,
        "kb-d": None,
    }


async def test_web_and_kb_cards_both_carry_rerank_score(monkeypatch: pytest.MonkeyPatch) -> None:
    """web/KB 行均写（data-model v1.32）：两类候选都挂载 rerank 分。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.31, 0.77]

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(
        {"fused": [_cand("https://web.example/a"), _kb_card("kb-a")], "query": "q", "spec": _spec()},
        _config(),
    )
    scores = {item.get("url") or item.get("chunk_id"): item.get("rerank_score") for item in update["fused"]}
    assert scores == {"https://web.example/a": 0.31, "kb-a": 0.77}


async def test_internal_signal_carries_scores_and_batch_stays_contract_pure(
    monkeypatch: pytest.MonkeyPatch, _rerank_signals: list[list[float | None]]
) -> None:
    """rerank 分经**独立内部信号**传输（与 sources 批次 index 对位）；sources 批次
    条目保持 api.md §7.2 契约形状（无 rerank_score 键——事件 payload 零字段变更）。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.42, 0.11]

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    await fuse_rerank(
        {"fused": [_cand("https://web.example/a"), _kb_card("kb-a")], "query": "q", "spec": _spec()},
        _config(),
    )
    assert _rerank_signals == [[0.42, 0.11]]  # 分值与最终 fused 序对位（rerank 重排后）
    batch = batches[0]["batch"]
    assert all("rerank_score" not in item for item in batch)


async def test_rerank_failure_emits_no_internal_signal(
    monkeypatch: pytest.MonkeyPatch, _rerank_signals: list[list[float | None]]
) -> None:
    """rerank 失败兜底 → 零内部信号（落库 null，不伪造分）。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        raise RuntimeError("down")

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    await fuse_rerank(
        {"fused": [_cand("https://web.example/a"), _kb_card("kb-a")], "query": "q", "spec": _spec()},
        _config(),
    )
    assert _rerank_signals == []
    assert all("rerank_score" not in item for item in batches[0]["batch"])


# ---- supply_floor：生效三条件 + drop/flag 两档 ----


def _mixed_with_low_kb() -> list[dict[str, Any]]:
    return [
        _cand("https://web.example/a", score=0.9),
        _kb_card("kb-low", score=0.03),
        _kb_card("kb-high", score=0.05),
        _cand("https://web.example/b", score=0.6),
    ]


async def _floor_state(
    *, action: str, enabled: bool = True, min_score: float = 0.5
) -> dict[str, Any]:
    return {
        "fused": _mixed_with_low_kb(),
        "query": "q",
        "spec": _spec(
            top_n=10,
            supply_floor={"enabled": enabled, "min_rerank_score": min_score, "action": action},
        ),
    }


async def test_drop_action_removes_low_kb_cards_only(
    monkeypatch: pytest.MonkeyPatch, _rerank_signals: list[list[float | None]]
) -> None:
    """drop 档：低于阈值 KB 卡剔除（不进 fused/不进 sources）；web 卡与高分 KB 保留，
    存活序与 score 列值零变化；内部信号分值与存活序对位。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        # 输入序 a/kb-low/kb-high/b：kb-low 0.1（低于阈值）、web a 0.2（web 不受控）、
        # kb-high 0.9、web b 0.4
        return [0.2, 0.1, 0.9, 0.4]

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(await _floor_state(action="drop"), _config())

    identities = [item.get("chunk_id") or item.get("url") for item in update["fused"]]
    assert identities == ["kb-high", "https://web.example/b", "https://web.example/a"]  # kb-low 剔除
    assert [item.get("ref_no") for item in batches[0]["batch"]] == [1, 2, 3]
    assert "kb-low" not in [item.get("kb_chunk_id") for item in batches[0]["batch"]]
    # KB 行 score 仍为 RRF 序数分（0.05 原值，未被 rerank 分覆盖）
    kb_row = next(item for item in batches[0]["batch"] if item["source_type"] == "kb")
    assert kb_row["score"] == 0.05
    assert "rerank_score" not in kb_row  # 事件 payload 零字段变更
    assert _rerank_signals == [[0.9, 0.4, 0.2]]  # 内部信号=存活序对位分值
    # drop 档无诊断码、不置 degraded
    assert not update.get("errors")
    assert update.get("degraded") is False


async def test_flag_action_keeps_all_and_emits_diagnostic(monkeypatch: pytest.MonkeyPatch) -> None:
    """flag 档：不剔除 + errors[] `kb_low_relevance`（一条/低分 KB 卡 → 聚合
    `{code, stage:"search", count}` 恰为低分 KB 卡数）；不置 degraded。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.2, 0.1, 0.4, 0.9]  # kb-low + kb-high 均低于 0.5（count=2）

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(await _floor_state(action="flag"), _config())

    assert len(update["fused"]) == 4  # 零剔除
    assert len(batches[0]["batch"]) == 4
    raw_errors = update["errors"]
    assert raw_errors and all(entry.get("code") == "kb_low_relevance" for entry in raw_errors)
    assert all(entry.get("detail", {}).get("stage") == "search" for entry in raw_errors)
    assert aggregate_diagnostics(raw_errors) == [
        {"code": "kb_low_relevance", "stage": "search", "count": 2}
    ]
    assert "degraded" not in update  # 不置 degraded（诊断非终态失败面）


async def test_flag_action_web_cards_never_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    """web 卡不受 supply_floor 影响（仅 KB 卡受控）：低于阈值的 web 卡不进诊断计数。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.1, 0.9]  # web 0.1 低于阈值：不计诊断

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(
        {
            "fused": [_cand("https://web.example/a"), _kb_card("kb-high")],
            "query": "q",
            "spec": _spec(supply_floor={"enabled": True, "min_rerank_score": 0.5, "action": "flag"}),
        },
        _config(),
    )
    assert not update.get("errors")  # 零低分 KB 卡 → 零诊断（web 低分不算）


async def test_disabled_never_filters_even_min_high(monkeypatch: pytest.MonkeyPatch) -> None:
    """enabled=false → 不生效（min 再高也不过滤、零诊断）。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.1] * len(documents)

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(await _floor_state(action="drop", enabled=False), _config())
    assert len(update["fused"]) == 4
    assert not update.get("errors")


async def test_min_zero_disables_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """min_rerank_score=0（门条件关闭语义）→ 不过滤、零诊断。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.0] * len(documents)

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(await _floor_state(action="drop", min_score=0.0), _config())
    assert len(update["fused"]) == 4
    assert not update.get("errors")


async def test_rerank_failure_supplies_kb_cards_unfiltered(
    monkeypatch: pytest.MonkeyPatch, _rerank_signals: list[list[float | None]]
) -> None:
    """rerank 失败 → 不过滤（无分数不是「不相关」的证据；GWT#5）：KB 卡照常供给，
    仅 rerank_fallback 留痕，无 kb_low_relevance；零内部信号（落库 null）。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        raise RuntimeError("down")

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(await _floor_state(action="drop"), _config())
    assert len(update["fused"]) == 4  # 零过滤（兜底按 score 排序）
    assert update["errors"] == [{"stage": "search", "reason": "rerank_fallback"}]
    assert _rerank_signals == []
    assert all("rerank_score" not in item for item in batches[0]["batch"])


async def test_no_kb_hit_never_applies_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """rerank 未跑（无 KB 卡直通）→ floor 不生效（也不应产生诊断/过滤）。"""
    calls: list[list[str]] = []

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        calls.append(list(documents))
        return [0.0] * len(documents)

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    update = await fuse_rerank(
        {
            "fused": [_cand("https://web.example/a")],
            "query": "q",
            "spec": _spec(supply_floor={"enabled": True, "min_rerank_score": 0.9, "action": "drop"}),
        },
        _config(),
    )
    assert calls == []  # 门控保持：无 KB 零 rerank 调用
    assert len(update["fused"]) == 1 and not update.get("errors")


async def test_none_score_kb_card_not_filtered(monkeypatch: pytest.MonkeyPatch) -> None:
    """单条无分（rerank 响应未覆盖该 index）→ 该 KB 卡不参与过滤（保留）。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float | None]:
        return [None, 0.9]

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(
        {
            "fused": [_kb_card("kb-none"), _kb_card("kb-high")],
            "query": "q",
            "spec": _spec(supply_floor={"enabled": True, "min_rerank_score": 0.5, "action": "drop"}),
        },
        _config(),
    )
    assert [item.get("chunk_id") for item in update["fused"]] == ["kb-high", "kb-none"]
    assert not update.get("errors")


async def test_floor_spec_malformed_defensive(monkeypatch: pytest.MonkeyPatch) -> None:
    """spec 形态异常（非 Mapping/非法 action/布尔型 min）→ 回落安全缺省（不生效、零诊断）。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.1, 0.1]

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    update = await fuse_rerank(
        {
            "fused": [_cand("https://web.example/a"), _kb_card("kb-a")],
            "query": "q",
            "spec": _spec(supply_floor={"enabled": True, "min_rerank_score": True, "action": "bogus"}),
        },
        _config(),
    )
    assert len(update["fused"]) == 2  # min=True 非合法数字 → 回落 0.0 → 不生效
    assert not update.get("errors")


# ---- kb_only 全 drop：沿既有 kb_only_fallback_web（纠错补 web，不新造终止态）----


def _kb_only_spec() -> dict[str, Any]:
    return _spec(
        es_enabled=True,
        route={"default": "hybrid", "correction_enabled": True, "min_kb_sources": 1},
        supply_floor={"enabled": True, "min_rerank_score": 0.5, "action": "drop"},
    )


async def test_kb_only_all_dropped_triggers_fallback_trace_and_edge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """kb_only + 全部 KB 卡被 drop 且零 web → errors kb_only_fallback_web（既有留痕）
    + route_after_fuse 走 Send("rewrite") 纠错回边（不新造终止态、不走 500101）。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.1]

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    state = {
        "fused": [_kb_card("kb-low", score=0.02)],
        "query": "q",
        "spec": _kb_only_spec(),
        "kb_route": "kb_only",
        "correction_round": 0,
    }
    update = await fuse_rerank(deepcopy(state), _config())

    assert update["fused"] == []  # 全 drop
    assert {"stage": "search", "reason": "kb_only_fallback_web"} in update["errors"]
    assert "degraded" not in update
    edge = route_after_fuse({**state, **update})
    assert getattr(edge, "node", None) == "rewrite"
    assert edge.arg["correction_round"] == 1


async def test_kb_only_floor_off_keeps_existing_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """floor 关闭的 kb_only 同输入：KB 卡保留、无 fallback 诊断（G3 行为面控制组）。"""
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.1]

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    spec = _kb_only_spec()
    spec["kb"]["supply_floor"]["enabled"] = False
    update = await fuse_rerank(
        {
            "fused": [_kb_card("kb-low", score=0.02)],
            "query": "q",
            "spec": spec,
            "kb_route": "kb_only",
            "correction_round": 0,
        },
        _config(),
    )
    assert len(update["fused"]) == 1
    assert not update.get("errors")
    assert update.get("degraded") is False


async def test_kb_only_all_dropped_correction_disabled_goes_straight_to_synthesis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-5 锁定：correction_enabled=false（缺省灰度）+ kb_only 全 drop → 直达 synthesis。

    纠错回边受 route_after_fuse→kb_supply_verdict 的 correction_enabled/轮帽约束：
    关闭时 kb_only 已按 CR-3 降级 hybrid，本节点不产 kb_only_fallback_web 留痕，
    零源直达 synthesis（既有 500101 SynthesisError 零源收束——不是本过滤新造的
    终止态）。该用例锁死注释前提，防未来把「纠错回边补 web」写成无条件语义。
    """
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(fuse_module, "emit_sources", lambda batch, total: batches.append({"batch": batch, "total": total}))
    monkeypatch.setattr(fuse_module, "emit_images", lambda images: None)
    monkeypatch.setattr(fuse_module, "emit_stage", lambda *a, **kw: None)

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        return [0.1]

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    spec = _spec(
        es_enabled=True,
        route={"default": "hybrid", "correction_enabled": False, "min_kb_sources": 1},
        supply_floor={"enabled": True, "min_rerank_score": 0.5, "action": "drop"},
    )
    state = {
        "fused": [_kb_card("kb-low", score=0.02)],
        "query": "q",
        "spec": spec,
        "kb_route": "kb_only",
        "correction_round": 0,
    }

    update = await fuse_rerank(deepcopy(state), _config())

    assert update["fused"] == []  # 供给底线照常 drop（与纠错开关正交）
    assert not update.get("errors")  # 纠正关闭 → 无 kb_only_fallback_web 留痕
    assert batches and batches[0]["batch"] == []  # sources 零条目（零源面直达下游）
    # 边：correction_enabled=false → kb_supply_verdict True → 直达 synthesis（500101 面）
    assert route_after_fuse({**state, **update}) == "synthesis"

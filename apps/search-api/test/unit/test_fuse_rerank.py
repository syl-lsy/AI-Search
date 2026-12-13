"""unit 层：fuse_rerank 节点（B3 节点 4/5——ARCH §4.1 fuse_rerank 行 / §4.3 TTFT）。

钉住的语义（冻结契约，逐条对应测试）：
- `fused = kb 命中 ? rerank(candidates)[:topN] : candidates[:topN]`（ARCH §4.1）：
  无 KB 标记（B3 常态，kb_search 未接入）→ **零 rerank 调用**直通截断（保护 30s 预算，
  rerank 目标 ≤2s 不变）；KB 命中 → 按 relevance 降序取 topN；
- rerank 失败（异常/超时）→ 按 origin 得分降序排序兜底（不终止）+ **不置 degraded**
  （ARCH §6.2 v1.41 二分口径：机制兜底不属 api.md §7.2 degraded_reason 枚举任一语义，
  置位会被 TurnRunner._finish_completed 派生为 source_failure 误标正常轮——update
  语义对齐 fast_rewrite._fallback_update 先例）+ errors 记录 + stage(search, done)
  detail/extra 留痕 + AgentLog WARN 埋点（fuse_rerank 无独立 stage_key，复用 search
  key 不新增枚举值）；
- fuse_top_n=10（nacos-config §3 fast.fuse_top_n，spec 快照读取缺省回落 10）；
  rerank 超时 = spec kb.rerank_timeout_s（缺省 2s，§3）；模型别名 = 轮内映射快照
  model.mapping.rerank（OQ-11 同源，缺省回落内置默认）；
- snippet 截断 ≤500 chars（§4.3 TTFT 手段，M1 冻结现值，单测锁死）；
- sources 事件发射点 = fuse_rerank（最终集定序后 ref_no 首现冻结——merge 产出的去重集
  经 topN 截断/rerank 重排后才是终态来源面）；
- 节点纯函数：rerank 客户端可 mock；零 DB/EventBus。
"""

import asyncio
import json
from typing import Any

import httpx

import pytest

from app.agent.nodes import fuse_rerank as fuse_module
from app.agent.nodes.fuse_rerank import (
    SNIPPET_MAX_CHARS,
    fuse_rerank,
    has_kb_hit,
    rerank_via_gateway,
    truncate_snippets,
)


def _cand(
    url: str,
    *,
    origin: list[str] | str = "tavily",
    score: float = 0.9,
    snippet: str = "s",
) -> dict[str, Any]:
    return {"url": url, "title": f"t:{url}", "snippet": snippet, "score": score, "origin": origin}


def _spec(top_n: int = 10, rerank_timeout: int = 2) -> dict[str, Any]:
    return {"fast": {"fuse_top_n": top_n}, "kb": {"rerank_timeout_s": rerank_timeout}}


def _config(mapping: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "configurable": {
            "model_mapping": mapping
            if mapping is not None
            else {"rerank": "qwen3-rerank", "chat": {"options": {}}}
        }
    }


def _stages(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        fuse_module,
        "emit_stage",
        lambda key, status, **kw: emitted.append({"stage_key": key, "status": status, **kw}),
    )
    return emitted


def _sources(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    batches: list[dict[str, Any]] = []
    monkeypatch.setattr(
        fuse_module,
        "emit_sources",
        lambda batch, total: batches.append({"batch": batch, "total": total}),
    )
    # REQ-071：rerank 分内部信号（emit 在 sources 之前）——节点直调测试无 stream
    # writer，堵住出口；信号内容断言归 test_kb_supply_floor。
    monkeypatch.setattr(fuse_module, "emit_rerank_scores", lambda scores: None, raising=False)
    return batches


def _mock_reranker(
    monkeypatch: pytest.MonkeyPatch, scores: list[float] | BaseException
) -> list[list[str]]:
    """注入 rerank 客户端假体；记录每次收到的 documents。

    异常面收 BaseException（非 Exception）：`asyncio.CancelledError` 自 Python 3.8 起
    直接继承 BaseException，取消信号护栏单测依赖它穿透 `except Exception` 兜底。
    """
    seen: list[list[str]] = []

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        seen.append(list(documents))
        if isinstance(scores, BaseException):
            raise scores
        return scores

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    return seen


# ---- 常态路径：无 KB 标记直通（零 rerank 调用）----


async def test_no_kb_hit_passes_through_with_topn_slice_and_no_rerank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无 KB 标记：candidates[:topN] 保 merge 序直通；rerank 客户端零调用（预算保护）。"""
    seen = _mock_reranker(monkeypatch, [0.99] * 15)  # 若被调用即失败（哨兵）
    candidates = [_cand(f"https://a/{i}", score=0.5 + i / 100) for i in range(15)]
    batches = _sources(monkeypatch)

    update = await fuse_rerank({"fused": candidates, "query": "q", "spec": _spec(top_n=10)}, _config())

    assert seen == []  # 无 KB 命中零 rerank（§4.1 双分支）
    assert len(update["fused"]) == 10  # fuse_top_n 截断
    assert [c["url"] for c in update["fused"]] == [f"https://a/{i}" for i in range(10)]  # 保 merge 序
    assert update["degraded"] is False and "errors" not in update
    assert batches[0]["total"] == 10  # sources 事件=最终集


async def test_fuse_top_n_read_from_spec_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """fuse_top_n 读轮内 spec 快照（OQ-11）：快照 top_n=3 即切 3。"""
    _mock_reranker(monkeypatch, [])
    _sources(monkeypatch)
    candidates = [_cand(f"https://a/{i}") for i in range(8)]

    update = await fuse_rerank(
        {"fused": candidates, "query": "q", "spec": _spec(top_n=3)}, _config()
    )

    assert len(update["fused"]) == 3


# ---- KB 命中分支：rerank 重排 ----


async def test_kb_hit_reranks_and_sorts_by_relevance(monkeypatch: pytest.MonkeyPatch) -> None:
    """KB 命中：rerank(query, docs) → relevance 降序取 topN；sources 按新序冻结 ref_no。"""
    candidates = [
        _cand("https://low/1", origin=["tavily"], score=0.9),
        _cand("https://kb/2", origin=["kb", "tavily"], score=0.5),  # KB 标记
        _cand("https://mid/3", origin=["bocha"], score=0.7),
    ]
    seen = _mock_reranker(monkeypatch, [0.1, 0.95, 0.5])  # 按 docs 输入序：low/kb/mid
    batches = _sources(monkeypatch)

    update = await fuse_rerank(
        {"fused": candidates, "query": "用户原始问题", "spec": _spec(top_n=2)}, _config()
    )

    assert seen == [["t:https://low/1", "t:https://kb/2", "t:https://mid/3"]]  # docs=标题行
    assert [c["url"] for c in update["fused"]] == ["https://kb/2", "https://mid/3"]  # relevance 降序 top2
    (batch,) = [b["batch"] for b in batches]
    assert [item["ref_no"] for item in batch] == [1, 2]  # 新序冻结
    assert update["degraded"] is False


# ---- rerank 失败：按 origin 得分排序兜底（不终止；不置 degraded——§6.2 v1.41 二分口径）----


async def test_rerank_failure_falls_back_to_score_sort_without_degraded(
    monkeypatch: pytest.MonkeyPatch,
    log_records: list[dict[str, Any]],
) -> None:
    """rerank 异常 → 按 origin 得分降序兜底 + errors/extra/AgentLog 留痕；不置 degraded。

    2026-11-13 M1 后专项②（ARCH §6.2 v1.41 二分口径）：机制兜底不属 api.md §7.2
    degraded_reason 枚举任一语义，update 不携带 degraded=True（对齐
    fast_rewrite._fallback_update 先例）——置位会被 TurnRunner._finish_completed
    一律派生为 source_failure，把答案完整的正常轮误标「研究未完成」。
    """
    candidates = [
        _cand("https://a/1", origin=["kb", "tavily"], score=0.5),
        _cand("https://b/2", origin=["kb"], score=0.95),
        _cand("https://c/3", origin=["kb"], score=0.7),
    ]
    seen = _mock_reranker(monkeypatch, RuntimeError("rerank 网关挂了"))
    stages = _stages(monkeypatch)
    _sources(monkeypatch)

    update = await fuse_rerank(
        {"fused": candidates, "query": "q", "spec": _spec(top_n=2)}, _config()
    )

    assert seen != []  # rerank 确实被调用过
    assert [c["url"] for c in update["fused"]] == ["https://b/2", "https://c/3"]  # score 降序 top2
    assert "degraded" not in update  # state.degraded 不被置位（FastState.or_ reducer 缺键=不写）
    assert update["errors"] == [{"stage": "search", "reason": "rerank_fallback"}]  # 留痕不丢
    done = [s for s in stages if s["status"] == "done"]
    assert done and "rerank" in done[-1]["detail"] and "兜底" in done[-1]["detail"]
    # 措辞二分口径（§6.2 v1.41）：机制兜底（done.degraded=false）不得在 detail 里
    # 写成「降级」，否则观测面会把正常轮读成降级轮。
    assert "降级" not in done[-1]["detail"]
    assert done[-1]["stage_key"] == "search"  # 不新增 stage_key 枚举值
    assert done[-1]["extra"] == {"fallback": "rerank_fallback"}  # stage extra 留痕
    # AgentLog WARN 埋点（只记不吞）：reason=rerank_fallback + 异常摘要
    rerank_warnings = [
        r for r in log_records
        if r["level"].name == "WARNING" and "rerank_fallback" in str(r["message"])
    ]
    assert rerank_warnings, "兜底路径须落 AgentLog WARNING（reason=rerank_fallback）"
    assert "RuntimeError" in str(rerank_warnings[0]["message"])  # 异常摘要进消息
    assert any(r["extra"].get("node") == "fuse_rerank" for r in rerank_warnings)


async def test_rerank_timeout_falls_back_identically(monkeypatch: pytest.MonkeyPatch) -> None:
    """rerank 超时与异常同构兜底（分级超时包络 TimeoutError → 兜底路径；同样不置 degraded）。"""
    candidates = [_cand(f"https://a/{i}", origin=["kb"], score=0.9 - i / 10) for i in range(3)]
    _mock_reranker(monkeypatch, asyncio.TimeoutError())
    _stages(monkeypatch)
    _sources(monkeypatch)

    update = await fuse_rerank(
        {"fused": candidates, "query": "q", "spec": _spec()}, _config()
    )

    assert [c["url"] for c in update["fused"]] == ["https://a/0", "https://a/1", "https://a/2"]
    assert "degraded" not in update  # 超时兜底同口径（机制兜底 ≠ 枚举内降级）
    assert update["errors"] == [{"stage": "search", "reason": "rerank_fallback"}]


async def test_rerank_cancellation_propagates_without_fallback_side_effects(
    monkeypatch: pytest.MonkeyPatch,
    log_records: list[dict[str, Any]],
) -> None:
    """rerank 调用期间的取消信号必须原样向外传播，**不得**被兜底路径吞成正常结果。

    `asyncio.CancelledError` 自 Python 3.8 起直接继承 BaseException，`except Exception`
    （fuse_rerank.py 兜底分支）结构上不会命中——本用例把它钉成回归护栏：一旦有人把兜底
    改成 `except BaseException`/裸 `except`，取消会被转成 rerank_fallback 兜底并继续发
    sources/stage，客户端取消语义即被破坏（R14② 跨子图取消透传面）。

    断言面（取消后无返回 update，故以可观测副作用取证）：
    - 异常类型原样（`asyncio.CancelledError`，非被包装）；
    - 零 stage 事件（未走到 emit_stage(search, done)）；
    - 零 sources 事件（未走到 emit_sources 最终集发射）；
    - 零 rerank_fallback AgentLog WARNING（未进入兜底分支——等价于「零 errors 留痕」：
      errors[] 只在兜底分支内构造，未进入即不存在）。
    """
    candidates = [_cand("https://a/1", origin=["kb"], score=0.9)]
    _mock_reranker(monkeypatch, asyncio.CancelledError())
    stages = _stages(monkeypatch)
    sources = _sources(monkeypatch)

    with pytest.raises(asyncio.CancelledError):
        await fuse_rerank(
            {"fused": candidates, "query": "q", "spec": _spec()}, _config()
        )

    assert stages == []  # 零 stage 副作用（未落到兜底后的 stage(search, done)）
    assert sources == []  # 零 sources 事件（最终集未发射）
    assert not [
        r for r in log_records
        if r["level"].name == "WARNING" and "rerank_fallback" in str(r["message"])
    ], "取消信号不得走 rerank_fallback 兜底分支（零 errors 留痕等价断言）"


# ---- 空候选 / 截断 / 纯函数 ----


async def test_empty_candidates_emit_empty_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """空候选：空批次照发（不失败语义）；零 rerank。"""
    seen = _mock_reranker(monkeypatch, [])
    batches = _sources(monkeypatch)

    update = await fuse_rerank({"fused": [], "query": "q", "spec": _spec()}, _config())

    assert seen == [] and update["fused"] == []
    assert batches[0]["batch"] == [] and batches[0]["total"] == 0


def test_snippet_truncated_to_500_chars() -> None:
    """snippet 截断 ≤500 chars（§4.3 TTFT 手段，M1 冻结现值）。"""
    long_snippet = "长" * 600
    truncated = truncate_snippets([_cand("https://a/1", snippet=long_snippet)])
    assert len(truncated[0]["snippet"]) == SNIPPET_MAX_CHARS == 500
    assert truncate_snippets([_cand("https://a/1", snippet="短")])[0]["snippet"] == "短"


async def test_fused_output_snippets_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    """节点输出面（含 rerank 分支）snippet 全量 ≤500。"""
    candidates = [_cand("https://a/1", origin=["kb"], snippet="x" * 700)]
    _mock_reranker(monkeypatch, [0.9])
    _sources(monkeypatch)

    update = await fuse_rerank(
        {"fused": candidates, "query": "q", "spec": _spec()}, _config()
    )

    assert len(update["fused"][0]["snippet"]) == 500


def test_has_kb_hit_detection() -> None:
    """KB 标记判定：origin 列表含 kb 即命中；纯 web 源不命中。"""
    assert has_kb_hit([_cand("https://a/1", origin=["kb", "tavily"])]) is True
    assert has_kb_hit([_cand("https://a/1", origin=["tavily", "bocha"])]) is False
    assert has_kb_hit([]) is False


async def test_fuse_writes_only_faststate_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """state 写入 ⊆ FastState 声明（fused/errors/degraded）。"""
    _mock_reranker(monkeypatch, [])
    _sources(monkeypatch)

    update = await fuse_rerank({"fused": [], "query": "q", "spec": _spec()}, _config())

    from app.agent.state import FastState

    assert set(update) <= set(FastState.__annotations__)


# ---- rerank 客户端：LiteLLM /rerank 网关形态（httpx MockTransport）----


def test_rerank_via_gateway_request_and_score_mapping() -> None:
    """网关形态（S0 落档：cohere 兼容通道）：POST /rerank + Bearer 网关键；
    results[].relevance_score 按 index 映射回分数列表。值绝不进断言。"""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization", "")[:7]  # 仅前缀形态
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"results": [
                {"index": 2, "relevance_score": 0.88},
                {"index": 0, "relevance_score": 0.42},
            ]},
        )

    import httpx as _httpx

    real_client = _httpx.AsyncClient

    def _factory(**kwargs: Any) -> Any:
        kwargs["transport"] = _httpx.MockTransport(handler)
        return real_client(**kwargs)

    original = fuse_module.httpx.AsyncClient
    fuse_module.httpx.AsyncClient = _factory  # type: ignore[method-assign]
    try:
        scores = asyncio.run(rerank_via_gateway(
            "向量数据库选型",
            ["doc-zero", "doc-one", "doc-two"],
            model_alias="qwen3-rerank",
            timeout_s=2.0,
        ))
    finally:
        fuse_module.httpx.AsyncClient = original

    assert captured["url"].endswith("/rerank")
    assert captured["auth"].startswith("Bearer")
    assert captured["body"]["model"] == "qwen3-rerank"
    assert captured["body"]["query"] == "向量数据库选型"
    assert captured["body"]["documents"] == ["doc-zero", "doc-one", "doc-two"]
    assert scores == [0.42, None, 0.88]  # 按 docs index 对位（未返回的 index=None）


def _gateway_scores(
    monkeypatch: pytest.MonkeyPatch,
    results: list[dict[str, Any]],
    documents: list[str],
) -> list[float | None]:
    """注入 httpx MockTransport 跑一次 rerank_via_gateway（返回按 docs index 对位的分）。"""

    import httpx as _httpx

    def handler(request: httpx.Request) -> httpx.Response:
        # allow_nan 保留 NaN/Infinity 字面（网关异常出参形态；httpx json= 会拒收）
        return _httpx.Response(200, content=json.dumps({"results": results}))

    real_client = _httpx.AsyncClient

    def _factory(**kwargs: Any) -> Any:
        kwargs["transport"] = _httpx.MockTransport(handler)
        return real_client(**kwargs)

    monkeypatch.setattr(fuse_module.httpx, "AsyncClient", _factory)
    return asyncio.run(
        rerank_via_gateway("q", documents, model_alias="qwen3-rerank", timeout_s=2.0)
    )


def test_rerank_via_gateway_sanitizes_invalid_scores(
    monkeypatch: pytest.MonkeyPatch, log_records: list[dict[str, Any]]
) -> None:
    """P1-1 修复轮：非有限/越界/非数值分值 → None + AgentLog warning（无分不过滤）。

    - NaN/inf/-inf/负数/>1/非数值（字符串 "0.5"、None、布尔）一律置 None——落库
      null（与「rerank 未跑/失败=无分」同语义），**不抛错、不整轮失败**；
    - 恰好 0.0 与 1.0 是合法边界（relevance 分类分 [0,1] 闭区间）；
    - warning 只记类型名与值类别（类型+类别），零 payload 原文（不出现具体分值）。
    """
    results = [
        {"index": 0, "relevance_score": float("nan")},
        {"index": 1, "relevance_score": float("inf")},
        {"index": 2, "relevance_score": float("-inf")},
        {"index": 3, "relevance_score": -0.1},
        {"index": 4, "relevance_score": 1.0001},
        {"index": 5, "relevance_score": "0.5"},  # 字符串数字不猜测（形态漂移）
        {"index": 6, "relevance_score": None},
        {"index": 7, "relevance_score": True},
        {"index": 8, "relevance_score": 0.0},  # 合法下界
        {"index": 9, "relevance_score": 1.0},  # 合法上界
        {"index": 10, "relevance_score": 0.42},  # 合法普通值
    ]
    documents = [f"doc-{i}" for i in range(len(results))]

    scores = _gateway_scores(monkeypatch, results, documents)

    assert scores == [None] * 8 + [0.0, 1.0, 0.42]
    warnings = [
        r for r in log_records
        if r["level"].name == "WARNING" and "rerank" in str(r["message"])
    ]
    assert len(warnings) == 8, f"每个非法分一条 warning，实际 {len(warnings)}"
    messages = [str(r["message"]) for r in warnings]
    assert any("nan" in m for m in messages)
    assert any("inf" in m for m in messages)
    assert any("out_of_range" in m for m in messages)
    assert any("non_numeric" in m for m in messages)
    # 零 payload 原文：具体分值/字符串值不进日志
    assert all("0.5" not in m and "1.0001" not in m and "-0.1" not in m for m in messages)


def test_rerank_score_of_defensive_against_nan_inf_and_out_of_range() -> None:
    """P1-1 纵深防御：内部键被畸形值污染时 `_rerank_score_of` 同样只出合法分/None。"""
    from app.agent.nodes.fuse_rerank import _rerank_score_of

    assert _rerank_score_of({"rerank_score": float("nan")}) is None
    assert _rerank_score_of({"rerank_score": float("inf")}) is None
    assert _rerank_score_of({"rerank_score": -0.01}) is None
    assert _rerank_score_of({"rerank_score": 1.01}) is None
    assert _rerank_score_of({"rerank_score": True}) is None
    assert _rerank_score_of({"rerank_score": "0.7"}) is None
    assert _rerank_score_of({"rerank_score": 0.0}) == 0.0
    assert _rerank_score_of({"rerank_score": 1}) == 1.0
    assert _rerank_score_of({}) is None


def test_rerank_via_gateway_raises_on_http_error() -> None:
    """网关非 2xx → 异常上抛（节点兜底路径触发面）。"""
    import httpx as _httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return _httpx.Response(502, text="bad gateway")

    real_client = _httpx.AsyncClient

    def _factory(**kwargs: Any) -> Any:
        kwargs["transport"] = _httpx.MockTransport(handler)
        return real_client(**kwargs)

    original = fuse_module.httpx.AsyncClient
    fuse_module.httpx.AsyncClient = _factory  # type: ignore[method-assign]
    try:
        with pytest.raises(RuntimeError):
            asyncio.run(rerank_via_gateway(
                "q", ["d"], model_alias="qwen3-rerank", timeout_s=2.0
            ))
    finally:
        fuse_module.httpx.AsyncClient = original


# ---------------------------------------------------------------------------
# B19 基数上界截取 + KB 来源卡 + kb_only 兜底留痕（plan §4.3 / R27）
# ---------------------------------------------------------------------------


def _kb_card(chunk_id: str, *, score: float = 0.05, doc_id: str = "44444444-4444-4444-8444-000000000001") -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "kb_doc_id": doc_id,
        "title": "第一章",
        "content": f"KB 正文 {chunk_id}",
        "snippet": f"KB 正文 {chunk_id}",
        "score": score,
        "origin": "kb",
        "heading_path": ["示例文档", "第一章"],
        "node_id": f"loc:blk:{chunk_id}",
    }


def _capped_state(fused: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    state: dict[str, Any] = {"fused": list(fused), "query": "q", "spec": _spec(), "images_raw": []}
    state.update(extra)
    return state


class TestRerankBaseCap:
    async def test_31_candidates_rerank_documents_exactly_30(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """① 基数上界（R27 行为增量显式测试）：31 候选 → rerank documents 恰 30。"""
        seen = _mock_reranker(monkeypatch, [1.0] * 30)
        fused = [
            {**_cand(f"https://a.example/{i}"), "score": 0.9 - i * 0.01} for i in range(20)
        ] + [_kb_card(f"kb-{i}", score=0.05) for i in range(11)]
        _stages(monkeypatch)
        _sources(monkeypatch)
        await fuse_rerank(_capped_state(fused))
        assert len(seen[0]) == 30

    async def test_truncated_not_into_rerank_but_candidates_pool_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """② 被截者不进 rerank 不丢来源池：KB 卡优先保入（rerank 主要受益面），
        web 按得分竞争余量；sources 事件=fused topN（供给面语义不变）。"""
        seen = _mock_reranker(monkeypatch, [1.0] * 30)
        kb_cards = [_kb_card(f"kb-{i}", score=0.05) for i in range(25)]
        web = [{**_cand(f"https://a.example/{i}"), "score": 0.5} for i in range(10)]
        batches = _sources(monkeypatch)
        _stages(monkeypatch)
        await fuse_rerank(_capped_state(kb_cards + web))
        docs = seen[0]
        assert len(docs) == 30
        assert sum(1 for d in docs if d == "第一章") == 25  # KB 全保（rerank documents=投影 title）
        assert sum(1 for d in docs if d.startswith("t:")) == 5  # web 得分竞争余量
        assert len(batches[0]["batch"]) == 10  # topN 截断照常（供给面=fused 序 topN）

    async def test_zero_kb_round_beyond_cap_web_only_slice(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """纯 web 轮超上界 → 按得分截 30 进 rerank——零 rerank 门控保持（回归）。"""
        seen = _mock_reranker(monkeypatch, [1.0] * 30)
        web = [{**_cand(f"https://a.example/{i}"), "score": 0.9 - i * 0.01} for i in range(35)]
        _stages(monkeypatch)
        _sources(monkeypatch)
        await fuse_rerank(_capped_state(web))
        assert seen == []  # 纯 web 零 rerank（门控回归——被截者不进 rerank）


class TestKbSourceCard:
    async def test_kb_source_item_shape(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """③ KB 来源卡 _source_item：source_type=kb / kb_doc_id+kb_chunk_id 恒带 /
        url=None / title=heading 尾段 / snapshot_available=False。"""
        _mock_reranker(monkeypatch, [1.0])
        batches = _sources(monkeypatch)
        kb = _kb_card("kb-1", score=0.0163)
        await fuse_rerank(_capped_state([kb]))
        card = batches[0]["batch"][0]
        assert card["source_type"] == "kb"
        assert card["kb_doc_id"] == "44444444-4444-4444-8444-000000000001"
        assert card["kb_chunk_id"] == "kb-1"
        assert card["url"] is None
        assert card["title"] == "第一章"
        assert card["snapshot_available"] is False

    async def test_web_source_item_keeps_legacy_shape(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """④ web 卡形状回归：source_type=web / kb_doc_id=None（既有面零变化）。"""
        batches = _sources(monkeypatch)
        await fuse_rerank(_capped_state([_cand("https://a.example/1")]))
        card = batches[0]["batch"][0]
        assert card["source_type"] == "web"
        assert card["kb_doc_id"] is None


class TestKbOnlyFallbackTrace:
    async def test_kb_only_zero_hit_correction_on_marks_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """kb_only + 零 KB + correction_enabled → errors kb_only_fallback_web
        （纠错回边补 web 留痕——不置 degraded）。"""
        _mock_reranker(monkeypatch, [])
        spec = _spec()
        spec["kb"]["es_enabled"] = True
        spec["kb"]["route"] = {"default": "hybrid", "correction_enabled": True}
        state = _capped_state([], spec=spec, kb_route="kb_only")
        _sources(monkeypatch)
        _stages(monkeypatch)
        update = await fuse_rerank(state)
        assert update["errors"] == [{"stage": "search", "reason": "kb_only_fallback_web"}]
        assert "degraded" not in update

    async def test_kb_only_gray_off_no_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """correction_enabled=false（灰度缺省）→ 零留痕（现状路径）。"""
        _mock_reranker(monkeypatch, [])
        spec = _spec()
        spec["kb"]["es_enabled"] = True
        spec["kb"]["route"] = {"default": "hybrid", "correction_enabled": False}
        state = _capped_state([], spec=spec, kb_route="kb_only")
        _sources(monkeypatch)
        _stages(monkeypatch)
        update = await fuse_rerank(state)
        assert update.get("errors") is None or update["errors"] == []


# ---------------------------------------------------------------------------
# REQ-074 W1：rerank 输入形态键控（kb.rerank_input / kb.rerank_content_max_chars，
# nacos-config §3 v1.68——两消费点同批改：供给链 fuse_rerank 与门内 kb_gate preview）
# ---------------------------------------------------------------------------


def _kb_rerank_cand(
    chunk_id: str,
    *,
    title: str = "第一章",
    heading_path: list[str] | None = None,
    content: str = "KB 正文内容",
    score: float = 0.9,
    url: str | None = None,
) -> dict[str, Any]:
    """KB 卡假体（kb_search._candidate_from_row 形态子集——content/heading_path 全带）。"""
    card: dict[str, Any] = {
        "chunk_id": chunk_id,
        "kb_doc_id": "44444444-4444-4444-8444-000000000001",
        "title": title,
        "content": content,
        "snippet": content[:500],
        "score": score,
        "origin": "kb",
        "channel": "bm25",
        "channel_rank": 1,
        "search_query_index": 0,
        "heading_path": heading_path if heading_path is not None else ["示例文档", "第一章"],
    }
    if url is not None:
        card["url"] = url
    return card


class TestRerankInputMode:
    """W1 rerank 输入=标题+正文截断（键控灰度——缺省 title=现状逐字节 G3）。"""

    async def test_default_title_mode_kb_cards_emit_title_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """G3 缺省锁死：spec 无 rerank_input → KB 卡（带 content/heading）documents
        仍=「title or url」逐字节（正文不参与）。"""
        seen = _mock_reranker(monkeypatch, [0.9, 0.5])
        _sources(monkeypatch)
        _stages(monkeypatch)
        candidates = [
            _kb_rerank_cand("c1", title="检索融合", heading_path=["手册", "检索融合"], content="正文" * 500),
            _cand("https://w/1", origin="tavily"),
        ]
        update = await fuse_rerank(
            {"fused": candidates, "query": "q", "spec": _spec()}, _config()
        )
        assert seen == [["检索融合", "t:https://w/1"]]  # title-only 逐字节（含 web 卡）
        assert update["degraded"] is False

    async def test_title_content_mode_kb_card_chain_plus_truncated_content(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """title_content 态：KB 卡 documents=「标题链 + 正文前 N 字符」（标题链=heading
        join " > "；正文截断 N=消费键值）；web 卡维持 title（RQ-074-OQ-03）。"""
        seen = _mock_reranker(monkeypatch, [0.9, 0.5])
        _sources(monkeypatch)
        _stages(monkeypatch)
        content = "A" * 150
        candidates = [
            _kb_rerank_cand("c1", title="外观", heading_path=["A200 手册", "外观"], content=content),
            _cand("https://w/1", origin="tavily"),
        ]
        spec = _spec()
        spec["kb"]["rerank_input"] = "title_content"
        spec["kb"]["rerank_content_max_chars"] = 100  # 值域下沿（100~4000）
        await fuse_rerank({"fused": candidates, "query": "q", "spec": spec}, _config())
        assert seen == [["A200 手册 > 外观\n" + content[:100], "t:https://w/1"]]

    async def test_title_content_mode_default_max_chars_400(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """title_content 态缺省 N=400（rerank_content_max_chars 键缺失回落契约缺省）。"""
        seen = _mock_reranker(monkeypatch, [0.9])
        _sources(monkeypatch)
        _stages(monkeypatch)
        content = "字" * 800
        candidates = [_kb_rerank_cand("c1", heading_path=["手册", "章"], content=content)]
        spec = _spec()
        spec["kb"]["rerank_input"] = "title_content"
        await fuse_rerank({"fused": candidates, "query": "q", "spec": spec}, _config())
        assert seen == [["手册 > 章\n" + content[:400]]]

    async def test_bogus_rerank_input_falls_back_to_title(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """防御性回落：rerank_input 枚举外（validator 拒收之外的运行面第二道防线）
        → title 态=现状逐字节。"""
        seen = _mock_reranker(monkeypatch, [0.9])
        _sources(monkeypatch)
        _stages(monkeypatch)
        candidates = [_kb_rerank_cand("c1", title="检索融合", content="正文")]
        spec = _spec()
        spec["kb"]["rerank_input"] = "bogus"
        await fuse_rerank({"fused": candidates, "query": "q", "spec": spec}, _config())
        assert seen == [["检索融合"]]

    async def test_title_content_mode_out_of_range_max_chars_falls_back_400(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """防御性回落：rerank_content_max_chars 越界（99）→ 400 缺省。"""
        seen = _mock_reranker(monkeypatch, [0.9])
        _sources(monkeypatch)
        _stages(monkeypatch)
        content = "字" * 800
        candidates = [_kb_rerank_cand("c1", heading_path=["手册", "章"], content=content)]
        spec = _spec()
        spec["kb"]["rerank_input"] = "title_content"
        spec["kb"]["rerank_content_max_chars"] = 99
        await fuse_rerank({"fused": candidates, "query": "q", "spec": spec}, _config())
        assert seen == [["手册 > 章\n" + content[:400]]]

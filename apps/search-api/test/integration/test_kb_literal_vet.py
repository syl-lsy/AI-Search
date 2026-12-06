"""integration 层：门判定器专名字面验证腿真链路（REQ-071 批 1 A 段，requires_db）。

契约锚点：
- plan §3.1(b) OQ-1=pg ILIKE：`kb_documents.title` ∪ `kb_chunks.content` 子串语义；
  ready 门（failed/未 ready 文档不参与）+ user_id 隔离（SA-4 用户域收口）+
  `%`/`_` 通配符转义（特殊字符 term 不误配）；
- plan §3.1(c) 判定树：AI-Geo 事故夹具（KB 有检索命中、语料零字面专名）→ 判
  no_hit/web_only；语料内专名（A200）→ 不误压，has_hit/await 照常；
- data-model §1.20 v1.32：审计行 `hits_summary[].literal_vet/term_count` 与
  `gate_payload.literal_vet={enabled}` 真库落盘（JSONB 可读回）。

检索面用「真 KbRetriever（真 pg 字面查询）+ bm25/vector 桩行」混合形态（同 B22
批次 2「真 _Deps + 真契约工具」探针纪律）：字面验证走真 SQL，检索行确定性桩化，
不依赖 ES/LLM/embedding。
"""

import json
import uuid
from typing import Any

import psycopg2
import pytest

from app.agent.nodes import kb_gate as kb_gate_module
from app.agent.nodes.kb_gate import kb_gate
from app.core.config import common_settings
from app.db.session import get_session_factory
from app.rag.retrieval import KbRetriever
from app.services.event_bus import EventBus
from app.services.turn_service import ThreadScheduler, _RunContext

pytestmark = pytest.mark.requires_db

_USER_ID = common_settings.default_user_id
_OTHER_USER_ID = "99999999-9999-4999-8999-999999999999"

#: 语料夹具（user1 ready 文档）：含 Redis GEO / A200 / 转义正例；无 AI-Geo
_DOC_REDIS = uuid.uuid4()
_DOC_A200 = uuid.uuid4()
_DOC_PERCENT = uuid.uuid4()
_DOC_PLAIN_500 = uuid.uuid4()
_DOC_UNDERSCORE = uuid.uuid4()
#: user1 但 status=failed（ready 门负例：字面命中不得参与）
_DOC_FAILED = uuid.uuid4()
#: 他用户 ready 文档（隔离负例）
_DOC_OTHER = uuid.uuid4()


def _chunk(content: str) -> Any:
    from app.rag.chunker import Chunk

    return Chunk(
        document_id="0",
        chunk_index=0,
        content=content,
        token_count=10,
        heading_path=["夹具"],
        kind="paragraph",
        raw_type="p",
        node_id="loc:blk:0",
        loc={},
        references=[],
        char_start=0,
        char_end=len(content),
        content_hash="d" * 64,
    )


@pytest.fixture
async def seeded_corpus(migrated_db: Any) -> Any:
    """真库语料夹具（user1/user2 各若干 ready 文档 + failed 文档）；用后自管清理。"""
    from sqlalchemy import delete

    from app.db.models import KbDocument
    from app.rag.pipeline import KbDocumentRepository

    docs = [
        (_DOC_REDIS, _USER_ID, "ready", "Redis GEO 面试题整理", "Redis 的 GEO 命令用于地理位置查询与附近的人。"),
        (_DOC_A200, _USER_ID, "ready", "A200 加速卡规格", "A200 芯片的显存容量与前向算力参数。"),
        (_DOC_PERCENT, _USER_ID, "ready", "命中率记录", "本次测试命中率达到了 50% 以上。"),
        (_DOC_PLAIN_500, _USER_ID, "ready", "价格表", "该设备价格为 500 元。"),
        (_DOC_UNDERSCORE, _USER_ID, "ready", "命名规则", "命名规则 aXb 示例说明。"),
        (_DOC_FAILED, _USER_ID, "failed", "AI-Geo 失败文档", "AI-Geo 出现在索引失败的文档里。"),
        (_DOC_OTHER, _OTHER_USER_ID, "ready", "他人文档", "AI-Geo 属于另一个用户的知识库。"),
    ]
    async with get_session_factory()() as session:
        for doc_id, user_id, status, title, _content in docs:
            session.add(
                KbDocument(
                    id=doc_id,
                    user_id=uuid.UUID(user_id),
                    doc_type="md",
                    title=title,
                    status=status,
                    chunk_count=0,
                )
            )
        await session.commit()

    repo = KbDocumentRepository()
    for doc_id, user_id, status, _title, content in docs:
        await repo.replace_chunks(
            doc_id, user_id=user_id, chunks=[_chunk(content)], content_hash="d" * 64
        )
    try:
        yield migrated_db
    finally:
        async with get_session_factory()() as session:
            await session.execute(
                delete(KbDocument).where(
                    KbDocument.id.in_(
                        [
                            _DOC_REDIS,
                            _DOC_A200,
                            _DOC_PERCENT,
                            _DOC_PLAIN_500,
                            _DOC_UNDERSCORE,
                            _DOC_FAILED,
                            _DOC_OTHER,
                        ]
                    )
                )
            )
            await session.commit()


# ---- ① literal_exists 真 SQL：present/absent/ready 门/user 隔离 ----


async def test_literal_exists_present_on_title_and_content(seeded_corpus: Any) -> None:
    """标题命中（`A200` 在标题）与正文命中（`Redis GEO` 在正文）均判 present——
    两条命中腿都通。"""
    retriever = KbRetriever()
    assert (await retriever.literal_exists(["a200"], user_id=_USER_ID)).present is True
    assert (await retriever.literal_exists(["redis geo"], user_id=_USER_ID)).present is True


async def test_literal_exists_absent_for_out_of_corpus_proper_noun(seeded_corpus: Any) -> None:
    """语料外专名（AI-Geo）→ absent（事故上下文：检索层有 Redis GEO 误召回，
    字面层必须判无）。"""
    retriever = KbRetriever()
    check = await retriever.literal_exists(["ai-geo"], user_id=_USER_ID)
    assert check.present is False


async def test_literal_exists_ready_gate_excludes_failed_documents(seeded_corpus: Any) -> None:
    """ready 门：failed 文档的标题/正文不参与字面判定（`AI-Geo` 只在 failed 文档
    里 → absent）。"""
    retriever = KbRetriever()
    check = await retriever.literal_exists(["ai-geo"], user_id=_USER_ID)
    assert check.present is False


async def test_literal_exists_user_isolation(seeded_corpus: Any) -> None:
    """user_id 隔离（SA-4）：他用户语料里的 `AI-Geo` 不计入本用户 present；反之
    他用户查自己的语料命中。"""
    retriever = KbRetriever()
    assert (await retriever.literal_exists(["ai-geo"], user_id=_USER_ID)).present is False
    assert (
        await retriever.literal_exists(["ai-geo"], user_id=_OTHER_USER_ID)
    ).present is True


async def test_literal_exists_space_form_matches_space_separated_spelling(
    seeded_corpus: Any,
) -> None:
    """空格形派生匹配（修复轮 4.5）：term `redis-geo` 的 `redis geo` 形命中语料
    空格拼写（标题 `Redis GEO 面试题整理`）——批 4 探针实证的误压向 3/3 由此翻正。

    对照：仅压扁形 `redisgeo` 仍不命中（空格拼写不是无分隔符拼写），证明命中来自
    新派生空格形而非原形/压扁形。"""
    retriever = KbRetriever()
    assert (await retriever.literal_exists(["redis-geo"], user_id=_USER_ID)).present is True
    assert (await retriever.literal_exists(["redisgeo"], user_id=_USER_ID)).present is False


# ---- ② ILIKE 通配符转义：% / _ 不得当通配符 ----


async def test_literal_exists_escapes_percent_wildcard(seeded_corpus: Any) -> None:
    """`%` 转义：term `50%` 只在字面含 `50%` 的文档命中；`价格为 500 元` 不得被
    `50%`（未转义=50+任意串）误配成 present。"""
    retriever = KbRetriever()
    assert (await retriever.literal_exists(["50%"], user_id=_USER_ID)).present is True
    # 独立语料里只有 500 的形态时（term 带 % 不得当通配符）——用只含 500 的 term 对照
    assert (await retriever.literal_exists(["500%"], user_id=_USER_ID)).present is False


async def test_literal_exists_escapes_underscore_wildcard(seeded_corpus: Any) -> None:
    """`_` 转义：term `a_b` 不得匹配 `aXb`（未转义时单字符通配会命中）。"""
    retriever = KbRetriever()
    assert (await retriever.literal_exists(["a_b"], user_id=_USER_ID)).present is False
    assert (await retriever.literal_exists(["axb"], user_id=_USER_ID)).present is True


# ---- ③ 门节点端到端：AI-Geo 判 no_hit / A200 不误压 ----


class _HybridLiteralRetriever(KbRetriever):
    """真 KbRetriever（真 pg 字面查询）+ bm25/vector 确定性桩行（零 ES/LLM）。"""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        super().__init__()
        self._rows = rows
        self.literal_calls: list[list[tuple[str, ...]]] = []

    async def bm25_search(self, query: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        return [dict(row, channel="bm25") for row in self._rows]

    async def vector_search(self, query_text: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        return [dict(row, channel="vector") for row in self._rows]

    async def literal_exists_batch(
        self, per_query_terms: list[tuple[str, ...]], *, user_id: Any
    ) -> list[bool | None]:
        self.literal_calls.append([tuple(terms) for terms in per_query_terms])
        return await super().literal_exists_batch(per_query_terms, user_id=user_id)


def _redis_geo_row() -> list[dict[str, Any]]:
    return [
        {
            "chunk_id": "geo",
            "kb_doc_id": "dgeo",
            "content": "Redis GEO 面试题：地理位置查询",
            "score": 9.0,
            "heading_path": ["Redis GEO 面试题整理"],
            "node_id": None,
        }
    ]


class _FakeRerank:
    def __init__(self, scores: list[list[float]]) -> None:
        self._scores = scores
        self.calls = 0

    async def __call__(
        self, query: str, documents: list[str], *, model_alias: str, timeout_s: float
    ) -> list[float | None]:
        scores = self._scores[min(self.calls, len(self._scores) - 1)]
        self.calls += 1
        return list(scores)


def _spec(*, shadow: bool = False, literal_enabled: bool = True) -> dict[str, Any]:
    return {
        "kb": {
            "es_enabled": True,
            "embedding_enabled": True,
            "per_query_top_k": 30,
            "rrf_k": 60,
            "kb_fuse_top_k": 20,
        },
        "hitl": {
            "enabled": True,
            "shadow": shadow,
            "skip_query_types": ["navigational", "temporal"],
            "preview_count": 3,
            "preview_chars": 200,
            "timeout_s": 120,
            "noise_floor": {"enabled": False, "vector_sim_min": 0.0, "rerank_top1_min": 0.0},
            "literal_vet": {"enabled": literal_enabled, "stoplist": []},
        },
    }


def _state(spec: dict[str, Any], queries: list[str]) -> dict[str, Any]:
    return {
        "spec": spec,
        "rewritten_queries": queries,
        "query_type": "factoid",
        "query_lang": "zh",
        "time_range": None,
        "user_id": _USER_ID,
        "correction_round": 0,
    }


def _config(retriever: KbRetriever) -> dict[str, Any]:
    return {"configurable": {"kb_retriever": retriever, "model_mapping": {"rerank": "qwen3-rerank"}}}


async def test_gate_ai_geo_low_relevance_hits_judged_no_hit(
    seeded_corpus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AI-Geo 事故夹具端到端（turn 3c6683a5 语义）：KB 检索命中 Redis GEO 无关块
    （rerank 0.633）但语料零字面专名 → 字面腿判 absent → 该子问题视同空 →
    verdict=no_hit、enforce 走 web_only（KB 候选不进载荷）；审计键落库形态正确。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
    retriever = _HybridLiteralRetriever(_redis_geo_row())

    update = await kb_gate(
        _state(_spec(shadow=False), ["AI-Geo 是什么"]), _config(retriever)
    )

    assert retriever.literal_calls == [[("ai-geo",)]]  # 真探测 term
    assert update["kb_gate_action"] == "web_only"  # enforce 零命中 → web 直达
    assert update["kb_gate_verdict"] == "no_hit"
    assert update["kb_gate_payload"] is None
    entry = update["kb_gate_subqueries"][0]
    assert entry["top_k_count"] == 0  # 有检索命中仍视同空
    assert entry["literal_vet"] == "absent"
    assert entry["term_count"] == 1
    assert update["kb_gate_previews"] == []
    assert update["kb_gate_audit"]["literal_vet"] == {"enabled": True}
    assert update["kb_gate_audit"]["verdict"] == "no_hit"


async def test_gate_corpus_term_a200_not_suppressed(
    seeded_corpus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """语料内专名对照（硬门「语料内专名不被误压」）：A200 在语料 → literal present
    → has_hit/await 照常（KB 候选进载荷）。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.88]]))
    retriever = _HybridLiteralRetriever(
        [
            {
                "chunk_id": "a200",
                "kb_doc_id": "da200",
                "content": "A200 芯片的显存容量",
                "score": 8.0,
                "heading_path": ["A200 加速卡规格"],
                "node_id": None,
            }
        ]
    )

    update = await kb_gate(_state(_spec(), ["A200 参数"]), _config(retriever))

    assert update["kb_gate_action"] == "await"
    assert update["kb_gate_verdict"] == "has_hit"
    entry = update["kb_gate_subqueries"][0]
    assert entry["literal_vet"] == "present"
    assert entry["top_k_count"] == 1
    assert [c["chunk_id"] for c in update["kb_gate_payload"]["kb_candidates"]] == ["a200"]


async def test_gate_shadow_records_absent_but_keeps_hybrid(
    seeded_corpus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """shadow 态真链路：absent 只改 verdict 留痕，action 仍 hybrid（KB 照常供给、
    零 hitl_no_hit 诊断）。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
    retriever = _HybridLiteralRetriever(_redis_geo_row())

    update = await kb_gate(
        _state(_spec(shadow=True), ["AI-Geo 是什么"]), _config(retriever)
    )

    assert update["kb_gate_action"] == "hybrid"
    assert update["kb_gate_verdict"] == "no_hit"
    assert "errors" not in update
    assert update["kb_gate_subqueries"][0]["literal_vet"] == "absent"
    assert update["kb_gate_audit"]["gate"] == "shadow"


# ---- ④ 审计行真库落盘：新键 JSONB 可读回 ----


def _connect(info: Any) -> Any:
    return psycopg2.connect(
        host=info.host,
        port=int(info.port),
        user=info.user,
        password=info.password,
        dbname=info.name,
        connect_timeout=5,
    )


async def test_audit_row_persists_literal_vet_keys(
    seeded_corpus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计行落库（data-model §1.20 v1.32）：no_hit 行 hits_summary 携
    literal_vet/term_count、gate_payload 携 literal_vet={enabled:true}——真库
    JSONB 读回逐键核对（节点 state → _persist_gate_audit_row → turn_approvals）。"""
    monkeypatch.setattr(kb_gate_module, "emit_stage", lambda *a, **kw: None)
    monkeypatch.setattr(kb_gate_module, "rerank_via_gateway", _FakeRerank([[0.633]]))
    retriever = _HybridLiteralRetriever(_redis_geo_row())
    update = await kb_gate(_state(_spec(), ["AI-Geo 是什么"]), _config(retriever))

    thread_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    conn = _connect(seeded_corpus)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO threads (id, user_id, title, mode_summary, turn_count) "
                "VALUES (%s, %s, %s, %s, 1)",
                (str(thread_id), _USER_ID, "字面腿审计行", "fast"),
            )
            cursor.execute(
                "INSERT INTO turns (id, thread_id, user_id, mode, status, query, "
                "rewritten_queries, chat_model_key, model_name, timing, usage, query_lang) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, %s)",
                (
                    str(turn_id),
                    str(thread_id),
                    _USER_ID,
                    "fast",
                    "completed",
                    "AI-Geo 是什么",
                    json.dumps(["AI-Geo 是什么"]),
                    "qwen",
                    "chat-standard",
                    "{}",
                    "{}",
                    "zh",
                ),
            )
        conn.commit()
    finally:
        conn.close()

    scheduler = ThreadScheduler(
        bus=EventBus(), session_factory=get_session_factory(), graph=object()
    )
    ctx = _RunContext(
        turn_id=str(turn_id),
        thread_id=str(thread_id),
        spec_payload={"hitl": {"timeout_s": 120}},
    )
    final_state = {
        "kb_gate_verdict": update["kb_gate_verdict"],
        "kb_gate_subqueries": update["kb_gate_subqueries"],
        "kb_gate_previews": update["kb_gate_previews"],
        "kb_gate_audit": update["kb_gate_audit"],
    }
    await scheduler._persist_gate_audit_row(ctx, final_state, row_status="no_hit")

    conn = _connect(seeded_corpus)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT status, verdict, hits_summary, gate_payload FROM turn_approvals "
                "WHERE turn_id = %s",
                (str(turn_id),),
            )
            row = cursor.fetchone()
    finally:
        conn.close()
    assert row is not None
    status, verdict, hits_summary, gate_payload = row
    assert status == "no_hit"
    assert verdict == "no_hit"
    assert hits_summary[0]["literal_vet"] == "absent"
    assert hits_summary[0]["term_count"] == 1
    assert hits_summary[0]["top_k_count"] == 0
    assert gate_payload["form"] == "audit"
    assert gate_payload["literal_vet"] == {"enabled": True}
    assert gate_payload["subqueries"] == hits_summary

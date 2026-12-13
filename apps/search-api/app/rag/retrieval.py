"""KB 检索通道封装（plan-m3-b19 §2.2 B1 / ARCH ADR-017 决策⑨——检索通道可替换接口）。

fast kb_search 节点与 deep 子代理 kb_search 工具共用同一封装（供 fast/deep 复用）。

契约锚点：
- ARCH §4.1 漏斗：每 query **ES BM25 top30 ‖ pgvector top30**（kb.per_query_top_k=30）
  并行 → RRF(k=60)——本模块只封装单通道检索与通道开关判定，跨 query×通道融合收口
  归 merge_dedupe.rrf_fuse_kb（ADR-017 决策②字面「全副本完成后的单点」）；
- BM25 查询体**固定先例**（docs/research/m3-b18-golden-bm25-baseline-20261125.md §3.1 /
  data-model §1.19）：`bool.must = multi_match(query, fields=["content","heading_path^2",
  "content.en"], type="best_fields")` + `bool.filter = term(user_id)`——**user_id 恒携带**；
  multi_match 默认 OR 语义注记（基线报告 §5 解读前提）；权重数值契约未钉、基线探针固定
  `^2` 一次性钉定先例；**§11 增补（plan-m3-b19，2026-11-26 用户裁决）**：content.en
  multi-field（english analyzer）随 mapping 版本化 bump 进 fields——词干形态差词法可命中，
  best_fields 取优、中文主字段行为不挤出；
- 向量检索语句模板（data-model §1.8 v1.21）：`1 - (embedding <=> :qvec) AS score …
  WHERE user_id = :uid ORDER BY embedding <=> :qvec LIMIT :k`——**参数绑定禁拼接**
  （qvec 为绑定值的 CAST 显式定型——asyncpg 文本形态 vector 绑定所需，绑定纪律不破）；
  查询向量侧**零轨迹前缀**（plan §3.2：查询文本仅内容 embed，轨迹前置只作用于入库侧）；
- **通道开关判定（修订注 1，架构师冷读 2026-11-26）**：`kb_available = es_enabled ∨
  embedding_enabled`（任一通道开启即 KB 可用）——**禁用 ∧ 组合**（「ES 已回填 25979
  chunks 但 embedding 未回填」的现实状态不得整腿误判不可用）；各腿按自身开关独立
  短路（短路判定在消费面 kb_search 节点，本模块提供矩阵读取纯函数）。
- **专名字面验证器（REQ-071 A 段；plan §3.1(b) OQ-1 裁决=pg ILIKE）**：
  `literal_exists/ literal_exists_batch` 是**子串语义**确定性原语（不受 ES jieba 分词
  影响），事实源=pg：`kb_documents.title` ∪ `kb_chunks.content`（JOIN 带 **ready 门**
  + **user_id 恒携带**——SA-4 用户域收口）；`%`/`_`/`\\` 在 term 侧转义（LIKE 缺省
  转义符为反斜杠）；**单轮多子问题合并为一次查询**（VALUES + GROUP BY sq_index——
  一轮一条往返）；独立短超时 1s，超时/失败异常上抛（调用方映射 unknown，不判空）。

装配纪律：ES 走 get_es_client、DB 走 get_session_factory、embed 走 app.rag.embedding
——与生产路径同一工厂零分叉；凭据零打印（es_settings/litellm_settings 单例出口）；
单测经构造参数注入假体（test_kb_retrieval / test_kb_search_node 零网络）。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Callable

import asyncio
import uuid

from sqlalchemy import select, text as sql_text, tuple_

from app.agent.nodes.kb_literal_vet import LITERAL_VET_TIMEOUT_S, literal_match_forms
from app.db.session import get_session_factory
from app.rag.embedding import embed_texts
from app.rag.indexers.es_client import get_es_client
from app.rag.indexers.es_mapping import index_name

__all__ = [
    "KbRetriever",
    "LiteralCheck",
    "kb_available",
    "kb_channels_enabled",
    "get_kb_retriever",
]

#: BM25 multi_match 字段固定先例（基线探针 §3.1——heading_path 独立字段权重 ^2；
#: §11 增补 content.en multi-field 随 mapping 版本化 bump——english analyzer 独立
#: 分词，multi_match 逐字段用各自 search_analyzer，同份 query 天然双路）
_BM25_FIELDS: tuple[str, ...] = ("content", "heading_path^2", "content.en")

#: 检索 ready 门（data-model kb_documents.status 钉定「非 ready 文档不参与检索——
#: ready 门不变」）：向量腿 EXISTS 半连接 kb_documents 收口（场景：ES 写入重试
#: 耗尽置 failed 而 kb_chunks 已持久化——失败文档切片不得进向量腿；chunking→
#: indexing 窗口期同理被过滤）；BM25 腿结构性排除（ES 仅成功写入+失败级联删除）
#: ——两通道统一 ready 门。门值走绑定参数 :doc_status，非字面拼接（绑定纪律）
_READY_STATUS = "ready"

#: 字面验证短超时（与 agent/nodes/kb_literal_vet.LITERAL_VET_TIMEOUT_S 同值——
#: 保留模块级别名便于测试注入与单点调整；R49 已知代价：ILIKE 全量扫描语料增长
#: 后变慢，超阈值再上 pg_trgm GIN 索引（另开迁移））
_LITERAL_VET_QUERY_TIMEOUT_S: float = LITERAL_VET_TIMEOUT_S

_kb_retriever_instance: "KbRetriever | None" = None


@dataclass(frozen=True)
class LiteralCheck:
    """单子问题字面验证结果（plan §3.1(b) `literal_exists` 返回形态）。

    status = `ok`（查询完成，present 有语义）；调用方在**零 term** 场景不应调用本
    方法（零 term 语义为 unknown，由探测侧判定）。通道失败/超时以异常上抛（不落
    `present=False` 被解释成 absent——「检索失败不是零命中」）。
    """

    status: str
    present: bool


def _escape_like(value: str) -> str:
    """LIKE/ILIKE 通配符转义：反斜杠先转义（防二次解释），再 `%`/`_`。

    PostgreSQL LIKE 缺省转义符为反斜杠（standard_conforming_strings 下绑定值内的
    反斜杠是字面字符，由 LIKE 模式解释层消费）——故显式 ESCAPE 子句不必要，但
    必须在值侧把通配符转义；term 侧 `50%` 不得匹配任意串。
    """
    return (
        value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )


def _build_literal_exists_sql(
    rows: Sequence[tuple[int, str]], *, user_id: Any
) -> tuple[Any, dict[str, Any]]:
    """字面验证合并查询（一轮一条 SQL）：VALUES(sq_index, pattern) + GROUP BY。

    动态部分只有**占位符编号**（代码生成），term/pattern 全部走绑定参数（绑定纪律）；
    两条命中腿：`kb_chunks.content`（JOIN kb_documents 过 ready 门）∪
    `kb_documents.title`——任一命中该子问题即 present 面（bool_or）。
    """
    placeholders: list[str] = []
    if user_id is None:
        # P2-4：user_id 缺失不得退化成 str(None)="None" 的查询——退化查询查不到
        # 任何行 → 被解释成 absent → 误判 no_hit；直接 raise（调用方既有异常
        # 回落=unknown，不判空）
        raise ValueError("literal_exists 需要 user_id（缺失不得退化为 str(None) 查询）")
    params: dict[str, Any] = {"uid": str(user_id), "doc_status": _READY_STATUS}
    for index, (sq_index, pattern) in enumerate(rows):
        key = f"p{index}"
        placeholders.append(f"({int(sq_index)}, CAST(:{key} AS text))")
        # 子串语义 = 两侧锚定通配 + term 侧转义（`50%` 只找字面 `50%`，不做任意串）
        params[key] = f"%{_escape_like(pattern)}%"
    values_sql = ", ".join(placeholders)
    stmt = sql_text(
        "SELECT v.sq_index AS sq_index,"
        " bool_or("
        "   EXISTS ("
        "     SELECT 1 FROM kb_chunks c"
        "     JOIN kb_documents d ON d.id = c.kb_doc_id"
        "     WHERE c.user_id = :uid"
        "       AND d.user_id = :uid"
        "       AND d.status = :doc_status"
        "       AND c.content ILIKE v.pattern"
        "   )"
        "   OR EXISTS ("
        "     SELECT 1 FROM kb_documents dt"
        "     WHERE dt.user_id = :uid"
        "       AND dt.status = :doc_status"
        "       AND dt.title ILIKE v.pattern"
        "   )"
        " ) AS hit"
        f" FROM (VALUES {values_sql}) AS v(sq_index, pattern)"
        " GROUP BY v.sq_index"
    )
    return stmt, params


def kb_channels_enabled(spec: Mapping[str, Any] | None) -> tuple[bool, bool]:
    """通道开关矩阵读取（严格布尔；非 True 值/缺键一律 false——read_es_enabled
    灰度先例同判）。返回 (es_on, vec_on)。"""
    kb = spec.get("kb") if isinstance(spec, Mapping) else None
    kb = kb if isinstance(kb, Mapping) else {}
    es_on = kb.get("es_enabled") is True
    vec_on = kb.get("embedding_enabled") is True
    return es_on, vec_on


def kb_available(spec: Mapping[str, Any] | None) -> bool:
    """KB 可用判定（修订注 1）：es_enabled ∨ embedding_enabled——任一通道开启即
    可用，仅双 false 才 False。"""
    es_on, vec_on = kb_channels_enabled(spec)
    return es_on or vec_on


class KbRetriever:
    """双通道检索封装（单通道检索 + 通道开关矩阵读取；融合不在本类——ADR-017
    决策②「跨 query×通道合并」收口在 merge_dedupe.rrf_fuse_kb）。

    依赖全注入（ES 客户端工厂 / session 工厂 / embed 函数）——单测假体零网络；
    生产经 `get_kb_retriever` 装配单例、TurnRunner 经 configurable 注入。
    """

    def __init__(
        self,
        *,
        es_client_factory: Callable[[], Any] | None = None,
        session_factory: Callable[[], Any] | None = None,
        embed_fn: Callable[..., Any] | None = None,
    ) -> None:
        self._es_factory = es_client_factory or get_es_client
        # session_factory 形参口径 = 「可调用对象，调用即返回 session 上下文管理器」
        # （缺省惰性包一层——get_session_factory() 返回 sessionmaker，再调用一次得
        # Session 异步上下文；单测注入假体同口径）
        self._session_factory = session_factory or (
            lambda: get_session_factory()()
        )
        self._embed_fn = embed_fn or embed_texts

    async def bm25_search(self, query: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
        """ES BM25 单通道检索（multi_match content+heading_path^2+content.en
        best_fields + term user_id 恒携带；data-model §1.19 固定先例 + §11 增补
        content.en 双查）。

        行投影：{chunk_id, kb_doc_id, content, score, heading_path(list), node_id,
        channel:"bm25"}——heading_path 由 ES 联结串按 " > " 还原
        （es_mapping.build_chunk_doc 同一 join 口径逆变换）；node_id 与 vector 行
        投影对齐（溯源寻址）；零命中 → 空表（KB 空=降级链第一级）。
        **REQ-074 W2 增补**：`kind`（ES keyword 字段——node_kinds[node_id] 派生，
        caption chunk="image"）键可省投影（_source 无 kind/None → 零键不伪造——
        merge_image_exempt 豁免与兄弟挂接优先级的识别事实源）。
        """
        client = self._es_factory()
        es_query = {
            "bool": {
                "must": [
                    {
                        "multi_match": {
                            "query": query,
                            "fields": list(_BM25_FIELDS),
                            "type": "best_fields",
                        }
                    }
                ],
                "filter": [{"term": {"user_id": str(user_id)}}],
            }
        }
        response = await client.search(index=index_name(), query=es_query, size=int(k))
        hits = (response.get("hits") or {}).get("hits") or []
        rows: list[dict[str, Any]] = []
        for hit in hits:
            if not isinstance(hit, Mapping):
                continue
            source = hit.get("_source") or {}
            joined = str(source.get("heading_path") or "")
            row: dict[str, Any] = {
                "chunk_id": source.get("chunk_id"),
                "kb_doc_id": source.get("kb_doc_id"),
                "content": str(source.get("content") or ""),
                "score": float(hit.get("_score") or 0.0),
                "heading_path": [seg for seg in joined.split(" > ") if seg],
                "node_id": source.get("node_id"),
                "channel": "bm25",
            }
            kind = source.get("kind")
            if isinstance(kind, str) and kind:
                row["kind"] = kind  # 键可省（普通文本 chunk 零键=行逐字节现状）
            rows.append(row)
        return rows

    async def vector_search(
        self, query_text: str, *, user_id: Any, k: int
    ) -> list[dict[str, Any]]:
        """pgvector cosine 单通道检索（查询文本自身 embed → data-model §1.8 语句
        模板；**调用前提 = kb.embedding_enabled=true**——false 灰度态消费面短路
        不发本查询，通道级判定而非行级零向量过滤）。

        参数绑定：qvec（向量文本形态绑定值，CAST 显式定型）/ uid / k / doc_status
        四绑定；user_id 过滤恒携带；**ready 门（评审 P1③ 钉正——data-model「非
        ready 文档不参与检索」）**：EXISTS 半连接 kb_documents 过滤
        d.status = :doc_status（失败/非 ready 文档切片不进向量腿，与 BM25 腿
        结构性排除统一）；行投影同 bm25_search（channel:"vector"，heading_path/
        node_id 直读 meta 七键物化列）；**REQ-074 W2 增补**：`image_id`（caption
        chunk meta 第八键）键可省投影（meta 无 image_id → 零键不伪造——pg 行无
        kind 列，image_id 在场即 caption 识别事实源，与 ES kind 统一判据
        `is_caption_card`）。
        """
        vectors = await self._embed_fn([query_text])
        vector = vectors[0]
        qvec = "[" + ",".join(f"{float(v):.6f}" for v in vector) + "]"
        stmt = sql_text(
            "SELECT id, kb_doc_id, content, meta,"
            " 1 - (embedding <=> CAST(:qvec AS vector)) AS score"
            " FROM kb_chunks"
            " WHERE user_id = :uid"
            "   AND EXISTS ("
            "     SELECT 1 FROM kb_documents d"
            "     WHERE d.id = kb_chunks.kb_doc_id"
            "       AND d.user_id = :uid"
            "       AND d.status = :doc_status"
            "   )"
            " ORDER BY embedding <=> CAST(:qvec AS vector)"
            " LIMIT :k"
        )
        async with self._session_factory() as session:
            result = await session.execute(
                stmt,
                {
                    "qvec": qvec,
                    "uid": str(user_id),
                    "k": int(k),
                    "doc_status": _READY_STATUS,
                },
            )
            rows = result.all()
        out: list[dict[str, Any]] = []
        for row in rows:
            meta = row.meta if isinstance(row.meta, Mapping) else {}
            path = meta.get("heading_path")
            item: dict[str, Any] = {
                "chunk_id": str(row.id),
                "kb_doc_id": str(row.kb_doc_id),
                "content": str(row.content or ""),
                "score": float(row.score) if row.score is not None else 0.0,
                "heading_path": [str(seg) for seg in path] if isinstance(path, list) else [],
                "node_id": meta.get("node_id"),
                "channel": "vector",
            }
            image_id = meta.get("image_id")
            if isinstance(image_id, str) and image_id:
                item["image_id"] = image_id  # 键可省（普通文本 chunk 零键=行逐字节现状）
            out.append(item)
        return out

    async def corpus_chunk_count(self, *, prefer_es: bool, user_id: Any) -> int:
        """语料规模探针（修订注 6：kb_search 入口零文档/零 chunk 短路判定）——
        优先通道计数（ES _count / pg count；均只读单查）。

        **SA-4 用户域收口**：语义=「当前用户语料空」（与检索同域）——ES `_count`
        携带 `bool.filter term(user_id)`、pg `count(*)` 携带 `WHERE user_id = :uid`
        绑定参数；消除跨用户语料规模聚合信息暴露面。
        """
        if prefer_es:
            client = self._es_factory()
            response = await client.count(
                index=index_name(),
                query={"bool": {"filter": [{"term": {"user_id": str(user_id)}}]}},
            )
            return int(response.get("count") or 0)
        stmt = sql_text("SELECT count(*) FROM kb_chunks WHERE user_id = :uid")
        async with self._session_factory() as session:
            total = await session.scalar(stmt, {"uid": str(user_id)})
        return int(total or 0)

    async def literal_exists_batch(
        self, per_query_terms: Sequence[Sequence[str]], *, user_id: Any
    ) -> list[bool | None]:
        """专名字面验证批（REQ-071 A 段；**单轮多子问题合并为一次查询**）。

        - 入参=逐子问题的**已归一化 term**（探测侧 `extract_proper_terms` 产物——
          str 子类携带原大小写形态时按原形派生空格形）；
          每 term 按 `literal_match_forms` 展开原形 + 空格形 + 压扁形，任一形命中
          即该 term 字面存在（SQL 内**逐 term EXISTS 以 bool_or 聚合**为子问题级
          命中面）；
        - 返回逐子问题 `True`（present）/`False`（absent）/`None`（零 term，未检查
          ——调用方映射 unknown，**永不判空**）；
        - 零 term 子问题不进 VALUES 行；全部零 term → 零 SQL 调用；
        - ready 门 + user_id 恒携带 + 通配符转义在 SQL/绑定值层；超时 1s；
        查不通/超时异常上抛（调用方映射 unknown——R38 同向：失败≠零命中）。
        """
        rows: list[tuple[int, str]] = []
        for sq_index, terms in enumerate(per_query_terms):
            for term in terms:
                # 不做 str() 强转：提取侧 str 子类携带原大小写形态（P2-1——驼峰/
                # 字母数字空格形派生需要）；纯 str 入参行为不变
                for form in literal_match_forms(term):
                    rows.append((sq_index, form))
        if not rows:
            return [None] * len(per_query_terms)
        stmt, params = _build_literal_exists_sql(rows, user_id=user_id)
        async with asyncio.timeout(_LITERAL_VET_QUERY_TIMEOUT_S):
            async with self._session_factory() as session:
                result = await session.execute(stmt, params)
                hit_rows = result.all()
        hits = {int(row[0]): bool(row[1]) for row in hit_rows}
        # 有 term 的子问题 = 已检查：SQL 未返回该分组行 ⇒ 全部 term 未命中（absent）；
        # 零 term 子问题不进 SQL ⇒ None（未检查，调用方映射 unknown）
        checked = {int(sq_index) for sq_index, _ in rows}
        return [
            hits.get(index, False) if index in checked else None
            for index in range(len(per_query_terms))
        ]

    async def literal_exists(
        self, terms: Sequence[str], *, user_id: Any
    ) -> LiteralCheck:
        """单子问题便捷形态（plan §3.1(b) 签名）；零 term 调用方不应使用（unknown
        语义归探测侧）。查询完成即 `status="ok"`，失败/超时异常上抛。"""
        flags = await self.literal_exists_batch([list(terms)], user_id=user_id)
        return LiteralCheck(status="ok", present=bool(flags[0]))

    async def image_descriptors(
        self,
        candidates: Sequence[Mapping[str, Any]],
        *,
        user_id: Any,
    ) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], list[dict[str, Any]]]]:
        """KB 候选 → 图片描述符（REQ-072 批 3，api.md v1.58 §7.2 `origin:"kb"`）。

        两条触发路径（img-OQ-04 缺省裁决）：
        - 路径①：命中 chunk 自身就是图片 caption chunk → `kb_images.chunk_id == chunk_id`；
        - 路径②：命中 chunk 是图片的父节点文本 chunk → `kb_images.parent_node_id ==
          node_id`（范围钉死直接父子；查询走 `(doc_id, parent_node_id)` 复合索引）。

        返回 `(own, by_parent)`：`own[chunk_id] = {image_id,width,height}`；
        `by_parent[(doc_id,node_id)] = [descriptor, ...]`。只取 `status="stored"` 且
        `user_id` 归属行（越权/未落桶不出图）。描述符只含对外可投影键——对象键/
        token/sha 不进入响应面。
        """
        from app.db.models.kb_image import KbImage  # noqa: PLC0415

        chunk_ids: list[uuid.UUID] = []
        pairs: list[tuple[uuid.UUID, str]] = []
        for item in candidates:
            if not isinstance(item, Mapping):
                continue
            chunk_id = item.get("chunk_id")
            if chunk_id:
                try:
                    chunk_ids.append(uuid.UUID(str(chunk_id)))
                except (ValueError, AttributeError, TypeError):
                    pass
            doc_id = item.get("kb_doc_id")
            node_id = item.get("node_id")
            if doc_id and isinstance(node_id, str) and node_id:
                try:
                    pairs.append((uuid.UUID(str(doc_id)), node_id))
                except (ValueError, AttributeError, TypeError):
                    pass
        chunk_ids = list(dict.fromkeys(chunk_ids))
        pairs = list(dict.fromkeys(pairs))
        if not chunk_ids and not pairs:
            return {}, {}
        own: dict[str, dict[str, Any]] = {}
        by_parent: dict[tuple[str, str], list[dict[str, Any]]] = {}
        async with self._session_factory() as session:
            if chunk_ids:
                rows = (
                    await session.execute(
                        select(
                            KbImage.chunk_id,
                            KbImage.id,
                            KbImage.width,
                            KbImage.height,
                        ).where(
                            KbImage.user_id == uuid.UUID(str(user_id)),
                            KbImage.status == "stored",
                            KbImage.chunk_id.in_(chunk_ids),
                        )
                    )
                ).all()
                for chunk_id, image_id, width, height in rows:
                    if chunk_id is not None:
                        own[str(chunk_id)] = _image_descriptor(image_id, width, height)
            if pairs:
                rows = (
                    await session.execute(
                        select(
                            KbImage.doc_id,
                            KbImage.parent_node_id,
                            KbImage.id,
                            KbImage.width,
                            KbImage.height,
                        )
                        .where(
                            KbImage.user_id == uuid.UUID(str(user_id)),
                            KbImage.status == "stored",
                            tuple_(KbImage.doc_id, KbImage.parent_node_id).in_(pairs),
                        )
                        .order_by(KbImage.created_at.asc(), KbImage.id.asc())
                    )
                ).all()
                for doc_id, parent_node_id, image_id, width, height in rows:
                    if parent_node_id:
                        by_parent.setdefault((str(doc_id), str(parent_node_id)), []).append(
                            _image_descriptor(image_id, width, height)
                        )
        return own, by_parent


def _image_descriptor(image_id: Any, width: Any, height: Any) -> dict[str, Any]:
    descriptor: dict[str, Any] = {"image_id": str(image_id)}
    if isinstance(width, int) and not isinstance(width, bool):
        descriptor["width"] = width
    if isinstance(height, int) and not isinstance(height, bool):
        descriptor["height"] = height
    return descriptor


def get_kb_retriever() -> KbRetriever:
    """进程级单例（TurnRunner configurable 注入缝；get_kb_es_indexer 先例）。"""
    global _kb_retriever_instance
    if _kb_retriever_instance is None:
        _kb_retriever_instance = KbRetriever()
    return _kb_retriever_instance

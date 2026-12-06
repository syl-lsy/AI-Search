"""unit 层：`KbRetriever.literal_exists*` pg 字面验证器（REQ-071 批 1 A 段）。

契约锚点（plan §3.1(b)-(c) + OQ-1 裁决=pg ILIKE）：
- 单条参数绑定 SQL：`kb_documents.title` ∪ `kb_chunks.content`（JOIN kb_documents
  带 **ready 门** + **user_id 恒携带**——SA-4 用户域收口先例）；
- ILIKE 通配符转义（`%` / `_` / `\\` 在 term 侧转义）——特殊字符 term 不误配；
- **单轮多子问题合并为一次查询**（`literal_exists_batch`：VALUES + GROUP BY，
  按 sq_index 聚合 bool_or——一轮一条 SQL 往返）；
- 零 term 子问题不经 SQL（返回 None=未检查）；通道失败/超时=异常上抛（调用方
  映射 unknown，**永不判空**）；
- 行投影原始子串语义（不受 ES 分词影响——OQ-1 选 pg 的理由）。
"""

from typing import Any

import pytest

from app.rag import retrieval
from app.rag.retrieval import KbRetriever, LiteralCheck

_USER_ID = "00000000-0000-4000-8000-000000000001"
_OTHER_USER_ID = "99999999-9999-4999-8999-999999999999"


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)


class _FakeSession:
    def __init__(self, rows: list[Any] | None = None, *, delay_s: float = 0.0) -> None:
        self.executed: list[tuple[Any, dict[str, Any] | None]] = []
        self._rows = rows or []
        self._delay_s = delay_s

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        self.executed.append((stmt, params))
        if self._delay_s:
            import asyncio

            await asyncio.sleep(self._delay_s)
        return _FakeResult(self._rows)

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False


class _FakeSessionFactory:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session

    def __call__(self) -> _FakeSession:
        return self._session


def _retriever(session: _FakeSession) -> KbRetriever:
    return KbRetriever(session_factory=_FakeSessionFactory(session), embed_fn=None)


# ---- SQL 形态：单次往返 + 绑定参数 + ready 门 + user_id 恒携带 ----


async def test_literal_exists_batch_single_roundtrip_with_bindings() -> None:
    """一轮多子问题合并为**一次查询**（VALUES + GROUP BY）；ready 门与 user_id
    过滤在 SQL 内（非拼接值）；term 只经绑定参数进入（SQL 文本零 term 原文）。"""
    session = _FakeSession(rows=[(0, True), (1, False)])
    retriever = _retriever(session)

    flags = await retriever.literal_exists_batch(
        [("ai-geo", "langorbit"), ("a200",)], user_id=_USER_ID
    )

    assert flags == [True, False]
    assert len(session.executed) == 1  # 一次往返（合并查询）
    stmt, params = session.executed[0]
    sql = str(stmt)
    # 绑定纪律：term 不进 SQL 文本
    assert "ai-geo" not in sql and "a200" not in sql
    assert "kb_chunks" in sql and "kb_documents" in sql
    assert "status = :doc_status" in sql  # ready 门
    assert "user_id = :uid" in sql  # 用户域收口
    assert "GROUP BY" in sql.upper()  # 子问题聚合面
    assert params["uid"] == _USER_ID
    assert params["doc_status"] == "ready"
    bound_forms = {value for key, value in params.items() if key.startswith("p")}
    # 三个 term → 五个匹配形（a200/langorbit 无分隔符单形；ai-geo 三形=原形+空格形
    # +压扁形——修复轮 4.5 空格形），每形两侧锚定 `%`（子串语义）
    assert bound_forms == {
        "%ai-geo%",
        "%ai geo%",
        "%aigeo%",
        "%langorbit%",
        "%a200%",
    }


async def test_literal_exists_batch_hyphen_term_binds_space_form() -> None:
    """连字符 term 的空间形进入绑定参数（修复轮 4.5）：`redis-geo` → 原形/空格形/
    压扁形三 pattern；库内空格拼写（`Redis GEO`）由 `%redis geo%` 命中。"""
    session = _FakeSession(rows=[(0, True)])
    retriever = _retriever(session)

    flags = await retriever.literal_exists_batch([("redis-geo",)], user_id=_USER_ID)

    assert flags == [True]
    _, params = session.executed[0]
    bound = [value for key, value in params.items() if key.startswith("p")]
    assert bound == ["%redis-geo%", "%redis geo%", "%redisgeo%"]


async def test_literal_exists_batch_escapes_like_wildcards() -> None:
    """ILIKE 通配符转义：`%` / `_` / `\\` 在绑定值侧转义（`\\%` / `\\_` / `\\\\`）——
    问号里的特殊字符不得被当通配符（防「任意串」误配成 present）；两侧锚定的
    子串锚点不受影响。"""
    session = _FakeSession(rows=[(0, False)])
    retriever = _retriever(session)

    await retriever.literal_exists_batch([("50%", "a_b", "c\\d")], user_id=_USER_ID)

    _, params = session.executed[0]
    bound = [value for key, value in params.items() if key.startswith("p")]
    assert bound == ["%50\\%%", "%a\\_b%", "%c\\\\d%"]


async def test_literal_exists_batch_zero_term_subquery_skips_sql_row() -> None:
    """零 term 子问题不进 SQL（返回 None=未检查——调用方映射 unknown 不判空），
    其余子问题照常检查。"""
    session = _FakeSession(rows=[(1, True)])
    retriever = _retriever(session)

    flags = await retriever.literal_exists_batch([(), ("a200",)], user_id=_USER_ID)

    assert flags == [None, True]
    _, params = session.executed[0]
    bound = [value for key, value in params.items() if key.startswith("p")]
    assert bound == ["%a200%"]


async def test_literal_exists_batch_all_empty_terms_makes_no_query() -> None:
    """全部子问题零 term → 零 SQL 调用（不发空 VALUES 查询）。"""
    session = _FakeSession()
    retriever = _retriever(session)

    assert await retriever.literal_exists_batch([(), ()], user_id=_USER_ID) == [None, None]
    assert session.executed == []


async def test_literal_exists_batch_missing_group_means_absent() -> None:
    """SQL 未返回某 sq_index 的分组行 = 该子问题全部 term 未命中 → False（absent
    面）；非 bool 行值防御为 False。"""
    session = _FakeSession(rows=[(0, None)])
    retriever = _retriever(session)

    flags = await retriever.literal_exists_batch([("a1",), ("b2",)], user_id=_USER_ID)

    assert flags == [False, False]


# ---- 便捷单子问题形态（plan §3.1(b) 签名 `literal_exists(terms, *, user_id)`）----


async def test_literal_exists_returns_ok_check_for_present_and_absent() -> None:
    """`literal_exists` 行 → `LiteralCheck(status="ok", present=...)`；user_id 恒携带
    （隔离面在 SQL 层，本用例断言绑定值）。"""
    present_session = _FakeSession(rows=[(0, True)])
    check = await _retriever(present_session).literal_exists(["a200"], user_id=_USER_ID)
    assert check == LiteralCheck(status="ok", present=True)
    assert present_session.executed[0][1]["uid"] == _USER_ID

    absent_session = _FakeSession(rows=[])
    check = await _retriever(absent_session).literal_exists(["ai-geo"], user_id=_OTHER_USER_ID)
    assert check == LiteralCheck(status="ok", present=False)
    assert absent_session.executed[0][1]["uid"] == _OTHER_USER_ID


# ---- 失败语义：异常上抛（调用方映射 unknown）----


async def test_literal_exists_batch_propagates_db_failure() -> None:
    """通道失败=异常上抛（不落空列表被解释成 absent——「检索失败不是零命中」）。"""

    class _BoomSession(_FakeSession):
        async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
            raise RuntimeError("pg down")

    retriever = _retriever(_BoomSession())
    with pytest.raises(RuntimeError):
        await retriever.literal_exists_batch([("a200",)], user_id=_USER_ID)


async def test_literal_exists_batch_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """独立短超时（1s 语义）：超时以 TimeoutError 上抛（调用方映射 unknown）。"""
    monkeypatch.setattr(retrieval, "_LITERAL_VET_QUERY_TIMEOUT_S", 0.01)
    retriever = _retriever(_FakeSession(rows=[(0, True)], delay_s=0.2))

    with pytest.raises(TimeoutError):
        await retriever.literal_exists_batch([("a200",)], user_id=_USER_ID)


async def test_literal_exists_batch_none_user_id_raises_before_sql() -> None:
    """P2-4 修复轮：user_id 缺失不得退化成 `str(None)`="None" 的查询。

    退化查询查不到任何行 → 被解释成 absent → 误判 no_hit（空语料/用户域错配）；
    直接 raise——调用方既有异常回落=unknown（不判空，R38 同向）。
    """
    session = _FakeSession(rows=[(0, True)])
    retriever = _retriever(session)

    with pytest.raises(ValueError):
        await retriever.literal_exists_batch([("a200",)], user_id=None)
    assert session.executed == []  # 缺失 user_id 时零 SQL 发出

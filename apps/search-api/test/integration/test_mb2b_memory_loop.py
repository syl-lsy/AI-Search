"""M5 批次 2b integration：注入与显式写入真库回环（requires_db；跑在 .env.test 测试库）。

覆盖面（工作项 ⑤ integration 面 + §0a 无痕矩阵全格）：
- 显式写入 → 真实 store 落行（save_explicit 全链：门控/PII/去重 → aput + memory_events
  审计）→ 后续轮 pack_injection 真检索注入回环（memory_hints/memory_block 进图输入）；
- 无痕矩阵：incognito 轮指令丢弃（store 零行零审计）+ 注入整段跳过（零调用）；
- PII 拦截：命中硬拦（store 零行零审计 + done.memory_pii_rejected 可见痕）；
- 精确去重：同 text 第二次写入 duplicate（不计数）。

零裸 SQL 纪律：store 域全部经库 API（asearch/aput/adelete，memory-data-model §2）；
辅助表读取=ORM select 全量 + 进程内过滤（测试库量级极小——行级过滤在 Python 侧，
语义与 WHERE 等价且对扫描器无歧义）；嵌入通道整体换确定性假体（m5 批次 1 同款——
零网关依赖）；注入命中面用 spec inject_min_score=0 兜底确定性（假嵌入的哈希向量
不保证语义相近，score_eff 过滤/双帽裁剪的精确语义归 unit 层锁定、integration 只证
管道贯通）。
"""

from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.requires_db

from app.services.memory_service import MemoryService  # noqa: E402
from app.services.turn_service import ThreadScheduler  # noqa: E402
from test.unit.turn_fakes import (  # noqa: E402
    _MAPPING_PAYLOAD,
    _R14FakeRegistry,
    _FakeSession,
    _FakeSessionFactory,
    _TurnRow,
    _bus,
    _drain_all,
    _snapshot,
)

_DIRECTIVE = {"action": "save", "text": "回答使用中文，代码注释用英文", "category": "style"}

_SPEC: dict[str, Any] = {
    "routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "deep"}},
    "fast": {"turn_timeout_s": 10, "max_answer_chars": 3000},
    "deep": {"turn_timeout_s": 600},
    "followups": {"enabled": False},
    # M5 批次 2b：注入参数（integration 确定性口径——min_score=0 兜住假嵌入的任意
    # 相似度；score_eff 过滤/双帽裁剪的精确语义归 unit 层锁定）
    "memory": {
        "inject_top_k": 5,
        "inject_min_score": 0.0,
        "max_inject_tokens": 500,
        "profile_max_tokens": 300,
    },
}


class _UpdatesGraph:
    """假主图：捕获 initial_state payload + 按脚本发 updates 帧（真库回环用）。"""

    def __init__(self, steps: list[dict[str, Any]]) -> None:
        self._steps = steps
        self.payloads: list[Any] = []

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        self.payloads.append(dict(payload))

        async def gen():
            for update in self._steps:
                yield ((), "updates", {"node": update})

        return gen()


def _uuid(value: str):
    import uuid as _uuid

    return _uuid.UUID(value)


def _unique_user(tag: str) -> str:
    import uuid as _uuid

    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"mb2b-{tag}-{_uuid.uuid4()}"))


async def _store_row_count(store: Any, user_id: str) -> int:
    """store 域计数（库 API asearch——零裸 SQL，memory-data-model §2）。"""
    items = await store.asearch(("users", user_id, "memories"), limit=1000)
    return len(items)


async def _memory_event_count(user_id: str) -> int:
    """该用户审计行计数（ORM 全量 + 进程内过滤——测试库量级极小，语义等价）。"""
    from app.db.models import MemoryEvent
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        rows = (await session.scalars(select(MemoryEvent))).all()
    return sum(1 for row in rows if str(row.user_id) == user_id)


@pytest.fixture
async def memory_runtime(migrated_db, monkeypatch: pytest.MonkeyPatch):
    """真库 + 已迁移 head + 真实 store（确定性嵌入假体——零网关依赖）。"""
    import hashlib

    from app.db.langgraph_store import MemoryStoreRuntime

    class _DeterministicEmbedder:
        dims = 1024

        def embed(self, texts: list[str]) -> list[list[float]]:
            out = []
            for text in texts:
                digest = hashlib.sha256(text.encode("utf-8")).digest()
                seed = list(digest) * 32
                out.append([(seed[i % len(seed)] / 1024.0) - 0.5 for i in range(self.dims)])
            return out

    async def _fake_embed(texts) -> list[list[float]]:
        return _DeterministicEmbedder().embed(list(texts))

    monkeypatch.setattr("app.db.langgraph_store._embed_for_store", _fake_embed)
    runtime = MemoryStoreRuntime()
    await runtime.start()
    try:
        yield runtime
    finally:
        await runtime.stop()


@pytest.fixture
async def loop_env(memory_runtime):
    """真 store + 真辅助表 + 唯一用户隔离；用后清该用户 namespace 与审计行。

    users 行随 fixture 幂等种入（user_memory_settings FK→users.id——唯一用户不种行
    即 FK violation；用后删净）。"""
    from datetime import UTC, datetime

    from app.db.models import User
    from app.db.session import get_session_factory

    user_id = _unique_user("loop")
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            User(id=_uuid(user_id), name="mb2b-loop", created_at=datetime.now(UTC))
        )
        await session.commit()
    yield {"store": memory_runtime.store, "user_id": user_id}
    # 清理：该用户 namespace 全删 + 该用户辅助行删（全量取回 + 进程内按 user_id 过滤）
    store = memory_runtime.store
    for ns in (("users", user_id, "memories"), ("users", user_id, "profile")):
        items = await store.asearch(ns, limit=10000)
        for item in items:
            await store.adelete(ns, str(item.key))
    from app.db.models import MemoryEvent, User, UserMemorySettings
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        for model in (MemoryEvent, UserMemorySettings):
            rows = (await session.scalars(select(model))).all()
            for row in rows:
                if str(row.user_id) == user_id:
                    await session.delete(row)
        user_row = await session.get(User, _uuid(user_id))
        if user_row is not None:
            await session.delete(user_row)
        await session.commit()


def _real_memory_factory(store: Any):
    """生产同形工厂：store 单例 + 应用短事务 session（get_session_factory）——TurnRunner
    缺省装配 `_default_memory_service_factory` 的真库形态。"""

    @asynccontextmanager
    async def _cm():
        from app.db.session import get_session_factory

        factory = get_session_factory()
        async with factory() as session:
            yield MemoryService(session, store)
            await session.commit()

    return _cm


def _scheduler(loop_env: dict[str, Any], turn: _TurnRow, graph: _UpdatesGraph) -> ThreadScheduler:
    return ThreadScheduler(
        bus=_bus(),
        session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
        graph=graph,
        spec_snapshot=_snapshot(_SPEC),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=_R14FakeRegistry(),
        memory_service_factory=_real_memory_factory(loop_env["store"]),
    )


# ---- 用例 ----


async def test_explicit_write_then_injection_roundtrip(loop_env) -> None:
    """写入→注入回环（工作项 ⑤ 主链）：轮 1 指令 → save_explicit 真库落行 + 审计；
    轮 2（同用户）→ pack_injection 真检索 → 图输入 memory_hints/memory_block 非空。"""
    user_id = loop_env["user_id"]
    store = loop_env["store"]
    turn1 = _TurnRow(status="running", query="记住：回答使用中文", user_id=user_id)
    graph1 = _UpdatesGraph([{"memory_directive": dict(_DIRECTIVE)}, {"answer_md": "好的"}])
    scheduler1 = _scheduler(loop_env, turn1, graph1)
    await scheduler1._execute_turn(turn1)

    assert turn1.status == "completed"
    assert await _store_row_count(store, user_id) == 1  # 真实 store 落行
    assert await _memory_event_count(user_id) == 1  # 审计 op=add actor=rewrite

    turn2 = _TurnRow(status="running", query="帮我选个数据库", user_id=user_id)
    graph2 = _UpdatesGraph([{"answer_md": "答案"}])
    scheduler2 = _scheduler(loop_env, turn2, graph2)
    await scheduler2._execute_turn(turn2)

    payload = graph2.payloads[0]
    assert payload["memory_hints"] == []  # style 类→prompt 通道（不走 hints）
    assert "<memory_context" in payload["memory_block"]
    assert "回答使用中文，代码注释用英文" in payload["memory_block"]

    published = await _drain_all(scheduler1._bus, str(turn1.id))
    done1 = next(e.data for e in published if e.event_type == "done")
    assert done1["memory_saved"] == 1


async def test_incognito_no_write_no_injection(loop_env) -> None:
    """§0a 无痕矩阵：无痕轮指令丢弃（store 零行、审计零行、done 无 memory 键）+
    注入整段跳过（pack 零调用——状态键空值）。"""
    user_id = loop_env["user_id"]
    store = loop_env["store"]
    turn = _TurnRow(status="running", query="无痕轮：记住 X", user_id=user_id)
    turn.incognito = True
    graph = _UpdatesGraph([{"memory_directive": dict(_DIRECTIVE)}, {"answer_md": "答案"}])
    scheduler = _scheduler(loop_env, turn, graph)
    await scheduler._execute_turn(turn)

    assert turn.status == "completed"
    assert await _store_row_count(store, user_id) == 0  # 指令丢弃零写入
    assert await _memory_event_count(user_id) == 0  # 无痕拒绝不落审计
    published = await _drain_all(scheduler._bus, str(turn.id))
    done = next(e.data for e in published if e.event_type == "done")
    assert "memory_saved" not in done
    assert "memory_pii_rejected" not in done
    assert graph.payloads[0]["memory_hints"] == []  # 注入整段跳过
    assert graph.payloads[0]["memory_block"] == ""


async def test_pii_rejected_hard_block(loop_env) -> None:
    """PII 门（REQ-068）：显式指令含手机号 → 硬拦（store 零行零审计）+
    done.memory_pii_rejected=True 用户可见痕。"""
    user_id = loop_env["user_id"]
    store = loop_env["store"]
    directive = {"action": "save", "text": "我的手机号是 13812345678，记住", "category": "fact"}
    turn = _TurnRow(status="running", query="记住我的手机号", user_id=user_id)
    graph = _UpdatesGraph([{"memory_directive": directive}, {"answer_md": "答案"}])
    scheduler = _scheduler(loop_env, turn, graph)
    await scheduler._execute_turn(turn)

    assert turn.status == "completed"
    assert await _store_row_count(store, user_id) == 0  # 硬拦零写入
    assert await _memory_event_count(user_id) == 0  # PII 拦截不落审计（§4.3 三注）
    published = await _drain_all(scheduler._bus, str(turn.id))
    done = next(e.data for e in published if e.event_type == "done")
    assert done["memory_pii_rejected"] is True
    assert "memory_saved" not in done


async def test_duplicate_directive_dedup(loop_env) -> None:
    """精确去重（§7 辅助防线 4）：同 text 两次写入 → 第二次 duplicate、store 恰 1 行、
    done.memory_saved=1（重复不计数）。"""
    user_id = loop_env["user_id"]
    store = loop_env["store"]
    turn = _TurnRow(status="running", query="记住偏好", user_id=user_id)
    graph = _UpdatesGraph([
        {"memory_directive": dict(_DIRECTIVE)},
        {"memory_directive": dict(_DIRECTIVE)},  # 纠错第二趟重复指令形态
        {"answer_md": "答案"},
    ])
    scheduler = _scheduler(loop_env, turn, graph)
    await scheduler._execute_turn(turn)

    assert turn.status == "completed"
    assert await _store_row_count(store, user_id) == 1
    published = await _drain_all(scheduler._bus, str(turn.id))
    done = next(e.data for e in published if e.event_type == "done")
    assert done["memory_saved"] == 1  # 去重命中不计数


async def test_normal_turn_done_has_no_memory_keys(loop_env) -> None:
    """G3 缺省行为：零指令轮 done 零 memory 键（§5.1「仅 >0 出现」+ v1.32「仅拦截轮
    出现」逐字）。"""
    user_id = loop_env["user_id"]
    turn = _TurnRow(status="running", query="普通问题", user_id=user_id)
    graph = _UpdatesGraph([{"answer_md": "答案"}])
    scheduler = _scheduler(loop_env, turn, graph)
    await scheduler._execute_turn(turn)

    published = await _drain_all(scheduler._bus, str(turn.id))
    done = next(e.data for e in published if e.event_type == "done")
    assert "memory_saved" not in done
    assert "memory_pii_rejected" not in done
    assert "diagnostics" not in done


async def test_incognito_gate_reads_persisted_row(loop_env) -> None:
    """生产路径端到端（REQ-036 修复锚点）：payload.incognito=true 经
    ThreadService.create_thread_with_turn **真落库** → 真 Turn 行喂 ThreadScheduler
    → §0a 第 1/2 行门控生效（注入整段跳过 + 指令丢弃）。

    既有无痕矩阵用例（上方 test_incognito_no_write_no_injection / unit
    test_mb2b_turn_memory.py 全族）以 turn.incognito=True 手工构造假行——绕过
    API→落库层，thread_service 两处 Turn 构造漏写 incognito 由此逃逸（退出批 P0）。
    本用例把「payload → 落库 → 门控」整缝焊死：门读的是持久化值，不是测试手工值。

    前置种入 1 条记忆（非无痕轮指令写入，roundtrip 用例同链已证 min_score=0 下
    注入可达）→ 无痕轮若门失效将注入该条 + 指令落库（store 2 行/审计 2 条）；
    门生效则 store 恒 1 行、审计恒 1 条、payload 零覆盖、done 零 memory 键。
    """
    user_id = loop_env["user_id"]
    store = loop_env["store"]

    # 前置：非无痕轮指令 → store 1 行 + 审计 1 条（种子，证明注入面有货可注）
    seed_turn = _TurnRow(status="running", query="记住：回答使用中文", user_id=user_id)
    seed_graph = _UpdatesGraph([{"memory_directive": dict(_DIRECTIVE)}, {"answer_md": "好的"}])
    await _scheduler(loop_env, seed_turn, seed_graph)._execute_turn(seed_turn)
    assert await _store_row_count(store, user_id) == 1
    assert await _memory_event_count(user_id) == 1

    # 生产路径建轮：真 ThreadService + 真库行（payload.incognito=True）
    from app.db.models import Thread, Turn
    from app.db.session import get_session_factory
    from app.schemas.thread import ThreadCreate
    from app.services.thread_service import ThreadService

    factory = get_session_factory()
    async with factory() as session:
        result = await ThreadService(session).create_thread_with_turn(
            ThreadCreate(query="无痕轮：记住 Y", mode="fast", incognito=True),
            user_id=user_id,
            chat_model_key="qwen",
            model_name="qwen3.5-4b-ollama",
        )
        await session.commit()

    # 真 Thread/Turn 行挂在本测用户下——loop_env teardown 删用户有 FK，先自清理
    try:
        # 新会话回读持久化行：server_default false 即断链（P0 断言点）
        async with factory() as session:
            row = await session.get(Turn, _uuid(result.turn_id))
        assert row is not None
        assert row.incognito is True

        # 真 ORM 行（非测试假行）喂调度器：门读持久化值
        row.status = "running"  # 调度拾取等价态（mb2b 既有用例同口径）
        graph = _UpdatesGraph([{"memory_directive": dict(_DIRECTIVE)}, {"answer_md": "答案"}])
        scheduler = _scheduler(loop_env, row, graph)
        await scheduler._execute_turn(row)

        assert row.status == "completed"
        assert await _store_row_count(store, user_id) == 1  # 指令丢弃：store 恒种子 1 行
        assert await _memory_event_count(user_id) == 1  # 无痕拒绝不落审计：恒种子 1 条
        published = await _drain_all(scheduler._bus, str(row.id))
        done = next(e.data for e in published if e.event_type == "done")
        assert "memory_saved" not in done
        assert "memory_pii_rejected" not in done
        # 注入整段跳过：种子行在库、min_score=0 下本可命中（roundtrip 用例已证同参数
        # 注入可达）——无痕轮 payload 零覆盖即门短路实证
        assert graph.payloads[0]["memory_hints"] == []
        assert graph.payloads[0]["memory_block"] == ""
    finally:
        async with factory() as session:
            turn_row = await session.get(Turn, _uuid(result.turn_id))
            if turn_row is not None:
                await session.delete(turn_row)
            thread_row = await session.get(Thread, _uuid(result.thread_id))
            if thread_row is not None:
                await session.delete(thread_row)
            await session.commit()

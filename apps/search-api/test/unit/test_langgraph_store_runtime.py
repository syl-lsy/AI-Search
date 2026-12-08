"""unit 层：langgraph schema 装配四参数钉版 + MemoryStoreRuntime 状态化 + 双单例出口。

契约锚（memory-data-model.md §8 v1.6 API 形态钉注 / 批次 0 探针 verdict 1/2）：
- 连接四参数：autocommit=True / prepare_threshold=0 / row_factory=dict_row /
  options="-c search_path=langgraph,public"（**双值**——单值实测炸 store_vectors DDL）；
- index 构造参数形态：{dims:1024 同源 KB_EMBEDDING_DIM, embed:<异步 fn>, fields:["text"]}；
- MemoryStoreRuntime：start 幂等（二次调用复用实例零重连）/ setup 失败关连接上抛
  （失败不静默）/ stop 关连接复位 / 未启动 store fail-fast；
- get_checkpointer 懒加载单例与 close_checkpointer 收口；
- dependencies.get_store 未启动 fail-fast。
真库 setup 幂等两遍（store.setup() 连续两次零错）由 integration 兜住。
"""
from typing import Any

import pytest

from app.db import langgraph_store
from app.db.langgraph_store import (
    LANGGRAPH_SEARCH_PATH_OPTIONS,
    MemoryStoreRuntime,
    build_langgraph_conn_kwargs,
    build_store_index_config,
    close_checkpointer,
    get_checkpointer,
    get_memory_store_runtime,
)
from psycopg.rows import dict_row


# ---- 装配四参数钉版（逐字断言——漂移即红） ----


def test_conn_kwargs_pinned_four_param_form() -> None:
    kwargs = build_langgraph_conn_kwargs()
    assert kwargs["autocommit"] is True
    assert kwargs["prepare_threshold"] == 0
    assert kwargs["row_factory"] is dict_row
    assert kwargs["options"] == LANGGRAPH_SEARCH_PATH_OPTIONS
    assert kwargs["options"] == "-c search_path=langgraph,public"  # 双值逐字
    # DB_ 组拼装来源（契约 §1 规则 4：DSN 从既有 DB_ 组，.env 零新增）
    assert kwargs["host"] and kwargs["port"] and kwargs["dbname"] and kwargs["user"]
    assert "password" in kwargs  # 密钥只经 kwargs 程序化传入（不进 conninfo 字符串）


def test_store_index_config_pinned_form() -> None:
    from app.core.config import kb_settings

    config = build_store_index_config()
    assert config["dims"] == kb_settings.embedding_dim == 1024  # 同源常量（契约 §2）
    assert list(config["fields"]) == ["text"]  # text 唯一嵌入源（ADR-M2）
    assert callable(config["embed"])


async def test_embed_for_store_delegates_to_embed_texts(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    async def _fake_embed_texts(texts, **kw):
        calls.append(list(texts))
        return [[1.0] * 4 for _ in texts]

    monkeypatch.setattr(langgraph_store, "embed_texts", _fake_embed_texts)
    vectors = await langgraph_store._embed_for_store(["a", "b"])
    assert vectors == [[1.0, 1.0, 1.0, 1.0], [1.0, 1.0, 1.0, 1.0]]
    assert calls == [["a", "b"]]


# ---- MemoryStoreRuntime（失败不静默 + 幂等） ----


class _FakeStore:
    def __init__(self, conn, index=None) -> None:
        self.conn = conn
        self.index = index
        self.setup_calls = 0

    async def setup(self) -> None:
        self.setup_calls += 1


class _FakeConn:
    def __init__(self) -> None:
        self.closed = False
        self.connect_kwargs: dict | None = None
        self.executed: list[object] = []

    async def execute(self, query: object, *args: object, **kwargs: object) -> None:
        # start() 的幂等建 schema 步（CREATE SCHEMA IF NOT EXISTS langgraph）走本缝
        self.executed.append(query)

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def runtime_env(monkeypatch: pytest.MonkeyPatch) -> list[_FakeConn]:
    conns: list[_FakeConn] = []

    async def _fake_connect(**kwargs) -> _FakeConn:
        conn = _FakeConn()
        conn.connect_kwargs = kwargs
        conns.append(conn)
        return conn

    monkeypatch.setattr(langgraph_store.psycopg.AsyncConnection, "connect", _fake_connect)
    monkeypatch.setattr(langgraph_store, "AsyncPostgresStore", _FakeStore)
    return conns


async def test_runtime_start_constructs_store_with_pinned_index(runtime_env) -> None:
    runtime = MemoryStoreRuntime()
    store = await runtime.start()
    assert isinstance(store, _FakeStore)
    assert store.setup_calls == 1  # setup 恰一遍
    assert runtime_env[0].connect_kwargs is not None
    assert runtime_env[0].connect_kwargs["options"] == "-c search_path=langgraph,public"
    assert runtime_env[0].executed  # schema 前置建步已执行（先于 setup）
    assert runtime.store is store


async def test_runtime_start_idempotent_second_call_reuses(runtime_env) -> None:
    runtime = MemoryStoreRuntime()
    first = await runtime.start()
    second = await runtime.start()
    assert first is second
    assert len(runtime_env) == 1  # 零重连
    assert runtime_env[0].closed is False


async def test_runtime_setup_failure_closes_conn_and_raises(
    runtime_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _BrokenStore(_FakeStore):
        async def setup(self) -> None:
            raise RuntimeError("provisioning failed")

    monkeypatch.setattr(langgraph_store, "AsyncPostgresStore", _BrokenStore)
    runtime = MemoryStoreRuntime()
    with pytest.raises(RuntimeError, match="provisioning failed"):
        await runtime.start()  # 失败不静默：原样上抛
    assert runtime_env[0].closed is True  # 连接已收口


async def test_runtime_store_property_fail_fast_before_start() -> None:
    runtime = MemoryStoreRuntime()
    with pytest.raises(RuntimeError, match="未启动"):
        _ = runtime.store  # noqa: B018 —— 属性访问即断言点


async def test_runtime_stop_closes_and_resets(runtime_env) -> None:
    runtime = MemoryStoreRuntime()
    await runtime.start()
    await runtime.stop()
    assert runtime_env[0].closed is True
    with pytest.raises(RuntimeError):
        _ = runtime.store  # 复位后 fail-fast
    await runtime.stop()  # 幂等可重入


def test_module_singleton_accessor() -> None:
    assert get_memory_store_runtime() is get_memory_store_runtime()


# ---- checkpointer 懒加载单例（本批只装配不挂图） ----


async def test_get_checkpointer_lazy_singleton_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """批次 2a 池形态：懒加载恰一次池创建；装配四参数经 pool kwargs 逐连接下发；
    close 后单例/池复位、再借出重建（pytest-asyncio 每 loop 生命周期）。"""
    created: list[Any] = []

    class _FakePool:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs
            self.closed = False
            created.append(self)

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(langgraph_store, "_checkpointer", None)
    monkeypatch.setattr(langgraph_store, "_checkpointer_pool", None)
    monkeypatch.setattr(langgraph_store, "AsyncConnectionPool", _FakePool)
    first = await get_checkpointer()
    second = await get_checkpointer()
    assert first is second
    assert len(created) == 1  # 懒加载恰一次池创建
    conn_kwargs = created[0].kwargs["kwargs"]  # psycopg_pool：连接参数经 kwargs 字典下发
    assert conn_kwargs["autocommit"] is True
    assert conn_kwargs["prepare_threshold"] == 0
    assert conn_kwargs["row_factory"] is dict_row
    assert conn_kwargs["options"] == "-c search_path=langgraph,public"
    await close_checkpointer()
    assert created[0].closed is True
    third = await get_checkpointer()
    assert third is not first  # 收口后重建
    assert len(created) == 2
    await close_checkpointer()


async def test_close_checkpointer_survives_wedged_pool_cancelled_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """批次 5 余红修复（2026-12-08 全量 make test 实证）：b2_runtime setup 对上测
    旧 loop 残留池收口时，psycopg_pool close() 内部 agather→wait_for 以
    **CancelledError** 形态爆出——Python 3.12 起 CancelledError 挂 BaseException 族，
    既有 `except Exception` 护栏拦不住，Escaped 后 fixture setup 成批 ERROR
    （全量跑 95 errors 全部 ERROR at setup of b2_runtime 消费面，分批单跑不可复现）。

    收口契约：吞掉 CancelledError（与既有 Exception 同等「非关键路径失败不阻塞
    复位」），且单例/池指针必须复位——下测 provisioning 在当前 loop 重建。
    """
    import asyncio

    class _WedgedPool:
        """旧 loop 残留池实态：close() 卡死在已死 worker 队列上被取消。"""

        def __init__(self) -> None:
            self.close_calls = 0

        async def close(self) -> None:
            self.close_calls += 1
            raise asyncio.CancelledError()

    wedged = _WedgedPool()
    monkeypatch.setattr(langgraph_store, "_checkpointer", object())
    monkeypatch.setattr(langgraph_store, "_checkpointer_pool", wedged)
    await close_checkpointer()  # 不得抛——收口非关键路径
    assert wedged.close_calls == 1
    assert langgraph_store._checkpointer is None  # 单例复位
    assert langgraph_store._checkpointer_pool is None  # 池指针复位（下测重建）


# ---- dependencies 出口 ----


async def test_dependencies_get_store_fail_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import dependencies

    monkeypatch.setattr(langgraph_store, "_runtime", MemoryStoreRuntime())  # 未启动态
    with pytest.raises(RuntimeError, match="未启动"):
        dependencies.get_store()


def test_dependencies_exports_reexported() -> None:
    from app import dependencies

    assert dependencies.get_store is not None
    # get_store 走 runtime.store（start 后）——成功路径由 integration 真库兜住
    assert callable(dependencies.get_checkpointer)
    assert callable(dependencies.close_checkpointer)

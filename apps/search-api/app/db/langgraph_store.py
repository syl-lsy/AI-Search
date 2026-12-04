"""langgraph schema 域装配（ADR-M1）：psycopg 连接参数 + store/checkpointer 双单例运行时。

所有权边界（memory-data-model.md §1 ADR-M1）：langgraph schema 的库自建表
（checkpoints/store/store_vectors…）归 langgraph-checkpoint-postgres 库管，由应用
启动钩子幂等 `await store.setup()` 创建与升级（库自带 checkpoint_migrations 自管
版本）；Alembic 只管 public（env.py include_name 过滤，ADR-M1 规则 1）。DSN 从既有
DB_ 组拼装——.env 零新增（契约 §1 规则 4）；连接由库 API 全权使用，项目代码不做
库自建表的直接 SQL（契约 §2 只读认知纪律）。

装配四参数钉版（批次 0 探针 dwfrun-8d40457f verdict 2 / memory-data-model.md §8
v1.6 API 形态钉注，逐字）：
- autocommit=True；
- prepare_threshold=0；
- row_factory=dict_row；
- options="-c search_path=langgraph,public"——**双值**：vector 扩展装在 public，
  单值 `search_path=langgraph` 实测炸 store_vectors DDL（探针实证）。

store 语义检索（构造参数 index 钉版，批次 0 verdict 1 / 契约 §8 v1.6）：
`AsyncPostgresStore(conn, index={"dims": 1024, "embed": <异步 fn>, "fields": ["text"]})`
——dims 与 KB_EMBEDDING_DIM 同源常量（kb_settings.embedding_dim）；embed 走
LiteLLM 网关 /embeddings（text-embedding-v4，与 KB 同通道）；text 唯一嵌入源
（ADR-M2，结构化旁路字段不参与嵌入）。

本批（M5 批次 1 MB1）只装配不挂图编译：get_checkpointer/get_store 双单例在
app/dependencies.py 出口；两图编译注入=批次 2a（G3 红线——TurnRunner/图节点零触碰），
checkpointer 的 setup() 亦随 2a 挂图时执行（本批 lifespan 只做 store 域 provisioning）。
**批次 2a 接线钉注（批次 0 verdict 2 实证）**：TurnRunner ainvoke 的 configurable
必含 `checkpoint_ns=""`（缺失→KeyError）；thread_id=threads.id（UUID 字符串）；
saver setup 前本运行时已建 langgraph schema（search_path 双值形态下库表落 langgraph）。
"""
import importlib.metadata
from collections.abc import Sequence
from typing import Any

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from langgraph.store.postgres.base import PostgresIndexConfig
from psycopg import sql as psycopg_sql
from psycopg.rows import DictRow, dict_row

from app.core.config import db_settings, kb_settings
from app.core.logger import CronLog
from app.rag.embedding import embed_texts

__all__ = [
    "LANGGRAPH_SEARCH_PATH_OPTIONS",
    "LANGGRAPH_SCHEMA_NAME",
    "MemoryStoreRuntime",
    "build_langgraph_conn_kwargs",
    "build_store_index_config",
    "close_checkpointer",
    "get_checkpointer",
    "get_memory_store_runtime",
]

#: schema 隔离双值形态（探针 verdict 2 钉版逐字；改单值即炸 store_vectors DDL——
#: 本常量旁不做任何运行时拼改）
LANGGRAPH_SEARCH_PATH_OPTIONS = "-c search_path=langgraph,public"

#: langgraph schema 名（ADR-M1：独立 schema 承载库自建表——schema 即所有权标识）。
#: **库的 setup() 不自建 schema**：search_path 首个 schema 不存在时 PG 静默忽略、
#: 建表落进 public（store 域表误入项目域 + alembic check 检出 removed table）——
#: 故启动钩子在 store.setup() 前显式幂等建 schema（ADR-M1「由应用启动钩子创建」
#: 的职责落点）。
LANGGRAPH_SCHEMA_NAME = "langgraph"

#: store/checkpointer 依赖锁定版本名（启动 INFO 日志记录库版本号——契约 §8「执行
#: 结果记 INFO（含库版本号）」）
_CHECKPOINT_POSTGRES_DIST = "langgraph-checkpoint-postgres"


def build_langgraph_conn_kwargs() -> dict[str, Any]:
    """psycopg.AsyncConnection.connect 关键字参数（装配四参数钉版 + DB_ 组拼装）。

    密钥经 get_secret_value() 在连接参数拼装处唯一出口（零打印零日志）；连接目标
    仅取自部署配置（db_settings 单例），不来自请求参数（SSRF 面口径同 config.py
    模块注）。password 以 libpq keyword 形态程序化传入（不经 conninfo 字符串——
    免特殊字符转义问题，SQL 注入面为零）。
    """
    return {
        "host": db_settings.host,
        "port": db_settings.port,
        "dbname": db_settings.name,
        "user": db_settings.user,
        "password": db_settings.password.get_secret_value(),
        "autocommit": True,
        "prepare_threshold": 0,
        "row_factory": dict_row,
        "options": LANGGRAPH_SEARCH_PATH_OPTIONS,
    }


async def _embed_for_store(texts: Sequence[str]) -> list[list[float]]:
    """store index.embed 异步嵌入函数（AEmbeddingsFunc：Sequence[str] → 向量列表）。

    薄委托 rag.embedding.embed_texts（LiteLLM 网关 /embeddings 透传：批窗切 ≤10、
    429/5xx 重试恰 1 次、维度不符 EmbeddingError 零 content 回显——与 KB 同通道）。
    store 域无轮内映射快照，别名沿 resolve_embedding_alias 缺省回落 text-embedding-v4
    （OQ-11 轮内快照语义不适用于图外 store 装配）。
    """
    return await embed_texts(list(texts))


def build_store_index_config() -> PostgresIndexConfig:
    """AsyncPostgresStore 构造参数 index 钉版（契约 §2/§8：index={dims,embed,fields}）。

    dims 与 KB_EMBEDDING_DIM 同源常量（kb_settings.embedding_dim=1024，契约 §2
    「维度与 KB_EMBEDDING_DIM 同源常量」）；fields=["text"]——text 唯一嵌入源
    （ADR-M2 不动，结构化旁路字段不参与嵌入）。
    """
    return {
        "dims": kb_settings.embedding_dim,
        "embed": _embed_for_store,
        "fields": ["text"],
    }


class MemoryStoreRuntime:
    """langgraph store 域启动钩子状态化持有者（KB pipeline/import_worker 同款先例）。

    start()：psycopg 建连（装配四参数钉版）→ 构造 AsyncPostgresStore（index 钉版）
    → `await store.setup()`（幂等可重入——两遍执行零错，批次 0 verdict 2 实证；
    契约 §8「幂等可重入，无需开关」）→ INFO 日志（含库版本号）。连接生命周期归本
    持有者（进程级单连接，store 全部读写经库 API 走此连接）；stop() 关连接复位。
    失败不静默：setup 异常原样上抛（lifespan 基础设施段口径——schema provisioning
    失败=部署级失败，拒启动；幂等可重入，重启即补做）。
    """

    def __init__(self) -> None:
        # 泛型锚定 DictRow（dict_row 装配形态——psycopg 3.3.9 connect 签名标注滞后
        # 的同一收窄口径，见 start() 注）
        self._conn: psycopg.AsyncConnection[DictRow] | None = None
        self._store: AsyncPostgresStore | None = None

    @property
    def started(self) -> bool:
        return self._store is not None

    @property
    def store(self) -> AsyncPostgresStore:
        """已启动的 store 实例（未启动 fail-fast——RuntimeError，get_asset_center 同款）。"""
        if self._store is None:
            raise RuntimeError("langgraph store 未启动（lifespan 钩子未执行或启动失败）")
        return self._store

    async def start(self) -> AsyncPostgresStore:
        """建连 + 幂等建 schema + 构造 store + 幂等 setup；返回 store（重复调用幂等）。

        失败不静默：任一步异常原样上抛（连接收口后随 lifespan 拒启动——schema
        provisioning 失败=部署级失败；幂等可重入，重启即补做）。
        """
        if self._store is not None:
            return self._store
        # row_factory=dict_row 使连接泛型为 AsyncConnection[DictRow]——psycopg 3.3.9
        # 的 connect 签名把 row_factory 标注为 AsyncRowFactory[TupleRow]（上游标注
        # 滞后：dict_row 正是官方文档推荐的库配套形态），以注解收窄泛型供 Conn 配型
        conn: psycopg.AsyncConnection[DictRow] = await psycopg.AsyncConnection.connect(
            **build_langgraph_conn_kwargs()  # type: ignore[arg-type]
        )
        try:
            # 幂等建 langgraph schema（先于 setup——search_path 首位必须真实存在，
            # 否则库表静默落 public；标识符经 psycopg sql.Identifier 组合引用）
            await conn.execute(
                psycopg_sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                    psycopg_sql.Identifier(LANGGRAPH_SCHEMA_NAME)
                )
            )
            store = AsyncPostgresStore(conn, index=build_store_index_config())
            await store.setup()  # 两遍幂等零错（批次 0 verdict 2；无 asetup——v1.6 钉注）
        except BaseException:
            await conn.close()
            raise
        self._conn = conn
        self._store = store
        try:
            lib_version = importlib.metadata.version(_CHECKPOINT_POSTGRES_DIST)
        except importlib.metadata.PackageNotFoundError:
            lib_version = "unknown"
        CronLog(
            message=(
                "启动钩子 langgraph store setup 完成（幂等）："
                f"langgraph-checkpoint-postgres=={lib_version}，"
                f"dims={kb_settings.embedding_dim}，fields=['text']，"
                f"schema=search_path 双值 {LANGGRAPH_SEARCH_PATH_OPTIONS}"
            ),
            task="startup_hook",
        ).info()
        return store

    async def stop(self) -> None:
        """关连接复位（lifespan finally 逆序收口；幂等可重入）。"""
        if self._conn is not None:
            await self._conn.close()
        self._conn = None
        self._store = None


_runtime = MemoryStoreRuntime()


def get_memory_store_runtime() -> MemoryStoreRuntime:
    """进程级运行时持有者（模块单例——main.py lifespan start/stop、dependencies 出口共用）。"""
    return _runtime


# ---- checkpointer 懒加载单例（本批只装配不挂图——挂图=批次 2a，G3 红线） ----

_checkpointer: AsyncPostgresSaver | None = None


async def get_checkpointer() -> AsyncPostgresSaver:
    """checkpointer 单例（懒加载）：独立 psycopg 连接（装配四参数钉版同款）。

    AsyncPostgresSaver 的 setup()（checkpoint 域 DDL provisioning）**不在本函数**
    ——契约 §8 口径它随图编译执行，归批次 2a 挂图时调用（本批 get_checkpointer
    只装配、无消费方——G3：TurnRunner/图节点零触碰）。重复调用复用同一连接。
    """
    global _checkpointer
    if _checkpointer is None:
        # 泛型收窄同 start()（dict_row 配型——上游 connect 签名标注滞后，见该处注）
        conn: psycopg.AsyncConnection[DictRow] = await psycopg.AsyncConnection.connect(
            **build_langgraph_conn_kwargs()  # type: ignore[arg-type]
        )
        _checkpointer = AsyncPostgresSaver(conn)
    return _checkpointer


async def close_checkpointer() -> None:
    """checkpointer 连接收口（测试/停机清理；幂等可重入）。"""
    global _checkpointer
    if _checkpointer is not None:
        await _checkpointer.conn.close()
        _checkpointer = None

"""M5/M6 批次 0 存储侧探针（probe_m5_store.py）。

三个探针项（各自独立 try，互不中断；失败记入 blockers）：
  ① MDQ-1 语义检索语法面：契约 `setup_index(EmbeddingsConfig(fields=["text"]))`
     在 langgraph-checkpoint-postgres==3.2.1 的真实 API 映射（构造参数
     index={dims,embed,fields}）；filter $eq 语法与语义排序；降级路径实测。
  ② 装配验证（ADR-M1/M3）：asetup() 幂等 ×2；schema 归属与 search_path 控制；
     checkpointer thread_id 写读回；store put/get。
  ③ 注入时延微基线：50 条中文记忆 + 20 条中文查询，embedding 与 asearch
     分开计时，各报 P50/P95/max（对照 memory-api §2 ≤100ms 目标，非硬门槛）。

纪律：
  - 探针库 ai_search_probe_m5b0（连系统默认库 postgres 创建，存在则复用，
    绝不 DROP 任何库）；绝不读写 DB_NAME 主库与测试库。
  - 密钥只从仓库根 .env 读进进程，零硬编码零回显。
  - langgraph 域表只经库 API 读写；查询 SQL 全参数绑定；建库/建 schema 为
    调用处字面常量 DDL（有 DB_NAME 碰撞防线、无变量插值）。

运行（从仓库根；--with 临时依赖零改 pyproject/uv.lock）：
  uv run --package search-api --with langgraph-checkpoint-postgres==3.2.1 \
    python scripts/probe_m5_store.py
"""

from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import psycopg
from psycopg.rows import DictRow, dict_row

# ---- 常量 ----

PROBE_DB = "ai_search_probe_m5b0"      # 探针库（固定名，幂等复用）
EMBED_MODEL = "text-embedding-v4"      # 与 KB 同通道别名（1024 维）
EMBED_DIM = 1024
EMBED_BATCH = 10                       # 对齐 rag/embedding.py 批窗
EMBED_TIMEOUT_S = 10.0
EMBED_PATH = "/embeddings"
SEARCH_PATH_OPTION = "-c search_path=langgraph,public"  # ADR-M1 装配旋钮
# 注：单值 search_path=langgraph 实测炸 store_vectors DDL——vector 类型在 public
# schema（扩展安装位置），不在路径上不可见；双值形态=建表落首 schema（langgraph）、
# public 类型仍可见（探针②实证，见报告批次 1 建议）。

NS_MEM = ("users", "b0-probe-user", "memories")     # 探针①语义面
NS_LAT = ("users", "b0-lat-user", "memories")       # 探针③时延面
NS_PROFILE = ("users", "b0-probe-user", "profile")  # 探针②put/get 面

ENV_KEYS = ("DB_HOST", "DB_PORT", "DB_USER", "DB_PASSWORD", "DB_NAME",
            "LITELLM_BASE_URL", "LITELLM_VIRTUAL_KEY")

# ---- .env（零回显） ----


def load_env() -> dict[str, str]:
    path = Path(".env")
    if not path.exists():
        raise SystemExit("FATAL: .env not found (run from repo root)")
    env: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip("'\"")
        if k in ENV_KEYS and v:
            env[k] = v
    missing = [k for k in ENV_KEYS if k not in env]
    if missing:
        raise SystemExit(f"FATAL: .env missing keys: {missing}")  # 只打键名
    return env


def conn_kwargs(env: dict[str, str]) -> dict[str, Any]:
    """连接参数（进程内持有；零打印零日志）。"""
    return {
        "host": env["DB_HOST"],
        "port": int(env["DB_PORT"]),
        "user": env["DB_USER"],
        "password": env["DB_PASSWORD"],
    }


def guard_probe_db(env: dict[str, str]) -> None:
    """防线：探针库绝不等于主库 DB_NAME 或测试库命名。"""
    if PROBE_DB == env["DB_NAME"]:
        raise SystemExit("FATAL: probe db name collides with DB_NAME (main db)")
    if PROBE_DB.startswith("ai_search_test"):
        raise SystemExit("FATAL: probe db name collides with test-db namespace")
    if env["DB_USER"] != "ai_search":
        # DDL 内 owner 角色名与 deploy/postgres/init.sh 钉死的栈常量一致；
        # .env 不符即停（键名提示，值零回显）
        raise SystemExit("FATAL: DB_USER != init.sh fixed role name (ai_search)")


# ---- 探针库准备 ----


def ensure_probe_db(env: dict[str, str]) -> None:
    """连系统默认库 postgres → 建探针库（存在则复用，绝不 DROP 任何库）。

    建库身份：本栈 compose 设计（deploy/docker-compose.yml postgres.environment 注释）
    超级用户 postgres 的引导密码复用 DB_PASSWORD——同一 DB_* 凭据组内建库，
    不引入新凭据；探针库 owner=DB_USER，其后续 DDL（schema/extension）均可自建。
    """
    guard_probe_db(env)
    super_kw = conn_kwargs(env)
    super_kw["user"] = "postgres"  # 超级用户引导名（compose POSTGRES_USER 缺省），
    # 密码仍取 DB_PASSWORD（compose 引导设计，零新凭据零回显）
    with psycopg.connect(dbname="postgres", autocommit=True, **super_kw) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (PROBE_DB,)
        ).fetchone()
        if not exists:
            conn.execute(
                "CREATE DATABASE ai_search_probe_m5b0 OWNER ai_search"
            )
            print(f"[SETUP] created probe db {PROBE_DB} (owner=DB_USER)")
        else:
            print(f"[SETUP] probe db {PROBE_DB} exists — reuse (kept for manual review)")


def ensure_vector_ext(env: dict[str, str]) -> None:
    """探针库内建 vector 扩展。

    该 pgvector 版本的 vector 扩展非 trusted（库 owner 亦被拒）——按本栈
    compose 引导设计以 postgres 超级用户（引导密码=DB_PASSWORD，零新凭据）
    在探针库内执行；setup() 自身含同款 DO 块，批次 1 生产装配须在启动钩子
    前由部署面完成（写入报告批次 1 建议）。
    """
    kw = conn_kwargs(env)
    kw["user"] = "postgres"
    with psycopg.connect(dbname=PROBE_DB, autocommit=True, **kw) as conn:
        cur = conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        print("[SETUP] CREATE EXTENSION IF NOT EXISTS vector — ok "
              f"(as postgres superuser, extversion={cur.statusmessage})")


# ---- embedding（KB 同通道镜像） ----


class EmbedClient:
    """LiteLLM 网关 /embeddings 客户端（镜像 app/rag/embedding.py 通道形态）。

    零凭据落日志：错误消息仅 HTTP 状态码/维度数；header 内虚拟键不进任何输出。
    """

    def __init__(self, env: dict[str, str]):
        # httpx.URL join 拼路径（不做字符串拼接）
        self._url = httpx.URL(env["LITELLM_BASE_URL"]).join(EMBED_PATH)
        self._headers = {"Authorization": "Bearer " + env["LITELLM_VIRTUAL_KEY"]}
        self._client = httpx.AsyncClient(timeout=EMBED_TIMEOUT_S)
        self.calls = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """库 index.embed 形态（AEmbeddingsFunc 契约）：Sequence[str] -> list[list[float]]（批窗 ≤10）。"""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            batch = list(texts[start : start + EMBED_BATCH])
            resp = await self._client.post(
                self._url, json={"model": EMBED_MODEL, "input": batch},
                headers=self._headers,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"embedding call failed: HTTP {resp.status_code}")
            data = resp.json()["data"]
            ordered = sorted(data, key=lambda d: d.get("index", 0))
            for d in ordered:
                vec = d["embedding"]
                if len(vec) != EMBED_DIM:
                    raise RuntimeError(
                        f"embedding dim mismatch: got={len(vec)} expect={EMBED_DIM}"
                    )
                vectors.append([float(x) for x in vec])
            self.calls += 1
        return vectors

    async def aclose(self) -> None:
        await self._client.aclose()


# ---- 探针① MDQ-1 语义检索语法面 ----

PROBE1_ITEMS = [
    # (text, category, validity) —— 6 current + 2 superseded
    ("用户的主力前端技术栈是 Vue3 + TypeScript", "fact", "current"),
    ("回答使用中文，代码注释用英文", "style", "current"),
    ("用户偏好官方文档站点作为技术信息来源", "source", "current"),
    ("用户所在时区为 UTC+8，偏好按北京时间表述时间", "region", "current"),
    ("用户对摄影和胶片相机有浓厚兴趣", "interest", "current"),
    ("用户的部署环境是 macOS + Docker Desktop", "fact", "current"),
    # superseded 两条与 current 条目同域（考 filter 能否滤掉语义近邻的旧事实）
    ("用户的主力前端技术栈是 Vue2 + JavaScript", "fact", "superseded"),
    ("用户回答语言偏好为英文", "style", "superseded"),
]


async def probe1_semantic(env: dict[str, str]) -> dict[str, Any]:
    """MDQ-1：index 配置映射 / filter $eq 语法 / 语义排序 / 降级路径。"""
    from langgraph.store.postgres import AsyncPostgresStore
    from langgraph.store.postgres.base import PostgresIndexConfig

    emb = EmbedClient(env)
    out: dict[str, Any] = {}
    try:
        conn: psycopg.AsyncConnection[DictRow] = await psycopg.AsyncConnection.connect(
            dbname=PROBE_DB,
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,  # type: ignore[arg-type] —— psycopg 3.3.9 签名标注滞后（dict_row=官方库配套形态）
            **conn_kwargs(env),
        )
        try:
            # 契约→真实 API 映射：3.2.1 无 setup_index 方法（内省实证），
            # 契约概念由构造期 index 配置承载
            index_cfg: PostgresIndexConfig = {
                "dims": EMBED_DIM, "embed": emb.embed, "fields": ["text"],
            }
            store = AsyncPostgresStore(conn, index=index_cfg)
            await store.setup()

            # 幂等清场（库 API only：先列出再逐条删，store_vectors 随 FK CASCADE）
            stale = await store.asearch(NS_MEM, limit=100)
            for item in stale:
                await store.adelete(NS_MEM, item.key)
            out["cleaned_old_items"] = len(stale)

            # 写条目（value = 契约 §3.2 字段子集）
            for text, category, validity in PROBE1_ITEMS:
                await store.aput(NS_MEM, str(uuid.uuid4()), {
                    "text": text, "category": category, "validity": validity,
                    "origin": "explicit", "confidence": 1.0, "importance": 0.9,
                })

            # A：契约字面 filter 形态 {"validity": {"$eq": "current"}}
            hits_a = await store.asearch(
                NS_MEM, query="我的主力前端框架是什么",
                filter={"validity": {"$eq": "current"}}, limit=10,
            )
            out["filter_dollar_eq"] = {
                "hits": len(hits_a),
                "validities": sorted({str(h.value.get("validity")) for h in hits_a}),
                "scores_desc": [
                    round(h.score, 4) if h.score is not None else None
                    for h in hits_a
                ],
                "top1_text": hits_a[0].value.get("text") if hits_a else None,
            }

            # B：plain 等值形态（库文档：$eq 与直值同义）
            hits_b = await store.asearch(
                NS_MEM, query="我的主力前端框架是什么",
                filter={"validity": "current"}, limit=10,
            )
            out["filter_plain_eq"] = {
                "hits": len(hits_b),
                "same_keys_as_A": {h.key for h in hits_b} == {h.key for h in hits_a},
            }

            # C：语义相关性排序（不相关 query 应把对应条目排前）
            hits_c = await store.asearch(
                NS_MEM, query="帮我挑一台胶片相机",
                filter={"validity": "current"}, limit=3,
            )
            out["relevance_top3_photography"] = [
                {"text": h.value.get("text"), "score": round(h.score or -1, 4)}
                for h in hits_c
            ]

            # D：契约降级路径——整 value 嵌入（fields 缺省）+ service 层后过滤。
            # 独立 namespace 自写自搜（排除与主 store 共享 store_vectors 的混淆——
            # 同 prefix 下 field_name='text' 的旧向量会被无 fields 的检索读到）
            ns_fb = ("users", "b0-fb-user", "memories")
            index_fb: PostgresIndexConfig = {
                "dims": EMBED_DIM, "embed": emb.embed  # 无 fields → 整值
            }
            store_fb = AsyncPostgresStore(conn, index=index_fb)
            await store_fb.setup()
            stale_fb = await store_fb.asearch(ns_fb, limit=100)
            for it in stale_fb:
                await store_fb.adelete(ns_fb, it.key)
            fb_items = [
                {"text": "用户的主力前端技术栈是 Vue3 + TypeScript", "validity": "current"},
                {"text": "用户对摄影和胶片相机有浓厚兴趣", "validity": "current"},
                {"text": "用户的主力前端技术栈是 Vue2 + JavaScript", "validity": "superseded"},
            ]
            for it in fb_items:
                await store_fb.aput(ns_fb, str(uuid.uuid4()), dict(it))
            hits_fb = await store_fb.asearch(
                ns_fb, query="我的主力前端框架是什么", limit=10,  # 无 filter——降级形态
            )
            post = [h for h in hits_fb if h.value.get("validity") == "current"]
            out["fallback_whole_value"] = {
                "raw_hits": len(hits_fb),
                "validities_in_raw": sorted(
                    {str(h.value.get("validity")) for h in hits_fb}
                ),
                "post_filtered": len(post),
                "post_top1_text": post[0].value.get("text") if post else None,
                "post_scores": [round(h.score or -1, 4) for h in post[:3]],
            }

            # MDQ-2 观察项：store_vectors 索引类型（pg_indexes 目录直读，参数绑定）
            cur = await conn.execute(
                "SELECT indexdef FROM pg_indexes WHERE tablename = %s AND indexname = %s",
                ("store_vectors", "store_vectors_embedding_idx"),
            )
            row = await cur.fetchone()
            out["mdq2_vector_index"] = row["indexdef"] if row else "NO ANN INDEX"
            cur2 = await conn.execute(
                "SELECT DISTINCT field_name FROM store_vectors LIMIT 5"
            )
            out["store_vectors_field_names"] = [
                r["field_name"] for r in await cur2.fetchall()
            ]
        finally:
            await conn.close()
    finally:
        await emb.aclose()
    return out


# ---- 探针② 装配验证（ADR-M1/M3） ----

LG_TABLES = (
    "checkpoints", "checkpoint_blobs", "checkpoint_writes",
    "checkpoint_migrations", "store", "store_vectors",
)


async def probe2_assembly(env: dict[str, str]) -> dict[str, Any]:
    """asetup() 幂等 ×2 / schema 归属与 search_path 控制 / checkpoint 读写回 / put-get。"""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.store.postgres import AsyncPostgresStore
    from langgraph.store.postgres.base import PostgresIndexConfig

    out: dict[str, Any] = {}
    conn_pub: psycopg.AsyncConnection[DictRow] = await psycopg.AsyncConnection.connect(
        dbname=PROBE_DB,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,  # type: ignore[arg-type] —— psycopg 3.3.9 签名标注滞后（dict_row=官方库配套形态）
        **conn_kwargs(env),
    )
    try:
        # —— (a) 缺省 search_path：表落 public（对照面）——
        saver_pub = AsyncPostgresSaver(conn_pub)
        t0 = time.perf_counter()
        await saver_pub.setup()
        out["saver_setup_run1_public_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        t0 = time.perf_counter()
        await saver_pub.setup()
        out["saver_setup_run2_public_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        store_pub = AsyncPostgresStore(conn_pub)
        t0 = time.perf_counter()
        await store_pub.setup()
        out["store_setup_run1_public_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        t0 = time.perf_counter()
        await store_pub.setup()
        out["store_setup_run2_public_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        cur = await conn_pub.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = %s AND table_name = ANY(%s) ORDER BY table_name",
            ("public", list(LG_TABLES)),
        )
        out["public_tables_after"] = sorted(
            r["table_name"] for r in await cur.fetchall()
        )
    finally:
        await conn_pub.close()

    # —— (b) options=-c search_path=langgraph（ADR-M1 装配形态）——
    conn_lg: psycopg.AsyncConnection[DictRow] = await psycopg.AsyncConnection.connect(
        dbname=PROBE_DB,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,  # type: ignore[arg-type] —— psycopg 3.3.9 签名标注滞后（dict_row=官方库配套形态）
        options=SEARCH_PATH_OPTION,
        **conn_kwargs(env),
    )
    try:
        with psycopg.connect(dbname=PROBE_DB, autocommit=True, **conn_kwargs(env)) as c0:
            c0.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
        saver_lg = AsyncPostgresSaver(conn_lg)
        t0 = time.perf_counter()
        await saver_lg.setup()
        out["saver_setup_run1_langgraph_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        t0 = time.perf_counter()
        await saver_lg.setup()
        out["saver_setup_run2_langgraph_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        emb = EmbedClient(env)
        try:
            index_lg: PostgresIndexConfig = {
                "dims": EMBED_DIM, "embed": emb.embed, "fields": ["text"],
            }
            store_lg = AsyncPostgresStore(conn_lg, index=index_lg)
            t0 = time.perf_counter()
            await store_lg.setup()
            out["store_setup_run1_langgraph_ms"] = round(
                (time.perf_counter() - t0) * 1000, 1
            )
            t0 = time.perf_counter()
            await store_lg.setup()
            out["store_setup_run2_langgraph_ms"] = round(
                (time.perf_counter() - t0) * 1000, 1
            )
        finally:
            await emb.aclose()

        # schema 归属实证：六表各自落在哪个 schema（目录直读，参数绑定）
        cur = await conn_lg.execute(
            "SELECT table_name, table_schema FROM information_schema.tables "
            "WHERE table_name = ANY(%s) ORDER BY table_schema, table_name",
            (list(LG_TABLES),),
        )
        mapping: dict[str, list[str]] = {}
        for r in await cur.fetchall():
            mapping.setdefault(r["table_name"], []).append(r["table_schema"])
        out["table_schema_map"] = mapping

        # checkpointer 读写回：thread_id 写 checkpoint → aget 读回比对 id
        # （config 需含 checkpoint_ns=""——库实现必读键）
        thread_id = str(uuid.uuid4())
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        checkpoint = {
            "v": 4, "id": str(uuid.uuid4()), "ts": "2026-12-03T00:00:00+00:00",
            "channel_values": {"messages": [{"type": "human", "content": "探针消息"}]},
            "channel_versions": {"messages": "1"},
            "versions_seen": {},
        }
        await saver_lg.aput(
            config,  # type: ignore[arg-type] —— 探针刻意合成极简形态（真形由库内部消费面兜底）
            checkpoint,  # type: ignore[arg-type] —— 同上
            {"source": "input", "step": 1, "writes": {}, "parents": {}},  # type: ignore[arg-type] —— 探针刻意合成极简形态（CheckpointMetadata 合成面）
            {"messages": "1"},
        )
        got = await saver_lg.aget(config)  # type: ignore[arg-type] —— 同上

        out["checkpoint_roundtrip"] = {
            "thread_id": thread_id,
            "written_id": checkpoint["id"],
            "read_back_id": got["id"] if got else None,
            "match": bool(got and got["id"] == checkpoint["id"]),
            "channel_messages_len": len(
                (got or {}).get("channel_values", {}).get("messages", [])
            ),
        }

        # store put/get 基本面（profile 文档形态）
        value = {
            "kind": "profile", "markdown": "",
            "updated_at": "2026-12-03T00:00:00+00:00",
        }
        await store_lg.aput(NS_PROFILE, "main", value)
        item = await store_lg.aget(NS_PROFILE, "main")
        out["store_put_get"] = {
            "key": "main",
            "value_match": bool(item and dict(item.value) == value),
            "created_at_present": bool(item and item.created_at is not None),
        }
    finally:
        await conn_lg.close()
    return out


# ---- 探针③ 注入时延微基线（语料与查询集） ----

PROBE3_CORPUS = [
    ("用户的主力前端技术栈是 Vue3 + TypeScript", "fact"),
    ("回答使用中文，代码注释用英文", "style"),
    ("用户偏好官方文档站点作为技术信息来源", "source"),
    ("用户所在时区为 UTC+8，偏好按北京时间表述时间", "region"),
    ("用户对摄影和胶片相机有浓厚兴趣", "interest"),
    ("用户的部署环境是 macOS + Docker Desktop", "fact"),
    ("用户偏好简洁直接的回答风格，不需要客套铺垫", "style"),
    ("用户常用的包管理器是 pnpm 和 uv", "fact"),
    ("用户订阅了三本摄影杂志并定期投稿", "interest"),
    ("用户的公司团队规模约二十人，使用飞书协作", "fact"),
    ("用户习惯把会议安排在上午十点到十二点", "fact"),
    ("用户偏好 PostgreSQL 而不是 MySQL 作为数据库选型", "fact"),
    ("用户对菜谱类内容不感兴趣，请勿主动推荐", "interest"),
    ("用户的笔记本是 MacBook Pro 14 英寸 M3", "fact"),
    ("用户希望错误信息里包含排查步骤而不是只给结论", "style"),
    ("用户经常在通勤地铁上用手机浏览问答", "fact"),
    ("用户信任 Rust 社区的性能基准测试报告", "source"),
    ("用户的主页语言设置为简体中文", "language"),
    ("用户对中国大陆的互联网产品生态比较熟悉", "region"),
    ("用户喜欢在答案里看到可运行的代码示例", "style"),
    ("用户曾经用 FastAPI 写过生产级服务", "fact"),
    ("用户讨厌被推荐需要付费订阅的服务", "interest"),
    ("用户每周会整理一次自己的读书笔记", "interest"),
    ("用户对无障碍访问和键盘导航很在意", "style"),
    ("用户的备用邮箱只用于接收系统通知", "fact"),
    ("用户偏好深色主题的界面", "style"),
    ("用户在杭州生活了八年，熟悉本地生活服务", "region"),
    ("用户学习过一段时间的日语，水平大约 N3", "fact"),
    ("用户收集机械键盘，最喜欢红轴手感", "interest"),
    ("用户希望图表默认使用表格而非图片呈现数据", "style"),
    ("用户的技术阅读以中文为主，英文原文偶尔查阅", "language"),
    ("用户对开源许可证的兼容性问题很敏感", "fact"),
    ("用户习惯用快捷键操作，少用鼠标点击", "style"),
    ("用户家里的路由器刷了 OpenWrt 固件", "fact"),
    ("用户关注气候变化对农业的影响类研究", "interest"),
    ("用户要求引用来源必须给出可点击链接", "style"),
    ("用户在公司负责一个小型的内部工具团队", "fact"),
    ("用户喜欢喝手冲咖啡，偏酸口感", "interest"),
    ("用户的生活作息规律，晚上十一点前休息", "fact"),
    ("用户对 Windows 系统的使用经验较少", "fact"),
    ("用户希望长答案有目录可以快速跳转", "style"),
    ("用户的手机操作系统是 iOS 最新大版本", "fact"),
    ("用户支持国产开源项目，愿意优先尝试", "interest"),
    ("用户对金融投资类话题保持谨慎，偏好保守建议", "interest"),
    ("用户存储照片用 NAS 本地备份而不是云盘", "fact"),
    ("用户偏好看图说话式的讲解，配合示意图", "style"),
    ("用户所在城市夏季湿热，关心除湿类家电", "region"),
    ("用户经常查阅 Python 异步编程相关资料", "interest"),
    ("用户对 UI 设计规范有基本的了解", "fact"),
    ("用户要求对话历史超过六轮后仍保持话题连贯", "fact"),
]

PROBE3_QUERIES = [
    "他平时用什么框架写前端",
    "回答语言有什么讲究",
    "信息来源方面有什么偏好",
    "他在哪个时区",
    "有什么业余爱好",
    "开发环境是什么样的",
    "用什么工具管理依赖",
    "对摄影投入了多少",
    "公司团队怎么协作",
    "会议一般什么时候开",
    "数据库选型倾向",
    "对美食内容的态度",
    "用什么电脑",
    "希望报错信息长什么样",
    "平时怎么使用这个产品",
    "信任什么样的技术评测",
    "界面语言设置",
    "对中国互联网熟悉程度",
    "想不想看代码示例",
    "长答案要不要目录",
]


def pctl(sorted_vals: list[float], q: float) -> float:
    """最近秩百分位（ceil 索引）——20 样本下 P95=第 19 位。"""
    n = len(sorted_vals)
    return sorted_vals[max(0, math.ceil(q * n) - 1)]


async def probe3_latency(env: dict[str, str]) -> dict[str, Any]:
    """注入时延微基线：embedding 单次 / asearch 整体（内含嵌入+检索）分开计。"""
    from langgraph.store.postgres import AsyncPostgresStore
    from langgraph.store.postgres.base import PostgresIndexConfig

    emb = EmbedClient(env)
    out: dict[str, Any] = {}
    try:
        conn: psycopg.AsyncConnection[DictRow] = await psycopg.AsyncConnection.connect(
            dbname=PROBE_DB,
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,  # type: ignore[arg-type] —— psycopg 3.3.9 签名标注滞后（dict_row=官方库配套形态）
            **conn_kwargs(env),
        )
        try:
            index_lat: PostgresIndexConfig = {
                "dims": EMBED_DIM, "embed": emb.embed, "fields": ["text"],
            }
            store = AsyncPostgresStore(conn, index=index_lat)
            await store.setup()

            stale = await store.asearch(NS_LAT, limit=1000)
            for item in stale:
                await store.adelete(NS_LAT, item.key)

            # 50 条写入（库内部按批窗调用 embed）
            t0 = time.perf_counter()
            for text, category in PROBE3_CORPUS:
                await store.aput(NS_LAT, str(uuid.uuid4()), {
                    "text": text, "category": category, "validity": "current",
                    "origin": "explicit", "confidence": 1.0, "importance": 0.9,
                })
            out["write_50_items_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            out["embed_http_calls_total"] = emb.calls

            # 预热（连接池/网关首包不经计时面）
            await emb.embed(["预热查询"])
            await store.asearch(NS_LAT, query="预热",
                                filter={"validity": "current"}, limit=5)

            embed_ms: list[float] = []
            search_ms: list[float] = []
            for q in PROBE3_QUERIES:
                t0 = time.perf_counter()
                await emb.embed([q])
                embed_ms.append((time.perf_counter() - t0) * 1000)

                t0 = time.perf_counter()
                await store.asearch(
                    NS_LAT, query=q, filter={"validity": "current"}, limit=5,
                )
                search_ms.append((time.perf_counter() - t0) * 1000)

            embed_ms.sort()
            search_ms.sort()
            out["embed_ms"] = {"p50": round(pctl(embed_ms, 0.50), 1),
                               "p95": round(pctl(embed_ms, 0.95), 1),
                               "max": round(embed_ms[-1], 1), "n": len(embed_ms)}
            out["asearch_ms"] = {"p50": round(pctl(search_ms, 0.50), 1),
                                 "p95": round(pctl(search_ms, 0.95), 1),
                                 "max": round(search_ms[-1], 1), "n": len(search_ms)}
            out["asearch_minus_embed_mean_ms"] = round(
                sum(s - e for s, e in zip(search_ms, embed_ms)) / len(search_ms), 1
            )
        finally:
            await conn.close()
    finally:
        await emb.aclose()
    return out


# ---- 主流程 ----


async def main() -> int:
    env = load_env()
    print("[ENV] probe db={} | alias={} dims={} | creds loaded, values never printed"
          .format(PROBE_DB, EMBED_MODEL, EMBED_DIM))
    ensure_probe_db(env)
    try:
        ensure_vector_ext(env)
    except Exception as exc:  # 权限不足时 setup() 内 DO 块会再试；此处只记
        print("[SETUP] pre-create vector extension skipped: {}".format(
            type(exc).__name__))

    blockers: list[str] = []
    results: dict[str, Any] = {}

    for label, fn in (
        ("PROBE-1 MDQ-1 semantic", probe1_semantic),
        ("PROBE-2 assembly", probe2_assembly),
        ("PROBE-3 latency", probe3_latency),
    ):
        print("\n===== {} =====".format(label))
        t0 = time.perf_counter()
        try:
            r = await fn(env)
            results[label] = r
            print("[{}] OK in {:.1f}s".format(label, time.perf_counter() - t0))
            print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
        except Exception as exc:
            blockers.append("{}: {}: {}".format(label, type(exc).__name__, exc))
            print("[{}] BLOCKED: {}: {}".format(label, type(exc).__name__, exc))

    print("\n===== SUMMARY =====")
    for label in results:
        print("  {}: OK".format(label))
    for b in blockers:
        print("  BLOCKER: {}".format(b))
    return 2 if blockers else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

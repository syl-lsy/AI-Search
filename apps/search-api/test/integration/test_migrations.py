"""integration 层：迁移链（0001_m1_core → 0008_m1_turn_scheduler → 0009_m1_turn_followups
→ 0010_m2_turn_feedback → 0011_m2_thread_mgmt → 0012_m2_deep → 0013_m3_kb
→ 0014_b22_hitl_gate → 0015_b22_turn_query_type → 0016_decision_divergence_samples
→ 0017_m4_eval → 0018_m4_turn_images → 0019_m5_memory → 0020_kb_rerank_score
→ 0021_kb_literal_trgm → 0022_m6_memory_p1 → 0023_kb_images → 0024_memory_job_fk_cascade
→ 0025_m7_filegen → 0026_travel_domain_cards → 0027_travel_intakes →
0028_user_preferences）真库验证（requires_db；跑在 .env.test 测试库）。

链路：upgrade head → 断言核心表 + alembic_version=head(0028) + vector/pg_trgm 扩展；
downgrade base → 断言表与 alembic_version 清除、vector 扩展保留（0001 契约：downgrade
不删 extension）；再 upgrade head → 全链可重复；末尾 `alembic check` 零漂移
（迁移产物 == ORM metadata，即 autogenerate 闭环的运行时验证）。

0008（REQ-042）专段：turns.cancel_reason 增列 + idx_turns_running 部分索引条件
重建（扩 queued）的 upgrade→downgrade→upgrade 三段逐段断言（列存在性/类型/可空/
无默认 + 索引 WHERE 条件按 pg_indexes 实文核对，PG 对 IN 有规范化改写，断言取
字面值出现性而非完整 DDL 文本）。

0009/0010（REQ-046/REQ-057，v1.9/v1.13 契约）专段：turns.followups jsonb 增列 +
turn_feedback 表（UNIQUE(turn_id) 索引、FK CASCADE）的 upgrade→downgrade→upgrade
逐段断言。

0011（v1.14 契约，REQ-058~060，B10）专段：threads 三增列（pinned NOT NULL DEFAULT
false / read_at / archived_at）+ **存量行 read_at 回填 created_at** 的
upgrade→downgrade→upgrade 逐段断言（回填必须在 0010 态的存量行上验证——先降级造行
再升级）。零新索引断言（§1.2 v1.14 取舍注）。

0012（M2 deep 底座：契约逻辑名 0002_m2_deep → 实际编号 0012——迁移链实际为
0001→0008→…→0011，与 §4 迁移表逻辑名编号错位，交付说明留映射）专段：
snapshots 表（§1.6：url_hash char(64)、唯一键 uq_snapshots_turn_url (turn_id,url_hash)、
idx_snapshots_thread、turn_id FK CASCADE、content_type 默认 'text/markdown'、
fetched_at 无服务端默认）+ artifacts 表（§1.9：thread_id FK CASCADE / turn_id 可空
FK 无动作 / idx_artifacts_thread (thread_id, created_at DESC)）+ sources.snapshot_id
增列（§1.5 M2：可空 FK→snapshots.id 无动作）的 upgrade→downgrade→upgrade 逐段断言
（列事实 information_schema / 索引 pg_indexes / FK 级联 pg_constraint.confdeltype：
'c'=CASCADE 'a'=NO ACTION）。

0013（M3 KB 底座：契约逻辑名 0003_m3_kb → 实际编号 0013——data-model.md §4 v1.19
注钉定，迁移链实际为 0001→0008→…→0012，迁移 docstring 内写映射注）专段：
kb_documents 表（§1.7：17 列含 catalog_ids/catalog_path 增列、status varchar(12)
六态无 CHECK、parse_meta default '{}'、零 FK）+ kb_chunks 表（§1.8：embedding
vector(1024) 定型【vector_dims 行为断言 + 1023 维写入被拒】、kb_doc_id FK CASCADE
【删除级联行为断言——REQ-022】、uq_kb_chunks_doc_idx、HNSW m=16/ef_construction=64
vector_cosine_ops）+ kb_import_jobs 表（§1.17 基线形态 13 列：四态 default 'pending'
不设 canceled、progress/failures jsonb 默认、started_at/finished_at 可空、零自定义
索引）+ sources.kb_doc_id/kb_chunk_ids 增列（§1.5 M3：uuid/jsonb 均可空、无 FK）
的 upgrade→downgrade→upgrade 逐段断言。

默认用户 seed 断言（0001 已落地——2026-11-07 评审解锁，经 app/db/seed.py 的 ORM
形态，见迁移文件 docstring）：upgrade 后 users 恰一行且 id/name == 配置值；
链路用例末段补 seed 在全新 users 表上的再建断言（downgrade→upgrade 循环幂等）。

alembic 经 conftest 的 alembic fixture 子进程运行（.env.test DB_ 变量已注入环境；
密码脱敏后进断言信息）。缺 .env.test/测试库不可达时整模块 skip（conftest 口径）。
"""

import uuid
from pathlib import Path

import psycopg2
import pytest
from psycopg2 import connect  # 断言面连接（conftest 管理面已建库）

from app.core.config import common_settings

#: 0027_travel_intakes 物理迁移文件在位性（travel 批次 5 双工单——钉定书
#: travel-b5-interface-sheet-20270101.md §二.1/§三.3：0027 归双门链路工单 T5-A、
#: 0028 归 REST 面工单 T5-B，同批交付；0028_user_preferences down_revision='0027'
#: ——0027 文件缺位时本链 upgrade head 不可达，整模块 skip 留痕〔凭证缺失按需
#: skip 先例〕，T5-A 交付后自动启用；skip 非伪造通过——中间态如实登记）。
_MIGRATIONS_VERSIONS_DIR = (
    Path(__file__).resolve().parents[2] / "migrations" / "versions"
)
_MISSING_0027 = not (_MIGRATIONS_VERSIONS_DIR / "0027_travel_intakes.py").exists()

pytestmark = [
    pytest.mark.requires_db,
    pytest.mark.skipif(
        _MISSING_0027,
        reason="0027_travel_intakes（双门链路工单 T5-A）尚未交付——upgrade head "
        "不可达，三源对齐后自动启用（钉定书 §3.3 同批交付兜底；skip 留痕）",
    ),
]

#: 测试库应有的 public 表全集（M1 五表 + §1.16 turn_feedback + §1.6/§1.9 M2 deep 底座
#: + §1.7/§1.8/§1.17 M3 KB 底座 + §1.20 turn_approvals B22 + §1.21
#: decision_divergence_samples + §1.10/§1.11 eval_runs/eval_items M4 评测底座
#: + §4.1~4.4 记忆辅助四表 memory-data-model.md v1.6，0019_m5_memory 落地
#: + travel 批次 5：§1.24 turn_intakes〔0027——T5-A 双门链路工单；表名进全集=链尾
#: 随批同步义务，0027 专段断言归 T5-A〕、§1.25 user_preferences〔0028——T5-B
#: REST 面工单〕）
CORE_TABLES = (
    "users",
    "threads",
    "turns",
    "turn_events",
    "sources",
    "turn_feedback",
    "snapshots",
    "artifacts",
    "kb_documents",
    "kb_chunks",
    "kb_import_jobs",
    "kb_images",
    "turn_approvals",
    "decision_divergence_samples",
    "eval_runs",
    "eval_items",
    "user_memory_settings",
    "memory_extraction_jobs",
    "memory_events",
    "memory_archive",
    "turn_intakes",
    "user_preferences",
)

#: 链尾 revision（data-model.md §4 迁移表：0013 m3_kb → 0014 b22_hitl_gate →
#: 0015 b22_turn_query_type → 0016 decision_divergence_samples → 0017 m4_eval
#: → 0018 m4_turn_images → 0019 m5_memory → 0020 kb_rerank_score →
#: 0021 kb_literal_trgm → 0022 m6_memory_p1 → 0023 kb_images——契约逻辑名占位沿
#: 0002/0003 先例：0005_m5_memory 为 memory-data-model.md §8 迁移表逻辑名占位，0019
#: 为其实建（M5 批次 1 MB1 落地补链；实施前 make db-current 核实链头，契约 §8 注；
#: 0004_m4_eval_sandbox 为 §4 迁移表逻辑名占位，0017 为其实建——M4 批次 2 s0；
#: 00XX_kb_rerank_score 为 data-model.md §4 逻辑名占位，0020 为其实建——REQ-071；
#: 0021 非契约面〔索引不进 data-model〕，批 1.5 ARCH §10 R49 治本迁移实测实建；
#: 0022=m6_memory_p1 实建〔M6 线并行落盘〕；0023=契约逻辑名 0022_kb_images 的实建
#: 〔KB 图片管线批 2，data-model v1.35 钉正〕；0024=memory_extraction_jobs.thread_id
#: FK 补 ON DELETE CASCADE〔删线程 500 缺陷修复，memory-data-model v1.9 钉正〕；
#: 0025=artifacts.content_type varchar(64)→varchar(120)〔M7 file_gen OQ-70〕+
#: artifacts.turn_id FK NO ACTION→CASCADE〔删线程先删 turns 撞 FK 预存缺陷治本，
#: plan-m7-filegen-20261223.md 批次 2 单元①〕；
#: 0026=turns.travel_domain_cards jsonb 单列〔travel 批次 4——钉定书 §一 OQ-16 定案：
#: 域卡独立列，nullable 无 default 零回填零索引；迁移逻辑名 0026_travel_domain_cards〕；
#: 0027=turn_intakes 建表〔travel 批次 5——契约逻辑名 0026_travel_intakes 物理顺延
#: 0027（批次 4 实占物理 0026），down_revision='0026'；归双门链路工单 T5-A，专段断言
#: 归该工单〕；0028=user_preferences 建表〔同批——契约逻辑名 0027_user_preferences
#: 物理顺延 0028，down_revision='0027'；归 REST 面工单 T5-B；钉定书 §二.1 定案〕）
CHAIN_HEAD = "0028"


def _connect(info):
    return connect(
        host=info.host,
        port=int(info.port),
        user=info.user,
        password=info.password,
        dbname=info.name,
        connect_timeout=5,
    )


def _public_tables(cursor) -> set[str]:
    cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {row[0] for row in cursor.fetchall()}


def _extensions(cursor) -> set[str]:
    cursor.execute("SELECT extname FROM pg_extension")
    return {row[0] for row in cursor.fetchall()}


def _turns_cancel_reason(cursor) -> list[tuple]:
    """cancel_reason 列事实（data_type/长度/可空/默认）；information_schema 参数化查询。"""
    cursor.execute(
        "SELECT data_type, character_maximum_length, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        ("turns", "cancel_reason"),
    )
    return cursor.fetchall()


def _turns_running_indexdef(cursor) -> str:
    """idx_turns_running 实际 DDL（pg_get_indexdef 口径；PG 规范化后的 WHERE 文本）。"""
    cursor.execute(
        "SELECT indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND indexname = %s",
        ("idx_turns_running",),
    )
    rows = cursor.fetchall()
    assert len(rows) == 1, f"idx_turns_running 应恰一个，得到 {len(rows)}"
    return rows[0][0]


def test_chain_upgrade_downgrade_upgrade(alembic, test_db, db_truncate):
    """upgrade → downgrade base → 再 upgrade 全成功；seed/扩展/版本表逐段断言。"""
    # ── upgrade head ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        tables = _public_tables(cursor)
        assert set(CORE_TABLES) <= tables
        assert "alembic_version" in tables
        assert "vector" in _extensions(cursor)

        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]

    # ── downgrade base ──
    alembic(["downgrade", "base"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        tables = _public_tables(cursor)
        assert set(CORE_TABLES).isdisjoint(tables)
        # alembic 固有行为：downgrade base 清空版本行、不删 alembic_version 表
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == []
        assert "vector" in _extensions(cursor)  # 扩展保留（契约：downgrade 不删 extension）

    # ── 再 upgrade head：全链可重复 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        tables = _public_tables(cursor)
        assert set(CORE_TABLES) <= tables
        assert "alembic_version" in tables
        # seed 在全新 users 表上再建（downgrade 清表 → upgrade 重新 seed，§1.1）
        cursor.execute("SELECT id::text, name FROM users")
        assert cursor.fetchall() == [
            (common_settings.default_user_id, common_settings.default_user_name)
        ]

    # 零漂移：迁移产物 == ORM metadata（autogenerate 闭环的运行时验证）
    alembic(["check"])


def test_0001_default_user_seed(alembic, test_db, db_truncate):
    """默认用户 seed：upgrade 后 users 恰一行且 id/name == 配置值（§1.1/§4）。

    先 downgrade base 再 upgrade head：seed 仅随 0001 执行落行——测试库常驻
    head 态时 upgrade 为幂等 no-op、不触发 seed，无从断言；downgrade→upgrade
    后恰一行（不因重复执行累积多行）即幂等性的真库实证。
    """
    alembic(["downgrade", "base"])
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT id::text, name FROM users")
        rows = cursor.fetchall()
    assert rows == [
        (common_settings.default_user_id, common_settings.default_user_name)
    ]


def test_0008_turn_scheduler_upgrade_downgrade_upgrade(alembic, test_db, db_truncate):
    """0008（REQ-042）三段真库验证：upgrade→downgrade→upgrade 逐段断言。

    cancel_reason 增列（varchar(16) nullable 无默认）与 idx_turns_running 部分索引
    条件重建（扩 queued）在每个段位的真库事实：information_schema / pg_indexes
    参数化查询；PG 对 WHERE IN 有规范化改写（= ANY(ARRAY[...]) 等），索引断言取
    字面值出现性而非完整 DDL 文本（'queued' 出现/不出现 + 'pending'/'running' 恒在）。
    """
    # 起点锚到 0001（head 幂等升至链尾后回退，起点与执行顺序解耦）
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0001"])

    # ── 段 1：upgrade 0001→0008（cancel_reason + 索引扩 queued 落地）──
    alembic(["upgrade", "0008"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0008",)]
        assert _turns_cancel_reason(cursor) == [("character varying", 16, "YES", None)]
        indexdef = _turns_running_indexdef(cursor)
        assert "'queued'" in indexdef and "'pending'" in indexdef and "'running'" in indexdef

    # ── 段 2：downgrade 0008→0001（列删除、索引还原 pending/running——全量可逆）──
    alembic(["downgrade", "0001"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0001",)]
        assert _turns_cancel_reason(cursor) == []
        indexdef = _turns_running_indexdef(cursor)
        assert "'queued'" not in indexdef
        assert "'pending'" in indexdef and "'running'" in indexdef

    # ── 段 3：再 upgrade 0001→0008（可重复）+ 零漂移 ──
    alembic(["upgrade", "0008"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0008",)]
        assert _turns_cancel_reason(cursor) == [("character varying", 16, "YES", None)]
        assert "'queued'" in _turns_running_indexdef(cursor)

    # 迁移产物 == ORM metadata（含 0008 列与索引形态）：0008 非链尾，先升至 head
    # （0009/0010 为纯增量，不触本段断言面）
    alembic(["upgrade", "head"])
    alembic(["check"])


def _turns_followups(cursor) -> list[tuple]:
    """followups 列事实（data_type/可空/默认）；information_schema 参数化查询。"""
    cursor.execute(
        "SELECT data_type, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        ("turns", "followups"),
    )
    return cursor.fetchall()


def _turn_feedback_indexdef(cursor) -> str:
    """uq_turn_feedback_turn 实际 DDL（唯一索引 + 列 turn_id）。"""
    cursor.execute(
        "SELECT indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND indexname = %s",
        ("uq_turn_feedback_turn",),
    )
    rows = cursor.fetchall()
    assert len(rows) == 1, f"uq_turn_feedback_turn 应恰一个，得到 {len(rows)}"
    return rows[0][0]


def test_0009_0010_followups_and_feedback_upgrade_downgrade_upgrade(
    alembic, test_db, db_truncate
) -> None:
    """0009（turns.followups）+ 0010（turn_feedback）三段真库验证（REQ-046/REQ-057）。

    段 1：0008→0010 增列 + 建表/唯一索引落地；段 2：downgrade 到 0008 全量可逆
    （列与表/索引一并消失）；段 3：再 upgrade head 可重复 + `alembic check` 零漂移。
    """
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0008"])

    # ── 段 1：upgrade 0008→0010 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]
        # 0009：nullable jsonb、无默认
        assert _turns_followups(cursor) == [("jsonb", "YES", None)]
        # 0010：表 + UNIQUE(turn_id) 索引
        assert "turn_feedback" in _public_tables(cursor)
        indexdef = _turn_feedback_indexdef(cursor)
        assert "UNIQUE INDEX" in indexdef.upper() and "(turn_id)" in indexdef

    # ── 段 2：downgrade 0010→0008（列/表/索引全量可逆）──
    alembic(["downgrade", "0008"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0008",)]
        assert _turns_followups(cursor) == []
        assert "turn_feedback" not in _public_tables(cursor)

    # ── 段 3：再 upgrade head（可重复）+ 零漂移 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _turns_followups(cursor) == [("jsonb", "YES", None)]
        assert "turn_feedback" in _public_tables(cursor)
    alembic(["check"])


def test_turn_feedback_fk_cascade(alembic, test_db, db_truncate) -> None:
    """FK 定义含 ON DELETE CASCADE（data-model §1.16：线程删除经 turns 级联）。"""
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT confdeltype FROM pg_constraint "
            "WHERE conrelid = 'turn_feedback'::regclass AND contype = 'f'"
        )
        assert cursor.fetchall() == [("c",)]  # 'c' = CASCADE


# ---- 0011（v1.14，REQ-058~060/B10）：threads 三增列 + read_at 存量回填 ----


def _threads_mgmt_columns(cursor) -> list[tuple]:
    """threads 三增列事实（列名/类型/可空/默认），按 DDL 顺序返回。"""
    cursor.execute(
        "SELECT column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'threads' "
        "AND column_name IN ('pinned', 'read_at', 'archived_at') "
        "ORDER BY ordinal_position"
    )
    return cursor.fetchall()


def _insert_legacy_thread(info, *, title: str) -> uuid.UUID:
    """在 0010 态（无三列）造存量线程行：用于验证 0011 的 read_at 回填。"""
    thread_id = uuid.uuid4()
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO users (id, name) VALUES (%s, %s) "
                "ON CONFLICT (id) DO NOTHING",
                (
                    common_settings.default_user_id,
                    common_settings.default_user_name,
                ),
            )
            cursor.execute(
                "INSERT INTO threads (id, user_id, title, created_at, updated_at) "
                "VALUES (%s, %s, %s, now() - interval '2 days', now())",
                (str(thread_id), common_settings.default_user_id, title),
            )
        conn.commit()
    finally:
        conn.close()
    return thread_id


def test_0011_thread_mgmt_upgrade_downgrade_upgrade(alembic, test_db, db_truncate) -> None:
    """0011 三段真库验证（B-1）：升级增列 + 存量回填 → 降级三列移除 → 再升级可重复。

    回填断言必须在 0010 态的存量行上做（全新表无行 → 回填无从验证），故段 1 前先
    降级到 0010 并插入一行，再升级 head。
    """
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0010"])

    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _threads_mgmt_columns(cursor) == []  # 0010 态无三列
    legacy_id = _insert_legacy_thread(test_db, title="存量线程（升级前创建）")

    # ── 段 1：upgrade 0010→0011（三增列 + 存量回填）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]
        assert _threads_mgmt_columns(cursor) == [
            ("pinned", "boolean", "NO", "false"),  # NOT NULL DEFAULT false（§1.2）
            ("read_at", "timestamp with time zone", "YES", None),
            ("archived_at", "timestamp with time zone", "YES", None),
        ]
        cursor.execute(
            "SELECT pinned, read_at = created_at, archived_at "
            "FROM threads WHERE id = %s",
            (str(legacy_id),),
        )
        assert cursor.fetchall() == [(False, True, None)]  # 存量全部视为已读
        # 零新索引（§1.2 v1.14 取舍注）
        cursor.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'threads' "
            "AND indexname <> 'threads_pkey'"
        )
        assert {row[0] for row in cursor.fetchall()} == {"idx_threads_user_updated"}

    # ── 段 2：downgrade 0011→0010（drop 三列；read_at 数据丢失属回退语义）──
    alembic(["downgrade", "0010"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0010",)]
        assert _threads_mgmt_columns(cursor) == []
        cursor.execute("SELECT count(*) FROM threads WHERE id = %s", (str(legacy_id),))
        assert cursor.fetchone() == (1,)  # 降级只 drop 列，不动行
        # 回 0010 后存量行仍在（read_at 状态随列一起消失——schema 回退可接受语义）
        cursor.execute("SELECT title FROM threads WHERE id = %s", (str(legacy_id),))
        assert cursor.fetchone() == ("存量线程（升级前创建）",)

    # ── 段 3：再 upgrade head（可重复）+ 零漂移（ORM metadata 对齐）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert len(_threads_mgmt_columns(cursor)) == 3
        # 再升级时该行已存在 → 回填按 NULL 条件跳过（幂等）且 pinned 恢复 default
        cursor.execute(
            "SELECT pinned, read_at = created_at FROM threads WHERE id = %s",
            (str(legacy_id),),
        )
        assert cursor.fetchall() == [(False, True)]
    alembic(["check"])


# ---- 0012（M2 deep 底座，契约逻辑名 0002_m2_deep → 实际 0012）：
#      snapshots / artifacts 两表 + sources.snapshot_id 增列 ----


def _table_columns(cursor, table: str) -> list[tuple]:
    """整表列事实（列名/类型/长度/可空/默认），按 DDL 顺序返回。"""
    cursor.execute(
        "SELECT column_name, data_type, character_maximum_length, is_nullable, "
        "column_default FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s "
        "ORDER BY ordinal_position",
        (table,),
    )
    return cursor.fetchall()


def _sources_snapshot_id(cursor) -> list[tuple]:
    cursor.execute(
        "SELECT data_type, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'sources' "
        "AND column_name = 'snapshot_id'"
    )
    return cursor.fetchall()


def _indexdef(cursor, indexname: str) -> str:
    cursor.execute(
        "SELECT indexdef FROM pg_indexes "
        "WHERE schemaname = 'public' AND indexname = %s",
        (indexname,),
    )
    rows = cursor.fetchall()
    assert len(rows) == 1, f"{indexname} 应恰一个，得到 {len(rows)}"
    return rows[0][0]


def _fk_delete_types(cursor, table: str) -> list[tuple]:
    """表上全部 FK 的 (被引用表, confdeltype)：'c'=CASCADE、'a'=NO ACTION。"""
    cursor.execute(
        "SELECT confrelid::regclass::text, confdeltype FROM pg_constraint "
        "WHERE conrelid = %s::regclass AND contype = 'f' ORDER BY 1",
        (table,),
    )
    return cursor.fetchall()


def _snapshot_id_fk_delete_type(cursor) -> str:
    """sources.snapshot_id → snapshots FK 的 confdeltype（唯一 FK 指向 snapshots）。"""
    cursor.execute(
        "SELECT confdeltype FROM pg_constraint "
        "WHERE conrelid = 'sources'::regclass AND contype = 'f' "
        "AND confrelid = 'snapshots'::regclass"
    )
    rows = cursor.fetchall()
    assert len(rows) == 1, f"sources→snapshots FK 应恰一个，得到 {len(rows)}"
    return rows[0][0]


def test_0012_snapshots_artifacts_upgrade_downgrade_upgrade(
    alembic, test_db, db_truncate
) -> None:
    """0012 三段真库验证：升级建两表+增列 → 降级全量可逆 → 再升级可重复 + 零漂移。

    降级顺序敏感：sources.snapshot_id FK 引用 snapshots——drop 列必须先于 drop 表
    （否则 NO ACTION 依赖拒删）；本断言即该顺序的真库实证。
    """
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0011"])

    # ── 段 1：upgrade 0011→0012（两表 + 索引 + sources.snapshot_id）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]

        # snapshots（§1.6 契约 SQL 原文逐列）
        assert _table_columns(cursor, "snapshots") == [
            ("id", "uuid", None, "NO", None),
            ("user_id", "uuid", None, "NO", None),
            ("thread_id", "uuid", None, "NO", None),
            ("turn_id", "uuid", None, "NO", None),
            ("url", "text", None, "NO", None),
            ("url_hash", "character", 64, "NO", None),
            ("object_key", "text", None, "NO", None),
            # PG information_schema 对 varchar 默认值带 ::character varying 规范化后缀
            ("content_type", "character varying", 64, "NO", "'text/markdown'::character varying"),
            ("size_bytes", "bigint", None, "NO", None),
            ("fetched_at", "timestamp with time zone", None, "NO", None),
            ("created_at", "timestamp with time zone", None, "NO", "now()"),
        ]
        # 唯一键 (turn_id, url_hash) + 线程索引
        uq = _indexdef(cursor, "uq_snapshots_turn_url")
        assert "UNIQUE INDEX" in uq.upper() and "(turn_id, url_hash)" in uq
        idx_thread = _indexdef(cursor, "idx_snapshots_thread")
        assert "(thread_id)" in idx_thread
        assert _fk_delete_types(cursor, "snapshots") == [("turns", "c")]

        # artifacts（§1.9 契约 SQL 原文逐列；head 态含 0025 增量——content_type 120
        # 〔OQ-70 M7 file_gen〕与 turn_id FK CASCADE〔删线程缺陷治本〕，0012 原态
        # 64/NO ACTION 由 test_0025 段 2 的 downgrade 断言锁底）
        assert _table_columns(cursor, "artifacts") == [
            ("id", "uuid", None, "NO", None),
            ("user_id", "uuid", None, "NO", None),
            ("thread_id", "uuid", None, "NO", None),
            ("turn_id", "uuid", None, "YES", None),
            ("artifact_type", "character varying", 16, "NO", None),
            ("filename", "character varying", 256, "NO", None),
            ("rel_path", "text", None, "NO", None),
            ("size_bytes", "bigint", None, "NO", None),
            ("content_type", "character varying", 120, "NO", None),
            ("created_at", "timestamp with time zone", None, "NO", "now()"),
        ]
        idx_art = _indexdef(cursor, "idx_artifacts_thread")
        assert "(thread_id, created_at DESC)" in idx_art
        # thread_id CASCADE（线程删除链 REQ-024）；turn_id CASCADE（0025 起，
        # 0012 原态 NO ACTION 由 test_0025 段 2 断言锁底）
        assert _fk_delete_types(cursor, "artifacts") == [
            ("threads", "c"),
            ("turns", "c"),
        ]

        # sources.snapshot_id（§1.5 M2 增列）：uuid 可空、无默认、FK 无动作
        assert _sources_snapshot_id(cursor) == [("uuid", "YES", None)]
        assert _snapshot_id_fk_delete_type(cursor) == "a"

    # ── 段 2：downgrade 0012→0011（drop 列先于 drop 表——全量可逆）──
    alembic(["downgrade", "0011"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0011",)]
        tables = _public_tables(cursor)
        assert "snapshots" not in tables and "artifacts" not in tables
        assert _sources_snapshot_id(cursor) == []

    # ── 段 3：再 upgrade head（可重复）+ 零漂移（ORM metadata 对齐）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _sources_snapshot_id(cursor) == [("uuid", "YES", None)]
        assert _table_columns(cursor, "snapshots")[0] == ("id", "uuid", None, "NO", None)
        assert _table_columns(cursor, "artifacts")[0] == ("id", "uuid", None, "NO", None)
    alembic(["check"])


# ---- 0013（M3 KB 底座，契约逻辑名 0003_m3_kb → 实际 0013）：
#      kb_documents / kb_chunks / kb_import_jobs 三表 + sources kb 两列 ----


def _sources_kb_columns(cursor) -> list[tuple]:
    """sources.kb_doc_id/kb_chunk_ids 列事实（列名/类型/可空），按 DDL 顺序返回。"""
    cursor.execute(
        "SELECT column_name, data_type, is_nullable "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'sources' "
        "AND column_name IN ('kb_doc_id', 'kb_chunk_ids') "
        "ORDER BY ordinal_position"
    )
    return cursor.fetchall()


def _insert_kb_doc_with_chunk(info) -> tuple[uuid.UUID, uuid.UUID]:
    """造 kb_documents 行 + 恰 1024 维向量的 kb_chunks 行（行为断言载体）。

    向量在 SQL 服务端构造（`array_fill(0.1::float4, ARRAY[1024])::vector`——
    pgvector ≥0.7 的 real[]→vector cast，服务端 pgvector 0.8.7 实证在位）；
    零客户端拼接、全参数绑定。独立连接自管事务（造行即提交——后续断言连接
    可读）。
    """
    doc_id, chunk_id = uuid.uuid4(), uuid.uuid4()
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO kb_documents (id, user_id, doc_type, title) "
                "VALUES (%s, %s, 'md', '维度断言文档')",
                (str(doc_id), common_settings.default_user_id),
            )
            cursor.execute(
                "INSERT INTO kb_chunks (id, kb_doc_id, user_id, chunk_index, "
                "content, token_count, embedding) "
                "VALUES (%s, %s, %s, 0, '切片正文', 4, "
                "array_fill(0.1::float4, ARRAY[1024])::vector)",
                (str(chunk_id), str(doc_id), common_settings.default_user_id),
            )
        conn.commit()
    finally:
        conn.close()
    return doc_id, chunk_id


def test_0013_kb_tables_upgrade_downgrade_upgrade(
    alembic, test_db, db_truncate
) -> None:
    """0013 三段真库验证：升级建三表 + sources 两列 → 降级全量可逆 → 再升级可重复。

    段 1 附行为断言：embedding vector(1024) 定型（vector_dims=1024、1023 维写入
    被拒——维度变更属破坏性迁移，一期定死 §4 回滚注）+ kb_documents 删除经 FK
    CASCADE 清 kb_chunks（REQ-022 删除语义）。降级顺序敏感：kb_chunks FK 引用
    kb_documents——drop kb_chunks 先于 drop kb_documents；段 2 成功即该顺序的
    真库实证。
    """
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0012"])

    # ── 段 1：upgrade 0012→0013（三表 + HNSW + sources 两列 + 行为断言）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]

        # kb_documents（§1.7 契约 SQL 原文逐列 + :301 增列，按 DDL 顺序 17 列）
        assert _table_columns(cursor, "kb_documents") == [
            ("id", "uuid", None, "NO", None),
            ("user_id", "uuid", None, "NO", None),
            ("doc_type", "character varying", 8, "NO", None),
            ("title", "character varying", 512, "NO", None),
            ("source_url", "text", None, "YES", None),
            ("file_object_key", "text", None, "YES", None),
            ("file_size_bytes", "bigint", None, "YES", None),
            ("content_hash", "character", 64, "YES", None),
            ("status", "character varying", 12, "NO", "'pending'::character varying"),
            ("fail_reason", "text", None, "YES", None),
            ("chunk_count", "integer", None, "NO", "0"),
            ("parse_meta", "jsonb", None, "NO", "'{}'::jsonb"),
            ("created_at", "timestamp with time zone", None, "NO", "now()"),
            ("updated_at", "timestamp with time zone", None, "NO", "now()"),
            ("ready_at", "timestamp with time zone", None, "YES", None),
            ("catalog_ids", "jsonb", None, "YES", None),
            ("catalog_path", "text", None, "YES", None),
        ]
        assert "(user_id, created_at DESC)" in _indexdef(
            cursor, "idx_kb_docs_user_created"
        )
        assert "(user_id, status)" in _indexdef(cursor, "idx_kb_docs_user_status")
        assert _fk_delete_types(cursor, "kb_documents") == []  # 全表零 FK（契约原文）

        # kb_chunks（§1.8 逐列：embedding 为 USER-DEFINED 扩展类型，单独断言）
        cols = _table_columns(cursor, "kb_chunks")
        assert cols[:6] == [
            ("id", "uuid", None, "NO", None),
            ("kb_doc_id", "uuid", None, "NO", None),
            ("user_id", "uuid", None, "NO", None),
            ("chunk_index", "integer", None, "NO", None),
            ("content", "text", None, "NO", None),
            ("token_count", "integer", None, "NO", None),
        ]
        assert cols[7:] == [
            ("meta", "jsonb", None, "NO", "'{}'::jsonb"),
            ("created_at", "timestamp with time zone", None, "NO", "now()"),
        ]
        cursor.execute(
            "SELECT udt_name, is_nullable, column_default "
            "FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'kb_chunks' "
            "AND column_name = 'embedding'"
        )
        assert cursor.fetchall() == [("vector", "NO", None)]

        uq = _indexdef(cursor, "uq_kb_chunks_doc_idx")
        assert "UNIQUE INDEX" in uq.upper() and "(kb_doc_id, chunk_index)" in uq
        assert "(user_id)" in _indexdef(cursor, "idx_kb_chunks_user")
        hnsw = _indexdef(cursor, "idx_kb_chunks_hnsw")
        assert "USING hnsw" in hnsw and "vector_cosine_ops" in hnsw
        assert ("m='16'" in hnsw) or ("m=16" in hnsw)
        assert ("ef_construction='64'" in hnsw) or ("ef_construction=64" in hnsw)
        assert _fk_delete_types(cursor, "kb_chunks") == [("kb_documents", "c")]

        # kb_import_jobs（§1.17 基线形态逐列 13 列）+ 零自定义索引（PK 索引除外）
        assert _table_columns(cursor, "kb_import_jobs") == [
            ("id", "uuid", None, "NO", None),
            ("user_id", "uuid", None, "NO", None),
            (
                "connector",
                "character varying",
                16,
                "NO",
                "'feishu'::character varying",
            ),
            ("trigger", "character varying", 16, "NO", None),
            (
                "status",
                "character varying",
                12,
                "NO",
                "'pending'::character varying",
            ),
            ("cursor", "jsonb", None, "YES", None),
            ("progress", "jsonb", None, "NO", "'{}'::jsonb"),
            ("failures", "jsonb", None, "NO", "'[]'::jsonb"),
            ("stats", "jsonb", None, "YES", None),
            ("started_at", "timestamp with time zone", None, "YES", None),
            ("finished_at", "timestamp with time zone", None, "YES", None),
            ("created_at", "timestamp with time zone", None, "NO", "now()"),
            ("updated_at", "timestamp with time zone", None, "NO", "now()"),
        ]
        cursor.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'kb_import_jobs'"
        )
        assert {row[0] for row in cursor.fetchall()} == {"kb_import_jobs_pkey"}
        assert _fk_delete_types(cursor, "kb_import_jobs") == []

        # sources 增列（§1.5 M3：uuid/jsonb 均可空、无默认、无 FK）
        assert _sources_kb_columns(cursor) == [
            ("kb_doc_id", "uuid", "YES"),
            ("kb_chunk_ids", "jsonb", "YES"),
        ]

        # 行为断言①：vector(1024) 定型（写入 1024 维 → vector_dims=1024）
        doc_id, chunk_id = _insert_kb_doc_with_chunk(test_db)
        cursor.execute(
            "SELECT vector_dims(embedding) FROM kb_chunks WHERE id = %s",
            (str(chunk_id),),
        )
        assert cursor.fetchall() == [(1024,)]

        # 行为断言②：kb_documents 删除经 FK CASCADE 清 kb_chunks（REQ-022）
        cursor.execute("DELETE FROM kb_documents WHERE id = %s", (str(doc_id),))
        cursor.execute(
            "SELECT count(*) FROM kb_chunks WHERE kb_doc_id = %s", (str(doc_id),)
        )
        assert cursor.fetchone() == (0,)

        # 行为断言③（负向）：1023 维写入被 vector(1024) 定型拒绝
        # （InvalidParameterValue=DataError 子类；错误后事务中止 → rollback 恢复；
        # 向量在 SQL 服务端构造——array_fill 实时降维，零客户端拼接）
        doc3 = str(uuid.uuid4())
        cursor.execute(
            "INSERT INTO kb_documents (id, user_id, doc_type, title) "
            "VALUES (%s, %s, 'md', '负向维度断言')",
            (doc3, common_settings.default_user_id),
        )
        with pytest.raises(psycopg2.errors.DataError):
            cursor.execute(
                "INSERT INTO kb_chunks (id, kb_doc_id, user_id, chunk_index, "
                "content, token_count, embedding) "
                "VALUES (%s, %s, %s, 0, 'x', 1, "
                "array_fill(0.1::float4, ARRAY[1023])::vector)",
                (str(uuid.uuid4()), doc3, common_settings.default_user_id),
            )
        conn.rollback()

    # ── 段 2：downgrade 0013→0012（kb_chunks 先于 kb_documents drop——全量可逆）──
    alembic(["downgrade", "0012"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0012",)]
        tables = _public_tables(cursor)
        assert {"kb_documents", "kb_chunks", "kb_import_jobs"}.isdisjoint(tables)
        assert _sources_kb_columns(cursor) == []

    # ── 段 3：再 upgrade head（可重复）+ 零漂移（ORM metadata 对齐——含 Vector
    #    类型经 pgvector ischema_names 反射的比较语义）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _table_columns(cursor, "kb_documents")[0] == ("id", "uuid", None, "NO", None)
        assert _sources_kb_columns(cursor) == [
            ("kb_doc_id", "uuid", "YES"),
            ("kb_chunk_ids", "jsonb", "YES"),
        ]
    alembic(["check"])


# ---- 0014（B22 HITL 审批门，契约逻辑名 0014_b22_hitl_gate → 实际 0014）----


def _approval_columns(cursor) -> list[tuple]:
    """turn_approvals 列事实（information_schema 参数化查询）。"""
    cursor.execute(
        "SELECT column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
        ("turn_approvals",),
    )
    return cursor.fetchall()


def _turn_status_type(cursor) -> tuple[str, int] | None:
    """turns.status 列宽事实（character_maximum_length）。"""
    cursor.execute(
        "SELECT data_type, character_maximum_length FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        ("turns", "status"),
    )
    row = cursor.fetchone()
    return (row[0], row[1]) if row else None


def _turn_events_event_type_type(cursor) -> tuple[str, int] | None:
    """turn_events.event_type 列宽事实。"""
    cursor.execute(
        "SELECT data_type, character_maximum_length FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        ("turn_events", "event_type"),
    )
    row = cursor.fetchone()
    return (row[0], row[1]) if row else None


def test_0014_hitl_gate_upgrade_downgrade_upgrade(alembic, test_db, db_truncate) -> None:
    """0014（B22/REQ-069）三段真库验证（data-model.md §1.20 + §4 0014 行）。

    段 1：0013→0014 建表（13 列 + UNIQUE + 超时部分索引）+ turns.status /
    turn_events.event_type 双列扩宽 varchar(24)；段 2：downgrade 0014→0013 全量
    可逆（表与索引消失、两列回 varchar(12)）；段 3：再 upgrade head 可重复 +
    `alembic check` 零漂移。
    """
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0013"])

    # ── 段 1：upgrade 0013→0014 ──
    alembic(["upgrade", "0014"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0014",)]

        columns = _approval_columns(cursor)
        assert [c[0] for c in columns] == [
            "id",
            "turn_id",
            "status",
            "verdict",
            "hits_summary",
            "previews",
            "gate_payload",
            "choice",
            "note",
            "decided_by",
            "requested_at",
            "expires_at",
            "responded_at",
        ]
        by_name = {c[0]: c for c in columns}
        assert by_name["status"][1] == "character varying"
        assert by_name["status"][3] is not None and "pending" in by_name["status"][3]
        assert by_name["verdict"][2] == "NO"  # verdict NOT NULL
        assert by_name["hits_summary"][3] == "'[]'::jsonb"
        assert by_name["gate_payload"][2] == "YES"  # 可空（no_hit 轮=null）
        assert by_name["responded_at"][2] == "YES"

        # UNIQUE + 超时部分索引
        uq = _indexdef(cursor, "uq_turn_approvals_turn")
        assert "UNIQUE" in uq and "turn_id" in uq
        expiry = _indexdef(cursor, "idx_turn_approvals_expiry")
        assert "status" in expiry and "expires_at" in expiry and "pending" in expiry

        # 双列扩宽 varchar(24)
        assert _turn_status_type(cursor) == ("character varying", 24)
        assert _turn_events_event_type_type(cursor) == ("character varying", 24)

    # ── 段 2：downgrade 0014→0013 全量可逆 ──
    alembic(["downgrade", "0013"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0013",)]
        assert _approval_columns(cursor) == []
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "AND indexname IN (%s, %s)",
            ("uq_turn_approvals_turn", "idx_turn_approvals_expiry"),
        )
        assert cursor.fetchall() == []
        assert _turn_status_type(cursor) == ("character varying", 12)
        assert _turn_events_event_type_type(cursor) == ("character varying", 12)

    # ── 段 3：再 upgrade head 可重复 + 零漂移 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _turn_status_type(cursor) == ("character varying", 24)
        assert _approval_columns(cursor)[0][0] == "id"
    alembic(["check"])


# ---- 0015（B22 落痕，0015_b22_turn_query_type——§1.3 v1.24 turns.query_type）----


def _turn_query_type_column(cursor) -> list[tuple]:
    """turns.query_type 列事实（information_schema 参数化查询）。"""
    cursor.execute(
        "SELECT column_name, data_type, character_maximum_length, is_nullable, "
        "column_default FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        ("turns", "query_type"),
    )
    return list(cursor.fetchall())


def _turn_query_type_indexes(cursor) -> list[tuple]:
    """query_type 相关索引事实（契约：无索引）。"""
    cursor.execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
        "AND tablename = 'turns' AND indexdef LIKE %s",
        ("%query_type%",),
    )
    return list(cursor.fetchall())


def test_0015_turn_query_type_upgrade_downgrade_upgrade(alembic, test_db, db_truncate):
    """0015（turns.query_type，§1.3 v1.24 B22 落痕）三段真库验证。

    段 1：upgrade head（0014→0015）增列 nullable varchar(16) 无默认无索引；段 2：
    downgrade 0015→0014 列消失；段 3：再 upgrade head 可重复 + `alembic check`
    零漂移（模型 query_type 声明与迁移两侧同型——app/db/models/turn.py）。
    """
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]
        # 列形态：varchar(16) nullable 无默认（不回填、无 CHECK）
        assert _turn_query_type_column(cursor) == [
            ("query_type", "character varying", 16, "YES", None)
        ]
        assert _turn_query_type_indexes(cursor) == []  # 契约：无索引

    # ── 段 2：downgrade 0015→0014 全量可逆 ──
    alembic(["downgrade", "0014"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0014",)]
        assert _turn_query_type_column(cursor) == []  # 列消失

    # ── 段 3：再 upgrade head 可重复 + 零漂移 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _turn_query_type_column(cursor) == [
            ("query_type", "character varying", 16, "YES", None)
        ]
    alembic(["check"])


# ---- 0016（decision 分歧样本，0016_decision_divergence_samples——§1.21 v1.26）----


def _decision_divergence_columns(cursor) -> list[tuple]:
    """decision_divergence_samples 列事实（列名/类型/长度/可空/默认），DDL 顺序。"""
    cursor.execute(
        "SELECT column_name, data_type, character_maximum_length, is_nullable, "
        "column_default FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s "
        "ORDER BY ordinal_position",
        ("decision_divergence_samples",),
    )
    return list(cursor.fetchall())


def test_0016_decision_divergence_upgrade_downgrade_upgrade(
    alembic, test_db, db_truncate
) -> None:
    """0016（§1.21 v1.26，分歧样本表）三段真库验证。

    段 1：upgrade 0015→0016 建表（25 列）+ 两唯一索引 + pending 部分索引 + FK
    CASCADE；段 2：downgrade 0016→0015 全量可逆（表与索引消失）；段 3：再 upgrade
    head 可重复 + `alembic check` 零漂移（ORM 声明与迁移两侧同型）。
    """
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0015"])

    # ── 段 1：upgrade 0015→0016（表 + 三索引 + FK CASCADE）──
    alembic(["upgrade", "0016"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0016",)]
        assert "decision_divergence_samples" in _public_tables(cursor)

        columns = _decision_divergence_columns(cursor)
        assert [c[0] for c in columns] == [
            "id",
            "turn_id",
            "sample_kind",
            "query",
            "query_hash",
            "query_lang",
            "history",
            "pii_hit",
            "decision_query_type",
            "decision_search_strategy",
            "decision_answerable",
            "decision_safety_shadow",
            "decision_sources",
            "decision_confidence",
            "light_query_type",
            "light_search_strategy",
            "light_answerable",
            "divergence_mask",
            "rewrite_pass_count",
            "turn_status",
            "label_status",
            "expected_query_type",
            "expected_search_strategy",
            "expected_answerable",
            "expected_safety_shadow",
            "label_note",
            "labeled_at",
            "created_at",
        ]
        by_name = {c[0]: c for c in columns}
        assert by_name["query_hash"][1:3] == ("character varying", 64)
        assert by_name["divergence_mask"][1] == "smallint"
        assert by_name["divergence_mask"][3] == "NO"  # NOT NULL
        assert by_name["history"][3] == "NO"
        assert by_name["history"][4] == "'[]'::jsonb"
        assert by_name["decision_sources"][4] == "'{}'::jsonb"
        assert by_name["pii_hit"][4] == "false"
        assert by_name["label_status"][4] == "'pending'::character varying"
        # 可空金标四列 + 标注备注/时刻
        for nullable in (
            "decision_safety_shadow",
            "expected_query_type",
            "expected_search_strategy",
            "expected_answerable",
            "expected_safety_shadow",
            "label_note",
            "labeled_at",
        ):
            assert by_name[nullable][3] == "YES", nullable

        # 两唯一索引 + pending 部分索引
        assert "UNIQUE INDEX" in _indexdef(cursor, "uq_decision_divergence_turn").upper()
        assert "(turn_id)" in _indexdef(cursor, "uq_decision_divergence_turn")
        assert "UNIQUE INDEX" in _indexdef(cursor, "uq_decision_divergence_hash").upper()
        assert "(query_hash)" in _indexdef(cursor, "uq_decision_divergence_hash")
        pending = _indexdef(cursor, "idx_decision_divergence_pending")
        assert "created_at" in pending and "pending" in pending

        # FK→turns ON DELETE CASCADE
        assert _fk_delete_types(cursor, "decision_divergence_samples") == [("turns", "c")]

    # ── 段 2：downgrade 0016→0015 全量可逆 ──
    alembic(["downgrade", "0015"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0015",)]
        assert "decision_divergence_samples" not in _public_tables(cursor)
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "AND indexname IN (%s, %s, %s)",
            (
                "uq_decision_divergence_turn",
                "uq_decision_divergence_hash",
                "idx_decision_divergence_pending",
            ),
        )
        assert cursor.fetchall() == []

    # ── 段 3：再 upgrade head 可重复 + 零漂移（ORM metadata 对齐）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _decision_divergence_columns(cursor)[0][0] == "id"
    alembic(["check"])


# ---- 0017（M4 评测底座，契约逻辑名 0004_m4_eval_sandbox → 实际 0017）----


def _eval_numeric_facts(cursor) -> list[tuple]:
    """eval 两表 numeric 列精度事实（numeric_precision/numeric_scale），稳定排序。"""
    cursor.execute(
        "SELECT table_name, column_name, numeric_precision, numeric_scale "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public' AND data_type = 'numeric' "
        "AND table_name IN ('eval_runs', 'eval_items') "
        "ORDER BY table_name, ordinal_position"
    )
    return list(cursor.fetchall())


def _check_constraints(cursor, table: str) -> list[tuple]:
    """表上 CHECK 约束名（契约：零 CHECK——enum 一律 varchar 无约束列）。"""
    cursor.execute(
        "SELECT conname FROM pg_constraint "
        "WHERE conrelid = %s::regclass AND contype = 'c'",
        (table,),
    )
    return list(cursor.fetchall())


def test_0017_m4_eval_upgrade_downgrade_upgrade(alembic, test_db, db_truncate) -> None:
    """0017（data-model.md §1.10/§1.11 v1.27 + §4 迁移表）三段真库验证。

    段 1：upgrade 0016→0017 建两表（eval_runs 17 列 / eval_items 12 列；
    model_alias varchar(64)=用户裁决① 2026-11-30 首建即放宽）+ idx_eval_items_run
    恰一普通索引（多维多行定案：非 UNIQUE，(run, item_ref) 允许多行）+ 零 CHECK +
    eval_items.eval_run_id FK CASCADE；段 2：downgrade 0017→0016 全量可逆（先 drop
    索引再 drop 两表、eval_items 先于 eval_runs）；段 3：再 upgrade head 可重复 +
    `alembic check` 零漂移（ORM metadata 对齐）。
    """
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0016"])

    # ── 段 1：upgrade 0016→0017（两表 + 恰一普通索引 + 零 CHECK）──
    alembic(["upgrade", "0017"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0017",)]
        assert {"eval_runs", "eval_items"} <= _public_tables(cursor)

        # eval_runs（§1.10 契约 SQL 原文逐列 + 用户裁决① varchar(64)，DDL 顺序 17 列）
        assert _table_columns(cursor, "eval_runs") == [
            ("id", "uuid", None, "NO", None),
            ("benchmark", "character varying", 32, "NO", None),
            ("mode", "character varying", 8, "NO", None),
            ("status", "character varying", 12, "NO", None),
            # ★用户裁决①：0017 首建即 varchar(64)（非先建后改，无 0018 修正迁移）
            ("model_alias", "character varying", 64, "NO", None),
            ("model_name", "character varying", 64, "NO", None),
            ("prompt_version", "character varying", 64, "NO", None),
            ("agent_spec_version", "character varying", 64, "NO", None),
            ("config_snapshot", "jsonb", None, "NO", "'{}'::jsonb"),
            ("item_total", "integer", None, "NO", "0"),
            ("item_passed", "integer", None, "NO", "0"),
            ("score", "numeric", None, "YES", None),
            ("usage", "jsonb", None, "NO", "'{}'::jsonb"),
            ("cost_usd", "numeric", None, "YES", None),
            ("started_at", "timestamp with time zone", None, "YES", None),
            ("finished_at", "timestamp with time zone", None, "YES", None),
            ("created_at", "timestamp with time zone", None, "NO", "now()"),
        ]

        # eval_items（§1.11 契约 SQL 原文逐列，DDL 顺序 12 列）
        assert _table_columns(cursor, "eval_items") == [
            ("id", "uuid", None, "NO", None),
            ("eval_run_id", "uuid", None, "NO", None),
            ("item_ref", "character varying", 128, "NO", None),
            ("question", "text", None, "NO", None),
            ("expected", "text", None, "YES", None),
            ("actual", "text", None, "YES", None),
            ("judge_method", "character varying", 16, "NO", None),
            ("passed", "boolean", None, "YES", None),
            ("score", "numeric", None, "YES", None),
            ("latency_ms", "integer", None, "YES", None),
            ("meta", "jsonb", None, "NO", "'{}'::jsonb"),
            ("created_at", "timestamp with time zone", None, "NO", "now()"),
        ]

        # numeric 精度：eval_items.score(6,4) / eval_runs.score(6,4) /
        # eval_runs.cost_usd(12,6)——information_schema 排序 eval_items < eval_runs，
        # 表内按 ordinal_position（score 在 cost_usd 之前）
        assert _eval_numeric_facts(cursor) == [
            ("eval_items", "score", 6, 4),
            ("eval_runs", "score", 6, 4),
            ("eval_runs", "cost_usd", 12, 6),
        ]

        # 索引面恰一：普通索引（非 UNIQUE——多维多行 (run, item_ref) 允许多行）
        ix = _indexdef(cursor, "idx_eval_items_run")
        assert "UNIQUE" not in ix.upper() and "(eval_run_id)" in ix
        cursor.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'eval_items'"
        )
        assert {row[0] for row in cursor.fetchall()} == {
            "eval_items_pkey",
            "idx_eval_items_run",
        }
        cursor.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'eval_runs'"
        )
        assert {row[0] for row in cursor.fetchall()} == {"eval_runs_pkey"}

        # FK：eval_items.eval_run_id → eval_runs.id ON DELETE CASCADE；eval_runs 全表零 FK
        assert _fk_delete_types(cursor, "eval_items") == [("eval_runs", "c")]
        assert _fk_delete_types(cursor, "eval_runs") == []

        # 零 CHECK（enum 一律 varchar 无约束列，§4 迁移规则）
        assert _check_constraints(cursor, "eval_runs") == []
        assert _check_constraints(cursor, "eval_items") == []

    # ── 段 2：downgrade 0017→0016 全量可逆（索引与两表一并消失）──
    alembic(["downgrade", "0016"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0016",)]
        assert {"eval_runs", "eval_items"}.isdisjoint(_public_tables(cursor))
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "AND indexname = 'idx_eval_items_run'"
        )
        assert cursor.fetchall() == []

    # ── 段 3：再 upgrade head 可重复 + 零漂移（ORM metadata 对齐）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _table_columns(cursor, "eval_runs")[0] == ("id", "uuid", None, "NO", None)
        assert _table_columns(cursor, "eval_items")[1] == ("eval_run_id", "uuid", None, "NO", None)
    alembic(["check"])


# ---- 0018（M4 批次 3 附图，0018_m4_turn_images——§1.22 v1.29 REQ-025）----


def test_0018_turn_images_upgrade_downgrade_upgrade(alembic, test_db, db_truncate) -> None:
    """0018（data-model.md §1.22 v1.29 + §4 迁移表；规格 T3 专段）三段真库验证。

    段 1：upgrade 建 turn_images 八列（id uuid4 ORM 客户端承接——DDL 无 db 端
    DEFAULT / turn_id FK CASCADE / user_id 裸列无 FK / position smallint 零 CHECK /
    content_type varchar(16) / ext varchar(8) / object_key text / size_bytes integer /
    sha256 char(64)）+ uq_turn_images_turn_position UNIQUE(turn_id,position) +
    idx_turn_images_user 普通索引 + turns.vision_note TEXT NULL 增列；
    段 2：downgrade 0018→0017 全量可逆（drop 列 + 索引 + 表）；
    段 3：再 upgrade head 可重复 + `alembic check` 零漂移（ORM metadata 对齐）。
    """
    alembic(["upgrade", "head"])
    alembic(["downgrade", "0017"])

    # ── 段 1：upgrade 0017→0018（表 + 两索引 + vision_note 增列）──
    alembic(["upgrade", "0018"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0018",)]
        assert "turn_images" in _public_tables(cursor)

        # turn_images（§1.22 契约 SQL 原文逐列，DDL 顺序八列）
        assert _table_columns(cursor, "turn_images") == [
            ("id", "uuid", None, "NO", None),
            ("turn_id", "uuid", None, "NO", None),
            ("user_id", "uuid", None, "NO", None),
            ("position", "smallint", None, "NO", None),
            ("content_type", "character varying", 16, "NO", None),
            ("ext", "character varying", 8, "NO", None),
            ("object_key", "text", None, "NO", None),
            ("size_bytes", "integer", None, "NO", None),
            ("sha256", "character", 64, "NO", None),
        ]

        # 索引面恰二：UNIQUE(turn_id, position) + user 普通索引（F12：sha256 零索引）
        ix = _indexdef(cursor, "uq_turn_images_turn_position")
        assert "UNIQUE" in ix.upper() and "turn_id" in ix and "position" in ix
        user_ix = _indexdef(cursor, "idx_turn_images_user")
        assert "UNIQUE" not in user_ix.upper() and "(user_id)" in user_ix
        cursor.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'turn_images'"
        )
        assert {row[0] for row in cursor.fetchall()} == {
            "turn_images_pkey",
            "uq_turn_images_turn_position",
            "idx_turn_images_user",
        }

        # FK：turn_id → turns.id ON DELETE CASCADE；user_id 裸列无 FK
        assert _fk_delete_types(cursor, "turn_images") == [("turns", "c")]

        # 零 CHECK（position 0~2 应用层校验承担，0017 同规则）
        cursor.execute(
            "SELECT conname FROM pg_constraint "
            "WHERE conrelid = %s::regclass AND contype = 'c'",
            ("turn_images",),
        )
        assert cursor.fetchall() == []

        # turns.vision_note 增列：text 可空、零默认（§1.3 v1.29）
        vision_col = [c for c in _table_columns(cursor, "turns") if c[0] == "vision_note"]
        assert vision_col == [("vision_note", "text", None, "YES", None)]

    # ── 段 2：downgrade 0018→0017 全量可逆 ──
    alembic(["downgrade", "0017"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0017",)]
        assert "turn_images" not in _public_tables(cursor)
        assert all(c[0] != "vision_note" for c in _table_columns(cursor, "turns"))
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "AND indexname IN ('uq_turn_images_turn_position', 'idx_turn_images_user')"
        )
        assert cursor.fetchall() == []

    # ── 段 3：再 upgrade head 可重复 + 零漂移（ORM metadata 对齐）──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _table_columns(cursor, "turn_images")[0] == ("id", "uuid", None, "NO", None)
    alembic(["check"])


# ---- 0020（REQ-071，0020_kb_rerank_score——§1.5 v1.32 sources.rerank_score）----


def _sources_rerank_score_column(cursor) -> list[tuple]:
    """sources.rerank_score 列事实（information_schema 参数化查询）。"""
    cursor.execute(
        "SELECT column_name, data_type, numeric_precision, numeric_scale, "
        "is_nullable, column_default FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        ("sources", "rerank_score"),
    )
    return list(cursor.fetchall())


def test_0020_kb_rerank_score_upgrade_downgrade_upgrade(alembic, test_db, db_truncate):
    """0020（sources.rerank_score，§1.5 v1.32 REQ-071 KB 底线标定载体）三段真库验证。

    段 1：upgrade head（0019→0020）增列 numeric(6,4) nullable 无默认无索引、零回填
    （web/KB 行均写、rerank 未跑/失败/单条无分=null）；段 2：downgrade 0020→0019
    列消失；段 3：再 upgrade head 可重复 + `alembic check` 零漂移（Source ORM
    rerank_score 声明与迁移同型——app/db/models/source.py）。
    """
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]
        # 列形态：numeric(6,4) nullable 无默认（不回填、无 CHECK）
        assert _sources_rerank_score_column(cursor) == [
            ("rerank_score", "numeric", 6, 4, "YES", None)
        ]
        cursor.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "AND tablename = 'sources' AND indexdef LIKE %s",
            ("%rerank_score%",),
        )
        assert cursor.fetchall() == []  # 契约：无索引

    # ── 段 2：downgrade 0020→0019 全量可逆 ──
    alembic(["downgrade", "0019"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0019",)]
        assert _sources_rerank_score_column(cursor) == []  # 列消失

    # ── 段 3：再 upgrade head 可重复 + 零漂移 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _sources_rerank_score_column(cursor) == [
            ("rerank_score", "numeric", 6, 4, "YES", None)
        ]
    alembic(["check"])


# ---- 0021（REQ-071，0021_kb_literal_trgm——ARCH §10 R49 字面腿代价治本）----

_TRGM_INDEX_NAMES = (
    "idx_kb_chunks_content_trgm",
    "idx_kb_docs_title_trgm",
)


def _kb_trgm_index_defs(cursor) -> dict[str, str]:
    """两 trgm GIN 索引的实际 DDL（pg_indexes 口径，参数化查询）。"""
    cursor.execute(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
        "AND indexname = ANY(%s)",
        (list(_TRGM_INDEX_NAMES),),
    )
    return dict(cursor.fetchall())


def test_0021_kb_literal_trgm_upgrade_downgrade_upgrade(
    alembic, test_db, db_truncate
) -> None:
    """0021（pg_trgm GIN 两索引，ARCH §10 R49）三段真库验证。

    段 1：upgrade head（0020→0021）装 pg_trgm + 两索引均 `USING gin` 且 opclass
    `gin_trgm_ops`（content/title 各一；SQL 语义零变更，物理层治本）；段 2：
    downgrade 0021→0020 索引消失、**extension 保留**（drop extension 有连带风险）；
    段 3：再 upgrade head 可重复 + `alembic check` 零漂移（KbChunk/KbDocument ORM
    `__table_args__` 声明与迁移同型——app/db/models/kb.py）。
    """
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]
        assert "pg_trgm" in _extensions(cursor)
        defs = _kb_trgm_index_defs(cursor)
        assert set(defs) == set(_TRGM_INDEX_NAMES)
        assert "USING gin" in defs["idx_kb_chunks_content_trgm"]
        assert "gin_trgm_ops" in defs["idx_kb_chunks_content_trgm"]
        assert "(content gin_trgm_ops)" in defs["idx_kb_chunks_content_trgm"]
        assert "USING gin" in defs["idx_kb_docs_title_trgm"]
        assert "gin_trgm_ops" in defs["idx_kb_docs_title_trgm"]
        assert "(title gin_trgm_ops)" in defs["idx_kb_docs_title_trgm"]

    # ── 段 2：downgrade 0021→0020 索引消失、extension 保留 ──
    alembic(["downgrade", "0020"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0020",)]
        assert _kb_trgm_index_defs(cursor) == {}
        assert "pg_trgm" in _extensions(cursor)  # 契约：downgrade 不删 extension

    # ── 段 3：再 upgrade head 可重复 + 零漂移 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert set(_kb_trgm_index_defs(cursor)) == set(_TRGM_INDEX_NAMES)
    alembic(["check"])


# ---- 0024（memory_extraction_jobs.thread_id FK ON DELETE CASCADE——删线程 500 修复）----


def _memory_job_thread_fk_delete_type(cursor) -> str:
    """memory_extraction_jobs.thread_id → threads FK 的 confdeltype。

    'a'=NO ACTION（0019 裸 FK 原态）、'c'=CASCADE（0024 目标态）；该表恰一个 FK，
    断言唯一性防同列多约束把结果掩盖成首行巧合。
    """
    cursor.execute(
        "SELECT confdeltype FROM pg_constraint "
        "WHERE conrelid = 'memory_extraction_jobs'::regclass AND contype = 'f' "
        "AND confrelid = 'threads'::regclass"
    )
    rows = cursor.fetchall()
    assert len(rows) == 1, f"memory_extraction_jobs→threads FK 应恰一个，得到 {len(rows)}"
    return rows[0][0]


def test_0024_memory_job_fk_cascade_upgrade_downgrade_upgrade(
    alembic, test_db, db_truncate
) -> None:
    """0024 三段真库验证（缺陷=线程删除撞裸 FK 500；修复=FK 重建 ON DELETE CASCADE）。

    段 1：upgrade head → confdeltype='c'（CASCADE）；段 2：downgrade 0023→0024 逆向
    还原为无级联裸 FK（confdeltype='a' NO ACTION，0019 原态）；段 3：再 upgrade head
    可重复 + `alembic check` 零漂移（MemoryExtractionJob ORM ForeignKey(ondelete=
    "CASCADE") 与迁移同型——app/db/models/memory.py）。
    """
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]
        assert _memory_job_thread_fk_delete_type(cursor) == "c"

    # ── 段 2：downgrade 0024→0023 还原裸 FK（无级联，0019 原态） ──
    alembic(["downgrade", "0023"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0023",)]
        assert _memory_job_thread_fk_delete_type(cursor) == "a"

    # ── 段 3：再 upgrade head 可重复 + 零漂移 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _memory_job_thread_fk_delete_type(cursor) == "c"
    alembic(["check"])


# ---- 0025（M7 filegen，0025_m7_filegen——data-model §1.9 v1.42 迁移判定 +
#      plan-m7-filegen-20261223.md 批次 2 单元①）----


def _artifacts_content_type_len(cursor) -> int | None:
    """artifacts.content_type 列宽事实（character_maximum_length）。"""
    cursor.execute(
        "SELECT character_maximum_length FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'artifacts' "
        "AND column_name = 'content_type'"
    )
    row = cursor.fetchone()
    return row[0] if row else None


def _artifacts_turn_fk_delete_type(cursor) -> str:
    """artifacts.turn_id → turns FK 的 confdeltype（'a'=NO ACTION / 'c'=CASCADE）。

    artifacts 指向 turns 的 FK 恰一个，断言唯一性防同列多约束把结果掩盖成首行巧合。
    """
    cursor.execute(
        "SELECT confdeltype FROM pg_constraint "
        "WHERE conrelid = 'artifacts'::regclass AND contype = 'f' "
        "AND confrelid = 'turns'::regclass"
    )
    rows = cursor.fetchall()
    assert len(rows) == 1, f"artifacts→turns FK 应恰一个，得到 {len(rows)}"
    return rows[0][0]


def test_0025_artifacts_filegen_upgrade_downgrade_upgrade(
    alembic, test_db, db_truncate
) -> None:
    """0025 三段真库验证：单列宽化 + turn_id FK 级联化 → 双向可逆 → 可重复 + 零漂移。

    段 1：upgrade head（0024→0025）content_type varchar(64)→varchar(120)（OQ-70——
    xlsx/docx 标准 MIME 名 71 字符超 64，三类一律登记标准类型名不用短别名）+
    artifacts.turn_id FK NO ACTION→ON DELETE CASCADE（治 delete_thread 先删 turns
    撞 artifacts_turn_id_fkey 的预存缺陷——线程带产物行删除 500）；段 2：downgrade
    0025→0024 双向可逆（64 + NO ACTION 还原 0012 原态）；段 3：再 upgrade head
    可重复 + `alembic check` 零漂移（Artifact ORM String(120)/ondelete=CASCADE 同型
    ——app/db/models/artifact.py）。
    """
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]
        assert _artifacts_content_type_len(cursor) == 120
        assert _artifacts_turn_fk_delete_type(cursor) == "c"

    # ── 段 2：downgrade 0025→0024 还原（64 + NO ACTION，0012 原态）──
    alembic(["downgrade", "0024"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0024",)]
        assert _artifacts_content_type_len(cursor) == 64
        assert _artifacts_turn_fk_delete_type(cursor) == "a"

    # ── 段 3：再 upgrade head 可重复 + 零漂移 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert _artifacts_content_type_len(cursor) == 120
        assert _artifacts_turn_fk_delete_type(cursor) == "c"
    alembic(["check"])


# ---- 0028_user_preferences（travel 批次 5 REST 面工单 T5-B——§1.25 DDL 逐字）----


def _user_preferences_columns(cursor) -> list[tuple]:
    """user_preferences 列事实（列名/类型/长度/可空/默认——information_schema）。"""
    cursor.execute(
        "SELECT column_name, data_type, character_maximum_length, is_nullable, "
        "column_default FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'user_preferences' "
        "ORDER BY ordinal_position"
    )
    return cursor.fetchall()


def _user_preferences_unique_index(cursor) -> tuple:
    """uq_user_preferences_user_key 事实（唯一性 + 列序）。"""
    cursor.execute(
        "SELECT indisunique, pg_get_indexdef(indexrelid) FROM pg_indexes "
        "JOIN pg_class ON pg_class.relname = pg_indexes.indexname "
        "JOIN pg_index ON pg_index.indexrelid = pg_class.oid "
        "WHERE pg_indexes.schemaname = 'public' "
        "AND pg_indexes.tablename = 'user_preferences' "
        "AND pg_indexes.indexname = 'uq_user_preferences_user_key'"
    )
    row = cursor.fetchone()
    assert row is not None, "缺 uq_user_preferences_user_key 唯一索引"
    return row


def _user_preferences_user_fk_delete_type(cursor) -> str:
    """user_preferences.user_id → users FK confdeltype（§1.25 DDL 无 CASCADE——'a'）。"""
    cursor.execute(
        "SELECT confdeltype FROM pg_constraint "
        "WHERE conrelid = 'user_preferences'::regclass AND contype = 'f' "
        "AND confrelid = 'users'::regclass"
    )
    rows = cursor.fetchall()
    assert len(rows) == 1, f"user_preferences→users FK 应恰一个，得到 {len(rows)}"
    return rows[0][0]


def test_0028_user_preferences_upgrade_downgrade_upgrade(
    alembic, test_db, db_truncate
) -> None:
    """0028 三段真库验证：user_preferences 建表（§1.25 5 列 + UNIQUE(user_id,
    pref_key)）→ downgrade 0027 可逆 → 再 upgrade head 可重复 + 零漂移。

    段 1：upgrade head（0027→0028）5 列 DDL 逐字（id uuid PK / user_id uuid NOT NULL
    FK→users 无级联 / pref_key varchar(64) NOT NULL / pref_value jsonb NOT NULL /
    updated_at timestamptz NOT NULL DEFAULT now()）+ uq_user_preferences_user_key
    唯一索引（唯一索引而非列级约束——§1.16 turn_feedback 先例）+ **零 seed 行**
    （travel-OQ-14：运行时用户数据非 init 种子——api.md §9.1 GET 无行回落缺省）；
    段 2：downgrade 0028→0027 drop 表可逆（偏好数据丢失属可接受回退——GET 回落
    缺省语义无损）；段 3：再 upgrade head 可重复 + `alembic check` 零漂移
    （UserPreference ORM 同型——app/db/models/preference.py）。
    """
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [(CHAIN_HEAD,)]
        cols = {row[0]: row for row in _user_preferences_columns(cursor)}
        assert set(cols) == {"id", "user_id", "pref_key", "pref_value", "updated_at"}
        assert cols["id"][1] == "uuid" and cols["id"][3] == "NO"
        assert cols["user_id"][1] == "uuid" and cols["user_id"][3] == "NO"
        assert cols["pref_key"][1] == "character varying"
        assert cols["pref_key"][2] == 64 and cols["pref_key"][3] == "NO"
        assert cols["pref_value"][1] == "jsonb" and cols["pref_value"][3] == "NO"
        assert cols["updated_at"][1] == "timestamp with time zone"
        assert cols["updated_at"][3] == "NO" and cols["updated_at"][4] == "now()"
        unique, indexdef = _user_preferences_unique_index(cursor)
        assert unique is True
        assert "user_id" in indexdef and "pref_key" in indexdef
        assert _user_preferences_user_fk_delete_type(cursor) == "a"
        # 零 seed 行（travel-OQ-14 钉注——运行时用户数据非 init 种子）
        cursor.execute("SELECT count(*) FROM user_preferences")
        assert cursor.fetchone()[0] == 0
        # 除唯一索引外零索引（§1.25 无查询索引登记）
        cursor.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'user_preferences'"
        )
        names = {row[0] for row in cursor.fetchall()}
        assert names == {"uq_user_preferences_user_key", "user_preferences_pkey"}

    # ── 段 2：downgrade 0028→0027 还原（drop 表可逆）──
    alembic(["downgrade", "0027"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version")
        assert cursor.fetchall() == [("0027",)]
        cursor.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' "
            "AND tablename = 'user_preferences'"
        )
        assert cursor.fetchone()[0] == 0

    # ── 段 3：再 upgrade head 可重复 + 零漂移 ──
    alembic(["upgrade", "head"])
    with _connect(test_db) as conn, conn.cursor() as cursor:
        assert len(_user_preferences_columns(cursor)) == 5
    alembic(["check"])

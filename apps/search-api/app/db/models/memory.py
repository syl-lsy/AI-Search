"""记忆域辅助四表 ORM（memory-data-model.md §4.1~§4.4，0019_m5_memory；M5 批次 1 MB1）。

- user_memory_settings（§4.1）：用户级记忆开关（users 1:1）；profile_enabled 为
  REQ-068 增列（默认 false=画像默认关显式开）。迁移内为默认用户幂等 seed 一行；
- memory_extraction_jobs（§4.2）：后台抽取任务行（P0 建表、P1 起写入）；candidates
  jsonb 持久化**过 PII 门后形态**（命中候选占位覆写后落库，原文不落库——v1.4 钉注）；
  uq_mem_jobs_thread_active 部分唯一索引 = 每线程至多一个活动任务的 DB 级保证；
- memory_events（§4.3）：已生效记忆变更审计流水（无痕拒绝/噪音丢弃/PII 拦截均
  **不落本表**——语义=「已生效的变更」；op 六值 varchar(12) 无 CHECK）；before/after
  为非保留关键字（PG 可用，ORM 自动加引号兜底——契约注允许的自由度，取契约原名）；
- memory_archive（§4.4）：归档表（P1 sweeper 迁出 store 时的落地侧；**无向量列**
  ——归档条目不参与语义检索；物理删除仅随用户显式删除/清空联动，系统侧零物理删除）。

enum 一律 varchar 无 CHECK（§4 迁移规则，取值校验在 schema 层与 service 层）；
主键 UUID v4 由 ORM 客户端承接（§4 迁移规则）；归档表 created_at/updated_at 为
原 store item 时间列快照（not null，无服务端默认——由 sweeper 写入时显式赋值）。

**不建 store 记忆条目 ORM**（ADR-M2）：长期记忆条目单源存 LangGraph 域
AsyncPostgresStore（langgraph schema，库自管），读写唯一入口 services/memory_service.py。
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    func,
    literal_column,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class UserMemorySettings(Base):
    """用户记忆开关（§4.1，users 1:1；迁移内为默认用户幂等 seed 一行）。"""

    __tablename__ = "user_memory_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id"), primary_key=True
    )
    # 总开关 false=不注入、不写、抽取停调度（REST 写端点 403001；读/删/清空仍可用）。
    # Python 侧 default 与 server_default 双缺省：transient 实例与 INSERT 后未刷新
    # 的持久实例都立即读得到布尔值（get-or-create 后不回读 server default）。
    memory_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true", default=True
    )
    # 隐式学习开关 false=仅停后台自动抽取（显式「记住…」仍生效）
    implicit_learning_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true", default=True
    )
    # REQ-068（v1.4）：画像默认关、显式开；关闭不删除既有 profile 文档
    profile_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MemoryExtractionJob(Base):
    """后台抽取任务行（§4.2；表结构 P0 随 0019 先建，P0 无写入——MB4 起消费）。"""

    __tablename__ = "memory_extraction_jobs"
    __table_args__ = (
        Index("idx_mem_jobs_user_created", "user_id", literal_column("created_at DESC")),
        Index("idx_mem_jobs_thread", "thread_id"),
        # 每线程同时至多一个活动任务（409004 的 DB 级保证 + 启动恢复依据；§4.2 DDL 逐字）
        Index(
            "uq_mem_jobs_thread_active",
            "thread_id",
            unique=True,
            postgresql_where=text("status IN ('pending','running')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column()  # 裸 uuid（无 FK，随 DDL 契约）
    thread_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("threads.id", ondelete="CASCADE")
    )
    # 0024：job 行是纯线程从属物，删线程级联清理（修复删线程撞裸 FK 500；
    # memory-data-model.md §4.2 v1.9）
    # thread_idle | new_thread | manual | startup_recover（列名不用 trigger：PG 保留字）
    trigger_type: Mapped[str] = mapped_column(String(16))
    # pending | running | completed | failed | skipped（skipped=无新内容；增量输入
    # 全为无痕轮时亦 skipped，v1.2）
    status: Mapped[str] = mapped_column(String(12), server_default="pending")
    # 本次消费的 turns（uuid[]；仅含非无痕轮——构造时过滤 incognito=true，v1.2；
    # v1.5 起并滤 cancel_reason='rolled_back'——随 MB2 落稿生效）
    input_turn_ids: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    # 抽取器输出落库形态=**过 PII 门后**（命中候选全部字符串字段逐一 sanitize 占位
    # 覆写后再落库，结构保留供评测回放，原文不落库——v1.4 钉注）；schema 门丢弃
    # 候选不落库；重启恢复不得以已落库 candidates 作为 apply 输入
    candidates: Mapped[list[Any] | None] = mapped_column(JSONB)
    # [{op, key, reason}] AUDN 决策摘要
    applied: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    # {prompt_tokens, completion_tokens, total_tokens, cost_usd}（与 turns.usage 同名风格）
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'"))
    # {code, message} 失败原因
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MemoryEvent(Base):
    """记忆变更审计流水（§4.3；一切**已生效**的记忆变更留痕，回放/评测/纠纷定位源）。"""

    __tablename__ = "memory_events"
    __table_args__ = (
        Index("idx_mem_events_user_time", "user_id", literal_column("created_at DESC")),
        Index("idx_mem_events_key", "memory_key", "created_at"),
        Index("idx_mem_events_job", "job_id"),
    )

    # bigint GENERATED ALWAYS AS IDENTITY（DB 端生成，应用不赋值；§4.3 DDL 逐字）
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column()  # 裸 uuid（无 FK，随 DDL 契约）
    # store key（条目被物理删除后仍可凭 before 追溯）
    memory_key: Mapped[uuid.UUID] = mapped_column()
    # add | update | delete | invalidate | review | archive（v1.3 +review/+archive；
    # delete 语义收缩=仅用户显式删除，consolidate 冲突删除改走 invalidate 软失效）
    op: Mapped[str] = mapped_column(String(12))
    # rewrite（显式指令）| pipeline（后台抽取）| user（控制面操作）| ttl_sweeper
    actor: Mapped[str] = mapped_column(String(12))
    # 变更前/后的 value 快照（delete 时 after=null；before/after 非保留关键字，ORM 加引号）
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # LLM 合并理由 / 用户操作说明 / sweeper 依据（零 PII 原文——审计零 payload 纪律）
    reason: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("memory_extraction_jobs.id", ondelete="SET NULL")
    )
    thread_id: Mapped[uuid.UUID | None] = mapped_column()  # 变更来源上下文
    turn_id: Mapped[uuid.UUID | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MemoryArchive(Base):
    """记忆归档表（§4.4，v1.3 裁决 #9=A；P1 随 sweeper 交付，本批建表）。

    衰减穿地板置 stale 后 ≥archive_after_days(180d) 未访问/未恢复 → sweeper 迁出
    store 入本表（检索索引瘦身、数据零丢失）；restore 按原 key 回植 + 重嵌入一次。
    **无向量列**；物理删除仅随用户显式删除/清空联动（系统侧零物理删除）。
    """

    __tablename__ = "memory_archive"
    __table_args__ = (
        Index("idx_mem_arch_user", "user_id", literal_column("archived_at DESC")),
    )

    # 原 store key（=API memory_id，restore 后 ID 不变，审计链完整）
    memory_key: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column()  # 裸 uuid（无 FK，随 DDL 契约）
    # 原 store value 全量快照（含失效时点状态与全部旁路字段）
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # 原 store item 时间列快照（not null 无服务端默认——sweeper 写入时显式赋值）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

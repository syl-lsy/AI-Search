"""m5 memory (记忆辅助四表 + turns.incognito 无痕轮标志列)

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-04

0019_m5_memory（memory-data-model.md §4.1~§4.4 + §5 v1.2 + §8 迁移表 v1.6 钉注；
M5 批次 1 MB1 落地，规格逐字段对齐契约 DDL）：

- **编号映射注（沿 0012/0013/0014/0015/0016/0017/0018 先例）**：契约迁移表逻辑名
  `0005_m5_memory` 为 memory-data-model.md §8 迁移表行占位，本迁移取实际下一号
  **0019** 为其实建，衔接链尾（0014~0018 已被 B22/M4 占用——契约 §8 v1.5 防误撞
  钉注；实施前 `make db-current` 核实链头）；
- **建表四件**（§4.1~§4.4 DDL 逐字）：
  - user_memory_settings（§4.1）：users 1:1 开关表——memory_enabled /
    implicit_learning_enabled 缺省 true、profile_enabled 缺省 false（REQ-068，
    v1.4 增列）；迁移内为默认用户幂等 seed 一行（契约 §4.1 注；ORM 形态沿
    app/db/seed.py 先例——参数化最强形态）；
  - memory_extraction_jobs（§4.2）：后台抽取任务行（P0 建表 P0 无写入，MB4 消费）；
    candidates jsonb 持久化过 PII 门后形态（命中候选占位覆写后落库，原文不落库
    ——§4.2 v1.4 钉注）；索引三件含 uq_mem_jobs_thread_active 部分唯一索引
    （每线程至多一个活动任务——409004 的 DB 级保证 + 启动恢复依据）；
  - memory_events（§4.3）：已生效记忆变更审计流水（无痕拒绝/噪音丢弃/PII 拦截
    均不落本表）；id 为 GENERATED ALWAYS AS IDENTITY（五表外唯一非 uuid 主键）；
    before/after 非保留关键字（ORM 自动加引号兜底——契约注允许的实现自由度，
    取契约原名）；索引三件；
  - memory_archive（§4.4）：归档表（**无向量列**——归档条目不参与语义检索；
    created_at/updated_at 为原 store item 时间列快照 not null 无服务端默认）；
    索引一件；
- **增列一件**：turns.incognito BOOLEAN NOT NULL DEFAULT false（§5 v1.2，REQ-036
  无痕轮标志——记忆注入/显式写入全停、抽取输入排除的唯一门控依据，ADR-M4）；
- downgrade=drop 四表 + drop 列（全量可逆，契约 §8 回滚注）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0017/0018 先例）；seed 参数化全形态
（ORM 单元工作，零 SQL 字符串——seed.py 同款纪律）。
"""

import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

# revision identifiers, used by Alembic.
revision: str = '0019'
down_revision: Union[str, Sequence[str], None] = '0018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _seed_default_user_memory_settings(conn: sa.Connection) -> bool:
    """幂等 seed 默认用户记忆开关行（契约 §4.1「迁移内为默认用户幂等 seed 一行」）。

    前置：默认用户行（0001 的 seed 职责）幂等补种——增量升级窗口（0018→0019）下
    users 可能被运维清空（测试库套件级截断即此形态），settings 行 FK→users 须先有
    用户行；seed_default_user 以 id 为锚先查后插，已存在零副作用。
    以 user_id 为锚先查后插（ORM 单元工作零 SQL 字符串——seed.py 同款纪律）：
    已存在跳过（返回 False）、不存在插入（返回 True）；缺省值由列级 server_default
    承担（memory_enabled=true / implicit_learning_enabled=true /
    profile_enabled=false）。重复执行零副作用。
    """
    from app.core.config import common_settings  # noqa: PLC0415 —— 迁移内延迟导入
    from app.db.models.memory import UserMemorySettings  # noqa: PLC0415
    from app.db.seed import seed_default_user  # noqa: PLC0415

    seed_default_user(conn)
    user_id = uuid.UUID(common_settings.default_user_id)
    with Session(bind=conn, join_transaction_mode="create_savepoint") as session:
        if session.get(UserMemorySettings, user_id) is not None:
            return False
        session.add(UserMemorySettings(user_id=user_id))
        session.commit()
        return True


def upgrade() -> None:
    """建记忆辅助四表 + 六索引 + turns.incognito 增列 + 默认用户开关 seed。"""
    op.create_table(
        'user_memory_settings',
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('memory_enabled', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('implicit_learning_enabled', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('profile_enabled', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('user_id'),
    )
    op.create_table(
        'memory_extraction_jobs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('thread_id', sa.Uuid(), nullable=False),
        sa.Column('trigger_type', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False, server_default='pending'),
        sa.Column('input_turn_ids', JSONB(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column('candidates', JSONB(), nullable=True),
        sa.Column('applied', JSONB(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column('usage', JSONB(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column('error', JSONB(), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['thread_id'], ['threads.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'idx_mem_jobs_user_created',
        'memory_extraction_jobs',
        ['user_id', sa.literal_column('created_at DESC')],
        unique=False,
    )
    op.create_index('idx_mem_jobs_thread', 'memory_extraction_jobs', ['thread_id'], unique=False)
    op.create_index(
        'uq_mem_jobs_thread_active',
        'memory_extraction_jobs',
        ['thread_id'],
        unique=True,
        postgresql_where=sa.text("status IN ('pending','running')"),
    )
    op.create_table(
        'memory_events',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('memory_key', sa.Uuid(), nullable=False),
        sa.Column('op', sa.String(length=12), nullable=False),
        sa.Column('actor', sa.String(length=12), nullable=False),
        sa.Column('before', JSONB(), nullable=True),
        sa.Column('after', JSONB(), nullable=True),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('job_id', sa.Uuid(), nullable=True),
        sa.Column('thread_id', sa.Uuid(), nullable=True),
        sa.Column('turn_id', sa.Uuid(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['job_id'], ['memory_extraction_jobs.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'idx_mem_events_user_time',
        'memory_events',
        ['user_id', sa.literal_column('created_at DESC')],
        unique=False,
    )
    op.create_index('idx_mem_events_key', 'memory_events', ['memory_key', 'created_at'], unique=False)
    op.create_index('idx_mem_events_job', 'memory_events', ['job_id'], unique=False)
    op.create_table(
        'memory_archive',
        sa.Column('memory_key', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('value', JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_accessed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('archived_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('memory_key'),
    )
    op.create_index(
        'idx_mem_arch_user',
        'memory_archive',
        ['user_id', sa.literal_column('archived_at DESC')],
        unique=False,
    )
    # turns.incognito（REQ-036，§5 v1.2 并入本迁移）：无痕轮标志，NOT NULL DEFAULT
    # false（存量轮零行为变化=非无痕）
    op.add_column(
        'turns',
        sa.Column('incognito', sa.Boolean(), nullable=False, server_default=sa.text('false')),
    )
    _seed_default_user_memory_settings(op.get_bind())


def downgrade() -> None:
    """先 drop 列与后建表（依赖逆序），再 drop 先建表（全量可逆，契约 §8）。"""
    op.drop_column('turns', 'incognito')
    op.drop_index('idx_mem_arch_user', table_name='memory_archive')
    op.drop_table('memory_archive')
    op.drop_index('idx_mem_events_job', table_name='memory_events')
    op.drop_index('idx_mem_events_key', table_name='memory_events')
    op.drop_index('idx_mem_events_user_time', table_name='memory_events')
    op.drop_table('memory_events')
    op.drop_index('uq_mem_jobs_thread_active', table_name='memory_extraction_jobs')
    op.drop_index('idx_mem_jobs_thread', table_name='memory_extraction_jobs')
    op.drop_index('idx_mem_jobs_user_created', table_name='memory_extraction_jobs')
    op.drop_table('memory_extraction_jobs')
    op.drop_table('user_memory_settings')

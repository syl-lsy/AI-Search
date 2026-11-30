"""decision divergence samples (decision shadow 分歧样本 → 金标评测集自动累积)

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-30

0016_decision_divergence_samples（data-model.md §1.21 v1.26 + §4 迁移表 0016 行；
意图识别调研裁决候选 A，依据 `.zcode/plans/plan-decision-divergence-golden-20261130.md`
§2.4；实施归单批工单）：

- **编号映射注（沿 0012/0013/0014/0015 先例）**：契约迁移表逻辑名
  0016_decision_divergence_samples；经 `make db-current` 实证链尾=0015（2026-11-30），
  本迁移取实际下一号 **0016**，衔接链尾，未为凑号改历史链；
- **建表 + 三索引**（§1.21 DDL 逐字）：decision_divergence_samples 25 列——来源轮
  turn_id FK→turns ON DELETE CASCADE（线程删除级联，OQ-07）+ UNIQUE(turn_id)（一轮
  至多一行）+ UNIQUE(query_hash)（去重键）+ pending 部分索引（WHERE
  label_status='pending'，标注工作件导出面）；
- **无 CHECK**（§4 规则：取值合法性由应用层 schema 校验承担；divergence_mask > 0
  由应用层保证并用单测锁死）；**无 thread_id 冗余列**（经 turn_id→turns 可得，§1.20
  先例）；
- downgrade=drop 表（标注数据丢失属 schema 回退可接受语义——已导出件不受影响，
  §1.21 迁移注）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0016'
down_revision: Union[str, Sequence[str], None] = '0015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """建 decision_divergence_samples 表 + 三索引（§1.21 DDL 逐字）。"""
    op.create_table(
        'decision_divergence_samples',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('turn_id', sa.Uuid(), nullable=False),
        sa.Column('sample_kind', sa.String(length=16), server_default=sa.text("'divergence'"), nullable=False),
        sa.Column('query', sa.Text(), nullable=False),
        sa.Column('query_hash', sa.String(length=64), nullable=False),
        sa.Column('query_lang', sa.String(length=8), nullable=False),
        sa.Column('history', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'"), nullable=False),
        sa.Column('pii_hit', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('decision_query_type', sa.String(length=16), nullable=False),
        sa.Column('decision_search_strategy', sa.String(length=16), nullable=False),
        sa.Column('decision_answerable', sa.Boolean(), nullable=False),
        sa.Column('decision_safety_shadow', sa.String(length=12), nullable=True),
        sa.Column('decision_sources', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('decision_confidence', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('light_query_type', sa.String(length=16), nullable=False),
        sa.Column('light_search_strategy', sa.String(length=16), nullable=False),
        sa.Column('light_answerable', sa.Boolean(), nullable=False),
        sa.Column('divergence_mask', sa.SmallInteger(), nullable=False),
        sa.Column('rewrite_pass_count', sa.SmallInteger(), server_default=sa.text('1'), nullable=False),
        sa.Column('turn_status', sa.String(length=12), nullable=False),
        sa.Column('label_status', sa.String(length=12), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('expected_query_type', sa.String(length=16), nullable=True),
        sa.Column('expected_search_strategy', sa.String(length=16), nullable=True),
        sa.Column('expected_answerable', sa.Boolean(), nullable=True),
        sa.Column('expected_safety_shadow', sa.String(length=12), nullable=True),
        sa.Column('label_note', sa.Text(), nullable=True),
        sa.Column('labeled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['turn_id'], ['turns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_decision_divergence_turn',
        'decision_divergence_samples',
        ['turn_id'],
        unique=True,
    )
    op.create_index(
        'uq_decision_divergence_hash',
        'decision_divergence_samples',
        ['query_hash'],
        unique=True,
    )
    op.create_index(
        'idx_decision_divergence_pending',
        'decision_divergence_samples',
        ['created_at'],
        unique=False,
        postgresql_where=text("label_status = 'pending'"),
    )


def downgrade() -> None:
    """drop 表（标注数据丢失属可接受回退语义；已导出件不受影响）。"""
    op.drop_index('idx_decision_divergence_pending', table_name='decision_divergence_samples')
    op.drop_index('uq_decision_divergence_hash', table_name='decision_divergence_samples')
    op.drop_index('uq_decision_divergence_turn', table_name='decision_divergence_samples')
    op.drop_table('decision_divergence_samples')

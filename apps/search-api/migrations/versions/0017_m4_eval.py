"""m4 evaluation mirror tables (eval_runs / eval_items 评测镜像表)

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-30

0017_m4_eval（data-model.md §1.10/§1.11 v1.27 + §4 迁移表；M4 批次 2 s0 落地，
规格 `.zcode/tmp/m4-b2-eval-regression-spec-20261130.md` D2 定案）：

- **编号映射注（沿 0012/0013/0014/0015/0016 先例）**：契约迁移表逻辑名
  0004_m4_eval_sandbox 为 §4 迁移表占位（v1.25 注「评测迁移归批次 2 s0」摘牌），
  本迁移取实际下一号 **0017** 为其实建，衔接链尾，未为凑号改历史链；
- **建表两件**（§1.10/§1.11 DDL 逐字）：eval_runs 17 列（benchmark varchar(32)
  七值枚举无 CHECK / model_alias varchar(64) / jsonb 面 config_snapshot·usage
  server_default '{}' / cost_usd 恒 NULL 口径 tokens）+ eval_items 12 列
  （eval_run_id FK→eval_runs ON DELETE CASCADE / passed·score 可空——
  not_applicable 行 NULL / judge_method varchar(16) 四值）；
- **用户裁决①（2026-11-30）**：model_alias **varchar(64)** 首建即按放宽列宽建
  （§1.10 v1.27 冻结口径原 varchar(16)；放宽注随钉正批落 data-model v1.28），
  非先建后改、不产生 0018 修正迁移；
- **用户裁决②（2026-11-30）**：benchmark varchar(32) 无 CHECK——追加枚举
  xbench_deepsearch_2510 / injection_probe / kb_golden 三值为零 DDL 文档性扩展；
- **索引面恰一**：idx_eval_items_run 为**普通索引**（§1.11 DDL 原文 CREATE INDEX
  非 UNIQUE——多维多行定案下 (run, item_ref) 允许多行）；**零 CHECK**（§4 规则：
  取值合法性由应用层 schema 校验承担）；
- downgrade=先 drop 索引再 drop 两表（eval_items 先于 eval_runs——FK 依赖方向）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '0017'
down_revision: Union[str, Sequence[str], None] = '0016'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """建 eval_runs / eval_items 两表 + idx_eval_items_run 恰一普通索引（§1.10/§1.11 DDL 逐字）。"""
    op.create_table(
        'eval_runs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('benchmark', sa.String(length=32), nullable=False),
        sa.Column('mode', sa.String(length=8), nullable=False),
        sa.Column('status', sa.String(length=12), nullable=False),
        # 用户裁决①：首建即 varchar(64)（v1.27 冻结口径 varchar(16) 的放宽随钉正批注记）
        sa.Column('model_alias', sa.String(length=64), nullable=False),
        sa.Column('model_name', sa.String(length=64), nullable=False),
        sa.Column('prompt_version', sa.String(length=64), nullable=False),
        sa.Column('agent_spec_version', sa.String(length=64), nullable=False),
        sa.Column('config_snapshot', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('item_total', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('item_passed', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('score', sa.Numeric(precision=6, scale=4), nullable=True),
        sa.Column('usage', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('cost_usd', sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'eval_items',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('eval_run_id', sa.Uuid(), nullable=False),
        sa.Column('item_ref', sa.String(length=128), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('expected', sa.Text(), nullable=True),
        sa.Column('actual', sa.Text(), nullable=True),
        sa.Column('judge_method', sa.String(length=16), nullable=False),
        sa.Column('passed', sa.Boolean(), nullable=True),
        sa.Column('score', sa.Numeric(precision=6, scale=4), nullable=True),
        sa.Column('latency_ms', sa.Integer(), nullable=True),
        sa.Column('meta', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['eval_run_id'], ['eval_runs.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    # 恰一普通索引（非 UNIQUE——多维多行 (run, item_ref) 允许多行，D5 镜像回写）
    op.create_index('idx_eval_items_run', 'eval_items', ['eval_run_id'], unique=False)


def downgrade() -> None:
    """先 drop 索引再 drop 两表（eval_items 先于 eval_runs——FK 依赖方向）。"""
    op.drop_index('idx_eval_items_run', table_name='eval_items')
    op.drop_table('eval_items')
    op.drop_table('eval_runs')

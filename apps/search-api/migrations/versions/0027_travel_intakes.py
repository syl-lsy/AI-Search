"""turn_intakes 问询门挂起行表（travel 批次 5 双门链路——travel-OQ-9 定案）

Revision ID: 0027
Revises: 0026
Create Date: 2027-01-01

0027_travel_intakes（data-model.md §1.24 + §4 迁移表 0026_travel_intakes 行；
travel T3 批次 5 双门链路工单 T5-A；REQ-079/travel-OQ-9；钉定书
`docs/research/travel-b5-interface-sheet-20270101.md` §三 A10）：

- **编号映射注（沿 0014_b22_hitl_gate 先例）**：契约迁移表用逻辑名
  0026_travel_intakes（data-model.md §1.24 登记名；〔v1.50 原位勘误钉注
  （2027-01-01）：物理编号顺延为 0027_travel_intakes——批次 4 已实占物理 0026
  〔0026_travel_domain_cards〕，与 §4 迁移链 v1.49 顺延钉注同源；实际编号取届时链尾
  下一号、开工前 `make db-current` 实证，docstring 映射注沿 0014 先例〕；
  本会话双实证：`ls apps/search-api/migrations/versions/` → 0026 在档、目录物理链尾
  =0026；`make db-current` → 0025〔0026 文件已交付未对该库 upgrade，`make db-upgrade`
  推进 0026 后本迁移取链尾下一号衔接，未为凑号改历史链〕）；
- 建表 **turn_intakes**（§1.24 DDL 原文逐字，11 列）：intake 问询门挂起行与 brief
  持久化——一轮回一行（UNIQUE(turn_id)）；线程级可查是纠错通道 B 的依赖（查询走
  JOIN turns.thread_id、**无 thread_id 冗余列**——§1.20 turn_approvals 口径）；
  **轮级挂起态复用 turns.status=awaiting_approval（零新状态值）**，与 trip_approval
  门以载体区分（审批=turn_approvals 行、问询=本表行）；
- **UNIQUE(turn_id)**（uq_turn_intakes_turn）一轮一行 + **超时部分索引**
  idx_turn_intakes_expiry (expires_at) WHERE status='pending' AND expires_at IS
  NOT NULL（travel-OQ-14：偏好「提问后继续」关闭缺省=expires_at NULL=一直挂起，
  NULL 行结构性不进扫描判据；扫描器=B22 30s cron 同体扩展消费本表）；除二者外
  零索引（无历史/列表查询需求——§1.20 :651 取舍注同源）；
- **overrides/inherited_from_turn_id 两审计列**：通道 A intake_overrides 载荷快照
  （regenerate 提交值原样留痕）/ 通道 B 继承源轮审计串联（**无 FK**——继承引用是
  审计串联语义而非生命周期从属，源轮删除不影响本行）；
- **G3 约束**：`spec.travel.enabled=false`（缺省灰度）期间 mode=travel 一律 400001、
  本表零写入零读取——迁移建空表不触任何既有读写路径，fast/deep 逐字节现状；
- downgrade = drop 表（brief/答案数据丢失属可接受回退，§1.24 :910 downgrade 注）。

与 0028_user_preferences 同批、两迁移各自独立（§1.25 迁移注顺延沿用；0028 归
REST 面工单 B8——钉定书 §三 零交集表）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0014/0017/0018/0026 先例；
0015 源文件丢失重建教训——落地即提交）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy import text

# revision identifiers, used by Alembic.
revision: str = '0027'
down_revision: Union[str, Sequence[str], None] = '0026'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """turn_intakes 建表 + UNIQUE(turn_id) + 超时部分索引一体（11 列 §1.24 逐字）。"""
    op.create_table(
        'turn_intakes',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column(
            'turn_id',
            sa.Uuid(),
            sa.ForeignKey('turns.id', ondelete='CASCADE'),
            nullable=False,
        ),
        sa.Column('status', sa.String(16), nullable=False, server_default='pending'),
        sa.Column('intent', sa.String(20), nullable=False),
        sa.Column('brief', JSONB(), nullable=False),
        sa.Column('missing_fields', JSONB(), nullable=False, server_default=text("'[]'")),
        sa.Column('overrides', JSONB(), nullable=True),
        sa.Column(
            'requested_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text('now()'),
        ),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('inherited_from_turn_id', sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    # UNIQUE(turn_id)：一轮一行（§1.16 turn_feedback/§1.20 turn_approvals 先例——
    # 唯一索引而非列级约束）
    op.create_index('uq_turn_intakes_turn', 'turn_intakes', ['turn_id'], unique=True)
    # 超时扫描器判据面（§1.24 OQ-14）：WHERE status='pending' AND expires_at IS NOT NULL
    op.create_index(
        'idx_turn_intakes_expiry',
        'turn_intakes',
        ['expires_at'],
        postgresql_where=text("status = 'pending' AND expires_at IS NOT NULL"),
    )


def downgrade() -> None:
    """drop 表+两索引（brief/答案数据丢失属可接受回退——§1.24 downgrade 注原文）。"""
    op.drop_index('idx_turn_intakes_expiry', table_name='turn_intakes')
    op.drop_index('uq_turn_intakes_turn', table_name='turn_intakes')
    op.drop_table('turn_intakes')

"""user_preferences 用户偏好键值表（travel 批次 5——「提问后继续」开关承载）

Revision ID: 0028
Revises: 0027
Create Date: 2027-01-01

0028_user_preferences（data-model.md §1.25 + §4 迁移表 0027_user_preferences 行；
travel T3 批次 5 REST 面 B8 工单；REQ-079/OQ-14；钉定书
`docs/research/travel-b5-interface-sheet-20270101.md` §三 B8）：

- **编号映射注（沿 0014_b22_hitl_gate 先例）**：契约迁移表用逻辑名
  0027_user_preferences（data-model.md §4 v1.45 登记/v1.49 顺延钉注——批次 4 已实占
  物理 0026〔0026_travel_domain_cards〕，契约逻辑名 0027_user_preferences 物理顺延为
  **0028**；开工前 `make db-current` 实证链尾 0026〔upgrade 至 0026 后〕，本迁移取
  届时链尾下一号衔接，未为凑号改历史链；钉定书 §二.1 定案）；
- 建表 **user_preferences**（§1.25 DDL 原文逐字，5 列）：通用用户偏好键值形态——
  未来新增用户偏好落新 pref_key 行免再建表；首键 `travel.intake.ask_continue` 承载
  「提问后继续」开关（api.md §9.1/§9.2；运行态消费面=turn_intakes.expires_at 写入
  判据——归 0027_turn_intakes 批次 5 同批）；
- **UNIQUE(user_id, pref_key)**（uq_user_preferences_user_key）一用户一键一行
  （唯一索引而非列级约束——§1.16 turn_feedback 先例）；除二者外零索引（§1.25 无
  查询索引登记——GET 按 (user_id, pref_key) 走唯一索引）；
- **零 seed 行**（travel-OQ-14 钉注）：首键缺省 `{"enabled": false}`（关闭=intake
  sheet 一直挂起=现状语义）——**运行时用户数据、非 init 种子**：迁移不 seed 行；
  GET 无行回落缺省 false 不建行（api.md §9.1 读不写），PUT upsert 建行（§9.2）；
- downgrade = drop 表（偏好数据丢失属可接受回退——GET 回落缺省语义无损，§1.25
  downgrade 注原文）。

与 0027_travel_intakes 同批、两迁移各自独立（§1.25 迁移注：turn_intakes 归双门
链路工单、user_preferences 归 REST 面工单——钉定书 §三 零交集表）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0014/0017/0018/0026 先例；
0015 源文件丢失重建教训——落地即提交）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = '0028'
down_revision: Union[str, Sequence[str], None] = '0027'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """user_preferences 建表 + UNIQUE(user_id, pref_key) 一体（零 seed 行）。"""
    op.create_table(
        'user_preferences',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('pref_key', sa.String(64), nullable=False),
        sa.Column('pref_value', JSONB(), nullable=False),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text('now()'),
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    # UNIQUE(user_id, pref_key)：一用户一键一行（§1.16 turn_feedback 先例——
    # 唯一索引而非列级约束）
    op.create_index(
        'uq_user_preferences_user_key',
        'user_preferences',
        ['user_id', 'pref_key'],
        unique=True,
    )


def downgrade() -> None:
    """drop 表（偏好数据丢失属可接受回退——GET 回落缺省语义无损）。"""
    op.drop_index('uq_user_preferences_user_key', table_name='user_preferences')
    op.drop_table('user_preferences')

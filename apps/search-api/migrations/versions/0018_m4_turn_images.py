"""m4 turn images (turn_images 附图表 + turns.vision_note 转写文字列)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-01

0018_m4_turn_images（data-model.md §1.22 v1.29 + §4 迁移表；M4 批次 3 s1 落地，
规格 `.zcode/tmp/m4-b3-multimodal-spec-20261201.md` §3 逐字；REQ-025 附图提问）：

- **编号映射注（沿 0012/0013/0014/0015/0016/0017 先例）**：契约迁移表逻辑名为
  §4 迁移表行占位，本迁移取实际下一号 **0018** 为其实建，衔接链尾；
- **建表一件**（§1.22 DDL 逐字）：turn_images 八列——id uuid4 ORM 客户端承接
  （DDL 无 db 端 DEFAULT）/ turn_id FK→turns ON DELETE CASCADE（删轮级联删行，
  用户裁决④）/ user_id 裸列无 FK（读取面归属过滤）/ position smallint 0~2
  （应用层校验承担，零 CHECK——0017 同规则）/ content_type varchar(16) MIME
  四值 / ext varchar(8) / object_key text（MinIO `turns/{user_id}/{turn_id}/
  {image_id}.{ext}`，复用 bucket_snapshot 桶）/ size_bytes integer ≤5MB 应用层闸 /
  sha256 char(64) 解码后原始字节摘要（**F12：不去重、仅观测——禁 unique(sha256)**）；
- **索引面恰二**：uq_turn_images_turn_position 为 **UNIQUE(turn_id, position)**
  （一轮一位唯一）；idx_turn_images_user 为普通索引（user 域读取面）；
- **增列一件**：turns.vision_note TEXT NULL（仅附图且转写成功非空落值、不回填
  旧轮、无索引——TurnRunner 图外前置步骤短事务写）；
- downgrade=drop 表 + drop 列。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0017 先例）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0018'
down_revision: Union[str, Sequence[str], None] = '0017'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """建 turn_images 表 + 两索引 + turns.vision_note 增列（§1.22 DDL 逐字）。"""
    op.create_table(
        'turn_images',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('turn_id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('position', sa.SmallInteger(), nullable=False),
        sa.Column('content_type', sa.String(length=16), nullable=False),
        sa.Column('ext', sa.String(length=8), nullable=False),
        sa.Column('object_key', sa.Text(), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.CHAR(length=64), nullable=False),
        sa.ForeignKeyConstraint(['turn_id'], ['turns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_turn_images_turn_position', 'turn_images', ['turn_id', 'position'], unique=True
    )
    op.create_index('idx_turn_images_user', 'turn_images', ['user_id'], unique=False)
    op.add_column('turns', sa.Column('vision_note', sa.Text(), nullable=True))


def downgrade() -> None:
    """先 drop 列再 drop 索引与表（turns.vision_note 独立回退）。"""
    op.drop_column('turns', 'vision_note')
    op.drop_index('idx_turn_images_user', table_name='turn_images')
    op.drop_index('uq_turn_images_turn_position', table_name='turn_images')
    op.drop_table('turn_images')

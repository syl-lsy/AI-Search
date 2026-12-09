"""m6 memory p1 (turns.memory_hits 记忆命中投影列)

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-08

0022_m6_memory_p1（memory-data-model.md §5 v1.1 增列 + §8 v1.8 钉注「0006 实施编号
应为 0022 起沿 v1.5 防误撞先例」；M6 批次 6 MB4/REQ-040 落地）：

- **编号映射注（沿 0019 先例）**：契约迁移表逻辑名 `0006` 为 memory-data-model.md
  §5 行占位（立项文档 §5 批次 6 行所写 `0020_m6_memory_p1` 编号已被 REQ-071 占用
  ——§8 v1.8 核对钉注防误撞），本迁移取实际链尾下一号 **0022** 为其实建；
- **增列一件**：turns.memory_hits JSONB NOT NULL DEFAULT '{}'（SSE memory 事件的
  终态投影源——内容 {"profile_used": bool, "items": [{memory_id, text_head(≤80
  chars), category, channel, score}][, "truncated": true]}；TurnRunner 注入完成即
  写一次（不再变化），终态 GET /turns/{id} memory_hits 字段返回（api.md §2.5）；
  无痕轮恒 {"profile_used": false, "items": []}（不注入即无命中）；存量轮保持
  '{}' 缺省（M5 及之前无此投影形态，2.5 投影侧归一空命中形态）；
- downgrade=drop 列（全量可逆）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0019/0020/0021 先例）。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = '0022'
down_revision: Union[str, Sequence[str], None] = '0021'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """turns.memory_hits 增列（jsonb NOT NULL DEFAULT '{}'——存量轮零回填）。"""
    op.add_column(
        'turns',
        sa.Column('memory_hits', JSONB(), nullable=False, server_default=sa.text("'{}'")),
    )


def downgrade() -> None:
    op.drop_column('turns', 'memory_hits')

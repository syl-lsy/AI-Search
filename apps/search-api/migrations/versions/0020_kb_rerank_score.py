"""kb rerank score (sources.rerank_score 相关性分落痕列)

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-05

0020_kb_rerank_score（data-model.md §1.5 v1.32 + §4 迁移表 v1.32；REQ-071 KB
相关性硬底线标定数据载体，实施归批 0.5——只加列不写值，写侧归批 2）：

- **编号映射注（沿 0002/0003/0012/0013/0019 先例）**：契约迁移表逻辑名
  `00XX_kb_rerank_score` 为 data-model.md §4 链尾下一号的占位，本迁移取实际
  **0020** 为其实建（0019_m5_memory 为现行链尾，开工前 `make db-current` 核实）；
- **增列一件**：sources.rerank_score numeric(6,4) NULL（§1.5 v1.32）——reranker
  相关性分，web/KB 行均写；rerank 未跑、失败兜底或单条无分时为 null（**必须
  nullable**：无分不是「不相关」的证据，底线过滤面按 null 不过滤）；列语义与
  `score` 正交——`score` 为 KB 行 RRF 序数分/web 行源 relevance 分（§1.5 钉正），
  本列仅 reranker 分；
- downgrade=drop column，无数据回填（rerank 分为派生观测值，可重算——§4 注）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0017/0018/0019 先例）。
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0020'
down_revision: Union[str, Sequence[str], None] = '0019'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """sources 增列 rerank_score numeric(6,4) NULL（零回填、无索引）。"""
    op.add_column(
        'sources',
        sa.Column('rerank_score', sa.Numeric(precision=6, scale=4), nullable=True),
    )


def downgrade() -> None:
    """drop column（派生观测值，丢弃属可接受回退——契约 §4 注）。"""
    op.drop_column('sources', 'rerank_score')

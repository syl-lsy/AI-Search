"""b22 turn query type (vector-leg calibration audit trail)

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-29

0015_b22_turn_query_type（data-model.md §1.3 query_type 行 + §4 迁移表 0015 行；
B22 前置③向量腿落痕批 v1.24，纯落痕零行为变更 G3；**重建注**：本文件源文件曾
丢失（git 历史从未提交、仅 __pycache__ 残留），按 data-model v1.24 契约规格与
残留字节码原文重建，2026-11-29；dev DB 已应用至 0015，文件归位即与库对齐，无需
库侧动作）：

- **编号映射注（沿 0012/0013/0014 先例）**：契约迁移表逻辑名
  0015_b22_turn_query_type（§4 v1.24 注：0015 预留给本行、实施前不锁号）；经
  `make db-current` 实证链尾=0014（2026-11-29），本迁移取实际下一号 **0015**，
  衔接链尾，未为凑号改历史链；
- **turns 增列 query_type varchar(16) nullable**：轮次题型
  factoid | list | comparison | multi_facet | temporal | how_to | navigational |
  other（与 app.agent.state.QueryType 逐字一致）；TurnRunner 终态落库时自
  final_state 写入，rewrite 前失败轮为 null；审计/标定按题型分组用，**无查询过滤
  需求不建索引**；无 CHECK（§4 规则：取值合法性由应用层 schema 校验承担）；
- **不回填**：存量行保持 null（历史轮无题型留痕，标定按新增行分组）；
- downgrade=drop 列（题型数据丢失属 schema 回退可接受语义，§4 0015 行原文）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0015'
down_revision: Union[str, Sequence[str], None] = '0014'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """turns 增列 query_type varchar(16) nullable（不回填、无索引、无 CHECK）。"""
    op.add_column(
        'turns',
        sa.Column('query_type', sa.String(16), nullable=True),
    )


def downgrade() -> None:
    """drop 列（题型数据丢失属可接受回退语义）。"""
    op.drop_column('turns', 'query_type')

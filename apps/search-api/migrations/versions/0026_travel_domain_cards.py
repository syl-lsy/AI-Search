"""travel 域卡独立列（turns.travel_domain_cards jsonb 单列——travel-OQ-16 定案）

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-31

0026_travel_domain_cards（钉定书 `docs/research/travel-b4-interface-sheet-20261231.md`
§一写侧形态；plan 批次 4 四专家运行时单元；M8 travel 旅游规划子图）：

- **turns 增列 travel_domain_cards jsonb（nullable、无 default、零回填、零索引）**：
  OQ-16 三选一定案=独立列——域卡=轮级中间态（resume 读侧=单轮一次性读），OQ-9
  立新表的两条判据（线程级可查/表单答案远大于四值 choice）对域卡均不成立；
  turns 表 jsonb 语义列家法先例=memory_hits/followups/timing/usage（data-model
  §1.3，「新轮域载荷=语义列」）；R-T6「JSON 列零 DDL 变更倾向」家族口径。
- **列 shape**：对象 map（按域键）``{"transport": {…}, "hotel": {…}, "attraction":
  {…}, "dining": {…}}``——与 state 键 travel_domain_cards 的 list 形态**有意不同**
  （map 形态承接按域单键原子更新语义；批次 5 读侧注入时 map→list 转换，钉定书
  显式登记防批次 5 误读同形状）。
- **线程删除随 turns 行 FK CASCADE 回收**（turns 从属 threads，0001 原链）——零
  清理动作。写侧消费面=tools/travel/persist.py persist_domain_card（TravelExpertGate
  卡校验通过回调内即时写——落盘即持久化，OQ-16）。

ORM 同步：app/db/models/turn.py 增列声明（alembic check 零漂移面）。
归属注：迁移与 ORM 扩列按钉定书⑨归 C 路迁移批；本件系 B 路四专家运行时单元的
最小先行件（persist 写侧依赖列在位），归属偏差已在 WorkReport notes 登记，文档批
同步 data-model.md。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0017/0018/0024/0025 先例）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

# revision identifiers, used by Alembic.
revision: str = '0026'
down_revision: Union[str, Sequence[str], None] = '0025'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = 'turns'
_COLUMN = 'travel_domain_cards'


def upgrade() -> None:
    """turns 增列 travel_domain_cards jsonb（nullable、无 default、零回填、零索引）。"""
    op.add_column(_TABLE, sa.Column(_COLUMN, JSONB(), nullable=True))


def downgrade() -> None:
    """逆向：drop 该列（域卡为可再生产物——重跑 travel 轮即重建，零数据保全义务）。"""
    op.drop_column(_TABLE, _COLUMN)

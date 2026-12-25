"""m7 filegen artifacts（content_type 64→120 + turn_id FK ON DELETE CASCADE）

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-23

0025_m7_filegen（data-model.md §1.9 v1.42 迁移判定 + OQ-70/OQ-71 裁决；
plan `.zcode/plans/plan-m7-filegen-20261223.md` 批次 2 单元①；M7 对话内文件生成）：

- **content_type varchar(64)→varchar(120)**（OQ-70，2026-12-23 确认点②）：xlsx/docx
  标准 MIME 类型名 71 字符超 64（如
  `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`），file_gen
  三类一律登记标准类型名、不用短别名。单列宽化、无数据回填——存量行 content_type
  均 ≤64（report='text/markdown'/code_output 白名单短名），PG varchar 宽化为纯
  catalog 变更零表重写；契约只钉 DDL 意图（data-model §1.9 v1.42 迁移判定注），
  迁移 SQL 文件归本批（批次 2）。
- **artifacts.turn_id FK NO ACTION→ON DELETE CASCADE**（删线程 500 预存缺陷治本）：
  0012 建表时 turn_id 为裸 FK（`sa.ForeignKeyConstraint(['turn_id'], ['turns.id'])`，
  PG 默认 confdeltype='a' NO ACTION）——`ThreadService.delete_thread` 的显式级联链
  **先删该线程全部 turns**（thread_service.py DELETE turns → DELETE threads），线程
  带产物行时删 turns 撞 `artifacts_turn_id_fkey`
  （`ForeignKeyViolationError: Key (id)=… is still referenced from table "artifacts"`，
  REST 面表现为删线程 500）。0024 对 memory_extraction_jobs.thread_id 已以同名重建
  方式补 CASCADE（先例），本迁移同法：drop 既有约束 → 以**同名**重建 + ondelete=
  'CASCADE'（约束名保持 PG 默认匿名名不变，诊断信息零漂移）。产物行是轮次从属物
  （rel_path 锚定 threads/{thread_id}/ 轮次子目录），轮删不连带删产物在
  「先删 turns 的显式级联链」下无可达路径，CASCADE 与行语义一致。
- **downgrade 双向可逆**：content_type 120→64（若存量行已落 >64 字符的标准 MIME 名
  会因超宽被 PG 拒绝——回退语义=放弃 M7 file_gen 登记，与「回退即下线 file_gen」
  一致；M7 前存量行全 ≤64 零风险）；FK drop → 还原无 ondelete 裸 FK（0012 原态，
  confdeltype='a'）。零数据迁移、零索引变更、零列新增。

ORM 同步：app/db/models/artifact.py `String(120)` + `ForeignKey("turns.id",
ondelete="CASCADE")`（`alembic check` 零漂移面）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0017/0018/0024 先例）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0025'
down_revision: Union[str, Sequence[str], None] = '0024'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: 0012 建表时 PG 为匿名 FK 生成的默认约束名（drop/重建共用，保持约束名稳定；
#: 0024 同款先例）
_FK_NAME = 'artifacts_turn_id_fkey'
_TABLE = 'artifacts'


def upgrade() -> None:
    """content_type 宽化至 120 + turn_id FK 重建为 ON DELETE CASCADE。"""
    op.alter_column(
        _TABLE,
        'content_type',
        existing_type=sa.String(64),
        type_=sa.String(120),
        existing_nullable=False,
    )
    op.drop_constraint(_FK_NAME, _TABLE, type_='foreignkey')
    op.create_foreign_key(
        _FK_NAME,
        _TABLE,
        'turns',
        ['turn_id'],
        ['id'],
        ondelete='CASCADE',
    )


def downgrade() -> None:
    """逆向：还原 0012 原态（content_type varchar(64) + turn_id 裸 FK NO ACTION）。"""
    op.drop_constraint(_FK_NAME, _TABLE, type_='foreignkey')
    op.create_foreign_key(
        _FK_NAME,
        _TABLE,
        'turns',
        ['turn_id'],
        ['id'],
    )
    op.alter_column(
        _TABLE,
        'content_type',
        existing_type=sa.String(120),
        type_=sa.String(64),
        existing_nullable=False,
    )

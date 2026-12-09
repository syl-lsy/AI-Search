"""memory extraction jobs fk cascade（memory_extraction_jobs.thread_id → threads
补 ON DELETE CASCADE）

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-09

0024_memory_job_fk_cascade（缺陷修复迁移；memory-data-model.md §4.2 + §8 v1.9 钉正）：

- **缺陷背景（2026-12-09）**：0019 建 memory_extraction_jobs 时 thread_id 外键为
  裸 FK（`sa.ForeignKeyConstraint(['thread_id'], ['threads.id'])`，PG 默认
  confdeltype='a' NO ACTION）。M6 记忆抽取管道上线后线程会落 job 行，而
  `ThreadService.delete_thread` 的显式级联链（先删 turns 再删 threads）不覆盖本表——
  删线程时 `DELETE FROM threads` 撞 FK violation
  （`memory_extraction_jobs_thread_id_fkey`），REST 面表现为侧边栏删除线程 500。
- **修复选择=CASCADE（而非先删 jobs）**：job 行是**纯线程从属物**（status/candidates/
  usage 全为该线程抽取产物，脱离线程无独立语义），与其他从属表（turns / artifacts /
  turn_approvals / turn_images 等）的 CASCADE 口径一致；DB 级约束兜底也覆盖 service
  级联链遗漏的旁路写入（如后台 worker 直落 job 行）。0019 同迁移内
  memory_events.job_id 已用 ondelete='SET NULL'，说明级联声明是项目既有惯例，本条
  为遗漏。
- **本迁移**：drop 既有约束（PG 默认名 memory_extraction_jobs_thread_id_fkey）→
  以**同名**重建 + ondelete='CASCADE'（约束名保持不变，运维脚本/诊断信息零漂移）；
  downgrade 逆向：drop 同名约束 → 还原为无 ondelete 的裸 FK（0019 原态，confdeltype
  'a'）。零数据迁移、零索引变更、零列变更。
- ORM 同步：app/db/models/memory.py `ForeignKey("threads.id", ondelete="CASCADE")`
  （`alembic check` 零漂移面）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0017/0018/0019 先例）。
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0024'
down_revision: Union[str, Sequence[str], None] = '0023'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

#: 0019 建表时 PG 为匿名 FK 生成的默认约束名（drop/重建共用，保持约束名稳定）
_FK_NAME = 'memory_extraction_jobs_thread_id_fkey'
_TABLE = 'memory_extraction_jobs'


def upgrade() -> None:
    """thread_id → threads FK 重建为 ON DELETE CASCADE（删线程级联清 job 行）。"""
    op.drop_constraint(_FK_NAME, _TABLE, type_='foreignkey')
    op.create_foreign_key(
        _FK_NAME,
        _TABLE,
        'threads',
        ['thread_id'],
        ['id'],
        ondelete='CASCADE',
    )


def downgrade() -> None:
    """逆向：还原 0019 原态裸 FK（无 ondelete，confdeltype='a' NO ACTION）。"""
    op.drop_constraint(_FK_NAME, _TABLE, type_='foreignkey')
    op.create_foreign_key(
        _FK_NAME,
        _TABLE,
        'threads',
        ['thread_id'],
        ['id'],
    )

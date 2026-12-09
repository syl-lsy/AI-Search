"""kb images (kb_images 知识库图片元数据表)

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-08

0023_kb_images（data-model.md §1.23 v1.34 + §4 迁移表；KB 图片管线批 2 落地，
REQ-072/A58；规格 `.zcode/plans/plan-kb-image-pipeline-20261208.md` §8.3）：

- **编号映射注（沿 0012/0013/0014 先例）**：契约迁移表逻辑名为 **0022_kb_images**，
  但开工时 `alembic heads` 实证链尾=0022_m6_memory_p1（M6 线并行占用 0022，契约
  §4 v1.34 注写明「开工前以 make db-current 实证链尾为准」）——本迁移取链尾下一号
  **0023** 为其实建，down_revision='0022'，契约逻辑名 + docstring 映射注落此。
- **建表一件**（§1.23 DDL 逐字）：kb_images 二十四列——id uuid4 ORM 客户端承接 /
  user_id 裸 uuid 无 FK / doc_id FK→kb_documents ON DELETE CASCADE / node_id /
  parent_node_id / block_id / image_token / object_key / original_object_key / ext /
  content_type / width / height / size_bytes bigint default 0 / sha256 char(64) /
  status / fail_reason / text_status default 'pending' / text_source / ocr_text /
  caption / chunk_id FK→kb_chunks ON DELETE SET NULL / ticket_hash char(64) /
  ticket_expires_at / created_at / updated_at。
- **索引面恰五**：uq_kb_images_doc_node UNIQUE(doc_id,node_id)（重入队幂等）/
  uq_kb_images_ticket_hash 部分唯一 `WHERE ticket_hash IS NOT NULL` /
  idx_kb_images_user_doc / idx_kb_images_chunk / idx_kb_images_doc_parent。
- **零 CHECK**（§4 规则——status/text_status/fail_reason 值域与 MIME 白名单由应用层
  schema 校验承担）。
- downgrade=drop table（图片元数据丢失属可接受回退；MinIO 对象残留挂 best-effort
  清理——§1.2/§1.22 同先例）。

全部语句为 op.* 常量字面量（零 SQL 文本拼接，0017/0018 先例）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0023'
down_revision: Union[str, Sequence[str], None] = '0022'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """建 kb_images 表 + 五索引（§1.23 DDL 逐字）。"""
    op.create_table(
        'kb_images',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('doc_id', sa.Uuid(), nullable=False),
        sa.Column('node_id', sa.String(length=128), nullable=False),
        sa.Column('parent_node_id', sa.String(length=128), nullable=True),
        sa.Column('block_id', sa.String(length=64), nullable=False),
        sa.Column('image_token', sa.String(length=128), nullable=False),
        sa.Column('object_key', sa.Text(), nullable=True),
        sa.Column('original_object_key', sa.Text(), nullable=True),
        sa.Column('ext', sa.String(length=8), nullable=True),
        sa.Column('content_type', sa.String(length=16), nullable=True),
        sa.Column('width', sa.Integer(), nullable=True),
        sa.Column('height', sa.Integer(), nullable=True),
        sa.Column('size_bytes', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('sha256', sa.CHAR(length=64), nullable=True),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('fail_reason', sa.String(length=32), nullable=True),
        sa.Column('text_status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('text_source', sa.String(length=8), nullable=True),
        sa.Column('ocr_text', sa.Text(), nullable=True),
        sa.Column('caption', sa.Text(), nullable=True),
        sa.Column('chunk_id', sa.Uuid(), nullable=True),
        sa.Column('ticket_hash', sa.CHAR(length=64), nullable=True),
        sa.Column('ticket_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['doc_id'], ['kb_documents.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['chunk_id'], ['kb_chunks.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('uq_kb_images_doc_node', 'kb_images', ['doc_id', 'node_id'], unique=True)
    op.create_index(
        'uq_kb_images_ticket_hash',
        'kb_images',
        ['ticket_hash'],
        unique=True,
        postgresql_where=sa.text('ticket_hash IS NOT NULL'),
    )
    op.create_index('idx_kb_images_user_doc', 'kb_images', ['user_id', 'doc_id'], unique=False)
    op.create_index('idx_kb_images_chunk', 'kb_images', ['chunk_id'], unique=False)
    op.create_index('idx_kb_images_doc_parent', 'kb_images', ['doc_id', 'parent_node_id'], unique=False)


def downgrade() -> None:
    """drop 五索引与表（§1.23：图片元数据丢失属可接受回退）。"""
    op.drop_index('idx_kb_images_doc_parent', table_name='kb_images')
    op.drop_index('idx_kb_images_chunk', table_name='kb_images')
    op.drop_index('idx_kb_images_user_doc', table_name='kb_images')
    op.drop_index('uq_kb_images_ticket_hash', table_name='kb_images')
    op.drop_index('uq_kb_images_doc_node', table_name='kb_images')
    op.drop_table('kb_images')

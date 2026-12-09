"""kb_images 表 ORM（data-model.md §1.23 v1.34，迁移 0023_kb_images；REQ-072/A58）。

一图一行：净化件二进制落 MinIO（`kb/{user}/{doc}/img/{block_id}.{ext}`），DB 行只存
元数据 / 对象键 / 状态机字段。**后端全程不解码像素**（沙箱解码校验 + 重编码净化的
产物才是本表对象，img-OQ-03=F1）。

状态机（§1.23 票据状态机与用途绑定）：`pending → fetched → stored`；任一阶段失败
`failed`（终态，重试归下一导入轮）。票据只存 sha256（`ticket_hash`，部分唯一索引）、
`stored`/`failed` 终态把 `ticket_hash` 置 null。

表名复数、类名单数（turn_feedback/turn_images 先例）；无 CHECK（§4 规则——status/
text_status/fail_reason 值域与 MIME 白名单由应用层 schema 校验承担）。
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CHAR, DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

#: status 三态 + failed（§1.23；字符串无 CHECK）
KbImageStatus = str
#: fail_reason 封闭枚举（**零飞书错误原文、零 payload**）
KB_IMAGE_FAIL_REASONS: frozenset[str] = frozenset(
    {
        "sandbox_unavailable",
        "sandbox_disabled",
        "download_failed",
        "image_invalid",
        "store_failed",
    }
)
#: text_status 四态（批 3 文本化段消费；本批恒 pending）
KB_IMAGE_TEXT_STATUSES: frozenset[str] = frozenset({"pending", "done", "empty", "failed"})


class KbImage(Base):
    """知识库图片元数据行（§1.23：一图一行，`stored` 后才可被展示）。"""

    __tablename__ = "kb_images"
    __table_args__ = (
        # 文档重入队 / 重导幂等（同块同文档恒一行）
        Index("uq_kb_images_doc_node", "doc_id", "node_id", unique=True),
        # 票据摘要部分唯一（非票据行不占唯一性；两行不可能共享同一票据）
        Index(
            "uq_kb_images_ticket_hash",
            "ticket_hash",
            unique=True,
            postgresql_where=text("ticket_hash IS NOT NULL"),
        ),
        Index("idx_kb_images_user_doc", "user_id", "doc_id"),
        Index("idx_kb_images_chunk", "chunk_id"),
        # 答案出图路径②：父节点文本 chunk 命中带出其下图片（批 3 消费）
        Index("idx_kb_images_doc_parent", "doc_id", "parent_node_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column()
    doc_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("kb_documents.id", ondelete="CASCADE")
    )
    node_id: Mapped[str] = mapped_column(String(128))
    parent_node_id: Mapped[str | None] = mapped_column(String(128))
    block_id: Mapped[str] = mapped_column(String(64))
    image_token: Mapped[str] = mapped_column(String(128))
    object_key: Mapped[str | None] = mapped_column(Text)  # 净化件对象键
    original_object_key: Mapped[str | None] = mapped_column(Text)  # 原图对象键（审计）
    ext: Mapped[str | None] = mapped_column(String(8))
    content_type: Mapped[str | None] = mapped_column(String(16))
    width: Mapped[int | None] = mapped_column(Integer())
    height: Mapped[int | None] = mapped_column(Integer())
    size_bytes: Mapped[int] = mapped_column(BigInteger(), server_default=text("0"))
    sha256: Mapped[str | None] = mapped_column(CHAR(64))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    fail_reason: Mapped[str | None] = mapped_column(String(32))
    text_status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    text_source: Mapped[str | None] = mapped_column(String(8))
    ocr_text: Mapped[str | None] = mapped_column(Text)
    caption: Mapped[str | None] = mapped_column(Text)
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("kb_chunks.id", ondelete="SET NULL")
    )
    ticket_hash: Mapped[str | None] = mapped_column(CHAR(64))
    ticket_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


def image_backfill_meta(
    *,
    total: int,
    stored: int,
    failed: dict[str, int],
    truncated: int = 0,
    sandbox: str | None = None,
) -> dict[str, Any]:
    """`parse_meta.feishu.image_backfill` 块（§1.7 v1.34 ②；0 值省略键）。

    形态：`{enabled: true[, sandbox: "disabled"], total, stored, failed: {reason: n}[, truncated]}`
    —— `enabled` 恒显式（本函数只在开关开启时被调用）；`failed` 只在非空时携带。
    """
    block: dict[str, Any] = {"enabled": True}
    if sandbox:
        block["sandbox"] = sandbox
    block["total"] = int(total)
    block["stored"] = int(stored)
    if failed:
        block["failed"] = {str(key): int(value) for key, value in failed.items()}
    if truncated:
        block["truncated"] = int(truncated)
    return block

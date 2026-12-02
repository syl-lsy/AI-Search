"""turn_images 表 ORM（data-model.md §1.22，0018_m4_turn_images；REQ-025 M4 批次 3）。

附图登记行：建轮请求事务内随 bind_turn_images 落行（对象先于记录——put 成功才建行）；
turn 删除经 FK CASCADE 级联删行（用户裁决④），线程删除再由 purger best-effort 清
MinIO `turns/{user_id}/{turn_id}/` 前缀对象。表名复数、类名单数（turn_feedback.py:20
先例）；UNIQUE(turn_id, position) 一轮一位（position 0~2 应用层校验承担，零 CHECK
——0017 同规则）；user_id 裸列无 FK（读取面归属过滤，与指令列清单一致）；sha256
为解码后原始字节摘要——**F12：不去重、仅观测**（禁 unique(sha256) 唯一索引、禁以
摘要去重）。列名 position 为 PostgreSQL 低保留度普通词，SQLAlchemy 映射无冲突。
"""
import uuid

from sqlalchemy import CHAR, ForeignKey, Index, Integer, SmallInteger, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TurnImage(Base):
    """轮次附图登记行（§1.22：一图一行，position=request 序 0..2）。"""

    __tablename__ = "turn_images"
    __table_args__ = (
        # UNIQUE(turn_id, position)：一轮一位（§1.22 DDL「CREATE UNIQUE INDEX
        # uq_turn_images_turn_position」——DB 侧去重守卫与 schema max_length=3 双保险）
        Index("uq_turn_images_turn_position", "turn_id", "position", unique=True),
        Index("idx_turn_images_user", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("turns.id", ondelete="CASCADE")
    )
    # 裸 uuid 无 FK（读取面归属过滤；与指令列清单一致——§1.22）
    user_id: Mapped[uuid.UUID] = mapped_column()
    position: Mapped[int] = mapped_column(SmallInteger())
    # MIME 四值 image/png|image/jpeg|image/webp|image/gif（魔数判定回源，非请求声明值）
    content_type: Mapped[str] = mapped_column(String(16))
    ext: Mapped[str] = mapped_column(String(8))  # png|jpg|webp|gif
    # MinIO `turns/{user_id}/{turn_id}/{image_id}.{ext}`（bucket_snapshot 桶）
    object_key: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer())  # ≤5*1024*1024 应用层闸
    # 解码后原始字节摘要（char(64) hex；F12 不去重仅观测——零唯一索引）
    sha256: Mapped[str] = mapped_column(CHAR(64))

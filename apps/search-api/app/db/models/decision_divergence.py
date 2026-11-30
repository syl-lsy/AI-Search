"""decision_divergence_samples 表 ORM（data-model.md §1.21 v1.26，迁移 0016）。

decision shadow 双跑与 light 全职责路径判定不一致轮的样本留存表——供人工标注后
并回金标评测集（`score_decision_golden.py --golden` 同形 JSONL）。**仅 TurnRunner
旁路落库**（`_finish_completed` 内 `_persist_terminal` 成功后独立短事务），图节点
与 SSE 事件面零改动；只落 `completed | degraded` 终态轮；light 兜底路径轮不落。
**零 API 零事件面**（仅 `scripts/export_decision_divergence.py` 脚本读写）。

去重与生命周期：
- UNIQUE(turn_id)——一轮至多一行；随轮/线程删除 CASCADE（OQ-07）；
- UNIQUE(query_hash)——同 query+history 规范化后二次出现 `ON CONFLICT DO NOTHING`
  （日志零 query 内容，§2.3）；
- pending 部分索引 WHERE label_status='pending'——标注工作件导出面（§1.21 DDL）。
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, SmallInteger, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

#: §1.21 sample_kind：恒 divergence；预留 agreement（未来一致样本作阴性对照，零迁移）
SAMPLE_KINDS = ("divergence", "agreement")

#: §1.21 label_status 三态：pending=待标注 / labeled=已标注 / skipped=标注者弃用
LABEL_STATUSES = ("pending", "labeled", "skipped")


class DecisionDivergenceSample(Base):
    """decision/light 分歧样本行（UNIQUE(turn_id) + UNIQUE(query_hash) + pending 部分索引）。"""

    __tablename__ = "decision_divergence_samples"
    __table_args__ = (
        # UNIQUE(turn_id)：一轮至多一行（§1.21 DDL「CREATE UNIQUE INDEX
        # uq_decision_divergence_turn」；唯一索引而非列级约束——§1.20 先例）
        Index("uq_decision_divergence_turn", "turn_id", unique=True),
        # UNIQUE(query_hash)：去重键（同 query+history 规范化后二次出现不重复落行）
        Index("uq_decision_divergence_hash", "query_hash", unique=True),
        # pending 部分索引：标注工作件导出面（§1.21 DDL WHERE label_status='pending'）
        Index(
            "idx_decision_divergence_pending",
            "created_at",
            postgresql_where=text("label_status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("turns.id", ondelete="CASCADE")
    )
    sample_kind: Mapped[str] = mapped_column(
        String(16), server_default=text("'divergence'")
    )
    query: Mapped[str] = mapped_column(Text)
    query_hash: Mapped[str] = mapped_column(String(64))
    query_lang: Mapped[str] = mapped_column(String(8))
    history: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'"))
    pii_hit: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    decision_query_type: Mapped[str] = mapped_column(String(16))
    decision_search_strategy: Mapped[str] = mapped_column(String(16))
    decision_answerable: Mapped[bool] = mapped_column(Boolean)
    decision_safety_shadow: Mapped[str | None] = mapped_column(String(12))
    decision_sources: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    decision_confidence: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    light_query_type: Mapped[str] = mapped_column(String(16))
    light_search_strategy: Mapped[str] = mapped_column(String(16))
    light_answerable: Mapped[bool] = mapped_column(Boolean)
    divergence_mask: Mapped[int] = mapped_column(SmallInteger)
    rewrite_pass_count: Mapped[int] = mapped_column(SmallInteger, server_default=text("1"))
    turn_status: Mapped[str] = mapped_column(String(12))
    label_status: Mapped[str] = mapped_column(
        String(12), server_default=text("'pending'")
    )
    expected_query_type: Mapped[str | None] = mapped_column(String(16))
    expected_search_strategy: Mapped[str | None] = mapped_column(String(16))
    expected_answerable: Mapped[bool | None] = mapped_column(Boolean)
    expected_safety_shadow: Mapped[str | None] = mapped_column(String(12))
    label_note: Mapped[str | None] = mapped_column(Text)
    labeled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

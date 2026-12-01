"""eval_runs / eval_items 表 ORM（data-model.md §1.10/§1.11 v1.27，迁移 0017）。

M4 评测回归批镜像表——评测进程（app/benchmarks 管线，D1 落位定案）专属写入面，
仓库既有业务模块零消费（D1 依赖方向铁律的镜像面：eval 两表仅 benchmarks/mirror
回写与读）。写法沿 decision_divergence.py 现行范式（Mapped[] 注解 + 客户端 uuid4
default + jsonb server_default）。

列宽/枚举注（用户裁决 2026-11-30）：
- model_alias varchar(64)——0017 首建即按放宽列宽建（§1.10 v1.27 冻结口径原
  varchar(16)；放宽注随钉正批落 data-model v1.28），不产生 0018 修正迁移；
- benchmark varchar(32) 七值枚举无 CHECK——四套基线原四值 + xbench_deepsearch_2510 /
  injection_probe / kb_golden 三追加（用户裁决②，零 DDL 文档性扩展；四套基线原
  四值 + GAIA 永不入枚举口径 A12 不动）。

多维多行（D5 镜像回写规则）：每 (item, 维度) 一行 eval_items，维度名落
meta.dimension；not_applicable 行 passed=NULL score=NULL；eval_runs.score /
item_passed 只统计主判分口径（维度族 run 的 score=NULL——A33 禁跨维度聚合）；
idx_eval_items_run 为普通索引（(run, item_ref) 允许多行，data-model.md:432
CREATE INDEX 原文非 UNIQUE）。
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class EvalRun(Base):
    """评测 run 行（四套基线与维度族共用承载；usage 形状={"turns":…,"judge":…}）。"""

    __tablename__ = "eval_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    benchmark: Mapped[str] = mapped_column(String(32))
    mode: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(12))
    # ★用户裁决①：0017 首建即 varchar(64)（非先建后改）
    model_alias: Mapped[str] = mapped_column(String(64))
    model_name: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(64))
    agent_spec_version: Mapped[str] = mapped_column(String(64))
    config_snapshot: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    item_total: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    item_passed: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    score: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    usage: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class EvalItem(Base):
    """评测条目镜像行（多维多行：每 (item, 维度) 一行；not_applicable 行 passed/score=NULL）。"""

    __tablename__ = "eval_items"
    __table_args__ = (
        # 恰一普通索引（data-model.md:432 CREATE INDEX 原文非 UNIQUE——
        # 多维多行定案下 (run, item_ref) 允许多行）
        Index("idx_eval_items_run", "eval_run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    eval_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("eval_runs.id", ondelete="CASCADE")
    )
    item_ref: Mapped[str] = mapped_column(String(128))
    question: Mapped[str] = mapped_column(Text)
    expected: Mapped[str | None] = mapped_column(Text)
    actual: Mapped[str | None] = mapped_column(Text)
    judge_method: Mapped[str] = mapped_column(String(16))
    passed: Mapped[bool | None] = mapped_column(Boolean)
    score: Mapped[Decimal | None] = mapped_column(Numeric(6, 4))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    meta: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

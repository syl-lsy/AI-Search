"""turn_intakes 表 ORM（data-model.md §1.24，0027_travel_intakes；travel 批次 5/REQ-079/OQ-9）。

intake 问询门挂起行与 brief 持久化（travel 轮第一站 `travel_intake` 结构化解析后缺
第一档硬必答项时挂起，立项 §3.9）：一轮回一行（UNIQUE(turn_id)）；线程级可查是纠错
通道 B 的依赖（「最近有效 brief per thread」——查询走 JOIN turns.thread_id，无
thread_id 冗余列）。**轮级挂起态复用 turns.status=awaiting_approval（零新状态值）**
，与 trip_approval 门以载体区分：trip_approval=turn_approvals 行、intake=本表行。

**状态机语义注（§1.24 status 五态）**：pending=挂起待答；answered=用户表单提交后复检
通过；assisted=超时兜底/「帮我建议」假设模式收口（含缺目的地未规划轮）；passthrough=
零缺项直通（不挂起也落一行——审计面「门判了零缺项」可查，§1.20 no_hit 留痕先例）；
canceled=关联轮取消收尾。

**expires_at 语义注（travel-OQ-14 裁决①）**：偏好「提问后继续」开启=now()+`travel.
intake.ask_continue_timeout_s`（缺省 300）；**关闭〔缺省〕=NULL=一直挂起直到作答**
（NULL 行不进超时扫描判据——部分索引 WHERE 条件同构）；计时权威在服务端（B22 30s
扫描 cron 同体扩展）。trip_approval 裁决门不受此偏好影响（红线=裁决门禁止静默放行）。

**迁移编号映射注（沿 0014_b22_hitl_gate 先例）**：契约逻辑名 0026_travel_intakes
（data-model.md §1.24/§4 v1.49 顺延钉注）——批次 4 已实占物理 0026
（0026_travel_domain_cards），物理编号顺延为 **0027**（钉定书 §二 定案；开工前
`make db-current` 实证，docstring 映射注同源）。
"""
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

# ---- 行形状常量（契约值域唯一事实源：data-model.md §1.24 逐字）----

#: §1.24 status 五态：pending=挂起待答（轮 status=awaiting_approval）；
#: answered=用户表单提交后复检通过；assisted=超时兜底/「帮我建议」假设模式收口
#: （含目的地为空不可假设轮——assumptions 记「缺目的地未规划」、轮 done(completed)
#: 非 degraded）；passthrough=零缺项直通（不挂起也落一行——审计面）；canceled=关联轮取消收尾
INTAKE_STATUSES = (
    "pending",
    "answered",
    "assisted",
    "passthrough",
    "canceled",
)

#: §1.24 intent 四态（立项 §3.9 解析漏斗；correction_ambiguous 恰满 varchar(20)）
INTENT_VALUES = (
    "new_trip",
    "correction_explicit",
    "correction_ambiguous",
    "non_travel",
)


class TurnIntake(Base):
    """轮次问询门记录（UNIQUE(turn_id) 一轮一行；超时部分索引双条件）。"""

    __tablename__ = "turn_intakes"
    __table_args__ = (
        # UNIQUE(turn_id)：一轮一行（K7——复检回挂=UPDATE 既有行禁 INSERT 第二行；
        # 唯一索引而非列级约束——§1.16 turn_feedback/§1.20 turn_approvals 先例）
        Index("uq_turn_intakes_turn", "turn_id", unique=True),
        # 超时扫描器判据面（§1.24 OQ-14）：expires_at WHERE status='pending' AND
        # expires_at IS NOT NULL——偏好关闭缺省 NULL 行结构性不进扫描判据
        Index(
            "idx_turn_intakes_expiry",
            "expires_at",
            postgresql_where=text("status = 'pending' AND expires_at IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    turn_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("turns.id", ondelete="CASCADE")
    )
    status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    intent: Mapped[str] = mapped_column(String(20))
    # 解析产物快照 {fields: {<key>: {value, source}}, assumptions: [...],
    # registry_version: "..."}——source 三值 extracted|user|assist（§1.24 brief 行）
    brief: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # 挂起时刻缺项清单（string[]；收口后值保留供审计——不随复检清空）
    missing_fields: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'"))
    # 通道 A intake_overrides 载荷快照（regenerate §2.12 提交值原样留痕；非通道 A 恒 null）
    overrides: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # OQ-14：偏好开启=now()+ask_continue_timeout_s；关闭（缺省）=NULL=一直挂起；
    # 收口后值保留供审计（不清空）
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 通道 B 继承源轮审计串联（无 FK——继承引用是审计串联语义而非生命周期从属）
    inherited_from_turn_id: Mapped[uuid.UUID | None] = mapped_column()

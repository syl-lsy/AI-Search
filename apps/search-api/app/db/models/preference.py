"""user_preferences 表 ORM（data-model.md §1.25，0028_user_preferences；travel 批次 5/REQ-079/OQ-14）。

通用用户偏好键值表（键值形态——未来新增用户偏好落新 pref_key 行免再建表）；
首个键=travel intake「提问后继续」开关（api.md §9.1/§9.2）。

**零 seed 行钉注（travel-OQ-14）**：首键 `travel.intake.ask_continue` 缺省
`{"enabled": false}`（关闭=intake sheet 一直挂起=现状语义）——**运行时用户数据、
非 init 种子**：迁移不 seed 行；GET 无行回落缺省 false 不建行（api.md §9.1 读不写），
PUT upsert 建行（api.md §9.2）。

**REST 键名 ↔ 存储键转换注（钉定书 travel-b5-interface-sheet-20270101.md §四.4）**：
REST 键名 `ask_continue_enabled` 与存储键 `enabled`（pref_value 内层）的映射为
服务端固定转换——本模块常量只承载**存储键形态**（pref_key 行键），REST 键面归
schemas/preferences.py + api/v1/preferences.py；PreferenceService 收发存储键形态。

单用户 MVP 注：user_id=服务端注入 DEFAULT_USER_ID（dependencies.get_current_user
同源），无独立鉴权=MVP 既有面（沿 B22 审批端点先例——auth 二期统一收口）。
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

# ---- 行形状常量（契约值域唯一事实源：data-model.md §1.25 逐字）----

#: §1.25 首键（pref_key 命名空间式）：travel intake「提问后继续」开关——
#: REST 键名 ask_continue_enabled ↔ pref_value={"enabled": <bool>} 内层键 enabled
#: 的固定转换在端点侧（钉定书 §四.4），本常量为**存储键**（service 收发形态）
PREF_KEY_ASK_CONTINUE = "travel.intake.ask_continue"

#: pref_value 内层键（首键形态 {"enabled": <bool>}）
PREF_VALUE_ENABLED_KEY = "enabled"


class UserPreference(Base):
    """用户偏好键值行（UNIQUE(user_id, pref_key) 一用户一键一行）。"""

    __tablename__ = "user_preferences"
    __table_args__ = (
        # UNIQUE(user_id, pref_key)：一用户一键一行（§1.25 DDL「CREATE UNIQUE INDEX
        # uq_user_preferences_user_key」；唯一索引而非列级约束——§1.16 turn_feedback
        # 先例、§1.20 turn_approvals 同款）
        Index("uq_user_preferences_user_key", "user_id", "pref_key", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # §1.25：FK→users.id NOT NULL（无 ondelete 子句——DDL 原文无 CASCADE；MVP 单
    # 用户 DEFAULT_USER_ID 行集）
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    pref_key: Mapped[str] = mapped_column(String(64))
    pref_value: Mapped[dict] = mapped_column(JSONB)
    # upsert 刷新（api.md §9.2 PUT 写面）；ON UPDATE 现值由 service upsert 显式赋值
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

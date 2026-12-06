"""记忆域 DTO（memory-api.md / memory-data-model.md §3.2 冻结契约；M5 批次 1 MB1）。

- MemoryItemValue：store value JSONB 的 pydantic 校验门（§3.2 逐字段；**value 无
  DB 级约束，字段校验在 memory_service 写入口统一执行——ADR-M2 后果**）。结构化
  旁路七字段（subject/predicate/object/directive/scope/review + importance）服务
  冲突判定与管理面，**不参与嵌入——text 唯一嵌入源**（ADR-M2，store index
  fields=["text"] 承载）；
- MemorySettingsResponse / MemorySettingsUpdateRequest：settings 双端点
  （memory-api.md §4.1/§4.2，P0）。

schema/DTO ≠ ORM 铁律不变：本文件不 import db/models（store 条目无 ORM，ADR-M2）。
"""
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "MemoryCategory",
    "MemoryItemListResponse",
    "MemoryItem",
    "MemoryItemValue",
    "MemoryOrigin",
    "MemoryProfileResponse",
    "MemoryReviewState",
    "MemoryScope",
    "MemorySettingsResponse",
    "MemorySettingsUpdateRequest",
    "MemoryValidity",
]

#: category 七值枚举（§3.2；注入分流依据——memory-api.md §2：source/language/region
#: → rewrite 通道；style/interest/fact → prompt 通道）
MemoryCategory = Literal["style", "source", "language", "region", "interest", "fact", "other"]

#: origin 四值枚举（§3.2：explicit=对话内显式指令；extracted=后台抽取；
#: user_manual=控制面手工添加；user_edit=用户编辑过）
MemoryOrigin = Literal["explicit", "extracted", "user_manual", "user_edit"]

#: validity 枚举（§3.2 四态 + §6 v1.3 pending_review——HITL 审批态；archived 为
#: 归档表虚拟态不进 store value）
MemoryValidity = Literal["current", "superseded", "stale", "expired", "pending_review"]

#: scope 枚举（§3.2 procedural 旁路键作用域）
MemoryScope = Literal["global", "thread"]


class MemoryReviewState(BaseModel):
    """HITL 冲突审批态（§3.2 v1.3 增；仅 validity=pending_review 时存在）。

    against=冲突对方 store key、created_at=审批态创建时点、deadline=超时回落时点
    （超时 sweeper 自动回落时间新者优先，reason=timeout_fallback——ADR-M5）。
    """

    against: uuid.UUID
    created_at: datetime
    deadline: datetime


def _round2(value: float) -> float:
    """两位小数归一（契约「0~1，两位小数」——store 归一形态，往返稳定）。"""
    return round(float(value), 2)


class MemoryItemValue(BaseModel):
    """记忆条目 store value（§3.2 冻结 schema；memory_service 写入口统一校验）。

    跨字段规则（§3.2 约束列 + §6/ADR-M6）：
    - explicit/user_manual/user_edit 的 confidence 恒 1.0（夹取——写入侧覆盖模型/
      手工给的值）；explicit 的 importance 夹取恒 1.0（「显式 1.0、按 category
      地板」——category 地板值属抽取器/管理面策略，schema 只钉显式上限夹取）；
    - thread_id/turn_id：explicit/extracted 必填（来源轮可溯——审计与「永不为无痕
      轮」约束的承载列）；user_manual/user_edit 恒 null（§3.2 逐字）；
    - review 仅 validity=pending_review 时存在（§3.2「仅 pending_review 时存在」）；
    - usage_count ≥0 默认 0（注入命中次数，P1 起回写）。
    """

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=500)  # 唯一嵌入源（ADR-M2）
    category: MemoryCategory
    origin: MemoryOrigin
    confidence: float = Field(ge=0, le=1)
    validity: MemoryValidity = "current"
    superseded_by: uuid.UUID | None = None  # AUDN UPDATE 时指向替代条目（store key）
    thread_id: uuid.UUID | None = None
    turn_id: uuid.UUID | None = None  # 永不为无痕轮（无痕轮不产生任何写入，§7 前置门）
    effective_at: datetime | None = None  # 存而不消费（OQ-48：审计与回溯消费面）
    expires_at: datetime | None = None  # sweeper 据此软失效（硬到期全 origin 生效）
    usage_count: int = Field(default=0, ge=0)
    last_accessed_at: datetime | None = None  # 衰减依据（LRU 触点回写，缺省回落 created_at）
    importance: float = Field(ge=0, le=1)
    subject: str | None = None  # 结构化旁路（episodic 候选必填；不参与嵌入）
    predicate: str | None = None
    object: str | None = None
    directive: str | None = None  # procedural 旁路（style/language/source 类指令载体）
    scope: MemoryScope | None = None
    review: MemoryReviewState | None = None

    @field_validator("confidence", "importance", mode="after")
    @classmethod
    def _normalize_two_decimals(cls, value: float) -> float:
        return _round2(value)

    @model_validator(mode="after")
    def _cross_field_rules(self) -> "MemoryItemValue":
        # confidence 夹取：explicit/user_manual/user_edit 恒 1.0（§3.2「恒 1.0」）
        if self.origin in ("explicit", "user_manual", "user_edit"):
            self.confidence = 1.0
        # importance 夹取：explicit 恒 1.0（「显式 1.0」；user_manual/user_edit 的
        # category 地板属调用方策略，schema 不代定）
        if self.origin == "explicit":
            self.importance = 1.0
        # 来源列必填/恒空二分（§3.2：「explicit/extracted 必填，user_manual/user_edit
        # 为 null」——extracted 由抽取管道构造时带上下文，schema 侧同样强制）
        if self.origin in ("explicit", "extracted"):
            if self.thread_id is None or self.turn_id is None:
                raise ValueError(
                    f"origin={self.origin} 的 thread_id/turn_id 必填（来源轮可溯）"
                )
        else:
            if self.thread_id is not None or self.turn_id is not None:
                raise ValueError(
                    f"origin={self.origin} 的 thread_id/turn_id 必须为 null（§3.2）"
                )
        # review 与 pending_review 同存同灭（§3.2「仅 validity=pending_review 时存在」）
        if self.validity == "pending_review" and self.review is None:
            raise ValueError("validity=pending_review 时 review 必填（HITL 审批态）")
        if self.validity != "pending_review" and self.review is not None:
            raise ValueError("review 仅 validity=pending_review 时存在（§3.2）")
        return self


#: API 投影 validity 值域 = store 五态 + archived（§4.4 归档虚拟态——仅 validity=
#: archived 查询面的联表投影出现；store value 内永无此值）
MemoryApiValidity = MemoryValidity | Literal["archived"]


class MemoryItem(BaseModel):
    """记忆条目 API 投影（memory-api.md §4.3/§4.4 列表项/单条字段；service 出口 DTO）。

    created_at/updated_at 使用 store item 自带列（§3.2 注——value 内不冗余，service
    合成）；score_eff 仅语义检索路径有值（无 q 列表恒 null，§4.3 示例形态）；
    validity=archived 仅归档虚拟态查询面（§4.4 联表投影）。
    """

    memory_id: str
    text: str
    category: MemoryCategory
    origin: MemoryOrigin
    confidence: float
    importance: float
    score_eff: float | None = None
    validity: MemoryApiValidity
    superseded_by: str | None = None
    thread_id: str | None = None
    turn_id: str | None = None
    effective_at: datetime | None = None
    expires_at: datetime | None = None
    usage_count: int
    last_accessed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class MemorySettingsResponse(BaseModel):
    """GET/PUT /api/v1/memory/settings 响应 data（memory-api.md §4.1/§4.2）。"""

    memory_enabled: bool
    implicit_learning_enabled: bool
    profile_enabled: bool
    updated_at: datetime


class MemorySettingsUpdateRequest(BaseModel):
    """PUT settings 请求体（§4.2）：三开关全可选、至少一个字段（否则 400001）。

    strict=True：不做宽松强制转换——「yes」/1/「true」一律 400001（沿 feedback DTO
    先例；开关语义 boolean-only）。service 层校验「至少一个有效字段」。
    """

    model_config = ConfigDict(strict=True)

    memory_enabled: bool | None = None
    implicit_learning_enabled: bool | None = None
    profile_enabled: bool | None = None


class MemoryItemListResponse(BaseModel):
    """GET /api/v1/memory/items 响应 data（memory-api.md §4.3）。

    形态={total, items}（无 page/page_size——limit/offset 是请求参数；§3.4 内存
    排序分页，total 由内存计数）。
    """

    total: int
    items: list[MemoryItem]


class MemoryProfileResponse(BaseModel):
    """GET /api/v1/memory/profile 响应 data（memory-api.md §4.10）。

    markdown="" 且 updated_at=null 表示尚未生成（P0 空文档占位）；**读端点不受
    profile_enabled/memory_enabled 门控**（关闭不删除——关闭态照常返回既有文档，
    §4.10 v1.6）。
    """

    markdown: str = ""
    updated_at: datetime | None = None

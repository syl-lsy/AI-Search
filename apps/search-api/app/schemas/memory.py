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
    "MemoryAppliedEntry",
    "MemoryCategory",
    "MemoryClearRequest",
    "MemoryClearResponse",
    "MemoryConflictAgainst",
    "MemoryConflictItem",
    "MemoryConflictListResponse",
    "MemoryConflictResolveRequest",
    "MemoryConflictReview",
    "MemoryDeleteResponse",
    "MemoryItemCreateRequest",
    "MemoryItemListResponse",
    "MemoryItem",
    "MemoryItemUpdateRequest",
    "MemoryItemValue",
    "MemoryJobBrief",
    "MemoryJobCreateRequest",
    "MemoryJobCreateResponse",
    "MemoryJobDetail",
    "MemoryJobListResponse",
    "MemoryJobUsage",
    "MemoryKind",
    "MemoryOrigin",
    "MemoryProfileResponse",
    "MemoryProfileUpdateRequest",
    "MemoryResolveResponse",
    "MemoryReviewState",
    "MemoryScope",
    "MemorySettingsResponse",
    "MemorySettingsUpdateRequest",
    "MemoryValidity",
    "MemoryVerdict",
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

#: kind 二值枚举（memory-data-model §3.2 v1.11 增量；抽取候选形态二分——episodic=
#: 情景类事实/偏好、procedural=程序类持久指令）。可选字段：抽取写入条目从候选带过，
#: 历史条目/非抽取 origin 缺省 None（向后兼容）。
MemoryKind = Literal["episodic", "procedural"]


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
    # 抽取候选形态（§3.2 v1.11 增）：episodic=情景类事实/偏好、procedural=程序类持久
    # 指令；抽取写入自候选带过，历史条目/非抽取 origin 缺省 None（可选，向后兼容）
    kind: MemoryKind | None = None
    confidence: float = Field(ge=0, le=1)
    validity: MemoryValidity = "current"
    superseded_by: uuid.UUID | None = None  # AUDN UPDATE 时指向替代条目（store key）
    thread_id: uuid.UUID | None = None
    turn_id: uuid.UUID | None = None  # 永不为无痕轮（无痕轮不产生任何写入，§7 前置门）
    # 支撑轮次集合证据链（§3.2 v1.8，OQ-49；向后兼容加列——存量条目零迁移，turn_id
    # 单值语义不变；extracted 抽取条目必填、explicit/user_manual/user_edit 为 null；
    # MDQ-3 distortion/insufficient 机械化判别的 provenance 面）
    source_turn_ids: list[uuid.UUID] | None = None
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
        # source_turn_ids 同源二分（§3.2 v1.8：extracted 抽取条目必填非空；其余 origin
        # 为 null——证据链只对抽取条目有意义）
        if self.origin == "extracted":
            if not self.source_turn_ids:
                raise ValueError("origin=extracted 的 source_turn_ids 必填（§3.2 v1.8 证据链）")
        elif self.source_turn_ids:
            raise ValueError(
                f"origin={self.origin} 的 source_turn_ids 必须为 null（§3.2 v1.8）"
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


# ---- P1 写面九端点 DTO（M6 批次 5；memory-api.md §4.5~4.11/§4.15~4.17；与 ORM
# 严格分离铁律不变——store value/请求/响应三种形态互不混用） ----

#: 冲突裁决四值（§4.17：new=新事实 current；old=新条 superseded；both=非真冲突两条
#: 均 current；dismiss=新条丢弃——软失效）
MemoryVerdict = Literal["new", "old", "both", "dismiss"]

#: 冲突裁决 note 防御上限（契约只标「可选备注」未定长——实现侧收敛防审计 reason
#: 无界落库；非契约字段约束，评审可调）
_NOTE_MAX_CHARS = 200

#: profile markdown 长度域单一事实源（§4.11 REST DTO 上限 = 管道产出帽 = PII 扫描窗
#: 上限——评审 f22：三处共享一常量，杜绝再现「写面长度域 > 扫描窗」组合盲区；
#: PII 门 profile 通道全量扫描窗提升到该帽，位置 >500 的 PII 不再绕过种子与扩展
#: patterns 落库/入注 prompt 画像段/导出全文）
PROFILE_MARKDOWN_MAX_CHARS = 2000


class MemoryItemCreateRequest(BaseModel):
    """POST /api/v1/memory/items 请求体（§4.5）：text 1~500 字符、category 七值枚举
    （越界=400001）；category 缺省 fact（§3.1 同款缺省）。"""

    text: str = Field(min_length=1, max_length=500)
    category: MemoryCategory = "fact"


class MemoryItemUpdateRequest(BaseModel):
    """PATCH /api/v1/memory/items/{memory_id} 请求体（§4.6）：text/category 均可选、
    至少一个；text 不可为空串（min_length=1——空串 400001）。"""

    text: str | None = Field(default=None, min_length=1, max_length=500)
    category: MemoryCategory | None = None

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "MemoryItemUpdateRequest":
        if self.text is None and self.category is None:
            raise ValueError("至少提供一个编辑字段（text / category）")
        return self


class MemoryClearRequest(BaseModel):
    """POST /api/v1/memory/clear 请求体（§4.8）：all（默认，全部）| auto（仅
    origin=extracted，保留显式/手工记忆）。"""

    scope: Literal["all", "auto"] = "all"


class MemoryDeleteResponse(BaseModel):
    """DELETE /api/v1/memory/items/{memory_id} 响应 data（§4.7）。"""

    deleted: bool


class MemoryClearResponse(BaseModel):
    """POST /api/v1/memory/clear 响应 data（§4.8：删除条数）。"""

    deleted: int


class MemoryResolveResponse(BaseModel):
    """POST /api/v1/memory/conflicts/{memory_id}/resolve 响应 data（§4.17）。"""

    resolved: bool


class MemoryConflictResolveRequest(BaseModel):
    """POST /api/v1/memory/conflicts/{memory_id}/resolve 请求体（§4.17）：verdict
    四值枚举必填（越界=400001）；note 可选备注（防御上限 200 字符）。"""

    verdict: MemoryVerdict
    note: str | None = Field(default=None, max_length=_NOTE_MAX_CHARS)


class MemoryProfileUpdateRequest(BaseModel):
    """PUT /api/v1/memory/profile 请求体（§4.11）：markdown ≤2000 字符；空串=清空
    画像（不受 profile_enabled/memory_enabled 限制，§4.2 v1.6）。"""

    markdown: str = Field(max_length=PROFILE_MARKDOWN_MAX_CHARS)


class MemoryConflictAgainst(BaseModel):
    """冲突对方（旧条）投影（§4.16 against 键：memory_id + text_head ≤80 字符）。"""

    memory_id: str
    text_head: str


class MemoryConflictReview(BaseModel):
    """审批态投影（§4.16 review 键：created_at/deadline——value.review 双时点直投）。"""

    created_at: datetime
    deadline: datetime


class MemoryConflictItem(BaseModel):
    """待裁决冲突列表项（§4.16 冻结 face 五键）。"""

    memory_id: str
    text_head: str
    against: MemoryConflictAgainst
    review: MemoryConflictReview
    policy: str


class MemoryConflictListResponse(BaseModel):
    """GET /api/v1/memory/conflicts 响应 data（§4.16：{total, items}）。"""

    total: int
    items: list[MemoryConflictItem]


# ---- MB4 抽取任务三端点 DTO（M6 批次 6；memory-api.md §4.12~4.14；与 ORM 严格
# 分离铁律不变——ORM 行不出 service 层） ----


class MemoryJobUsage(BaseModel):
    """任务 usage 投影（§4.12 usage 键面：total_tokens/cost_usd 两键）。

    cost_usd 沿 M2 先例恒 null（USD 换算通道不可得——价格面在网关 OTel trace；
    tokens 为真值、累计自 LiteLLM 响应 usage）。
    """

    total_tokens: int | None = None
    cost_usd: float | None = None


class MemoryJobBrief(BaseModel):
    """任务列表项（§4.12 冻结 face 十一键；input_turn_count 只计非无痕轮——无痕轮
    物理不进 input_turn_ids，故 len(input_turn_ids) 即契约口径）。"""

    job_id: str
    thread_id: str
    trigger_type: str
    status: str
    input_turn_count: int
    applied_count: int
    fail_reason: str | None = None
    usage: MemoryJobUsage = Field(default_factory=MemoryJobUsage)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


class MemoryAppliedEntry(BaseModel):
    """AUDN 决策摘要条目（§4.13 applied 键：[{op, key, reason}]）。"""

    op: str
    key: str | None = None
    reason: str | None = None


class MemoryJobDetail(BaseModel):
    """任务详情（§4.13 = 列表项字段 + applied + input_turn_ids；candidates 原始
    输出不进 API，仅供评测/排障读库）。"""

    job_id: str
    thread_id: str
    trigger_type: str
    status: str
    input_turn_count: int
    applied_count: int
    fail_reason: str | None = None
    usage: MemoryJobUsage = Field(default_factory=MemoryJobUsage)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    applied: list[MemoryAppliedEntry] = Field(default_factory=list)
    input_turn_ids: list[str] = Field(default_factory=list)


class MemoryJobListResponse(BaseModel):
    """GET /api/v1/memory/extraction/jobs 响应 data（§4.12：{total, items}）。"""

    total: int
    items: list[MemoryJobBrief]


class MemoryJobCreateRequest(BaseModel):
    """POST /api/v1/memory/extraction/jobs 请求体（§4.14：thread_id 必填 UUID）。"""

    thread_id: uuid.UUID


class MemoryJobCreateResponse(BaseModel):
    """POST /api/v1/memory/extraction/jobs 响应 data（§4.14：201 face 两键）。"""

    job_id: str
    status: str

"""轮次域 DTO（api.md §2.4/§2.5）。

TurnCreate 与 ThreadCreate 请求体同构（§2.4「请求体同 2.1」）——继承复用校验边界；
TurnDetail 为轮次终态详情（回看/终态渲染唯一数据源，§2.5 全字段）；
SourceBrief/StageBrief 对齐 §2.5 sources[]/stages[] 形状。

分期口径字段（用户裁决 2026-11-08，逐字段注释标注真实值启用批次）：
- incognito：请求侧（ThreadCreate）接收并校验、不落库；TurnDetail 恒 false——M5 起；
- followups：**M2 批次 2 起真实值**（0009 迁移 + 图外钩子 REQ-046；turns.followups 直读）；
- feedback_helpful：**M2 批次 2 起真实值**（0010 turn_feedback + api.md §2.9 REQ-057）；
- memory_hits：**不在 TurnDetail 返回**（api.md §2.5「M5 及之前无此字段」——评审 P2
  勘误：此前预置恒空命中字段属提前出面；M6（记忆 P1）随迁移与 §7.2 memory 事件一并增）；
- has_artifacts 属 ThreadDetail（thread.py）：已转真实投影（service 层 EXISTS artifacts）。
"""
from datetime import datetime
from typing import Any, Literal, Union

from pydantic import (
    BaseModel,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_serializer,
    model_validator,
)

from app.schemas.common import SearchMode, TurnStatus
from app.schemas.thread import ThreadCreate

# §2.5 stage_key 枚举 +file_gen（api.md v1.63，REQ-075——批次 2 图/State 面已接、本
# DTO 投影面批次 3 补齐；缺该值会让 §2.5 终态对账端点对文件生成轮整体 500，
# e2e test_fast_filegen_contract 真跑实证；frontend api.d.ts StageKey 镜像已含）
# +intake|orchestrate|conflict 三值（api.md v1.66，REQ-079——travel 子图专用：
# travel_writer 复用既有 write，label 区分；批次 2 后端补齐消除批次 1 前端镜像
# 临时漂移——关闸期 travel 轮不存在，本枚举扩值零行为变化 G3）
StageKey = Literal[
    "rewrite",
    "search",
    "read",
    "reflect",
    "plan",
    "write",
    "code_exec",
    "file_gen",
    "intake",
    "orchestrate",
    "conflict",
]
StageStatus = Literal["running", "done", "failed"]
SourceType = Literal["web", "kb"]
# v1.38 起 +timeout（B22 批次 2 契约钉正批——审批等待超时静默收口值，api.md §2.5；
# 与 frontend/src/types/api.d.ts CancelReason 镜像同批）
CancelReason = Literal["user", "superseded", "rolled_back", "timeout"]
DegradedReason = Literal["timeout", "budget", "source_failure"]
# v1.66 travel trip_approval 门 choice 三值（REQ-079——仅 gate_kind="trip_approval"
# 轮合法，判据载体=审批行 gate_payload.kind 行级；B22 KB 门轮四值仍合法、跨模式
# 混用一律 400001——判定归服务层，本 Literal 为请求/响应联合值域 additive 扩展）
TravelApprovalChoice = Literal["approve", "adjust", "cancel"]
# §2.13 v1.66 起 choice 联合值域（B22 四值 + travel 三值）——与 frontend api.d.ts
# ApprovalChoice 镜像同批同构（七值联合；B22 门轮请求体形状逐字节不变 G3）
ApprovalChoice = Literal["kb_only", "web_only", "both", "custom", "approve", "adjust", "cancel"]


class ApprovalDecisionRequest(BaseModel):
    """POST /turns/{turn_id}/approval 请求体（api.md §2.13 v1.37，REQ-069/A54）。

    choice 必填枚举（缺失/非法 → pydantic 400001）；note 可选，长度上限=
    `hitl.note_max_chars`（nacos 热更键，validator 值域 100~1000、缺省 500）——
    pydantic 边界取值域上界 1000（第一道宽防线），**配置值由服务层真实消费**
    （decide_approval，评审遗留④批次 5 清偿——原实现边界与服务层均硬编码 500、
    键不消费）；**任意 choice 可附带**——协议面无 choice 限制，api.md §2.13 note
    宽口径钉正；服务端过 query 同款 sanitize 管道〔R35〕后落库，不改检索范围。

    **v1.66 travel trip_approval 门 additive 扩展（REQ-079，批次 5）**：choice 值域
    扩 travel 三值 approve|adjust|cancel（仅 gate_kind="trip_approval" 轮合法——
    跨模式混用判定归服务层 gate_payload.kind 行级判读）；**可选键 selection**
    （string）——仅 choice="adjust" 时必填、值=gate_payload.transport_options[]
    .option_id，其余 choice 携带或取值不在域 → 400001（须行内 gate_payload 域数据，
    判定归服务层第二道）；B22 KB 门轮请求体形状逐字节不变〔G3〕——不携带 selection
    的既有调用行为零变化。
    """

    choice: ApprovalChoice
    note: str | None = Field(default=None, max_length=1000)
    # v1.66 travel 门 selection（§2.13）——DTO 第一道只管形状（可选 string），
    # adjust 必填与值域归服务层（需要 gate_payload.transport_options 行级数据）
    selection: str | None = Field(default=None, description="travel adjust 选中交通方案 option_id（仅 choice=adjust 合法——域校验归服务层）")


class ApprovalDecisionData(BaseModel):
    """§2.13 响应 data（202 首次成功 / 200 幂等重复——信封 code 恒 "0"，HTTP 状态
    码区分语义；status 恒 "running"——阶段 2 已调度）。"""

    turn_id: str
    status: Literal["running"]
    choice: ApprovalChoice


class TurnCreate(ThreadCreate):
    """POST /threads/{thread_id}/turns 请求体（§2.4）：请求体同 §2.1，继承复用校验边界。

    追问轮同样支持 incognito（无痕态下继续追问即继续无痕，前端逐轮携带）与
    on_conflict（并发提问天然发生在此端点）；追问轮同样支持附图（images 继承，
    api.md §2.4 v1.49「请求体同 2.1」——M4 批次 3 起 images 实装）。
    """


class SourceBrief(BaseModel):
    """来源条目（§2.5 sources[]）：ref_no 与答案 [n] 一一对应；source_id 用于 §5.1 快照查看。"""

    source_id: str
    ref_no: int
    source_type: SourceType
    title: str
    url: str | None  # kb 来源无 url
    snippet: str
    score: float
    snapshot_available: bool
    kb_doc_id: str | None
    # §2.5 v1.30（M3）：KB 来源恒携带——溯源下钻 §4.6 解析键（kb_chunk_ids[0]）；
    # web 来源 null
    kb_chunk_id: str | None


#: ImageBrief 可选键集（缺值 None 时序列化省略——api.md §7.2 v1.12 键可省；
#: v1.59 +origin/ref_no——§2.5 重建透传 KB 图判别键，缺省同省略不置 null）
_IMAGE_BRIEF_OPTIONAL_KEYS = frozenset(
    {"source_url", "title", "width", "height", "origin", "ref_no"}
)


class ImageBrief(BaseModel):
    """答案图片引用（§2.5 images[]，api.md §7.2 v1.12 键可省同口径）。

    url 恒在（必填）；source_url/title/width/height 上游缺则**序列化时省略该键**
    （不置 null、不伪造——v1.12 钉文字：键可省口径同 §7.2，前端缺键不渲染对应
    元数据，frontend-api.md v1.13）。

    KB 图判别键（api.md v1.59，§7.2 v1.57 同形镜像）：`origin`/`ref_no` 为 §2.5
    自 turn_events images 行重建时的**透传键**——此前本模型仅五键，pydantic 对
    payload 中两键静默忽略，致回看对账后 KB 图条目缺 `origin`、前端 origin 二分支
    落 web 侧不渲染（活体缺陷）。两键均 Optional 且缺值出序列化面（存量 web 轮零
    新键，G3）；`origin` Literal 严格（契约仅 `"kb"`，web 条目按契约不携带该键）、
    `ref_no` int ≥1（生产者 fuse_rerank._kb_image_item 同口径）。
    """

    url: str
    source_url: str | None = None
    title: str | None = None
    width: int | None = None
    height: int | None = None
    origin: Literal["kb"] | None = None
    ref_no: int | None = Field(default=None, ge=1)

    @model_serializer(mode="wrap")
    def _omit_absent_optional_keys(self, handler: Any) -> dict[str, Any]:
        """缺值可选键出序列化面（url 恒在；None 键不落响应——api.md v1.12 不置 null）。"""
        data = handler(self)
        return {
            key: value
            for key, value in data.items()
            if not (key in _IMAGE_BRIEF_OPTIONAL_KEYS and value is None)
        }


class StageBrief(BaseModel):
    """阶段条目（§2.5 stages[]）：stage_key/status 枚举见 §2.5 字段冻结说明。"""

    stage_key: StageKey
    status: StageStatus
    # §2.5 stages[].label（v1.52 钉正，B23 bug 根因面）：可选键缺则省略——不置 null、
    # **不写空串**（此前序列化把缺 label 写死 ""，绕过前端 `?? stage_key` 兜底）
    label: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_ms: int | None = None
    extra: dict[str, Any] | None = None
    # §2.5 stages[].detail（自 §7.2 stage 帧 detail 经 turns.timing.stages 落库重建）
    # ——running 占位条目/无 detail 帧不携带该键（键可省不置 null，serializer 弹 None）
    detail: str | None = None
    # §2.5 stages[].thinking（v1.52/v1.54 增，B23/REQ-070）：该阶段段思考链全文——自
    # turn_events thinking **聚合行**按 (stage_key, 段序) 重建；无思考链段省略键
    # （不置 null）；仅轮终态后可得（聚合行在终态收口时写入）
    thinking: str | None = None

    @model_serializer(mode="wrap")
    def _serialize_optional_keys(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if isinstance(data, dict):
            for optional_key in ("label", "detail", "thinking"):
                if data.get(optional_key) is None:
                    data.pop(optional_key, None)
        return data


class UsageBrief(BaseModel):
    """成本用量（§2.5 usage）：Langfuse 累计回填；进行中轮可缺省（返回已持久化部分）。"""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None


class TurnError(BaseModel):
    """终态错误载荷（data-model.md §1.3 turns.error：{code, message, stage_key}）。"""

    code: str
    message: str
    stage_key: str | None = None


class TurnDiagnostic(BaseModel):
    """§2.5 errors[] 条目（M4 批次 2 D4）：轮内非终态诊断聚合。

    与 `error`（终态失败载荷，仅 failed 轮）互不派生；code 不封闭枚举（服务侧
    已守卫 `^[a-z0-9_]{1,64}$` 不合置 unknown）；白名单两键 code/stage——
    detail/url/source/kind/dropped 不出 REST（防泄漏面，聚合实现在
    app/services/turn_diagnostics.py）。
    """

    code: str
    stage: str | None
    count: int


class MemoryHits(BaseModel):
    """记忆注入命中（api.md §2.5：结构与 §7.2 memory 事件一致，memory-api.md §5.2）。

    M6（记忆 P1）随 turns.memory_hits 增列（0005 后续迁移）一并启用并挂到
    TurnDetail——M5 及之前 TurnDetail 无此字段（api.md §2.5 冻结口径），本模型
    暂无消费方（保留类型定义供 M6 接线，评审 P2 勘误：此前提前挂 TurnDetail）。
    """

    profile_used: bool = False
    items: list[dict[str, Any]] = Field(default_factory=list)


class TurnCancelResult(BaseModel):
    """POST /turns/{turn_id}/cancel 响应 data（§2.7）：status 恒 "canceling"。

    canceling 仅为响应信号、非 turns.status 枚举值（api.md §2.7 v1.4 注——queued 轮
    取消在毫秒级出终态，canceling 仅存在于响应体）；终态经 SSE done(finish=canceled)
    与 §2.5 对账确认。
    """

    turn_id: str
    status: Literal["canceling"]


class TurnRegenerateResult(BaseModel):
    """POST /turns/{turn_id}/regenerate 响应 data（api.md §2.12 v1.19 / REQ-063）。

    status 恒 "running"：条件推进成功后该轮已置 running（SSE 同通道 seq 续推，
    前端重新订阅 + `stage(write,running)` 清空重渲约定承担重放幂等）。
    """

    turn_id: str
    status: Literal["running"]


# ---- §2.15/§2.16 intake 问询门（travel 批次 5，REQ-079；api.md v1.66 增节）----


#: §2.15 answers 值域 / brief.fields[].value（`string | number | string[]`——api.md
#: §2.15「类型不合 400001」逐字）：Strict 三值拒 lax 静默转换——bool 不入 number
#: 域（pydantic v2 strict int/float 拒 bool）、`"3"` 不静默收 3、数值数组/嵌套数组
#: 不入 string[]。与 frontend api.d.ts IntakeAnswerValue 镜像同构。
IntakeAnswerValue = Union[StrictStr, StrictInt, StrictFloat, list[StrictStr]]


class TurnRegenerateRequest(BaseModel):
    """POST /turns/{turn_id}/regenerate 请求体（api.md §2.12 v1.66 travel 分支，REQ-079）。

    fast/deep 分支**恒为空请求体**（不带本键——既有前置四条与行为逐字节不动
    G3）；**键出现即入 travel 分支**（服务层 is None 判别——缺省 None=键省略、
    空对象 {} 非 None 亦入 travel 分支，钉定书 §四.5/K3）；`intake_overrides`
    非对象形态 → 400001（pydantic dict 判型第一道）。内层值形状按合并目标
    brief.fields 值域沿 §2.15 answers 落型（api.d.ts RegenerateTurnRequest 同批
    同构——批次 5 实批评审钉字可收紧）。"""

    intake_overrides: dict[str, IntakeAnswerValue] | None = None


class IntakeSubmitRequest(BaseModel):
    """POST /turns/{turn_id}/intake 请求体（api.md §2.15 v1.66，REQ-079）。

    answers/assist_fields 两键可省——两键皆缺按零答案提交处理（复检缺项判定
    语义沿 travel_intake 节点，归服务层）；**pydantic 第一道**只管形状：值域
    string|number|string[]（IntakeAnswerValue——Strict 拒静默转换）+
    **assist_fields ∩ answers 键交集必须为空**（交集非空 → ValueError →
    400001）；**answers 键 ∈ 注册表**须 turn_intakes.brief.registry_version 代次
    注册表数据（nacos-config.md :746 热更特例——在途挂起轮按挂起时快照），
    **键域校验归服务层第二道**。
    """

    answers: dict[str, IntakeAnswerValue] | None = None
    assist_fields: list[str] | None = None

    @model_validator(mode="after")
    def _answers_assist_disjoint(self) -> "IntakeSubmitRequest":
        """assist_fields ∩ answers 必须为空（api.md §2.15 逐字；交集非空 400001）。"""
        if self.answers and self.assist_fields:
            overlap = sorted(set(self.answers) & set(self.assist_fields))
            if overlap:
                raise ValueError(f"assist_fields ∩ answers 交集必须为空：{overlap}")
        return self


class IntakeSubmitData(BaseModel):
    """§2.15 响应 data（202=首次成功〔沿 §2.13 形态同构〕/ 200=幂等同载荷重复）。

    status 两值 Literal（G3 钉字——钉定书 §一 G3：「恒 running 或仍挂起态」契约
    文本语义已含、零契约变更；api.d.ts IntakeSubmitData 镜像同批）：running=
    复检已过门续跑；awaiting_approval=缺项复检未过——再次 intake_requested。"""

    turn_id: str
    status: Literal["running", "awaiting_approval"]


class IntakeFieldValue(BaseModel):
    """brief.fields 条目值（与 turn_intakes.brief 列同形——data-model.md §1.24）。

    source 三值：extracted=L0/L1 自原问题抽取 / user=表单提交 / assist=「帮我
    建议」假设模式（OQ-14）。"""

    value: IntakeAnswerValue
    source: Literal["extracted", "user", "assist"]


class IntakeBrief(BaseModel):
    """合并后 intake brief（§2.5/§2.16/§7.2 与 turn_intakes.brief 列同形）。

    assumptions=假设显式标注（纠错以补充为准/assist 默认值/缺目的地——OQ-14）；
    registry_version=解析时注册表版本快照（防热更后陈旧判读——nacos-config.md
    :746 特例）。"""

    fields: dict[str, IntakeFieldValue] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)
    registry_version: str


class ThreadIntakeBrief(BaseModel):
    """§2.16 响应 data（GET /threads/{thread_id}/intake，#50）——线程最近有效 brief。

    「最近有效」= turn_intakes.status ∈ {answered, assisted} 中 resolved_at 最新
    一行（api.md :550——pending/passthrough/canceled 不入选）；键恰 = api.md
    :564-570 投影（turn_id/status/intent/brief/missing_fields/requested_at/
    resolved_at）；无记录端点出 data:null（ThreadIntakeBrief | None），线程不存在/
    越权 404001 归服务层。intent 四态=解析留痕（OQ-10 评测/审计承载）。"""

    turn_id: str
    status: Literal["answered", "assisted"]
    intent: Literal[
        "new_trip", "correction_explicit", "correction_ambiguous", "non_travel"
    ]
    brief: IntakeBrief
    missing_fields: list[str] = Field(default_factory=list)
    requested_at: datetime
    resolved_at: datetime


class AttachedImage(BaseModel):
    """附图元数据条目（api.md §2.5 v1.49 `attached_images[]`，REQ-025 M4 批次 3）。

    **四键无 position**（image_id/url/content_type/size_bytes——api.md §2.5 :300 逐字）；
    排序由 get_turn_detail 投影按 turn_images.position 升序承担，前端按数组序渲染；
    url 为相对路径 `/api/v1/turns/{turn_id}/images/{image_id}`（§2.14，前端拼
    baseURL 消费）。无图轮 `attached_images` 键整体省略（serializer 弹 None 键，
    响应逐字节不变——沿 approval 键省略先例）。
    """

    image_id: str
    url: str
    content_type: str
    size_bytes: int


class TurnDetail(BaseModel):
    """轮次终态详情（§2.5）：进行中（running/queued）调用同样合法，返回已持久化部分。

    degraded/export_available 为服务端推导字段，推导口径落在 service 层映射处：
    degraded=status==degraded；export_available=mode=deep 且 answer_md 非空 且
    status∈{completed,degraded}（api.md v1.10 §2.5，判据与 §2.3 has_report 同源化）。
    """

    turn_id: str
    thread_id: str
    mode: SearchMode
    status: TurnStatus
    query: str
    query_lang: str | None = None
    rewritten_queries: list[str] = Field(default_factory=list)
    parent_turn_id: str | None = None  # REQ-017：深度报告后的快速追问指向该深度轮
    answer_md: str | None = None  # 快速=综合回答 Markdown（≤3000 字上限）；深度=完整报告
    sources: list[SourceBrief] = Field(default_factory=list)
    images: list[ImageBrief] = Field(default_factory=list)
    stages: list[StageBrief] = Field(default_factory=list)
    degraded: bool = False
    degraded_reason: DegradedReason | None = None  # M2 起写入（data-model.md §1.3）
    error: TurnError | None = None
    usage: UsageBrief | None = None
    duration_ms: int | None = None
    export_available: bool = False
    incognito: bool = Field(
        default=False,
        description="分期口径（用户裁决 2026-11-08）：恒 false——M5（0005 迁移）起真实值",
    )
    followups: list[str] | None = Field(
        default=None,
        description=(
            "后续提问建议（1~5 条，语言跟随 query_lang；REQ-046，api.md §2.5）：仅 "
            "fast 轮 + status=completed + answer_md 非空 + Agent Spec followups.enabled "
            "且生成成功时非空；TurnRunner 图外钩在 done 之后异步回填（done 时刻查询可能"
            "仍为 null，晚到对账可见）；生成失败/超时静默放弃，deep 轮与其余终态恒 null"
        ),
    )
    feedback_helpful: bool | None = Field(
        default=None,
        description=(
            "轮次用户反馈现值（REQ-057，api.md §2.5 v1.16 / §2.9）：true=有帮助 / "
            "false=没有帮助 / null=未反馈；数据源 turn_feedback（UNIQUE(turn_id) 一轮"
            "一行），经 POST /turns/{id}/feedback 写入，本字段为回看/刷新还原的读通道"
        ),
    )
    cancel_reason: CancelReason | None = None  # 仅 status=canceled 时非空（§2.5 v1.4 起；v1.38 四值含 timeout）
    created_at: datetime
    finished_at: datetime | None = None
    # §2.5 v1.37（B22/REQ-069）：awaiting_approval 累计时长（毫秒）——非零才携带
    # （键可省口径同 images v1.12，serializer 弹 None 键；hitl-OQ-03：duration_ms
    # 同步扣除 awaiting 时长，扣除在 TurnRunner 终态落库处）
    awaiting_ms: int | None = None
    # §2.5 v1.37（B22）：approval 四形态投影（pending/approved/no_hit/shadow dict——
    # 非门轮/canceled 审批行键整体省略不置 null，serializer 弹 None 键；v1.72 增
    # pending travel 形态：trip 门行 gate_kind+冲突摘要三可选键自行内 gate_payload
    # 投影、verdict 三值扩展——形态见 api.md §2.5 与镜像 TurnApproval 联合）
    approval: dict[str, Any] | None = None
    # §2.5 errors 可选数组（M4 批次 2 D4）：轮内非终态诊断聚合——completed/degraded/
    # failed 都可有；无诊断键整体省略不置 null（serializer 弹 None 键，键可省口径
    # 同 awaiting_ms/approval）；载体=done 事件 payload 可选键 diagnostics（api.md
    # §7.2，沿 v1.32 先例）重建
    errors: list[TurnDiagnostic] | None = None
    # §2.5 attached_images 可选数组（v1.49 增，M4 批次 3 REQ-025）：附图元数据四键
    # 投影（无 position、按 position 升序）；无图轮键整体省略（serializer 弹 None）。
    # 注意与 images（A6 检索配图，turn_events images 事件重建）是**两个字段**：
    # images=答案引用的检索配图、attached_images=用户本轮上传的附图
    attached_images: list[AttachedImage] | None = None
    # §2.5 vision 可选键（v1.49 增——图外前置转写留痕投影）：{image_count, note_chars,
    # ms} 三键，自 turns.timing.vision 落库重建；无图轮/转写失败轮零键（serializer
    # 弹 None——failed_images/tokens 不进此面，usage 走 Langfuse 观测通道）
    vision: dict[str, Any] | None = None
    # §2.5 memory_hits（v1.1 增，M6 记忆 P1 REQ-040 起）：本轮注入命中的记忆
    # {profile_used, items[{memory_id, text_head, category, channel, score}]
    # [, truncated]}——结构与 SSE memory 事件一致（§7.2；字段级契约 memory-api.md
    # §5.2）；**无痕轮恒为 {"profile_used": false, "items": []}**（v1.2）；数据源
    # turns.memory_hits（0022 增列，注入完成即写一次）；M5 及之前存量轮 '{}' 缺省
    # 由 service 层投影归一同形态（恒非 None——不走 serializer 弹键）
    memory_hits: dict[str, Any] = Field(
        default_factory=lambda: {"profile_used": False, "items": []}
    )
    # §2.5 artifacts 可选数组（v1.63 增，M7 REQ-075）：轮级生成文件清单五键 briefs
    # {artifact_id, artifact_type:"file_gen", filename, content_type, size_bytes}——
    # 自 turn_events done 帧 artifacts 重建（落库随 done 既有子集，单元⑤发射面）；
    # 非文件轮/shadow 轮/失败轮键整体省略（serializer 弹 None 键——不置 null 不置
    # 空数组，键可省口径同 approval/errors）；A63⑦ 刷新/回看恢复依据（前端
    # GeneratedFileZone done/reconcile 双源之 REST 源——api.d.ts v1.63/64 已镜像）
    artifacts: list[dict[str, Any]] | None = None
    # §2.5 v1.66（travel intake 问询门投影，REQ-079 批次 5——A6 投影承载面，双门
    # 链路工单 get_turn_detail 重建段消费）：intake 两形态 dict（pending/已收口——
    # 非 intake 轮键整体省略不置 null，serializer 弹 None 键；与 approval 二键互斥
    # 回填——同一轮至多一类挂起载体；v1.72 钉正：互斥判据=挂起载体语义，intake 行
    # 仅 pending 时抑制 approval 投影，已收口/审计行与 trip 门挂起并存合法——
    # travel 双门链 §7.4 同轮先 intake 后 trip_approval）
    intake: dict[str, Any] | None = None

    @model_serializer(mode="wrap")
    def _serialize_awaiting_ms_optional(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if isinstance(data, dict):
            for optional_key in ("awaiting_ms", "approval", "intake", "errors", "attached_images", "vision", "artifacts"):
                if data.get(optional_key) is None:
                    data.pop(optional_key, None)
        return data

/**
 * src/types/api.d.ts — api.md（v1.30）+ memory-api.md（v1.4；上游现行 v1.5，M5/M6 域增量
 * 未镜像——M5 开工前同步）字段/枚举的静态镜像（冻结）
 *
 * 镜像基准：
 *   - api.md v1.72（travel 批次 5 评审修复轮 G1 钉字——本批日期 2027-01-01；REQ-079
 *     code-reviewer 评审钉字「本批评审落 G1」）：§2.5 approval pending 形态 travel
 *     增量——TurnApproval pending 成员 verdict 值域扩 'budget'|'transport'|'conflict'
 *     （触发源留痕，open_approval 实态收编）+ 可选键 gate_kind?: 'trip_approval' /
 *     conflicts?: ConflictItem[] / budget_overage?: number / transport_options?:
 *     TransportOption[]（自行内 gate_payload 投影、键可省沿 §7.2 同键先例；B22 KB
 *     门行四键全部省略=缺省形态逐字节不变——KB 轮 verdict 仍 'has_hit'）。
 *   - api.md v1.71（travel T3 批次 5 REST 实装批——本批日期 2027-01-01；钉定书
 *     docs/research/travel-b5-interface-sheet-20270101.md §三 B9）：#49~#52 四端点后端实装
 *     （POST /turns/{id}/intake、GET /threads/{id}/intake、GET|PUT /preferences/travel-intake）
 *     + approval 端点 travel 分支 + regenerate 端点 travel 分支——**本文件零类型形状变更**
 *     （批次 1 契约先行批 v1.66 已全量落型，本批后端实装逐型核对一致：ApprovalDecisionRequest
 *     .selection? / TurnIntake 两形态 / IntakeSubmitRequest / IntakeSubmitData.status 两值
 *     Literal / ThreadIntakeData 七键 / SseIntakeRequested·ResolvedEvent / RegenerateTurnRequest
 *     .intake_overrides? / TravelIntakePreference〔ask_continue_enabled〕——DTO 逐型对照
 *     app/schemas/turn.py + preferences.py 实装面），仅本登记行 hygiene〔v1.67 零类型变更
 *     版次留行先例〕；前端消费仍归批次 6（IntakeSheet/TripApprovalSheet 组件零触碰）。
 *   - api.md v1.69（意图路由谓词化 + 落地寒暄 grounded 两阶段工单契约先行批——本批日期 2026-12-26；REQ-080/ADR-027；
 *     形状变更批=仅 StageExtra 四可省键；同批面=frontend-api.md v1.62 前端消费面登记）：StageExtra +has_request?: boolean /
 *     external_claim?: boolean（谓词判定留痕，仅 stage(rewrite,done) 携带、仅 LLM 输出含字段时携带——旧教形零键；
 *     实施归 Phase 1）/ +grounded_candidate?: boolean / claim_query?: string（grounded 候选留痕，仲裁开关与 grounded 闸
 *     各两态均携带、非候选轮零键）；StageExtra.strategy 值域注 +grounded（state 面五值；类型保持宽松 string 零形状变更）；
 *     零新事件类型 / 零端点 / 零请求响应字段 / ErrorCode 零新增；全部新面「实施归实现批」分期钉注（Phase 1=谓词与留痕键 /
 *     Phase 2=grounded 形态），零摘牌字样；前端零逻辑变更（留痕键不消费不展示）。
 *   - api.md v1.67（travel T3 批次 1 契约先行批·评审修复第 1 轮〔本批日期 2026-12-25〕：api.md §7.2
 *     补 `extra.fixed` per-key 随批扩型钉注 + §7.4 travel 序列注行补镜像交叉引用——契约语义零变更、
 *     本文件零类型形状变更，仅本登记行 hygiene〔v1.65/v1.64 零类型变更版次留行先例〕；★欠账登记
 *     （api.md v1.67 §7.2 钉注点名、补型前不静默）：`StageExtra.fixed?: number`〔宽松 number 同
 *     `citation_dropped` v1.27 先例〕在本文件尚未落型——随批次 4〔conflict_resolve 回路批〕与发射
 *     侧同批落型（api.md v1.67 钉字「api.d.ts 补型与发射侧同批落」；v1.67 修复仅落 api.md、不代改
 *     镜像文件）〔2026-12-25 修复轮 2 补登记行——评审 finding：该欠账此前从头注检索不到，本行闭合
 *     检索路径〕〔2026-12-31 travel 批次 4 清偿：`StageExtra.fixed?: number` 已落型（下方 StageExtra
 *     成员 + 注释行，钉定书 §7.2）——与发射侧 conflict_resolve 真件同批落型（api.md v1.67 钉字），
 *     欠账自此闭合〕
 *   - api.md v1.66（travel T3 批次 1 契约先行批——本批日期 2026-12-25、契约设计决定书 2026-12-26 编制；
 *     形状变更批；同批面=frontend-api.md v1.61（2026-12-26 钉正：frontend-api 修复轮终态）前端消费面登记）：AskMode +'travel'〔灰度总闸
 *     spec.travel.enabled 缺省 false——关闸期 mode=travel 服务端一律 400001=现状逐字节 G3，批次 2
 *     子图注册后由用户翻键放量〕/ StageKey +intake|orchestrate|conflict〔travel_writer 复用 write、
 *     label 区分〕/ SSE 新事件仅两枚 intake_requested|intake_resolved（SseEventName+SseDataMap 各两
 *     成员）/ approval_requested 增可选判别键 gate_kind?:"trip_approval" 与 conflicts?[]/
 *     budget_overage?/transport_options?[]〔B22 KB 门轮四键全部省略=缺省形态 G3，沿 v1.12 键可省
 *     先例〕/ ApprovalChoice +approve|adjust|cancel〔仅 gate_kind=trip_approval 轮合法，跨模式混用
 *     一律 400001〕+ ApprovalDecisionRequest +selection?〔choice=adjust 必填=transport_options[].
 *     option_id〕/ RegenerateTurnRequest +intake_overrides?〔出现即入 travel 分支；fast/deep 请求体
 *     逐字节不变 G3〕/ TurnDetail +intake? 投影〔与 approval? 互斥回填、各自键可省〕/ intake 端点族
 *     §2.15/§2.16 请求响应类型（#49/#50）/ ArtifactListItem·ArtifactBrief artifact_type +'trip'〔done
 *     零新键——TripPlan 经 artifacts 通道〕/ §9 TravelIntakePreference（#51/#52「提问后继续」）/
 *     ErrorCode 零新增〔409008 描述扩写=审批/问询两门共用条件 UPDATE 守卫〕——全部新面「实施归批次 N」
 *     分期钉注、零摘牌字样（子图=批次 2/工具层=批次 3/投影与 TripPlan=批次 4/HITL 双门+端点=批次 5/
 *     前端消费=批次 6）；扩值窄化点如实登记、本批收窄修正零行为变更：①ApprovalChoice 扩 travel 三值
 *     后 ApprovalSheet.vue submitReselect 原「仅排除 custom」守卫不再收窄到 HitlScopeOverride——
 *     守卫改 override 三值白名单（该 KB 门弹层 travel 三值本就不可达，运行时可达集零变化）；②travel
 *     轮事件面（intake 两帧/stage 三值）前端本批零派发零渲染——turnStream 未知事件名静默忽略（前向
 *     兼容既有语义，行 223），SSE_EVENT_NAMES 与 guards ARTIFACT_TYPES 白名单数组本批不扩（批次 6
 *     消费批随批扩）。镜像批 vue-tsc --noEmit 同批跑过（exit 0）。〔2026-12-25 修复轮 1 补记——评审
 *     finding：决定书红线 13「metadata 观测键名三面一致」第三腿（api.d.ts）此前缺失（沿观测键不进
 *     类型面惯例、tools_summary_compact/intake_brief_compact 零出现）；归一=键名以注释级钉注落本
 *     文件头部「Langfuse metadata 观测键」小节（键名逐字对齐 ARCH §6.6/立项 §3.10）——零类型形状
 *     变更〔api.md v1.66 本身零变更＝修复轮 1 时点事实；修复轮 2 终态追记：api.md 修复第 1 轮已升
 *     v1.67 并以 §7.2 钉注点名本文件 `StageExtra.fixed` 补型欠账——欠账登记见上方 v1.67 基准行，
 *     原「不另立基准行」理由句自此废止〕、vue-tsc --noEmit 修复轮复跑 exit 0，详见下方钉注小节〕
 *   - api.md v1.65（批次 5 契约钉正批 2026-12-24：文档-实态对齐钉注——§5.3 魔数嗅探字节精度/
 *     §7.4 done 例 filename 时间戳秒精度/register_error 孤儿回收实态钉注；端点/字段/事件/
 *     错误码/DDL 零变更——本文件零类型形状变更，仅本登记行 hygiene）
 *   - api.md v1.64（M7 确认点②钉正：StageExtra.file_gen_intent.kind 三值枚举 → string｜null（OQ-74 类型通用）；其余类型零变更）
 *   - api.md v1.63（M7 文件生成：SseDoneEvent.artifacts? / TurnDetail.artifacts? / ArtifactBrief / ArtifactListItem.artifact_type +file_gen / StageKey +file_gen / StageExtra.file_gen_intent?）
 *   - docs/contract/api.md v1.30（M3 知识库契约增量 2026-11-22：KbDocStatus 六态扩容
 *     〔旧 parsing/embedding 作废 → normalizing/chunking/indexing〕/Source.kb_chunk_id/
 *     KbChunkDetail 溯源下钻/KbImport* 导入任务面/KbParseMeta/KbDocument 增
 *     parse_meta·catalog 可选键/ErrorCode 409007——新增契约面已批准（2026-11-22 确认点②），
 *     实施随 M3 批次 1~6；【v1.31 镜像批注】KbChunkDetail 增可选键 node_token?/node_id?
 *     （api.md §4.6 A53 GWT#2 飞书原文回跳投影）
 *   - docs/contract/api.md v1.28（历史基准——REST + SSE 协议唯一事实源；批次 6 收口轮（2026-11-21，
 *     P2-3 用户裁决「当批收口全修」）随批钉正：**Artifact 镜像改 §2.8 export 八键线形**
 *     〔drop turn_id、补 thread_id——此前误按「与 §5.2 artifacts 条目同构」落型〕，详见
 *     Artifact docstring；两处消费面 fixture 同步：api-modules.test.ts / answer-actions.test.ts
 *     EXPORT_ARTIFACT；download_path 消费面增形态守卫〔AnswerActions P2-4，同源相对路径
 *     ∧ /api/ 前缀正则，非法 toast 不跳转〕）。M2 批次 6 主批随批镜像 = 注释级同步（零类型
 *     形状变更）——批次 6 消费面落地注记：第 8 钮可见性公式 mode∈{fast,deep}
 *     〔api.md §2.12 前置 3 v1.28，frontend-api.md v1.30 §3 生命周期 14 deep 形态注〕/ §2.8
 *     export 与 §5.1 snapshot 消费面（exportTurnReport→Artifact、fetchSnapshot→SnapshotData
 *     既有镜像直用，turnStore 增 exportAvailable 投影字段〔§2.5 export_available 对账回写〕））。
 *     M2 批次 5 批次注：§2.12 regenerate 前置放开
 *     mode∈{fast,deep}（deep 有源 degraded/failed 轮可重生成，api.md §7.4 v1.28 深度
 *     regenerate 形态）：RegenerateTurnData docstring 与 ErrorCode 409006 触发场景注释同步；
 *     §2.4 REQ-017 parented 轮消费面（TurnDetail.parent_turn_id 既有镜像不变）。B14 批已落
 *     镜像：§2.5/§7.2 stages[].extra 可选键 fallback——frontend-api.md §8.5 登记行）
 *   - docs/contract/memory-api.md v1.4 §4/§5（记忆域字段级契约——M2 镜像停留 v1.4 形态：
 *     v1.5 的 M5/M6 域增量〔2026-11-19 去噪/膨胀治理/冲突消解〕M2 零消费面、未镜像，
 *     M5 开工前同步镜像基准）
 *   - frontend-api.md §8.5（镜像类型清单）+ §8.9（类型盲区纪律）
 *   - .zcode/workflow-drafts/batch7-handoff.md §1（A6 前置小修落型口径：images 条目键可省）
 *
 * Langfuse metadata 观测键（travel 轮）——契约设计决定书红线 13「观测键名三面一致（ARCH §6.6 =
 * api.d.ts = 立项 §3.10）」归一落痕（批次 1 契约先行批 2026-12-25 修复轮 1；非 api.md 镜像面、
 * 注释级承载零类型形状变更）：travel GENERATION metadata 根键三枚 = mode:"travel"（OQ-7 收编进
 * 契约）+ tools_summary_compact（工具名+参数截断+结果状态）+ intake_brief_compact（intake brief
 * 摘要投影）；eval_* 声明键沿 ADR-023：travel_writer GENERATION 发 eval_answer、travel_orchestrate
 * GENERATION 发 eval_plan、intake GENERATION 归批次 2 随真件投影落。性质与边界：此为 Langfuse
 * 观测面键——前端零消费、非 REST/SSE 请求响应字段，api.md v1.66 / frontend-api.md v1.60 零承载
 * （修复轮 grep 实证三面零命中），故沿仓内「Langfuse 观测键不进 api.d.ts 类型面」惯例
 * （eval_answer/eval_plan 自 ADR-023 起同未入类型成员）仅以本钉注承载键名、不发明类型成员；
 * 权威定义面 = ARCHITECTURE §6.6「travel 观测面」（v1.120）与立项 docs/travel-initiation-20261129.md
 * §3.10，本钉注键名与其逐字一致——红线 13 三面一致自此字面成立；实装分期沿 ARCH §6.6 投影实装
 * 分期原文 = 批次 2（mode 根键 + intake GENERATION 投影）/ 批次 4（tools_summary_compact +
 * travel_writer/orchestrate eval_*，镜像 _with_strategy_metadata 先例）/ 批次 7（Langfuse 侧评估器
 * 配置与黄金集基线）。
 *
 * 铁律：契约变更必须同步本文件（评审 diff 核对）；本文件是静态镜像、非运行时校验器——
 * 运行时形态防线 = 镜像同步 + src/mocks fixture 测试 + 评审 diff（§8.9⑥）。
 * 禁 as 双重断言与 @ts-ignore；无类型边界产物先守卫收窄（§8.9①②③）。
 */

/* =============================================================
 * 0. 通用约定（api.md §0）
 * =========================================================== */

/** api.md §0：时间戳一律 ISO-8601 UTC 带时区 */
export type IsoTimestamp = string

/** api.md §0：ID 一律 UUID v4 字符串 */
export type Uuid = string

/** api.md §0 错误码表（REST 错误信封 code；MRO 兜底 500001） */
export type ErrorCode =
  | '400001' // 请求参数错误
  | '403001' // 记忆功能已关闭
  | '403002' // 内容安全拒绝——§0 域码（B13 拒答轮：轮终态 failed + turns.error 载荷携带本码）
  | '404001' // 资源不存在
  | '404002' // 该来源无快照 → 404
  | '404004' // 轮次不存在（反馈端点，api.md §0 v1.16；语义同 404001 turn 维度，独立码便于反馈面埋点区分）
  | '409001' // 线程已有进行中轮次
  | '409002' // 轮次已处于终态，不可取消
  | '409003' // 不满足导出条件
  | '409004' // 该线程已有进行中的记忆抽取任务
  | '409005' // 线程有进行中轮次，不可删除（api.md §0 v1.18，REQ-059）
  | '409006' // 轮次不支持重新生成（api.md §0 v1.28，REQ-063——非 {degraded,failed} 终态/零来源/regenerate 进行中重复点击单码覆盖；deep 有源 degraded/failed 轮 v1.28 起可重生成，原「deep 轮一律拒收」收窄为 deep 零源/进行中形态）
  | '409007' // 已有进行中的知识库导入任务（api.md §0 v1.30，REQ-067——已批准（2026-11-22 确认点②）；pending/running 导入任务存在时重复触发 POST /kb/import/jobs；409004 记忆抽取同族语义）
  | '409008' // 轮次不在待审批态或审批裁决冲突（api.md §0 v1.37，REQ-069——B22 HITL 审批门：非 awaiting_approval 轮调用 POST /turns/{id}/approval；或同轮已按不同 choice 裁决后再提交/超时收口后的人为裁决；同 choice 重复提交为幂等 200 不产生本码；定号注：计划草案 409007 已被 kb_import_jobs 占用顺延）。v1.66 描述扩写+触发面补 intake——「轮次不在挂起待决态（审批/问询）或收口冲突」：非 intake 挂起轮调用 POST /turns/{id}/intake、异载荷再提交同落本码（同载荷深比较相等=幂等 200）——审批/问询两门共用条件 UPDATE 守卫；travel 批次零新错误码（复用 400001/404001/409006/409008；409009 已被 M4 webhook 占用不新增）
  | '413001' // 文件超过大小上限
  | '413002' // 附图超过大小上限（api.md §0 v1.49，REQ-025——附图提问单张图片解码后 > 5MB；413001 已被 KB 上传占用顺延）
  | '415001' // 不支持的文件类型
  | '415002' // 不支持的附图类型（api.md §0 v1.49，REQ-025——data URL MIME 前缀不在 {image/png, image/jpeg, image/webp, image/gif} 白名单或与解码魔数不一致；415001 已被 KB 上传占用顺延）
  | '422001' // URL 非法
  | '500001' // 内部错误（兜底）
  | '503001' // 配置中心不可达且无缓存

/**
 * SSE 专属错误码（仅出现在 error 事件，不用于 REST；api.md §7.2）
 */
export type SseErrorCode =
  | '403002' // 内容安全拒绝——§0 域码，允许出现于 error 帧（B13 拒答轮：无部分内容 → error 后直接关闭、无 done）
  | '500101'
  | '500201'
  | '500301'
  | '500401'

/** api.md §0 成功信封（/api/ 前缀自动包装） */
export interface ApiSuccessEnvelope<T> {
  code: '0'
  message: string
  data: T
}

/** api.md §0 错误信封（message 为用户可读中文，前端可直接 toast） */
export interface ApiErrorEnvelope {
  code: ErrorCode
  message: string
}

/** api.md §0 信封联合（成功/错误以 code==='0' 判别） */
export type ApiEnvelope<T> = ApiSuccessEnvelope<T> | ApiErrorEnvelope

/** 分页统一 limit（默认 50，上限 200）+ offset（默认 0）；列表响应含 total（api.md §0） */
export interface Paginated<T> {
  total: number
  items: T[]
}

/* =============================================================
 * 1. 健康检查（api.md §1；不走信封）
 * =========================================================== */

/** §1.2 组件状态枚举（v1.10 补冻结：ok|degraded|unavailable；sandbox 恒为 disabled） */
export type ReadinessComponentStatus = 'ok' | 'degraded' | 'unavailable'
export type ReadinessStatus = 'ok' | 'unavailable'

export interface ReadinessResponse {
  status: ReadinessStatus
  components: {
    db: ReadinessComponentStatus
    nacos: ReadinessComponentStatus
    minio: ReadinessComponentStatus
    litellm: ReadinessComponentStatus
    /** sandbox 恒为 'disabled'（§1.2 v1.10 冻结） */
    sandbox: 'disabled'
  }
}

/* =============================================================
 * 2. 线程与轮次（api.md §2）
 * =========================================================== */

/** §2.1 mode 枚举（v1.66 起 +travel 第三值——travel 旅游规划轮，REQ-079/M8/ADR-026；灰度总闸 Agent Spec `spec.travel.enabled` 缺省 false：false 期间〔含批次 2 子图注册前全部时段〕服务端对 mode=travel 一律 400001=现状逐字节 G3，批次 2 子图注册后由用户翻键放量；前端模式选择器第三档与入口处理归批次 6） */
export type AskMode = 'fast' | 'deep' | 'travel'

/** §2.1/§3.1 chat 模型键集合（v1.7：qwen|glm|deepseek；选项以 GET /models 返回为准） */
export type ChatModelKey = 'qwen' | 'glm' | 'deepseek'

/** §0 on_conflict 四策略（对齐 LangGraph Agent Server multitask_strategy） */
export type OnConflictStrategy = 'reject' | 'enqueue' | 'interrupt' | 'rollback'

/**
 * §2.1/§2.4 HITL 手动重选范围覆盖（v1.46 增，api.md §2.1）：显式用户范围意图——门判定直接跳过
 * （零门检索零弹窗零 awaiting，hitl.enabled/deep_enabled/shadow 不参与判定）+ 按范围直跑检索扇出。
 * 三值枚举；**custom 不是合法值**（弹窗 custom 选项的实际范围经范围三值传递）。缺省缺键零改动（G3）。
 */
export type HitlScopeOverride = 'kb_only' | 'web_only' | 'both'

/** §2.5 status 枚举（v1.4 起 +queued；v1.37 起 +awaiting_approval——B22 HITL 审批门挂起态：占线/无协程/孤儿清理豁免；canceling 仅为 cancel 端点响应信号、非枚举值 §2.7） */
export type TurnStatus =
  | 'pending'
  | 'running'
  | 'queued'
  | 'awaiting_approval'
  | 'completed'
  | 'degraded'
  | 'failed'
  | 'canceled'

/** §2.5 cancel_reason 枚举（仅 status=canceled 时非空；v1.38 起 +timeout——B22 审批等待超时静默收口，hitl.on_timeout=cancel 裁决） */
export type CancelReason = 'user' | 'superseded' | 'rolled_back' | 'timeout'

/** §2.2 mode_summary（线程内轮次模式聚合，写入时计算） */
export type ThreadModeSummary = 'fast' | 'deep' | 'mixed'

/** §2.5 degraded_reason 枚举 */
export type DegradedReason = 'timeout' | 'budget' | 'source_failure'

/** §2.5/§7.2 stage_key 枚举（v1.66 起 +intake|orchestrate|conflict 三值——travel 子图专用〔解析问询段/统筹派发段/冲突校验段，REQ-079〕；travel_writer 复用既有 write、label 区分——write 不新增变体；travel 轮零 sources/images 帧，stage 派发消费归批次 6） */
export type StageKey = 'rewrite' | 'search' | 'read' | 'reflect' | 'plan' | 'write' | 'code_exec' | 'file_gen' | 'intake' | 'orchestrate' | 'conflict'

/** §2.5 stages[].status / §7.2 stage 事件 status */
export type StageStatus = 'running' | 'done' | 'failed'

/** §7.2 stage 事件 extra.subagents[]（deep 的 search/read 阶段专用；v1.66 travel 轮复用同形——orchestrate 段 subtopic 域值=transport|hotel|attraction|dining〔域进度帧同 key 多次出现、条目逐域就地更新，api.md §7.4 travel 序列〕，类型形状零变更） */
export interface SubAgent {
  subtopic: string
  status: 'running' | 'done' | 'failed'
}

/** §7.2 stage 事件 extra（subagents/subtopics/sections 为已知键；其余上游自定键放行） */
export interface StageExtra {
  subagents?: SubAgent[]
  subtopics?: number
  sections?: number
  /** api.md §7.4 v1.14 direct / v1.22 recall 形态留痕：rewrite 输出 search_strategy=direct|recall 时携带（前端不消费不展示；类型保持宽松 string——B9 先例，枚举扩容零类型形状变更）【v1.69】值域 +grounded（REQ-080 落地寒暄轮，api.md §7.4 grounded 形态；state 面五值、LLM 面四值不动） */
  strategy?: string
  /** api.md §7.2/§2.5 v1.19 P1b 留痕：源名→同源延迟重试次数映射（stage(search,done) extra，形如 {"tavily": 1}；无重试零键，前端零渲染义务） */
  source_retries?: Record<string, number>
  /** api.md §7.4/§2.5 v1.23 B13 安全拒绝轮 stage failed extra 留痕（命中类别 danger|profanity|privacy——privacy=隐私侵害意图轮一律 reject，api.md §7.4 v1.24 值域扩容（pii 走 sanitize 不产生 failed stage，前端零消费不展示）；宽松 string 同 strategy 先例） */
  safety?: string
  /** api.md §7.4/§2.5 v1.23 B13 拦截层标注（pre_route|rewrite|planner，前端零消费不展示） */
  layer?: string
  /** api.md §7.4/§2.5 v1.25 B14 兜底收束轮留痕（synthesis_digest=来源速览兜底 | synthesis_partial=部分正文收束——stage(write,done) extra 携带，评测/审计判兜底轮型与 M4 采样排除依据〔digest 轮不计入 P50/P90〕；前端零消费不展示——degraded 渲染走 done/2.5 的 status/degraded 字段；宽松 string 同 strategy/safety 先例，值域扩容零类型形状变更） */
  fallback?: string
  /** api.md §7.2/§2.5 v1.26 决策模型判定源留痕（Decision Model 工单批次 2）：decision=决策模型判定生效 | light_fallback=decision 失败/超时/结构异常/低置信回退 light 全职责（不置 degraded） | shadow=shadow 双跑观测态（decision 只记录不生效）——仅 stage(rewrite, done) 携带；decision 未启用〔model.mapping.decision 缺省空串 kill switch〕与存量轮不携带该键（键可省略不置 null，沿 v1.12 images 先例）；前端零渲染义务（观测/评测判读键，extra.strategy v1.14 先例同款——宽松 string 同 strategy/safety/fallback 先例，值域扩容零类型形状变更） */
  decision_source?: string
  /** api.md §7.2/§2.5 v1.27 finalize 越界引用剔除计数留痕：deep 轮 stage(write,done) extra 携带剔除处数（**仅 >0 时携带**，零剔除零键——键可省略不置 null，沿 v1.12 images 先例）；观测/评测判读键、前端零渲染义务（宽松 number 类型；值本身即计数无值域扩容面） */
  citation_dropped?: number
  /** api.md §7.2 `extra` 可选键 `fixed`（v1.66 增〔§7.4 travel 序列冻结例钉〕、v1.67 补随批扩型钉注，REQ-079）：travel 轮 stage(conflict,done) 携带 {"fixed": <int>}——conflict_resolve 回路 auto-fix 修复处数（含桩轮恒 0）；观测/评测判读键、前端零渲染义务（批次 6 消费面）；宽松 number 同 citation_dropped v1.27 先例【v1.67 镜像欠账批次 4 清偿 2026-12-31（钉定书 §7.2）：api.d.ts 补型与发射侧（conflict_resolve 真件）同批落】 */
  fixed?: number
  /** api.md v1.33 零面判定行（B19）：kb_route 三档路由留痕——值域 kb_only|kb_first|hybrid，仅 stage(rewrite,done) 携带且仅非缺省值（hybrid=灰度缺省键可省，沿 v1.12 images 先例不置 null）；前端零渲染义务（宽松 string 同 strategy/decision_source 先例，值域扩容零类型形状变更） */
  kb_route?: string
  /** api.md v1.33 零面判定行（B19）：fast 有界纠错轮标记——纠错第二趟的 stage(rewrite,done) extra 携带 correction:true（纠错轮=既有 stage 事件重复发射〔同 key 多次出现合法〕，零新事件类型）；前端零渲染义务（宽松 boolean） */
  correction?: boolean
  /** api.md v1.33 零面判定行（B19）：融合链路观测投影（A35 可观测留痕）——stage(search,done) extra 携带 {per_query_top_k, rrf_k, kb_fuse_top_k, es_hits, vec_hits, type_weights}（通道活跃副本才携带，键可省）；观测/评测判读键、前端零渲染义务（宽松 Record<string, unknown>） */
  kb_funnel?: Record<string, unknown>
  /** api.md §7.2/§2.5 v1.37 B22 HITL 门留痕（REQ-069）：仅门轮（含 shadow）携带 {gate: triggered|shadow, verdict: has_hit|no_hit, subqueries: [{query_index, top_k_count, top1_score?}], gate_ms?}——载体按模式（api.md §7.2 v1.39 载体钉正）：fast=stage(rewrite,done)、deep=stage(plan,done)（类型形状零变更）（评测/审计判读键——弹窗率分子=has_hit、误弹窗率=has_hit∧web_only；非门轮零键不置 null，前端零渲染义务；宽松 Record<string, unknown> 同 kb_funnel 先例）。v1.46 gate 值域 +override（HITL 手动重选轮：{gate:'override', scope, origin:'manual_reselect', reselect_of?}——不带 verdict/subqueries/gate_ms 不伪造门数据；评测分母不含 override 轮；宽松 Record 零类型形状变更，同 strategy 宽松先例）（v1.46 修复批注释前缀对齐） */
  hitl?: Record<string, unknown>
  /** api.md §7.2/§2.5 v1.63（M7 文件生成，REQ-076 shadow 留痕）：仅 stage(rewrite,done)〔fast〕/stage(plan,done)〔deep〕携带 { needs: boolean; kind: string | null; mode?: 'shadow' | 'enforce' }（v1.64：kind 开放字符串，见下行注；mode 键可省——终审 #12 落痕保真：灰度关闭〔fast_enabled/deep_enabled=false 或 file_gen 节缺失〕=路由不可达时省 mode 键，shadow=true→'shadow'、灰度全开→'enforce'）；前端零渲染义务（GeneratedFileZone 互斥判定的双保险读点） */
  /** v1.64（OQ-74）：kind=用户请求的目标类型提示（开放字符串，≤32，非枚举）；null=needs 但未给出类型。不代表已过白名单——真实校验在服务端收集层。前端勿对 kind 做 switch 穷举 */
  file_gen_intent?: { needs: boolean; kind: string | null; mode?: 'shadow' | 'enforce' }
  /** api.md §7.2/§2.5 v1.69（REQ-080 Phase 1，ADR-027）：rewrite 两谓词判定留痕——has_request=言语行为判定（有无疑问/请求/指令；true=请求句）/ external_claim=陈述句内嵌外部可核查断言判定；仅 stage(rewrite,done) 携带且仅 LLM 输出含该字段时携带（旧教形无字段=零键，键可省不置 null，沿 v1.12 images 先例）；仲裁开关两态均留痕；前端零渲染义务（观测/评测判读键） */
  has_request?: boolean
  external_claim?: boolean
  /** api.md §7.2/§2.5 v1.69（REQ-080）：grounded 候选留痕——rewrite 判定 !has_request ∧ external_claim 且核查 query 可得时携带 {grounded_candidate:true, claim_query}；仲裁开关与 grounded 闸各两态均携带（闸关轮实际为 direct 形态）；非候选轮零键；前端零渲染义务 */
  grounded_candidate?: boolean
  claim_query?: string
  /** api.md §7.2 v1.69（REQ-080，同日评审钉正）：仲裁修正观测——仅翻键态且仲裁改写策略时携带（LLM 原始 search_strategy 原值）；缺省关态/未改写轮零键；前端零渲染义务（PRD A78 仲裁修正率载体） */
  llm_strategy?: string
}

/** §2.5 usage（turns.usage jsonb：与 LiteLLM 用量列风格一致） */
export interface TokenUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cost_usd: number
}

/** §7.2 done 事件 usage（子集：total_tokens + cost_usd） */
export interface DoneUsage {
  total_tokens: number
  cost_usd: number
}

/** §2.5 sources[] / §7.2 sources 事件 batch[] 条目 */
export interface Source {
  source_id: Uuid
  ref_no: number
  source_type: 'web' | 'kb'
  title: string
  /** kb 来源 url 为 null（api.md §2.5 示例） */
  url: string | null
  snippet: string
  score: number
  snapshot_available: boolean
  kb_doc_id: Uuid | null
  /**
   * api.md §2.5/§7.2 v1.30（M3——已批准（2026-11-22 确认点②））：KB 来源恒携带——该来源对应知识库 chunk id（溯源下钻 §4.6 解析键）；
   * web 来源 null。可选键口径（就地修订 2026-11-22 门禁修复轮）：存量轮（M3 前落库）与缓冲重放的旧事件
   * 无此键——前端按缺省 null 消费，镜像落可选键。
   */
  kb_chunk_id?: Uuid | null
}

/**
 * §7.2 images 事件条目 / §2.5 images[] 条目（v1.12：键可省——仅 url 恒在（必填），
 * source_url/title/width/height 上游缺则省略该键（不置 null、不伪造）。
 * 渲染口径：缺键不渲染对应元数据（frontend-api.md v1.13 §3 派发表 images 行）。
 * v1.54（REQ-072/A58，KB 图片管线，api.md §7.2 v1.57）：增两可选键
 * origin?/ref_no?——键可省、缺省省略不置 null；origin 缺省（省略）= web 图既有语义零变更。
 */
export interface TurnImageItem {
  url: string
  source_url?: string
  title?: string
  width?: number
  height?: number
  /** 仅 KB 图携带（字面量 kb）；缺省省略 = web 图（判别分支用 === 'kb' 收窄，禁 as 断言） */
  origin?: 'kb'
  /** 仅 origin === 'kb' 携带：指向同轮 sources[] 中该图片所属 KB 来源卡的 [n] 编号（int ≥1） */
  ref_no?: number
}

/** §2.5 memory_hits / §7.2 memory 事件 items[] 条目（字段级契约 memory-api.md §5.2） */
export interface MemoryHitItem {
  memory_id: Uuid
  /** ≤80 字符 */
  text_head: string
  category: MemoryCategory
  channel: MemoryChannel
  score: number
}

/**
 * §2.5 attached_images[] 条目（M4 批次 3 v1.49 逐字——本批上传附图的读取面投影，恰四键无
 * position 键；服务端 get_turn_detail 按 position 升序投影，前端按数组序渲染）。
 * url 为相对路径（api.md §2.14 GET /api/v1/turns/{turn_id}/images/{image_id}），渲染时拼
 * API_BASE_URL 出口同源。注意与 TurnImageItem（§7.2 images 事件/A6 检索配图）区分——T15。
 */
export interface AttachedImage {
  image_id: Uuid
  url: string
  content_type: string
  size_bytes: number
}

/** §2.5 memory_hits（M6 起返回；无痕轮恒为空对象） */
export interface MemoryHits {
  profile_used: boolean
  items: MemoryHitItem[]
}

/* -------------------------------------------------------------
 * 2.1 POST /api/v1/threads —— 首问建线程并启动轮次
 * ----------------------------------------------------------- */

/** §2.1/§2.4 提问请求体（v1.2 +incognito、v1.4 +on_conflict、v1.49 images 启用、v1.46 +hitl_scope_override/hitl_reselect_of） */
export interface CreateThreadRequest {
  /** 1~2000 字符 */
  query: string
  mode: AskMode
  /** 缺省走服务端缺省（Nacos chat.default）；无用户选择时不携带（frontend-api.md §2） */
  model?: ChatModelKey
  /** 已启用（M4 批次 3，REQ-025）：data URL（前端压缩 ≤1MB/张 后提交），≤3 张 */
  images?: string[]
  /** 无痕轮（默认 false）：该轮记忆注入/写入全停（REQ-036） */
  incognito?: boolean
  /** 同线程并发提问策略（REQ-042）；null=不携带走服务端缺省（frontend-api.md §2） */
  on_conflict?: OnConflictStrategy
  /**
   * §2.1/§2.4 HITL 手动重选范围覆盖（v1.46）：门判定跳过+按范围直跑；非法枚举 400001；
   * kb_only 且 KB 不可用回落 web+errors[] 诊断条（非降级）；不携带零改动（G3）。
   */
  hitl_scope_override?: HitlScopeOverride
  /**
   * §2.1/§2.4 源轮 id（v1.46，审计串联回带 extra.hitl.reselect_of（extra.hitl 内键名无 hitl_ 前缀，沿 gate/verdict 短键先例））；仅与
   * hitl_scope_override 同时携带合法（单独携带 400001）；不校验源轮存在性/归属。
   */
  hitl_reselect_of?: Uuid
}

/** §2.1/§2.4 响应 data：status 为 running（立即执行）或 queued（enqueue 排队轮） */
export interface StartTurnData {
  thread_id: Uuid
  turn_id: Uuid
  status: 'running' | 'queued'
}

/* -------------------------------------------------------------
 * 2.2 GET /api/v1/threads —— 线程列表
 * ----------------------------------------------------------- */

export interface ThreadListQuery {
  /** 默认 50，上限 200 */
  limit?: number
  /** 默认 0 */
  offset?: number
  /** mode 缺省=全部 */
  mode?: ThreadModeSummary
  /** v1.18：标题模糊搜索（ILIKE 包含、大小写不敏感；trim 后空串=不过滤；1~200 字符） */
  q?: string
  /** v1.18：缺省 false=活跃集；true=仅归档 */
  archived?: boolean
  /** v1.18：缺省 false；true=仅未读（read_at IS NULL）；与 archived 正交 */
  unread?: boolean
}

export interface ThreadListItem {
  thread_id: Uuid
  title: string
  mode_summary: ThreadModeSummary
  turn_count: number
  /** v1.18：置顶（活跃视图排序首位；归档视图不消费） */
  pinned: boolean
  /** v1.18：未读投影（read_at IS NULL） */
  is_unread: boolean
  /** v1.18：归档投影（archived_at IS NOT NULL） */
  archived: boolean
  created_at: IsoTimestamp
  updated_at: IsoTimestamp
}

export type ThreadListData = Paginated<ThreadListItem>

/* -------------------------------------------------------------
 * 2.10/2.11 —— 线程管理（PATCH 部分更新 / DELETE 物理删除，v1.18 增）
 * ----------------------------------------------------------- */

/** §2.10 PATCH 请求体（任意组合、至少一项——空对象 400001；title trim 后 1~120 字符） */
export interface ThreadPatchRequest {
  /** 1~120 字符（trim 后非空；空串/纯空白/超长 400001） */
  title?: string
  pinned?: boolean
  /** true=标记为未读（read_at 置 NULL）/ false=置已读 */
  is_unread?: boolean
  /** true=归档 / false=取消归档 */
  archived?: boolean
}

/** §2.10 响应 data：更新后的线程投影（与 §2.2 items[] 条目同构） */
export type ThreadPatchData = ThreadListItem

/** §2.11 DELETE 响应 data（§4.5 KbDeleteData 同构） */
export interface ThreadDeleteData {
  deleted: boolean
}

/* -------------------------------------------------------------
 * 2.3 GET /api/v1/threads/{thread_id} —— 线程详情（答案页骨架）
 * ----------------------------------------------------------- */

/** 2.3 turns[] 条目（turns 按 created_at 升序；has_report = mode=deep 且 answer_md 非空，§2.3 v1.10） */
export interface TurnSummary {
  turn_id: Uuid
  mode: AskMode
  status: TurnStatus
  query: string
  /** 检测语言（api.md §2.3 示例 "zh"；枚举未冻结，跟随上游） */
  query_lang: string
  has_report: boolean
  degraded: boolean
  duration_ms: number
  created_at: IsoTimestamp
}

export interface ThreadDetail {
  thread_id: Uuid
  title: string
  mode_summary: ThreadModeSummary
  turn_count: number
  has_artifacts: boolean
  created_at: IsoTimestamp
  updated_at: IsoTimestamp
  turns: TurnSummary[]
}

/* -------------------------------------------------------------
 * 2.5 GET /api/v1/turns/{turn_id} —— 轮次终态详情（回看/终态渲染唯一数据源）
 * ----------------------------------------------------------- */

/** §2.5 stages[] 条目 */
export interface StageRecord {
  stage_key: StageKey
  status: StageStatus
  /**
   * v1.52 可选化（B23 bug 根因面钉正，api.md §2.5 v1.52）：值=对应 §7.2 stage 帧的 label
   * 透传（running 帧动态话术；done 帧通常无 label→键省略）。**可选键缺则省略（不置 null、
   * 不写空串）**——服务端旧实现把缺 label 写死空串 `""` 绕过前端兜底致阶段行文字消失，
   * 契约口径=缺则省略键；前端 stageFromRecord 同批做空串归一（双重保险、互不依赖）。
   */
  label?: string
  started_at: IsoTimestamp | null
  ended_at: IsoTimestamp | null
  duration_ms: number | null
  /**
   * v1.45（M4 批次 1 修复批）：对应 §7.4 stage 事件的 detail 透传（REST 重建面，
   * 经 turns.timing.stages 落库重建）。**可选键缺则省略**（不置 null——沿 v1.12
   * images 键可省先例；running 占位条目/无 detail 帧不携带）；前端零渲染义务。
   */
  detail?: string
  /**
   * v1.52 增（B23/REQ-070，api.md §2.5）：该阶段段的思考链全文（模型 reasoning 逐字拼接，
   * 不截断不改写；自 turn_events 的 thinking 聚合行重建——**仅轮终态后可得**；无思考链阶段段
   * 省略键；同 stage_key 多段时按 (stage_key, 段序) 与第 N 个该 key 段一一对应）。
   * 消费面 = 回看/刷新后阶段折叠思考链恢复（frontend-api.md §3/§5 v1.49）。
   */
  thinking?: string
  extra?: StageExtra
}

/**
 * §2.5 error 字段载荷（镜像勘误 2026-11-15，随审计修复落地）——data-model.md §1.3 冻结口径
 * `turns.error: jsonb {code, message, stage_key} 终态错误；成功为 null`（后端 app/schemas/
 * turn.py TurnError 同构：code/message 必填、stage_key 可空可省）；api.md §2.5 仅给 null 示例
 * 未钉型——本镜像此前误落 `string | null`，failed/进程重启中断轮直写会渲染 [object Object]。
 */
export interface TurnError {
  code: string
  message: string
  /** 可空可省（pydantic 序列化形态两种均兼容；前端不消费不展示——失败定位在 SSE error 事件） */
  stage_key?: string | null
}

/** §2.5 errors 可选数组条目（M4 批次 2 s0 落地，api.md §2.5 升版随钉正批）——轮内非终态诊断聚合；服务侧 code 正则守卫 ^[a-z0-9_]{1,64}$ 不合置 unknown；白名单两键 code/stage（detail/url/source/kind/dropped 不出 REST） */
export interface TurnDiagnosticItem {
  code: string
  stage: string | null
  count: number
}

/** §2.5 响应 data（进行中调用同样合法：返回已持久化部分） */
export interface TurnDetail {
  turn_id: Uuid
  thread_id: Uuid
  mode: AskMode
  status: TurnStatus
  query: string
  query_lang: string
  rewritten_queries: string[]
  parent_turn_id: Uuid | null
  /** 快速=综合回答 Markdown（≤3000 字上限、含 [n]）；深度=完整报告 Markdown */
  answer_md: string
  sources: Source[]
  /** 【A6 检索配图】自该轮 turn_events 的 images 事件 payload 重建（轮内至多一次；零行→空数组；键可省口径同 §7.2）——与 attached_images（本批上传附图）语义互斥勿混淆（T15） */
  images: TurnImageItem[]
  /**
   * 【M4 上传附图】该轮用户上传附图的读取面投影（M4 批次 3 v1.49：四键 AttachedImage[]，服务端
   * 按 position 升序投影）——无图轮键整体省略（不置 null，沿 v1.12 images 先例）；与上方
   * images（A6 检索配图，images 事件重建）语义互斥勿混淆（T15）。渲染：url 相对路径拼
   * API_BASE_URL 出口同源。
   */
  attached_images?: AttachedImage[]
  /**
   * 【M4 批次 3 v1.49】图外前置转写留痕投影（自 turns.timing.vision 落库重建，api.md §2.5）：
   * image_count=本轮转写图片数、note_chars=vision_note 字符数、ms=转写耗时。无图轮/转写失败轮
   * 省略键（不置 null，沿 v1.12 images 先例）；转写失败经 errors[] 诊断码暴露
   * （vision_failed/vision_disabled/vision_note_blocked，不置 degraded）；前端零渲染义务
   * （frontend-api.md §8 v1.47 条④）。
   */
  vision?: { image_count: number; note_chars: number; ms: number }
  stages: StageRecord[]
  degraded: boolean
  degraded_reason: DegradedReason | null
  /** 失败信息（TurnError 对象载荷或 null；示例恒 null；failed/进程重启中断轮经本字段对账） */
  error: TurnError | null
  usage: TokenUsage
  duration_ms: number
  /** mode=deep 且 answer_md 非空 且 status ∈ {completed, degraded}（v1.10 同源化判据） */
  export_available: boolean
  created_at: IsoTimestamp
  finished_at: IsoTimestamp | null
  /** v1.2：所有轮返回（回看态解释「该轮为何无记忆提示」） */
  incognito: boolean
  /** v1.4：恒出现、仅 status=canceled 时非空 */
  cancel_reason: CancelReason | null
  /**
   * v1.7 实验功能：恒出现可空；仅达标 fast 轮非空、异步回填（done 时刻可能仍为 null）。
   * REST 为事实源（SSE followups 事件仅为通知通道）。
   */
  followups: string[] | null
  /**
   * v1.16（REQ-057/A41）：该轮用户反馈现值（true=有帮助 / false=没有帮助 / null=未反馈）。
   * M2 起返回、此前无此字段（可选字段语义，前端按可空处理）——A41 刷新/回看还原读通道。
   */
  feedback_helpful?: boolean | null
  /** M6（记忆 P1）起返回——M5 及之前无此字段，故可省（memory-api.md 镜像） */
  memory_hits?: MemoryHits
  /** v1.37（B22/REQ-069）审批门投影四形态（非门轮键整体省略不置 null；pending 即轮 status=awaiting_approval——刷新恢复以本字段为准源重新打开弹层；v1.38 钉：status=canceled 的审批行 approval 键整体省略——审计留痕在 turn_approvals 表，回看面无审批折叠条） */
  approval?: TurnApproval
  /** v1.66（travel intake 问询门投影，REQ-079；实施归批次 5）两形态（非 intake 轮键整体省略不置 null——镜像上方 approval 键省略先例）——**与 approval 二键互斥回填、各自键可省**（同一轮至多一类挂起载体：trip_approval=turn_approvals 行 / intake=turn_intakes 行；pending 即轮 status=awaiting_approval 且载体=turn_intakes 行——刷新恢复经本字段重开 IntakeSheet，沿生命周期 15 对账先例） */
  intake?: TurnIntake
  /** v1.37（B22）awaiting_approval 累计时长毫秒——非零才携带（键可省口径；duration_ms 同步扣除 awaiting 时长〔hitl-OQ-03〕） */
  awaiting_ms?: number
  /** M4 批次 2 s0（D4）非终态诊断聚合——completed/degraded/failed 都可有；无诊断键整体省略不置 null；与 error（终态失败载荷，仅 failed 轮）互不派生；前端本批零消费义务（frontend-api.md 零渲染判定） */
  errors?: TurnDiagnosticItem[]
  /** api.md §2.5 v1.63（M7，REQ-075）：轮级生成文件清单——仅文件生成轮成功时有；非文件轮/shadow 轮/失败轮键缺席（不置 null、不置空数组）；自 turn_events done 帧重建（回看恢复） */
  artifacts?: ArtifactBrief[]
}

/* -------------------------------------------------------------
 * 2.9 POST /api/v1/turns/{turn_id}/feedback —— 轮次有帮助反馈
 * ----------------------------------------------------------- */

/** §2.9 请求体（v1.17：helpful 为 boolean | null 必填——true/false=upsert 改判语义不变；
 * null = 清除反馈（删除该轮 turn_feedback 行）；缺失/非 boolean/null 一律 400001，strict 保留） */
export interface TurnFeedbackRequest {
  helpful: boolean | null
}

/**
 * §2.9 响应 data（v1.16 / REQ-057；v1.17 取消语义——true/false=upsert 改判后的现值；
 * null=已清除（反馈行已删除，updated_at 同为 null）。每轮一条 upsert 改判，
 * 两按钮互斥单击即改判/同钮再点即取消）。
 */
export interface FeedbackResponse {
  turn_id: Uuid
  helpful: boolean | null
  updated_at: IsoTimestamp | null
}

/* -------------------------------------------------------------
 * 2.13 POST /api/v1/turns/{turn_id}/approval —— 审批裁决（v1.37 增，B22/REQ-069/A54）
 * ----------------------------------------------------------- */

/** §2.5/§7.2 v1.37 审批裁决四选项（hitl-OQ 裁决值域）；v1.66 起 +approve|adjust|cancel 三值——travel trip_approval 门专用〔REQ-079：仅 gate_kind=trip_approval 轮合法，跨模式混用〔KB 门轮提交 travel 三值、travel 门轮提交 B22 四值〕一律 400001；判别键 gate_kind 携带于同门 approval_requested 帧〕 */
export type ApprovalChoice = 'kb_only' | 'web_only' | 'both' | 'custom' | 'approve' | 'adjust' | 'cancel'

/** §2.13 请求体：choice 必填枚举（缺失/非法→400001）；note 可选 ≤500 字（任意 choice 可附带——协议面无 choice 限制；服务端过 query 同款 sanitize 管道〔R35〕后落库，不改检索范围）。v1.66 travel trip_approval 门形态（REQ-079；实施归批次 5）+selection?：仅 choice="adjust" 时必填，值=gate_payload.transport_options[].option_id；其余 choice 携带或取值不在 transport_options 域→400001；B22 KB 门轮请求体形状逐字节不变〔G3〕 */
export interface ApprovalDecisionRequest {
  choice: ApprovalChoice
  note?: string
  /** v1.66 增（travel trip_approval 门）——键可省沿 v1.12 images 先例 */
  selection?: string
}

/** §2.13 响应 data：202=首次成功（阶段 2 已调度）/ 200=幂等重复（返回已记录裁决，不重复触发阶段 2）；信封 code 恒 "0"、status 恒 "running" */
export interface ApprovalDecisionData {
  turn_id: Uuid
  status: 'running'
  choice: ApprovalChoice
}

/** §7.2 approval_requested previews 条目（≤hitl.preview_count 条、excerpt 服务端截断 ≤preview_chars、按门内 rerank 分跨子问题全局去重排序；分数不下发） */
export interface ApprovalPreview {
  kb_doc_id: Uuid
  chunk_id: Uuid
  title: string
  heading_path: string[]
  excerpt: string
  query_index: number
}

/** §2.5 v1.37 approval 投影四形态（非门轮键整体省略不置 null；v1.38 钉：status=canceled 的审批行 approval 键整体省略——审计留痕在 turn_approvals 表）：pending=待裁决（轮 status=awaiting_approval）/ approved=已裁决（含超时/系统收口，decided_by 区分）/ no_hit=web 直达轻量留痕 / shadow=shadow 观测态（previews 不投影）。v1.72 增（REQ-079 批次 5 评审钉字 G1——travel trip_approval 门轮 pending travel 形态）：pending 成员 verdict 值域 +'budget'|'transport'|'conflict'（触发源留痕）+ 可选键 gate_kind/conflicts/budget_overage/transport_options（自行内 gate_payload 投影、键可省沿 §7.2 同键先例，travel 门轮 gate_kind 恒带；B22 KB 门行四键全部省略=缺省形态逐字节不变） */
export type TurnApproval =
  | { status: 'pending'; verdict: 'has_hit' | 'budget' | 'transport' | 'conflict'; expires_at: IsoTimestamp; previews: ApprovalPreview[]; gate_kind?: 'trip_approval'; conflicts?: ConflictItem[]; budget_overage?: number; transport_options?: TransportOption[] }
  | { status: 'approved'; choice: ApprovalChoice; note?: string; decided_by: 'user' | 'timeout' | 'system' }
  | { status: 'no_hit'; verdict: 'no_hit' }
  | { status: 'shadow'; verdict: 'has_hit' | 'no_hit' }

/** §7.2/§2.13 gate_payload travel 形态 conflicts[] 条目（v1.66 增，REQ-079；conflict_check 冲突规则产出——severity=soft 只产建议不进 trip_approval 触发条件、hard 触发行程确认门〔含 hard 冲突 ≤3 轮未解〕；实施归批次 4 规则注册表） */
export interface ConflictItem {
  rule_id: string
  severity: 'soft' | 'hard'
  /** 涉及实体（元素形状契约未钉——批次 4 TripPlan 契约落地随批钉字；宽松 string[] 同 query_lang 宽松先例，消费前按值收窄） */
  entities: string[]
  /** 可自动修复建议（缺则省略该键，沿 v1.12 先例） */
  suggestion?: string
}

/** §7.2/§2.13 gate_payload travel 形态 transport_options[] 条目（v1.66 增，REQ-079；option_id=§2.13 selection 取值域；其余键上游自定放行〔契约「…」开放形态，同 StageExtra docstring 注记先例〕——批次 4 TripPlan 契约落地随批扩型，本批不发明字段） */
export interface TransportOption {
  option_id: string
  summary: string
}

/** §7.2 approval_requested（审批请求，B22 HITL 门——仅 enforce 弹窗形态；阶段 1 门判定落库后发布，入 turn_events 落库子集可重放；受 seq 幂等门保护）。v1.66 travel trip_approval 门复用本帧承载（**零新事件类型**；发射时机/落库/重放/seq 幂等门语义沿既有条目）：+可选判别键 gate_kind:"trip_approval" 与 conflicts?[]/budget_overage?/transport_options?[] 三可选键——**B22 KB 门轮四键全部省略=缺省形态**（payload 逐字节现状 G3；键可省沿 v1.12 images/v1.57 origin 先例），travel 门轮恒带 gate_kind、其余三键按触发源（verdict=budget|transport|conflict）携带；实施归批次 5 */
export interface SseApprovalRequestedEvent extends SseBase {
  verdict: 'has_hit'
  /** 等待窗截止（服务端超时判据 expires_at；前端倒计时仅消费做展示，不做本地超时动作） */
  expires_at: IsoTimestamp
  previews: ApprovalPreview[]
  /** v1.66 travel 门判别键（仅 travel 门轮携带；前端 ==='trip_approval' 收窄分派 TripApprovalSheet、键省略走既有 ApprovalSheet 路径——frontend-api.md §3 v1.60 生命周期 17） */
  gate_kind?: 'trip_approval'
  conflicts?: ConflictItem[]
  /** 预算超支百分比（触发源=budget 时携带） */
  budget_overage?: number
  transport_options?: TransportOption[]
}

/** §7.2 approval_resolved（审批收口——裁决提交/超时收口/用户取消/interrupt·rollback 四路径；与 approval_requested 成对可重放）。v1.66 travel trip_approval 门轮**载体零新键**、choice 值域=approve|adjust|cancel（超时收口 choice=cancel、decided_by=timeout——§2.13 travel 形态；**红线钉字：裁决门禁止静默放行**；超时后再到的人为裁决→409008 沿既有竞态口径） */
export interface SseApprovalResolvedEvent extends SseBase {
  /** timeout 收口=缺省策略值 hybrid 对应 both；cancel 收口无 choice——键省略 */
  choice?: ApprovalChoice
  decided_by: 'user' | 'timeout' | 'system'
  /** 收口路径留痕：submit=裁决提交 | timeout=超时收口 | cancel=用户取消 | conflict=interrupt/rollback 直接收尾 */
  resolved_by: 'submit' | 'timeout' | 'cancel' | 'conflict'
  next_stage?: 'search'
}

/* -------------------------------------------------------------
 * 2.15/2.16 —— intake 问询门（travel 旅游规划轮，REQ-079，v1.66 增；实施归批次 5——
 * 本文件为契约先行镜像，消费面归批次 6）
 * ----------------------------------------------------------- */

/** §2.15 answers 值域 / brief.fields[].value（string | number | string[]——类型不合 400001） */
export type IntakeAnswerValue = string | number | string[]

/** intake brief 字段来源（extracted=解析抽取 | user=用户表单提交 | assist=「帮我建议」假设模式〔OQ-14——走假设并在 assumptions[] 醒目标注〕） */
export type IntakeFieldSource = 'extracted' | 'user' | 'assist'

/** §7.2 intake_requested.fields[] 条目（key/tier/type/required 的权威=Nacos travel.intake.fields 20 项三档注册表——档位/类型字面值不在契约钉、宽松 string；value?/source? 仅已解析字段携带〔source='extracted'〕，缺项条目省略两键——键可省沿 v1.12 先例） */
export interface IntakeFormField {
  key: string
  tier: string
  type: string
  required: boolean
  value?: IntakeAnswerValue
  source?: IntakeFieldSource
}

/** brief.fields 条目值（与 turn_intakes.brief 列同形） */
export interface IntakeFieldValue {
  value: IntakeAnswerValue
  source: IntakeFieldSource
}

/** 合并后 intake brief（§2.5/§2.16/§7.2 intake_resolved 与 turn_intakes.brief 列同形；assumptions=假设显式标注〔OQ-14〕、registry_version=注册表版本标识〔审计/评测判读该次解析对所属注册表代次〕） */
export interface IntakeBrief {
  fields: Record<string, IntakeFieldValue>
  assumptions: string[]
  registry_version: string
}

/**
 * §2.5 intake 投影两形态（v1.66 增，travel intake 问询门；实施归批次 5）：pending=待作答
 * （轮 status=awaiting_approval 且载体=turn_intakes 行；expires_at 仅「提问后继续」偏好开启时
 * 携带〔关闭〔缺省〕=一直挂起、键省略，OQ-14——沿 v1.12 键可省先例〕）；answered/assisted/
 * passthrough/canceled=已收口四态（turn_intakes 行列投影）+ intent 解析四态〔解析留痕，评测/
 * 审计承载 OQ-10〕。判别：status==='pending' 收窄 pending 形态（禁 as 断言）。
 */
export type TurnIntake =
  | {
      status: 'pending'
      brief: IntakeBrief
      missing_fields: string[]
      expires_at?: IsoTimestamp
      requested_at: IsoTimestamp
    }
  | {
      status: 'answered' | 'assisted' | 'passthrough' | 'canceled'
      intent: 'new_trip' | 'correction_explicit' | 'correction_ambiguous' | 'non_travel'
      brief: IntakeBrief
      resolved_at: IsoTimestamp
    }

/** §2.15 请求体（POST /api/v1/turns/{turn_id}/intake，#49；answers/assist_fields 两键可省——两键皆缺按零答案提交处理；answers 键须 ∈ 注册表〔非法键 400001〕；assist_fields ∩ answers 键交集必须为空〔交集非空 400001〕；实施归批次 5） */
export interface IntakeSubmitRequest {
  answers?: Record<string, IntakeAnswerValue>
  assist_fields?: string[]
}

/** §2.15 响应 data（202=首次成功〔沿 §2.13 形态同构〕/200=幂等同载荷重复；status 恒为 running〔复检已过门续跑〕或仍挂起态〔缺项复检未过——再次 intake_requested〕） */
export interface IntakeSubmitData {
  turn_id: Uuid
  status: 'running' | 'awaiting_approval'
}

/** §2.16 响应 data（GET /api/v1/threads/{thread_id}/intake，#50）：线程最近有效 brief（turn_intakes.status∈{answered,assisted} 中 resolved_at 最新一行；pending/passthrough/canceled 行不入选）——纠错通道 B 继承与 IntakeSheet 预填复开唯一数据源。**消费形态=data 可为 null**：无记录返回 data:null（非 404——线程存在尚无 intake 属正常初态）；线程不存在/越权 404001 */
export interface ThreadIntakeData {
  turn_id: Uuid
  status: 'answered' | 'assisted'
  intent: 'new_trip' | 'correction_explicit' | 'correction_ambiguous' | 'non_travel'
  brief: IntakeBrief
  missing_fields: string[]
  requested_at: IsoTimestamp
  resolved_at: IsoTimestamp
}

/** §7.2 intake_requested（intake 问询门挂起帧——travel 子图第一挂起点）：发射后轮置 awaiting_approval（载体=turn_intakes 行）、连接仅心跳〔挂起期心跳照常 §7.1〕；入 turn_events 落库子集可重放、受 seq 幂等门保护——**§2.5 intake 投影为事实源，本事件为通知通道**（IntakeSheet 断线重连/刷新恢复依据）；实施归批次 5 */
export interface SseIntakeRequestedEvent extends SseBase {
  fields: IntakeFormField[]
  /** 缺项键清单（挂起判据投影——硬必答缺项必在列） */
  missing_fields: string[]
  /** 「提问后继续」偏好开启时携带（=now+travel.intake.ask_continue_timeout_s 缺省 300s，OQ-14）；关闭〔缺省〕键省略=一直挂起（键可省沿 v1.12 先例；计时权威在服务端——前端倒计时纯展示，零本地超时动作〔HitlSheet 壳既有形态〕） */
  expires_at?: IsoTimestamp
  registry_version: string
}

/** §7.2 intake_resolved（intake 收口帧）：§2.15 提交/超时收口/用户取消三路径，TurnRunner 在轮置 running/canceled 后发布——与 approval_resolved 成对语义同构；入 turn_events 落库子集可重放（多标签页收敛通知）；随后 stage(intake,done) 与后续事件流照常〔canceled 路径 done(finish=canceled, cancel_reason=user)〕；实施归批次 5 */
export interface SseIntakeResolvedEvent extends SseBase {
  /** submitted=用户表单提交（§2.15）| timeout_assist=「提问后继续」超时自动关闭〔空字段走「帮我建议」假设模式继续、未填字段不阻塞不重问，OQ-14；目的地为空不可假设→轮以「缺目的地未规划」说明收尾——不重问不死循环不置 degraded〕| canceled=用户关闭 sheet/显式取消轮 */
  resolution: 'submitted' | 'timeout_assist' | 'canceled'
  /** 合并后 brief（timeout_assist 收口含 assist 补齐字段与 assumptions[] 醒目标注）；canceled 收口无 brief——键省略（沿 approval_resolved cancel 收口无 choice 键省略先例） */
  brief?: IntakeBrief
}

/* -------------------------------------------------------------
 * 2.7/2.8 —— cancel / export
 * ----------------------------------------------------------- */

/** §2.7 cancel 响应 data（canceling 仅为响应信号，非 turns.status 枚举值） */
export interface CancelTurnData {
  turn_id: Uuid
  status: 'canceling'
}

/* -------------------------------------------------------------
 * 2.12 POST /api/v1/turns/{turn_id}/regenerate —— degraded 轮仅重新生成（v1.19 增；v1.66 +travel 分支）
 * ----------------------------------------------------------- */

/**
 * §2.12 请求体（v1.66 增，REQ-079 travel 分支；实施归批次 5）：fast/deep 分支**恒为空请求体**
 * （不带本键——既有前置四条与行为逐字节不动 G3）；键出现即入 travel 分支（分支前置=mode=travel ∧
 * status∈{completed,degraded,failed}〔completed 为 travel 常态入口——行程视图「调整需求重选」；
 * sources 非空判据对 travel 轮不适用〕∧ 同线程无进行中/排队轮〔第 4 条不变〕，任一不满足 409006
 * 单码覆盖零新错误码）；语义=overrides 与该轮 turn_intakes 最近 brief 合并成新 brief 后**同轮
 * 全量重规划**（四域专家重跑——与 fast/deep「重放起点=write」显式不同；同轮 EventBus reopen+
 * 409006 先例、非新轮）；合并后仍缺硬必答项→travel_intake 复检再走 intake 门挂起（§2.15）。
 * 内层值形状契约未钉（仅钉 object、非对象形态 400001）——按合并目标 brief.fields 值域沿 §2.15
 * answers 落型，批次 5 实批评审钉字可收紧。
 */
export interface RegenerateTurnRequest {
  intake_overrides?: Record<string, IntakeAnswerValue>
}

/**
 * §2.12 响应 data（v1.19 增，REQ-063/A47；v1.28 前置放开 mode∈{fast,deep}）：degraded/
 * failed-with-sources fast/deep 轮「仅重新生成」——复用既有 sources 只重跑 synthesis
 * （sources/[n] 映射稳定、images 不动不重发），请求体空、无参数。deep 分支重放起点=write
 * （无 plan/search/read/reflect 段，api.md §7.4 v1.28 深度 regenerate 形态）。轮已置 running、
 * SSE 续发同一 turn 既有通道（前端重订阅 + 清空重渲约定，frontend-api.md §3 生命周期 14）；
 * 错误 404001/409006/500001。
 */
export interface RegenerateTurnData {
  turn_id: Uuid
  status: 'running'
}

/**
 * §2.8 export 响应 data（八键线形，批次 6 收口轮 P2-3 钉正——此前误按「与 §5.2 artifacts
 * 条目同构」落型：§2.8 响应含 thread_id、不含 turn_id；§5.2 artifacts 列表条目则带 turn_id、
 * 无 thread_id，两者不同构。如需承载 §5.2 产物列表应另立 ArtifactListItem 类型，不共用本型）。
 */
export interface Artifact {
  artifact_id: Uuid
  thread_id: Uuid
  artifact_type: 'report' | 'code_output'
  filename: string
  size_bytes: number
  content_type: string
  created_at: IsoTimestamp
  /** 原样请求/跳转（§5.3：前端只用 download_path；消费面过形态守卫——AnswerActions P2-4） */
  download_path: string
}

/**
 * §5.2 GET /api/v1/threads/{thread_id}/artifacts 响应 data.items 条目（REQ-024 产物面板，
 * M4；api.md §5.2 v1.36 实装状态钉注——后端列表端点未实装，本 schema 冻结为实装依据）。
 * 八键逐字镜像 api.md §5.2 冻结 schema；与 §2.8 export 响应型（上方 Artifact）**不同构**
 * （本型带 turn_id、无 thread_id）——:552-556 docstring 明令另立本型，不共用不互指。
 * v1.66（travel 批次 1，REQ-079）：artifact_type +'trip'——travel TripPlan JSON
 * （content_type="application/json"、轮级归属 turn_id 恒非空）；前端线程级 ArtifactPanel 渲染集
 * 不含 trip（过滤在前端、本端点响应形状零变更）；trip 条目消费=TripItineraryView 轮终态经本端点
 * 列表（type=trip 过滤）+§5.3 下载拉取渲染（归批次 6）；实施归批次 4。
 */
export interface ArtifactListItem {
  artifact_id: Uuid
  artifact_type: 'report' | 'code_output' | 'file_gen' | 'trip'
  filename: string
  size_bytes: number
  content_type: string
  turn_id: Uuid
  created_at: IsoTimestamp
  /** 原样请求/跳转（§5.3：前端只用 download_path；消费面过形态守卫——DOWNLOAD_PATH 同款线形） */
  download_path: string
}

/** §5.2 响应 data（total + items；纯快速线程返回空 items——前端不渲染区块，api.md §5.2） */
export interface ArtifactListData {
  total: number
  items: ArtifactListItem[]
}

/** §7.2/§2.5 v1.63（M7，REQ-075）轮级生成文件条目——键集冻结五键，与 §5.2 列表条目不同构（无 created_at/download_path，下载经 §5.2 或同轮列表）。v1.66（travel 批次 1，REQ-079）：artifact_type 联合 +'trip'——done.artifacts 既有键携带 travel TripPlan 行（**done 零新键**，TripPlan 经 artifacts 通道；§7.4 travel 序列 done(completed, artifacts=[{artifact_type:"trip",…}])；实施归批次 4，TripItineraryView 渲染消费归批次 6） */
export interface ArtifactBrief {
  artifact_id: Uuid
  artifact_type: 'file_gen' | 'trip'
  filename: string
  content_type: string
  size_bytes: number
}

/* =============================================================
 * 3. 模型清单与建议池（api.md §3）
 * =========================================================== */

/** §3.1 GET /api/v1/models 响应 data（label 为服务端常量，前端不拼接不回退） */
export interface ModelsData {
  options: { key: ChatModelKey; label: string }[]
  default: ChatModelKey
}

/** §3.2 GET /api/v1/suggestions 响应 data（0~8 条、单条非空且 ≤200 字符；空数组合法） */
export interface SuggestionPoolData {
  items: string[]
}

/* =============================================================
 * 4. 知识库（api.md §4）
 * =========================================================== */

export type KbDocType = 'pdf' | 'md' | 'txt' | 'docx' | 'url'

/**
 * §4.3 状态机（api.md v1.30，REQ-052 多阶段——M3 起，已批准（2026-11-22 确认点②））：
 * pending → normalizing → chunking → indexing → ready；任一阶段失败 failed（fail_reason 阶段化）。
 * 旧 parsing/embedding 值作废（取代口径——M3 未上线无存量语义负担，迁移随 data-model.md 同批）。
 */
export type KbDocStatus = 'pending' | 'normalizing' | 'chunking' | 'indexing' | 'ready' | 'failed'

/**
 * §4.1/4.2/4.3/4.4 KB 文档条目。
 * 字段出现性按端点：上传（4.1）无 source_url/updated_at/ready_at/duplicated/parse_meta/catalog_ids/catalog_path；
 * URL 收藏（4.2）多 duplicated；列表（4.3）多 updated_at/ready_at/parse_meta/catalog_ids/catalog_path
 * 〔api.md §4.3 v1.30——已批准（2026-11-22 确认点②）〕；单条（4.4）同列表项。
 */
export interface KbDocument {
  document_id: Uuid
  doc_type: KbDocType
  title: string
  /** 4.2 起出现（URL 收藏） */
  source_url?: string
  /** URL 收藏无原始文件 → null */
  file_size_bytes: number | null
  status: KbDocStatus
  fail_reason: string | null
  chunk_count: number
  created_at: IsoTimestamp
  /** 4.3/4.4 出现 */
  updated_at?: IsoTimestamp
  ready_at?: IsoTimestamp | null
  /** 4.2 出现（重复收藏返回既有条目时 false） */
  duplicated?: boolean
  /** api.md §4.3 v1.30（M3——已批准（2026-11-22 确认点②））：归一化产物摘要——normalizing 完成前 null；页式来源 pages 有值、非页式 null */
  parse_meta?: KbParseMeta | null
  /** api.md §4.3 v1.30（M3——已批准（2026-11-22 确认点②））：飞书目录链节点 id 数组（root→leaf，连接器外部 token 非 UUID）——本地上传/URL 为 null */
  catalog_ids?: string[] | null
  /** api.md §4.3 v1.30（M3——已批准（2026-11-22 确认点②））：目录显示路径（目录层标题串联）——本地上传/URL 为 null */
  catalog_path?: string | null
}

/** §4.2 请求体 */
export interface CollectUrlRequest {
  url: string
}

/** §4.5 响应 data */
export interface KbDeleteData {
  deleted: boolean
}

/** §4.3 v1.30（M3——已批准（2026-11-22 确认点②））：归一化产物摘要（页数/表格数/代码块数——页式来源 pages 有值、非页式 null） */
export interface KbParseMeta {
  pages: number | null
  tables: number
  code_blocks: number
}

/** §4.3 响应 data：items 字段同 4.1 响应对象（另含 updated_at/ready_at/parse_meta/catalog_ids/catalog_path）+ total（limit/offset 分页约定同 §0） */
export type KbDocumentListData = Paginated<KbDocument>

/**
 * §4.3 文档列表查询参数（`?limit=50&offset=0&status=&doc_type=`——api.md §4.3；
 * P1-A 分页消费面：触底加载 limit/offset + ready 已入库计数条件请求 status）
 */
export interface KbDocumentListQuery {
  limit?: number
  offset?: number
  status?: KbDocStatus
  doc_type?: KbDocType
}

/* -------------------------------------------------------------
 * 4.6 GET /api/v1/sources/{source_id}/kb-chunk —— KB 来源溯源下钻（api.md v1.30 增，REQ-053——
 * 已批准（2026-11-22 确认点②）；v1.31 增列 node_token?/node_id? 两可选键）
 * ----------------------------------------------------------- */

/**
 * §4.6 响应可选块 image（v1.54 增，REQ-072/A58——KB 图片管线，api.md §4.6 v1.57）：
 * 仅该 chunk 的 meta.image_id 存在时携带（图片 caption chunk），缺则省略不置 null。
 * url 为同源相对路径 `/api/v1/kb/images/{image_id}`（经 api/kb.ts kbImageUrl 构造消费）；
 * content_type 六值白名单（image/png · image/jpeg · image/webp · image/gif · image/bmp · image/tiff）。
 */
export interface KbImageRef {
  image_id: Uuid
  url: string
  width: number
  height: number
  content_type: string
}

/**
 * §4.6 响应 data（chunk 原文与位置物化字段；溯源内容仅进 UI 不进 LLM、前端渲染过 DOMPurify——
 * frontend-api.md §5 v1.33/v1.34 KbChunkDrilldown）。
 */
export interface KbChunkDetail {
  chunk_id: Uuid
  document_id: Uuid
  document_title: string
  /** chunk 原文（纯文本/Markdown 形态随来源格式） */
  content: string
  /** 标题链 root→leaf（物化自 chunk.meta.heading_path）；无标题链来源可为空数组 */
  heading_path: string[]
  /** 页码/段落定位（键恒出现、值可空——页式来源有页码、结构化来源有段落序） */
  page: number | null
  paragraph: number | null
  /** 飞书来源才有（可选键，缺则省略不置 null，api.md §4.6 v1.31）——「回跳飞书原文」外链 URL = https://www.feishu.cn/wiki/{node_token}（KbChunkDrilldown 消费）；本地/URL 来源无此键 */
  node_token?: string
  /** 统一寻址可选键（仅飞书源，缺则省略，api.md §4.6 v1.31）——载荷形态 fs:node:{node_token} / fs:blk:{block_id}，对齐 data-model.md §1.8 meta.node_id */
  node_id?: string
  /** 图片 chunk 的图片引用（v1.54 增，REQ-072/A58——api.md §4.6 v1.57；仅 meta.image_id 存在时携带，缺则省略不置 null） */
  image?: KbImageRef
}

/* -------------------------------------------------------------
 * 4.7~4.9 /api/v1/kb/import/jobs —— 飞书导入任务（api.md v1.30 增，REQ-067/A53——已批准（2026-11-22 确认点②））
 * ----------------------------------------------------------- */

/** §4.7 connector 枚举（M3 仅 feishu——连接器扩展沿此键位） */
export type KbImportConnector = 'feishu'

/** §4.7 请求体（connector 非法 400001；进行中重复触发 409007） */
export interface KbImportTriggerRequest {
  connector: KbImportConnector
}

/** §4.7 响应 data */
export interface KbImportTriggerData {
  job_id: Uuid
  status: 'pending'
}

/** §4.8/4.9 任务 status 枚举 */
export type KbImportJobStatus = 'pending' | 'running' | 'completed' | 'failed'

/** §4.9 触发方式（手动触发/定时全量 diff 同表） */
export type KbImportTriggerKind = 'manual' | 'scheduled'

/** §4.9 失败清单条目（category 非封闭枚举——state errors[] 先例，宽松 string；document_id=null=文档未建成） */
export interface KbImportFailure {
  title: string
  category: string
  message: string
  document_id: Uuid | null
}

/** §4.9 失败分类计数（category 非封闭枚举，宽松 string） */
export interface KbImportFailureSummary {
  category: string
  count: number
}

/** §4.8 列表条目 / §4.9 详情条目基形（进度五数 + failure_summary；列表条目不含 failures） */
export interface KbImportJob {
  job_id: Uuid
  connector: KbImportConnector
  trigger: KbImportTriggerKind
  status: KbImportJobStatus
  /** 本批次待处理文档单元总数（触发时快照计数） */
  total_docs: number
  /** 已推进数 = imported + failed + skipped */
  processed_docs: number
  imported_docs: number
  failed_docs: number
  /** mindnote/slides 等无读取 API 能力类型跳过留痕（A53 第 3 GWT 不静默） */
  skipped_docs: number
  failure_summary: KbImportFailureSummary[]
  started_at: IsoTimestamp | null
  finished_at: IsoTimestamp | null
  created_at: IsoTimestamp
  updated_at: IsoTimestamp
}

/** §4.8 响应 data：items 为任务条目（同 4.9 详情基形、不含 failures，created_at DESC 新任务在前）+ total */
export type KbImportJobListData = Paginated<KbImportJob>

/** §4.9 详情 = 列表条目 + failures 失败清单（仅详情端点返回；自用 931+ 量级一次返回不设分页） */
export interface KbImportJobDetail extends KbImportJob {
  failures: KbImportFailure[]
}

/* =============================================================
 * 5. 快照与产物（api.md §5）
 * =========================================================== */

/** §5.1 GET /api/v1/sources/{source_id}/snapshot 响应 data */
export interface SnapshotData {
  snapshot_id: Uuid
  url: string
  content_type: string
  size_bytes: number
  fetched_at: IsoTimestamp
  /** 10 分钟有效 MinIO 预签名 URL */
  download_url: string
  /** 开头 2000 字符摘录（弹窗预览用） */
  excerpt: string
}

/* =============================================================
 * 6. 记忆域（memory-api.md §4/§5 镜像〔上游现行 v1.9；M6 批次 5 补齐 P1 端点族冲突裁决族
 *    与 MemoryClearData 镜像——frontend-api.md §8.5 v1.52；api.md §8 指认其为字段级唯一事实源〕）
 * =========================================================== */

/** memory-data-model.md §1（category 枚举，注入分流依据） */
export type MemoryCategory = 'style' | 'source' | 'language' | 'region' | 'interest' | 'fact' | 'other'

/** memory-data-model.md §1（origin 枚举） */
export type MemoryOrigin = 'explicit' | 'extracted' | 'user_manual' | 'user_edit'

/** memory-data-model.md §1/§6（validity 软失效状态机；v1.5 增量 frontend-api.md §8.5 v1.51：
 * pending_review=HITL 待裁决、archived=虚拟态（查询 memory_archive 归档表联表返回）——
 * memory-api.md §4.3 v1.5 查询值域；M5 P0 期数据域天然仅四态，后两态随 P1 数据域出现） */
export type MemoryValidity = 'current' | 'superseded' | 'stale' | 'expired' | 'pending_review' | 'archived'

/** memory-api.md §2（channel 分流通道） */
export type MemoryChannel = 'rewrite' | 'prompt' | 'profile'

/** §4.1/4.2 记忆开关（v1.6 +profile_enabled——REQ-068 L2 画像 opt-in，默认 false；
 * frontend-api.md §8.5 v1.51 镜像登记） */
export interface MemorySettings {
  memory_enabled: boolean
  implicit_learning_enabled: boolean
  profile_enabled: boolean
  updated_at: IsoTimestamp | null
}

/** §4.2 请求体（至少一个字段） */
export interface UpdateMemorySettingsRequest {
  memory_enabled?: boolean
  implicit_learning_enabled?: boolean
  profile_enabled?: boolean
}

/** §4.3/4.4 记忆条目（列表/单条/添加/编辑响应同构；v1.5 +importance/score_eff——
 * frontend-api.md §8.5 v1.51 镜像登记：score_eff 检索路径（q 存在）填充、缺省路径 null） */
export interface MemoryItem {
  memory_id: Uuid
  /** 1~500 字符 */
  text: string
  category: MemoryCategory
  origin: MemoryOrigin
  confidence: number
  /** v1.5（衰减基数，0~1；显式指令恒 1.0；后端必填 float 永不 null） */
  importance: number
  /** v1.5（score_eff = relevance × importance × confidence × decay——检索路径填充、缺省 null） */
  score_eff: number | null
  validity: MemoryValidity
  superseded_by: Uuid | null
  /** 手工添加（4.5）无对话来源 → null */
  thread_id: Uuid | null
  turn_id: Uuid | null
  effective_at: IsoTimestamp | null
  expires_at: IsoTimestamp | null
  usage_count: number
  last_accessed_at: IsoTimestamp | null
  created_at: IsoTimestamp
  updated_at: IsoTimestamp
}

/** §4.5 请求体（text 1~500 字符；category 非法枚举 400001） */
export interface CreateMemoryItemRequest {
  text: string
  category: MemoryCategory
}

/** §4.6 请求体（均可选、至少一个；text 不可为空串） */
export interface PatchMemoryItemRequest {
  text?: string
  category?: MemoryCategory
}

/** §4.7 响应 data */
export interface MemoryDeleteData {
  deleted: boolean
}

/** §4.8 请求体（scope：all=全部（默认）| auto=仅 origin=extracted） */
export interface ClearMemoryRequest {
  scope: 'all' | 'auto'
}

/** §4.8 响应 data（删除条数；scope=all 联动清空 profile——v1.6，服务端侧） */
export interface MemoryClearData {
  deleted: number
}

/** §4.9 导出文件（200 FileResponse，不走信封） */
export interface MemoryExportFile {
  schema_version: number
  exported_at: IsoTimestamp
  user_id: Uuid
  items: MemoryItem[]
  profile: { markdown: string }
}

/** §4.10/4.11 profile 卡（markdown='' 且 updated_at=null = 尚未生成） */
export interface MemoryProfile {
  markdown: string
  updated_at: IsoTimestamp | null
}

/** §4.11 请求体（≤2000 字符） */
export interface SaveMemoryProfileRequest {
  markdown: string
}

/** §4.12 query 参数 */
export interface ExtractionJobsQuery {
  limit?: number
  offset?: number
  status?: ExtractionJobStatus
  thread_id?: Uuid
}

/** memory-data-model.md §2（trigger_type 枚举；列名不用 trigger：PG 保留字） */
export type ExtractionTriggerType = 'thread_idle' | 'new_thread' | 'manual' | 'startup_recover'

/** memory-data-model.md §2（job status 枚举；skipped=无新内容，增量输入全为无痕轮时亦 skipped） */
export type ExtractionJobStatus = 'pending' | 'running' | 'completed' | 'failed' | 'skipped'

/**
 * §4.12 usage 投影（memory-api.md §4.12 usage 键面两键；后端 app/schemas/memory.py
 * MemoryJobUsage 逐键镜像——total_tokens/cost_usd **均可空**：cost_usd 沿 M2 先例
 * USD 换算通道不可得恒 null、tokens 累计自 LiteLLM 响应 usage 为真值（FE-2 镜像
 * 修正，2026-12-09 评审清偿）。**勿与 §7.2 done.usage 的 TokenUsage 合并**——后者为
 * 四键恒填形态，此处两键可空且缺键投影 null，出现性契约不同（cancel_reason 2.5/SSE
 * 双定义分立先例同款）。
 */
export interface ExtractionJobUsage {
  total_tokens: number | null
  cost_usd: number | null
}

/** §4.12/4.13 抽取任务条目 */
export interface ExtractionJob {
  job_id: Uuid
  thread_id: Uuid
  trigger_type: ExtractionTriggerType
  status: ExtractionJobStatus
  /** 只计非无痕轮（v1.2） */
  input_turn_count: number
  applied_count: number
  fail_reason: string | null
  usage: ExtractionJobUsage | null
  started_at: IsoTimestamp | null
  finished_at: IsoTimestamp | null
  created_at: IsoTimestamp
}

/** §4.13 任务详情 = 列表项 + applied/input_turn_ids */
export interface ExtractionJobDetail extends ExtractionJob {
  applied: ExtractionAppliedOp[] | null
  input_turn_ids: Uuid[]
}

/** applied 条目（memory-data-model.md §2：AUDN 决策摘要） */
export interface ExtractionAppliedOp {
  op: 'add' | 'update' | 'delete' | 'invalidate'
  key: string
  reason: string
}

/** §4.14 请求体 */
export interface TriggerExtractionRequest {
  thread_id: Uuid
}

/** §4.14 响应 data */
export interface TriggerExtractionData {
  job_id: Uuid
  status: 'pending'
}

/* ---- 冲突裁决族（§4.15~4.17 P1，v1.5 增三端点；frontend-api.md §8.5 v1.52 批次 5 落型） ---- */

/** memory-data-model.md §6/ADR-M5（conflict policy 三值：默认 hybrid=importance≥0.8 或
 * category∈{fact,style} 升级人工审批；auto_time_first=时间新者优先自动裁决——该值下
 * GET conflicts 恒空） */
export type MemoryConflictPolicy = 'hybrid' | 'ask_user' | 'auto_time_first'

/** §4.17 请求体 verdict 四值（new=新事实 current / old=新条 superseded / both=非真冲突两条转
 * current / dismiss=新条丢弃） */
export type MemoryConflictVerdict = 'new' | 'old' | 'both' | 'dismiss'

/** §4.16 冲突对方（现行条目投影；text_head ≤80 字符服务端截断） */
export interface MemoryConflictAgainst {
  memory_id: Uuid
  text_head: string
}

/** §4.16 HITL 审批态投影（review={created_at, deadline}——memory-data-model §1 review jsonb
 * 去掉 against 后的 API 面；deadline=7 天超时回落时点，前端纯展示零本地超时动作） */
export interface MemoryConflictReview {
  created_at: IsoTimestamp
  deadline: IsoTimestamp
}

/** §4.16 待裁决冲突条目（HITL 审批面数据源；policy=auto_time_first 时列表恒空；
 * text_head 为纯文本——前端文本插值渲染、禁 v-html） */
export interface MemoryConflictItem {
  /** 新条 key（待裁决条） */
  memory_id: Uuid
  text_head: string
  against: MemoryConflictAgainst
  review: MemoryConflictReview
  policy: MemoryConflictPolicy
}

/** §4.16 响应 data（{total, items[]} 信封内形态） */
export interface MemoryConflictsData {
  total: number
  items: MemoryConflictItem[]
}

/** §4.16 query 参数（status 缺省 pending——现行契约唯一登记值） */
export interface MemoryConflictsQuery {
  status?: 'pending'
}

/** §4.17 请求体（verdict 必填；note 可选备注，随裁决留审计——缺省不携带键） */
export interface ResolveConflictRequest {
  verdict: MemoryConflictVerdict
  note?: string
}

/** §4.17 响应 data */
export interface ResolveConflictData {
  resolved: boolean
}

/* =============================================================
 * 9. 用户偏好（api.md §9——travel intake 问询门「提问后继续」，REQ-079/OQ-14，v1.66 增；
 *    §6 总表 #51/#52；实施归批次 5〔端点〕、设置页消费归批次 6）
 * =========================================================== */

/**
 * §9.1/§9.2 GET|PUT /api/v1/preferences/travel-intake data：GET 无行返回缺省
 * `{ask_continue_enabled: false}` **不建行**（读不写，沿 GET 无副作用惯例）；PUT upsert 必填、
 * 非布尔 400001，响应=写入后现值。语义：开启=intake sheet 挂起 travel.intake.ask_continue_timeout_s
 * （缺省 300s，Nacos 热更键）无作答自动收口 timeout_assist；关闭〔缺省〕=一直挂起直到作答。
 * **作用域仅 intake 问询门**——trip_approval 裁决门不受本开关影响（超时策略独立键族
 * travel.approval.on_timeout 值域 {cancel}；**裁决门禁静默放行红线**）。REST 键
 * ask_continue_enabled 与存储键 enabled（pref_key=travel.intake.ask_continue，user_preferences
 * 表 UNIQUE(user_id, pref_key)）的映射为服务端固定转换、前端只见本契约键面。
 */
export interface TravelIntakePreference {
  ask_continue_enabled: boolean
}

/* =============================================================
 * 7. SSE 事件协议（api.md §7 独立冻结节）
 * =========================================================== */

/**
 * §7.1 data 通用信封：{"seq","turn_id","ts",...类型字段}。
 * seq 为线程内单调递增整数（SSE id 行同值）。
 */
export interface SseBase {
  seq: number
  turn_id: Uuid
  ts: IsoTimestamp
}

/** §7.2 stage 事件 */
export interface SseStageEvent extends SseBase {
  stage_key: StageKey
  status: StageStatus
  label?: string
  /** progress.total 缺省时前端不渲染计数 */
  progress?: { current: number; total?: number }
  detail?: string
  extra?: StageExtra
}

/** §7.2 token 事件（答案增量，打字机；delta 为 Markdown 增量片段直接拼接） */
export interface SseTokenEvent extends SseBase {
  delta: string
}

/**
 * §7.2 thinking 事件（v1.3 增；v1.52 起**两形态判别联合**，api.md v1.54 §7.2）：
 * - delta 帧（形态一）：打字机增量，`stage_key` 为可选键（v1.52 增——缺省省略、不置 null；
 *   缺键=旧事件兼容形态，归属「当前 running 的阶段段」时间窗；可达值 write 恒有，
 *   plan/reflect 自 v1.54 扩面可达〔节点内一次性全文 delta〕）；
 * - 聚合帧（形态二）：`stage_key` 必填 + `content`=该阶段段思考链全文，**无 `delta` 键**
 *   ——两形态以 `delta` 键存在性判别；轮终态收口时每有思考链的阶段段一条、入 turn_events
 *   落库子集；到达即以 content 整体替换该段缓冲（重放幂等）。
 */
export type SseThinkingEvent =
  | (SseBase & { delta: string; stage_key?: StageKey })
  | (SseBase & { stage_key: StageKey; content: string })

/** §7.2 sources 事件（分批追加；ref_no 首次出现即冻结、后续批次只增不改） */
export interface SseSourcesEvent extends SseBase {
  batch: Source[]
  total: number
}

/** §7.2 images 事件（至多一次、≤3 张；无图不发本事件） */
export interface SseImagesEvent extends SseBase {
  images: TurnImageItem[]
}

/** §7.2 context_compact 事件（v1.3，仅 deep；重放边界——本地 lastSeq 早于本 seq 则放弃增量续传） */
export interface SseContextCompactEvent extends SseBase {
  summarized_messages: number
  released_tokens: number
  retained_tokens: number
  /** 被卸载正文的文件引用与原 URL（可恢复压缩——丢正文保引用），可为空数组 */
  offloaded_files: { ref: string; url: string }[]
}

/** §7.2 memory 事件（M6；无命中且未用 profile 不发；无痕轮绝不发送） */
export interface SseMemoryEvent extends SseBase {
  items: MemoryHitItem[]
  profile_used: boolean
  truncated: boolean
}

/** §7.2 done 事件（终态；收到后对账 GET /turns/{id}） */
export interface SseDoneEvent extends SseBase {
  finish: 'completed' | 'degraded' | 'canceled'
  degraded: boolean
  degraded_reason: DegradedReason | null
  duration_ms: number
  source_count: number
  usage?: DoneUsage
  /** 可选出现、仅 finish=canceled 时携带（v1.4；与 2.5 同名字段同源，出现性契约不同——勿合并） */
  cancel_reason?: CancelReason
  /** 仅 >0 时出现（M5；无痕轮恒不含） */
  memory_saved?: number
  /** v1.32（REQ-068/A55，memory-api.md §5.1）：恒 true、仅显式指令命中 PII 门被硬拦的轮次出现，与 memory_saved 互补不同时出现（拦截轮 memory_saved 不出现）；无痕轮不产生（无痕门先短路）；前端消费 = toast「含敏感信息，未记住」（零原文回显——errors[] pii_rejected 为图内诊断零 payload） */
  memory_pii_rejected?: boolean
  /** v1.48（M4 批次 2 D4，api.md §7.2）轮内非终态诊断聚合的 SSE 载体——形状与 §2.5 errors 同源 TurnDiagnosticItem[]（聚合计数 ≤50）；无诊断零键（不置 null，沿 v1.32 memory_pii_rejected 先例）；落 turn_events 可重放（§2.5 errors 自本载体重建）；前端零渲染义务（沿 TurnDetail.errors 同款判定） */
  diagnostics?: TurnDiagnosticItem[]
  /** v1.63（M7，REQ-075）仅文件生成轮成功时出现；失败轮/shadow 轮/非文件轮键缺席（不置 null、不置空数组）；落 turn_events 可重放 */
  artifacts?: ArtifactBrief[]
}

/** §7.2 followups 事件（v1.7 实验默认关闭；必然晚于 done、至多一次、仅 fast+completed+answer 非空） */
export interface SseFollowupsEvent extends SseBase {
  /** string[]（长度 1~5，单条非空且 ≤200 字符） */
  items: string[]
}

/** §7.2 error 事件（error 不是终态；有部分内容时后跟 done(degraded)，无部分内容时直接关闭无 done） */
export interface SseErrorEvent extends SseBase {
  code: SseErrorCode
  message: string
  /** 定位失败时间线节点 */
  stage_key?: StageKey
}

/** SSE 事件类型枚举（§7.2 全集：stage/token/thinking/sources/images/context_compact/memory/done/followups/approval_requested/approval_resolved/intake_requested/intake_resolved/error；v1.66 起 +intake 两帧——travel 子图第一挂起点/收口帧，REQ-079；实施归批次 5，前端派发消费归批次 6） */
export type SseEventName =
  | 'stage'
  | 'token'
  | 'thinking'
  | 'sources'
  | 'images'
  | 'context_compact'
  | 'memory'
  | 'done'
  | 'followups'
  | 'approval_requested'
  | 'approval_resolved'
  | 'intake_requested'
  | 'intake_resolved'
  | 'error'

/** SSE data payload 按事件名的映射（turnStream.ts 解析时按 event 收窄的依据） */
export interface SseDataMap {
  stage: SseStageEvent
  token: SseTokenEvent
  thinking: SseThinkingEvent
  sources: SseSourcesEvent
  images: SseImagesEvent
  context_compact: SseContextCompactEvent
  memory: SseMemoryEvent
  done: SseDoneEvent
  followups: SseFollowupsEvent
  approval_requested: SseApprovalRequestedEvent
  approval_resolved: SseApprovalResolvedEvent
  intake_requested: SseIntakeRequestedEvent
  intake_resolved: SseIntakeResolvedEvent
  error: SseErrorEvent
}

/**
 * SSE 线格式事件（§7.1 三行式 id/event/data 的解析形态）：
 * id=seq、event=类型名、data=对应 payload。心跳 `: ping` 为注释行，不占 seq、不产事件。
 * 映射联合形态：event 与 data 按 SseDataMap 键关联——按 event 判别即可收窄 data。
 */
export type SseWireEvent = {
  [K in SseEventName]: { id: number; event: K; data: SseDataMap[K] }
}[SseEventName]

/** 单事件名形态的线格事件（turnStream 解析处按名字面量实例化时使用） */
export interface SseTypedWireEvent<T extends SseEventName = SseEventName> {
  id: number
  event: T
  data: SseDataMap[T]
}

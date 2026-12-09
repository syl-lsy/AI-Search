# 方案：HITL 门三段置信带路由（T2 契约先行段）

wf-level: T2 -- 门判定树扩展涉 Nacos 键族/审计契约/图路由三面，需契约先行后派后端实现（本批只出方案与契约 delta 提案，零实现；`wf-gate: contract` 待用户批准 delta 并落盘契约后再过）

- 状态：**方案草案，待用户裁决**（零实现代码、零冻结契约改动、零 git 写操作；本文所有建议值均未生效）
- 日期：2026-12-09
- 先例形态：`.zcode/plans/plan-hitl-kb-gate-20261126.md`
- 路径简写：`app/` = `apps/search-api/app/`
- 证据口径：标 `文件:行` 的为本次实际读过；标「未读/待复核」的是没打开的点。延迟数字除注明出处外均为估算。

---

## 0. 结论先行

1. **分区键族落 `hitl.zones` 新子节**（`enabled` 严格布尔缺省 false + `pure_kb_min`/`gray_min` + 内嵌 `ladder`），与 `noise_floor` **并存不替换**——地板仍是低带下界。缺节/`enabled=false` = 判定树逐字节退化回现状二值，审计 payload 省略 `zones` 键（存量审计行逐字节不变）。
2. **轴固定为 rerank_top1、不设轴选择键**；轮级分数 = 未被地板清空的子问题 top1_rerank 的最大值（沿用「一通全通」）。
3. **阶梯 step1 建议做「片段级字面命中」**而不是「语料级 present 即升格」：专名 term 的匹配形出现在门内 Top K 条目文本里才算命中。零 IO 零 LLM，但比「语料里任何地方出现过」严得多——pure 直答是静默决定，误升格的代价是整轮答案质量。
4. **需要纠正一处前提：pg_trgm 字面腿不存在**。现行字面验证是 `literal_exists_batch` 的 ILIKE 全量扫描（`app/rag/retrieval.py:72-73` 注明 pg_trgm GIN 是「超阈值再上、另开迁移」）。所以 step1 能复用的现成信号只有 `extract_proper_terms` + `literal_match_forms`（纯函数）与 `literal_vet.state`。
5. **阶梯 step2（加宽重排）在 shadow 期也要真跑**，只记反事实结果不改行为——否则标定期拿不到「阶梯会把低带判成什么」，边界无法校准。代价是 shadow 低带轮多一轮 KB 检索。
6. **pure_kb 直答在 fast 走单阶段**：门节点同一次执行内把候选写进 `candidates`、置 `approval_choice=kb_only`、路由直达 `merge_dedupe`。不落 awaiting、不建审批行等待、不新开阶段 2。门内候选必须先过 `attach_image_descriptors`。
7. **契约 delta 最小面**：nacos-config 必升；data-model（审计行 `status` 增 `pure_kb`、审计 payload 增可省 `zones` 键——全 JSONB，零迁移）；api.md（序列与投影注，SSE 事件面零新事件零新键）；frontend-api / `api.d.ts` 预判零变更；PRD 新 REQ-073/A59。
8. **版本基线以盘上为准**：实读 ARCH v1.108、data-model v1.38（任务书给的 v1.107 / v1.37 已被后续批占号），本文顺延号按盘上值给。

---

## 1. 背景与用户裁决（设计基准）

现行门是二值：`hitl.noise_floor`（向量腿 ∧ rerank 腿 AND 地板，T≈0.42 标定）→ has_hit（enforce 弹窗 / shadow 记录）或 no_hit（`no_hit_action=web` 直达）。enforce 态弹窗率约 100%（`docs/research/b22-shadow-calibration-20261128.md`：rerank top1 P50=0.46 / P95=0.68，并带「单一 rerank 阈值分离度不足」警告），远超 OQ-16 的 40% 上限。

2026-12-09 用户裁决扩展为三段置信带路由（边界全部 Nacos 热更键、shadow 先行）：

| 分数带（rerank_top1 轴；vector_sim 保持地板腿不变） | 行为 |
|---|---|
| ≥ `pure_kb_min`（初始 0.95） | 纯 kb_only 直答，零弹窗 |
| [`gray_min`=0.8, pure_kb_min) | 弹窗（ApprovalSheet 零改动，仅落痕记 zone） |
| [`noise_floor`, gray_min) | 零 LLM 升级阶梯：step1 字面命中 → 升格 pure_kb；step2 加宽召回重排 → 最高分 ≥ pure_kb_min → pure_kb；< gray_min → 降格 no_hit→web；仍 gray → 弹窗 |
| < noise_floor | `no_hit_action=web` 直达（现状零改动） |

**必须注记**：`pure_kb_min=0.95` 是用户定的意图值，现役分布 P95 才 0.68，初期 pure 区近空。该值靠 shadow 分位校准下调，不是定稿值。

其他既定：`hitl.skip_query_types` 跳门不变；分区判定全落痕；前端 ApprovalSheet 零改动；`hitl.shadow` 当前已被用户翻为 false（enforce），本工单落地后先回 `shadow=true` 跑标定再翻回，翻键归用户；OQ-01「判定零 LLM」原则维持。

---

## 2. 现状点位映射（实读）

| 点位 | 现状 | 证据 |
|---|---|---|
| 判定帧 | 门判定落在 `stage(rewrite,done).extra.hitl`（fast）/ `stage(plan,done)`（deep），四键 gate/verdict/subqueries/gate_ms | `app/agent/nodes/kb_gate.py:920-931`、`:1208-1219` |
| 审计行 | `turn_approvals`，`gate_payload` 存审计形态 `{schema_version, form:"audit", mode, gate, verdict, subqueries, gate_ms, query_type, noise_floor[, literal_vet]}`，为 SSE 帧超集 | `kb_gate.py:692-737`、`app/services/turn_service.py:2321`、`:5523-5536` |
| 审计行状态 | 六值 pending/approved/expired/canceled/shadow/no_hit；`verdict` 两值 has_hit/no_hit；`status` 列 String(12) 无 CHECK；`GATE_PAYLOAD_SCHEMA_VERSION=1` | `app/db/models/approval.py:30-53`、`:77-81` |
| verdict 聚合 | `all_empty = all(top_k_count==0)` → no_hit，否则 has_hit；enforce 下 has_hit→`await`、no_hit→`web_only` | `kb_gate.py:884-895` |
| 地板 | `evaluate_noise_floor` 纯函数，两腿均激活且均判空才 floored；floored 或 `literal_vet=absent` 清空条目 | `kb_gate.py:128-157`、`:457-462` |
| 字面验证 | `_run_literal_vet` 一轮合并一次 `literal_exists_batch`（ILIKE，1s 包络），与检索扇出同窗并发；只在 `hitl.literal_vet.enabled=true` 时跑 | `kb_gate.py:243-304`、`app/agent/nodes/kb_literal_vet.py:194-317` |
| rerank 取数 | 只对 `fused[:preview_count]`（≤3 条）rerank，`top1_rerank` 取该子集最大有限分 | `kb_gate.py:421-436` |
| 门出边 | `route_after_gate` 三叉 await→approval_wait / web_only→web Send / 其余→web+kb 双 Send；目标表 `["approval_wait","web_search","kb_search"]` | `kb_gate.py:579-598`、`app/agent/graphs/fast.py:59`、`:108` |
| kb_only 恢复路径 | 阶段 2 由 TurnRunner 把 `kb_candidates` 注入 `candidates`、置 `approval_choice`，`route_by_approval` 直达 `merge_dedupe`；search running/done 帧由恢复入口与流收尾处成对发射（fast 专属门） | `turn_service.py:5108-5119`、`:5157-5164`、`:5495-5510`；`kb_gate.py:552-576` |
| 图片描述符 | 2026-12-09 修复：enforce `await` 轮在门内对 `kb_candidates` 调 `attach_image_descriptors`（shadow 不调） | `kb_gate.py:897-909` |
| deep 门 | `deep_route_after_gate` 两叉 await→approval_wait / 其余→research；kb_only/web_only 的执行面差异是子代理工具桩化 `resolve_tool_scope`（读 `approval_choice`；无 choice 且 `kb_gate_action=web_only` → no_hit 桩） | `kb_gate.py:1027-1036`、`app/agent/nodes/deep_research.py:292-328` |
| 配置三源 | `HitlSpec`（`validator.py:1475-1512`，含 `noise_floor`/`literal_vet` 两个子节先例）/ `defaults.py:436-455` / `nacos_init.py` | 已读 validator 与 defaults |
| 标定脚本 | `scripts/analyze_hitl_shadow.py`：只读、SQL 全参数绑定；输出弹窗率、rerank/vector top1 分布、no_hit 复查 | 全文已读 |
| 影子样本 | 运行态 gated_rounds=0（B22 批次 5 挂账）；探针面 68 轮 | `docs/research/b22-shadow-calibration-20261128.md` |

**未读、实施前须复核**：
- fast `synthesis` 的 kb_only 变体由哪个键触发（在 synthesis.py / fuse_rerank.py 里没搜到 `approval_choice`），以及除了 TurnRunner 恢复段外还有谁消费 `approval_choice`（followups / 导出 / 2.5 投影）。
- 2.5 的 `approval` 投影构造体对新 `status` 的行为（`turn_service.py:2396` 附近只看到 previews 读取）。
- `_persist_gate_audit_row` 对 `row_status` 的白名单。
- `nacos_init.py` 的 hitl 种子。
- `candidates` 键的 state reducer 语义（Send 载荷与节点返回两种写入方式是否等价）。

---

## 3. 决策 A：分区键族

### 3.1 候选

| 方案 | 形态 | 优点 | 缺点 | 结论 |
|---|---|---|---|---|
| A1 独立子节 `hitl.zones` | `enabled` + 两阈值 + 内嵌 `ladder` | 有 kill switch，单键热更回现状；与 `noise_floor`/`literal_vet`/`vision` 的子节先例同形；阈值快照整体落审计 | 多一层嵌套 | **推荐** |
| A2 平铺到 `hitl` 节 | `hitl.pure_kb_min` / `hitl.gray_min` | 键路径短 | 没有总开关，G3 只能靠哨兵值；审计快照要散落取键 | 否决 |
| A3 新 dataId | 独立配置 | 与 spec 解耦 | 违背「五 dataId」现状，热更链路多一条 | 否决 |

### 3.2 推荐结构

```
hitl.zones:
  enabled: false            # 严格布尔；缺节/false = 现状二值逐字节
  pure_kb_min: 0.95         # (0,1]，用户意图值，待 shadow 校准
  gray_min: 0.80            # (0, pure_kb_min)
  ladder:
    enabled: true           # zones 开时缺省开；false = 低带不升不降、直接弹窗
    widen_top_k_mult: 2     # 2~4 整数
    widen_rerank_cap: 20    # 1~30 整数，扩档 pass 的 rerank 截取条数
```

- **与 `noise_floor` 的关系是并存**：地板仍是「该子问题视同空」的唯一清空机制，低带下界就是「未被地板清空」。不新增第三个阈值去复刻地板。
- **轴不设键**（zone-OQ-01）。分区只读 `top1_rerank`，向量相似度只经地板起作用。
- **G3 不用哨兵值**：不用 `pure_kb_min=1.01` 的写法，而是 `enabled=false`，理由是 `enabled` 严格布尔是本项目灰度键的统一惯例，且 validator 可以把阈值值域收紧到 ≤1.0。
- **校验规则（validator）**：
  - 硬拒收：`gray_min` 不在 (0, `pure_kb_min`) 内；`pure_kb_min` >1；`widen_top_k_mult`×`kb.per_query_top_k` 超过检索原语上限（需读 `bm25_search`/`vector_search` 的 k 上限后定）。
  - 硬拒收：`noise_floor.rerank_top1_min ≥ gray_min`（zone-OQ-11）。这个配置会让本该弹窗的灰区被地板静默清空成 no_hit，属于最坏失效方向，不应只告警。
  - 三源同步：`HitlSpec` 加 `zones: HitlZonesSpec | None`；`defaults.py` 与 `nacos_init.py` 加种子；运行面读法沿 `_floor_params` 的严格布尔 + 域守卫形态作第二道防线。

---

## 4. 决策 B：升级阶梯

### 4.1 轮级分区函数（新增纯函数，零 IO）

```
子问题分（未被地板/字面 absent 清空时）：
  top1_rerank ≥ pure_kb_min → pure
  top1_rerank ≥ gray_min    → gray
  其余（含 top1_rerank 为 None）→ low
轮分区 = 各子问题分区的最大者（pure > gray > low）；全空 → no_hit
```

- `top1_rerank` 为 None（rerank 未产分）归 low 而不是直接 no_hit——「管道缺口不是零命中」。
- 轮分区函数只产出标签，不决定行为；行为映射另立一层，便于 shadow 复用同一函数。

### 4.2 step1：字面命中

| 方案 | 判据 | 优点 | 缺点 | 结论 |
|---|---|---|---|---|
| B1-a 片段级 | 该子问题的专名 term（`extract_proper_terms` + `literal_match_forms`）出现在**门内该子问题 Top K 条目**的 content/title/heading 文本里 | 零 IO；命中与答案供给在同一批条目上，升格后直答用的就是这些条目；误升格面小 | 中文无引号专名是探测盲区（`kb_literal_vet.py:276` 已注记） | **推荐** |
| B1-b 语料级 | `literal_vet.state == "present"` | 现成信号，零新代码 | 「语料里任何地方出现过」≠「本轮检索到的条目相关」；专名只在别处出现就静默选 KB | 否决为缺省，可作叠加条件（zone-OQ-02） |
| B1-c 两者 AND | a ∧ b | 最严 | 依赖 `literal_vet.enabled`，多一次库查询 | 备选 |

要点：
- step1 只对 low 带子问题跑，纯函数；`ladder.enabled` 与 `hitl.literal_vet.enabled` **互不依赖**（zone-OQ-03）——否则开阶梯会被迫先开字面验证的「absent 判空」行为面。
- 命中即该子问题分区改 pure，来源记 `literal`。
- 不落 term 原文（沿 REQ-071 口径）。

### 4.3 step2：加宽召回重排（**修复轮修订：阶梯只对灰带子问题跑——见 §15**）

实现位置：`kb_gate` 节点内，对 step1 后仍为 low 的子问题**再调一次** `retrieve_top_k_single_query`，参数：

- `per_query_top_k = kb.per_query_top_k × widen_top_k_mult`（缺省 60）；
- `preview_rerank_cap = min(widen_rerank_cap, kb_fuse_top_k)`——**必须同步放宽 rerank 截取**，否则多召回的条目进不了 rerank，扩档白做（现状只 rerank 前 3 条，`kb_gate.py:421-423`）；
- 其余参数（rrf_k、weights、guards、地板、字面 absent）与首轮同源，语义不变。

不建议放进 `kb_search` 节点或 `retrieval.py` 原语里：那是现状路径，G3 要求逐字节不动。

结果处理：
- 新 top1 ≥ `pure_kb_min` → 该子问题升 pure，来源 `widen`，**答案候选换成扩档 pass 的条目**；
- 新 top1 < `gray_min` → 该子问题降格视同空（来源 `widen_drop`），轮级若因此全空 → no_hit → web；
- 仍在 [gray_min, pure_kb_min) → 维持 gray；
- 扩档 pass 抛异常或 `channel_failed` → 该子问题维持 low（zone-OQ-09 的缺省：**阶梯失败 = 升弹窗**，不降格、不判无）。

延迟预算（zone-OQ-09 一并裁）：
- 只由 low 带轮支付；step1 ≈ 0ms。
- step2 串行在首轮之后，上界由既有包络钉死、零新超时键：`dual_channel_timeout_s`（3s）+ `rerank_timeout_s`（2s）= 最坏 +5s；预期 +0.5~1.5s（估算，待测）。
- 建议声明：阶梯轮 `gate_ms` P95 ≤ 3s；超预算的回退门是 `ladder.enabled=false` 或调小 `widen_top_k_mult`。

---

## 5. 决策 C：pure_kb 直答分支

### 5.1 候选

| 方案 | 做法 | 优点 | 缺点 | 结论 |
|---|---|---|---|---|
| C1 fast 单阶段直答 | 门节点同次执行写 `candidates` + `approval_choice=kb_only`，`route_after_gate` 新增 `pure_kb` → `merge_dedupe` | 不落 awaiting、不开阶段 2、零审批等待；下游全部复用 kb_only 既有消费面；图一次跑完 | `_GATE_OUT_TARGETS` 增 `merge_dedupe`；TurnRunner 需认新 action | **推荐** |
| C2 复用两阶段 | 系统替用户写一条 `choice=kb_only` 审批行后自动 resume | 审计天然有 | 多一次协程往返；审批行语义被污染（没人被问过）；`awaiting_ms`、超时扫描都要绕 | 否决 |
| C3 跳过 rewrite 前置判定 | — | — | 门在 rewrite 之后，`rewritten_queries` 已在，直接进检索即可；没有可跳的东西 | 不适用 |

### 5.2 C1 要点

- **rewrite 产物恢复语义**：pure 轮不涉及恢复，`rewritten_queries`/`query_type`/`time_range` 本就在 state 里。阶段 2 载荷形态（含 `kb_candidates` 的 resume form）零改动。
- **图片描述符**：pure 轮在写 `candidates` 之前必须 `await attach_image_descriptors(...)`，与 `kb_gate.py:903-909` 同一助手同一参数；shadow 不调（无消费面）。
- **`approval_choice=kb_only`**（zone-OQ-12）：让 synthesis 的 KB-only 变体、followups、导出等下游看到的与用户手选 kb_only 一致。实施前须复核「`approval_choice` 在场」是否被某处当作「阶段 2」的判据（§2 未读清单）。
- **search 帧与 timing**（zone-OQ-08）：建议与 kb_only 恢复形态同形——`stage(search,running,label=检索知识库)` 由门节点在判定 pure 后发、`stage(search,done)` 由 TurnRunner 流收尾发（`turn_service.py:5495` 的条件扩到 `kb_gate_action==pure_kb`，fast 专属门不变）。
- **deep**：无 candidates 注入通道，pure = `approval_choice=kb_only` 直送 `research`，靠 `resolve_tool_scope` 桩化 web_search。`deep_route_after_gate` 无需改（非 await 即 research）。建议独立批做（zone-OQ-06）。

---

## 6. 决策 D：shadow 先行与标定扩展（**修复轮修订：反事实不得改写行为面——见 §15**）

- **shadow 期行为一律现状 hybrid**（不变），但分区判定与阶梯**真跑**，只记反事实。
- **落痕只进审计行，不进 SSE 帧**：`extra.hitl` 判定帧保持四键，api.md 的 SSE 事件面零新键。标定读 `turn_approvals`，与现行脚本同源。
- 审计 payload 增量（`zones.enabled=true` 时才带，否则整键省略）：

```
gate_payload.zones: {
  enabled: true, pure_kb_min, gray_min,
  zone: "pure" | "gray" | "low" | "no_hit",     # 阶梯后的轮级分区
  zone_before: 同上,                              # 阶梯前
  score: <轮级分数>,                              # 未清空子问题 top1_rerank 最大值，全空省略
  ladder: { step1: "hit|miss|off", step2: "upgraded|dropped|stayed|skipped|failed|off" }
}
gate_payload.subqueries[i].zone?:  pure|gray|low
gate_payload.subqueries[i].zone_src?: base|literal|widen|widen_drop
```

- `verdict` 保持两值不变（pure 轮记 has_hit）——保住存量弹窗率统计口径；新口径由 `zones.zone` 另算。
- `schema_version` 维持 1：增量只在审计形态上、键可省，恢复形态零变更。
- **pure 轮审计行**（zone-OQ-05）：建议 enforce 下 pure 轮也落一行，`status=pure_kb`、载荷为审计形态。理由：pure 是系统静默替用户选了 KB，属 R28 同类的「事后无处可查」风险面。String(12) 放得下，零迁移。
- **脚本扩展** `scripts/analyze_hitl_shadow.py`：
  - 轮级/子问题级分区计数与占比；
  - 阶梯漏斗：low → step1 命中 / step2 升格 / 降格 / 仍 gray / 失败；
  - 反事实弹窗率 =（gray + 低带仍 gray）/ gated，对照 OQ-16 的 40%；
  - `score` 分位表，支持 `--pure-min/--gray-min` 覆盖参数做离线重算（只对 `zone_before` 可重算，阶梯结果不可重算，如实注记）；
  - 存量行无 `zones` 键时分区面报 0 样本，不猜。

---

## 7. 决策 E：失败语义与 G3 矩阵

### 7.1 失败路径

| 段 | 失败 | 处理 | degraded |
|---|---|---|---|
| 首轮检索 | 任一子问题全通道失败 / 门内异常 | 现状不变：hybrid + `hitl_gate_error` | 否 |
| step1 | 纯函数，无失败面；零 term = miss | 维持 low | 否 |
| step2 扩档 | 异常 / channel_failed | 该子问题维持 low → enforce 弹窗；AgentLog WARN；不进 errors[] | 否 |
| step2 降格 | — | 轮全空 → `web_only` + `hitl_no_hit`（现状码） | 否 |
| pure 路由后 | `attach_image_descriptors` 失败 | 助手自身语义（非阻断） | 否 |
| pure 路由后 | fuse_rerank / synthesis 失败或零源 | 现状路径（零源走 `SynthesisError` 既有收口），不因 pure 另设降级 | 沿既有 |
| 配置畸形 | 阈值越界/类型不符 | validator 拒收；运行面第二道防线回落 `enabled=false` | 否 |

原则：阶梯与分区的任何失败都只会**多弹一次窗**，不会静默选 KB 或静默跳过 KB。零新增 errors[] 码。

### 7.2 G3 矩阵

| 配置 | 行为 | 审计 payload |
|---|---|---|
| `hitl.enabled=false` | 现状，门不存在 | 无行 |
| `zones` 缺节 / `enabled=false` | 现状二值（地板→has_hit/no_hit） | 无 `zones` 键，逐字节同存量 |
| `zones.enabled=true` + `shadow=true` | 行为现状 hybrid；分区与阶梯全跑并落痕 | 带 `zones` |
| `zones.enabled=true` + `ladder.enabled=false` + `shadow=false` | pure 直答 / gray 弹窗 / 低带弹窗 / no_hit web | 带 `zones`，`ladder.step*=off` |
| `zones.enabled=true` + `shadow=false` | 完整三段 | 带 `zones` |
| `deep_enabled=false` | deep 路径逐字节现状 | — |

---

## 8. 决策 F：契约 delta 提案

版本基线为盘上实读值。

| 契约 | 现版 → 提案版 | delta |
|---|---|---|
| `docs/contract/nacos-config.md` | v1.63 → v1.64 | §3 `hitl` 节增 `zones` 子节（§3.2 结构、值域、两条硬拒收规则、三源 parity）；热更边界=新轮快照；回退门=`zones.enabled=false` 单键；校验规则段同步 |
| `docs/contract/data-model.md` | v1.38 → v1.39 | §1.20 `turn_approvals.status` 六值 → 七值（+`pure_kb`，零 DDL）；审计形态 `gate_payload` 增可省 `zones` 键与 `subqueries[].zone?/zone_src?`；`schema_version=1` 不变注 |
| `docs/contract/api.md` | v1.59 → v1.60 | §7.4 fast 增「纯 KB 直达序列」一条；§2.5 注 `status=pure_kb` 行不投影 `approval` 键（zone-OQ-07）；§2.13 注自动 kb_only 不经本端点。**SSE 事件零新增、`extra.hitl` 零新键、errors[] 零新码** |
| `docs/contract/frontend-api.md` | v1.54 零变更 | 判定留档：ApprovalSheet/ApprovalRecall 零改动；`api.d.ts` 零变更 |
| `docs/ARCHITECTURE.md` | v1.108 → v1.109 | §4.1/§4.2 门判定树三分支；`route_after_gate` 四叉；ADR-019 增注或新 ADR-023（分区与阶梯取代二值判定、零 LLM 维持）；R55~R57 |
| `docs/PRD.md` | v1.51 → v1.52 | 新 REQ-073「门三段置信带路由」+ A59（zone-OQ-13）；REQ-069 加指向注；OQ-16 弹窗率口径按反事实新口径修订 |

---

## 9. 批次拆分

| 批 | 内容 | DoD |
|---|---|---|
| 0 契约先行 | 本方案裁决 → 六件契约 delta 落盘 → 过 contract 门 | 契约版本落盘；`api.d.ts` 零变更判定留档 |
| 1 判定与观测（全 shadow） | 三源键族；轮级分区纯函数；step1；step2 扩档 pass（只算不接线）；审计 `zones` 落痕；`analyze_hitl_shadow.py` 扩展 | G3 矩阵单测全绿（含存量审计行逐字节断言）；`zones.enabled=true ∧ shadow=true` 下事件序列与现状逐字节；typecheck 0 |
| 2 行为接线（fast） | `pure_kb` 路由 + `candidates` 注入 + 描述符 + search 帧对；降格 web；`pure_kb` 审计行；2.5 投影 | enforce 四分支集成测试；描述符挂接断言；零 LLM 断言（usage collector）；门段延迟实测留档 |
| 3 deep 同构 | `approval_choice=kb_only` 直送 research；审计 mode=deep | deep 集成测试；fast 路径零触碰 |
| 4 标定与收口 | 用户翻 shadow 跑标定 → 脚本出三段分布 → 校准边界 → 双评审 + 安全审计 → 文档巡检 | 标定报告；R55 误升格抽样；交付说明 |

- 批次 1 与批次 2 之间**不**需要等标定：批次 1 合入后即可翻 `shadow=true` 积累数据，批次 2 并行开发，enforce 翻键在批次 4。
- 并行切分线：契约落盘后，`kb_gate.py` 判定面（后端）与 `scripts/analyze_hitl_shadow.py`（独立文件）可并行；前端无工作量。
- 翻键次序（归用户）：`zones.enabled=true` + `shadow=true` → 标定 → 调 `pure_kb_min` → `shadow=false`。

---

## 10. 测试策略

- **unit（全 mock）**
  - 轮级分区纯函数：边界值（恰等阈值）、None 分、全空、单子问题升级对轮级的影响。
  - step1：term 匹配形命中 content / 不命中 / 零 term / 中文盲区。
  - step2：升格、降格、仍 gray、异常回落 low、`channel_failed` 回落 low；扩档参数计算（mult、cap 夹取）。
  - `_audit_payload`：`zones` 键在关闭时整键省略（逐字节对比存量形态）；非有限分数不入 `score`。
  - validator：两条硬拒收规则；三源 parity。
  - `route_after_gate`：`pure_kb` → `merge_dedupe`。
- **integration**
  - shadow 下 `zones.enabled=true`：事件序列与 `enabled=false` 逐字节一致，仅审计行多 `zones`。
  - enforce 四分支各一条；pure 轮 `candidates` 条目带图片描述符（与 kb_only 恢复路径同一断言）。
  - 阶梯扩档真实调 retriever 假体：断言 k 被放大且 rerank 截取同步放大。
  - 审计行 `status=pure_kb` 落库与 2.5 投影无 `approval` 键。
- **e2e**：pure 直达序列一条、阶梯升格一条、降格 web 一条；断言结构不断言文案。
- **门禁**：`make test` + `make typecheck` + `make test-e2e`；覆盖率门禁沿 80%；环境性红的甄别纪律沿先例。
- 质量面（误升格率、pure 答案质量）不进确定性测试，归评测线人工抽样。

---

## 11. 安全审计面

| 面 | 处理 |
|---|---|
| KB 条目文本进 step1 匹配 | 纯字符串包含判断，不进模型；顺序沿 B15——条目已过 `filter_candidates` |
| 静默选 KB | pure 轮落审计行；分区任何失败方向只会多弹窗 |
| 审计 payload 注入 | `zone`/`zone_src` 为服务端枚举字面量；不落 term 原文、不落 query 原文；阈值快照取运行面消费值 |
| 配置面 | 密钥嗅探规则不变（新键名不含敏感词）；硬拒收防「地板吞掉灰区」的静默配置 |
| 权限 | 零新端点；KB 检索仍按 `user_id` 过滤；无痕轮行为不变 |
| DoS 面 | 扩档受 `widen_top_k_mult` 上限与既有超时包络双重约束，零新无界查询 |

---

## 12. 风险条目草案

| 编号 | 风险 | 缓解 | 回退 |
|---|---|---|---|
| R55 | **pure 误升格**：低分命中被字面腿或扩档升成 pure，系统静默选 KB，答案质量下降且用户没被问过 | step1 用片段级；`pure_kb_min` 初值偏高；pure 轮全落审计行供抽样；shadow 期先量升格率 | `ladder.enabled=false` / `zones.enabled=false` |
| R56 | **扩档多重比较**：rerank 从 3 条放宽到 20 条，最大分天然抬高，更易越过 pure 线 | 只升到 pure 线不升到 gray；标定报告分「扩档前/后」两组分布 | 调小 `widen_rerank_cap` |
| R57 | 阶梯延迟与 pure 区近空 | 低带轮才付扩档成本；包络钉死上界；边界靠 shadow 分位下调 | `ladder.enabled=false` |

编号以落盘时 ARCH §10 末号为准（现至 R54）。

---

## 13. OQ 清单（需用户裁决）

| 编号 | 问题 | 建议值 | 备选 |
|---|---|---|---|
| zone-OQ-01 | 分区轴是否做成可配键 | 固定 rerank_top1，不设键 | `axis` 枚举 rerank_top1/vector_sim |
| zone-OQ-02 | step1 命中强度 | 片段级（term 在门内 Top K 条目文本中） | 语料级 `literal_vet=present`；两者 AND |
| zone-OQ-03 | step1 是否依赖 `hitl.literal_vet.enabled` | 不依赖，阶梯自持 | 依赖（开阶梯须先开字面验证） |
| zone-OQ-04 | 扩档 pass 的 rerank 截取 | 放宽到 `min(widen_rerank_cap=20, kb_fuse_top_k)` | 维持 `preview_count`（扩档基本无效） |
| zone-OQ-05 | pure 轮是否落审计行 | 落，`status=pure_kb` | 不落（仅 stage extra，enforce 下事后难查） |
| zone-OQ-06 | deep 是否同批 | fast 先行，deep 独立批 | 同批 |
| zone-OQ-07 | 2.5 对 `pure_kb` 行的 `approval` 投影 | 不投影（前端零改动） | 投影为「系统自动」形态（需前端改） |
| zone-OQ-08 | pure 轮 search 帧形态 | 与 kb_only 恢复同形的 running/done 对 | 不发（timing 无 search 条目） |
| zone-OQ-09 | step2 失败去向与延迟预算声明 | 失败=维持 low→弹窗；阶梯轮 gate_ms P95 ≤3s、上界 +5s | 失败=降格 |
| zone-OQ-10 | step2「< gray_min 降格 no_hit」是否要求向量腿同判 | 不要求，只看 rerank top1（与用户表一致） | 向量相似度也低于某值才降 |
| zone-OQ-11 | `noise_floor.rerank_top1_min ≥ gray_min` 的校验 | 硬拒收 | WARN 不拒收 |
| zone-OQ-12 | fast pure 轮是否置 `approval_choice=kb_only` | 置，复用下游 kb_only 消费面 | 另立 `kb_gate_auto` 键 |
| zone-OQ-13 | 用户裁决在 PRD 的记录形式 | 新 REQ-073/A59，REQ-069 加指向注 | REQ-069 附录 |
| zone-OQ-14 | enforce 翻键门槛 | shadow ≥130 轮后按分位把 `pure_kb_min` 下调到 pure 占比目标值；OQ-16 的 40% 按反事实弹窗率复核 | 直接按 0.95/0.80 翻 enforce |

共 14 条。建议先裁 02、04、05——它们决定批次 1 的实现范围。

---

## 14. 附：本文未核实清单

1. fast synthesis 的 kb_only 变体触发键；`approval_choice` 的全部消费点。
2. 2.5 `approval` 投影构造体对未知 `status` 的行为。
3. `_persist_gate_audit_row` 的 `row_status` 白名单。
4. `nacos_init.py` 的 hitl 种子现状。
5. `candidates` 的 state reducer 与 Send 载荷写入是否等价。
6. `bm25_search` / `vector_search` 的 k 上限（决定 `widen_top_k_mult` 的值域）。
7. 阶梯延迟的实测值（批次 2 量）。

---

## 15. 修复轮修订（2026-12-09，代码评审+安全审计合并 findings 清偿——覆盖 §4~§6 方案原文）

用户裁决两条行为修正（本修复轮行为基准）：
1. **阶梯只在灰带跑**：`[gray_min, pure_kb_min)` 子问题才进升级阶梯；**low 带（`[noise_floor, gray_min)`）子问题直接弹窗、不进阶梯**（用户裁决①「0~floor 仍有概率，要问用户」；安全审计 P1：低带无分数前提的字面升格=fail-open）。
2. **轮级聚合保守化**：pure 直答仅当**全部子问题 zone=pure**；任一子问题非 pure（gray/low/empty）→ 整轮弹窗（审计落各子题 zone 原值）。

其余固化的实现口径：step1 命中面收窄到 rerank 后 preview 子集 + ASCII term 整词边界/最短 4 字符 + 消费 `hitl.literal_vet.stoplist`；shadow 期 verdict/all_empty/previews/payload 一律按首轮结果（阶梯只落审计）；enforce 弹窗轮恢复载荷增可选 `zones` 快照（schema_version=1 不变）；阶梯总包络 `LADDER_TIMEOUT_S`(3s) 代码常量 + 灰带子问题并发，耗时单列 `zones.ladder_ms`；门节点 `_zones_params` 运行面第二道防线（地板 rerank 阈值 ≥ gray_min → zones 失效）；validator 侧地板 `enabled=false` 时不拒收。契约见 ARCH v1.109 三段注修复轮注 / PRD A59 / api.md §7.4 / data-model §1.20 / nacos-config §3（均同批注记、不升版本）。

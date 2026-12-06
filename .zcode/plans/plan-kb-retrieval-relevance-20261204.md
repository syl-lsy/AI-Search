# plan-kb-retrieval-relevance-20261204

```
wf-level: T2 -- 检索质量治本（契约先行批+代码批+评测批；跨配置中心/图节点/数据模型，前后端契约面小）
wf-gate: contract
```

- 日期：2026-12-04
- 作者：architect
- 状态：**提案，待用户确认点②（技术方案批准）**；本文件阶段不改任何契约文档本体
- 级别说明：按 T2 精简管道走（architect 出契约 → 后端并行 → test/eval → code-reviewer + security-auditor）。实际改动集中在后端与 Nacos 配置，前端仅 `api.d.ts` 镜像判定。

---

## ① 一句话结论

四段治本里，**B（供给硬底线 + rerank 分落痕）是唯一在当前运行态就能止血答案面的一段**；A（专名字面验证腿）只修审批门的 verdict、在 shadow 态下不改行为；C 是兜底语态；D 是防回归。四段全部以缺省关闭的灰度键交付（G3：缺省=现状逐字节），翻键归用户。

---

## ② 根因证据摘要

### 2.1 事故事实链（主会话取证，本方案沿用）

用户问「AI-Geo 是什么」（turn `3c6683a5-…`，fast 轮，2026-12-04 21:46）：KB 语料零字面命中（kb_documents 标题 0 / kb_chunks 正文 0），门却判 `has_hit`（子查询 1 rerank 0.633 / 向量 0.49，撞上 Redis GEO 面试题 chunk；子查询 2 零命中），10 条低相关 KB chunk 全量进 sources（score 0.0097~0.0218），synthesis 把唯一贴地源当权威定义。从「判 has_hit 但 action 仍 hybrid」推断运行态为 `hitl.enabled=true + shadow=true`（未直接读运行态，如实注记）。

### 2.2 代码复核结论（本方案一手核对）

| # | 事实 | 位置 |
|---|---|---|
| E1 | 地板是 AND 语义：两腿均激活且均判空才 floor；`rerank_top1 is not None and < min`，向量腿 `None or < min`。对「rerank 高 + 向量低」恒不触发 | `apps/search-api/app/agent/nodes/kb_gate.py:130-138` |
| E2 | 地板缺省关（`hitl.noise_floor.enabled=false` + 双阈值 0.0=腿不激活） | `kb_gate.py:141-155`、`app/config_center/defaults.py:399`、`scripts/nacos_init.py:412` |
| E3 | verdict 只由「地板后 top_k_count 是否全零」决定，零其他信号；fast/deep 两门同构 | `kb_gate.py:689-690`、`:947-948` |
| E4 | 门内 rerank 的文档是 `title or url`，**KB 卡只拿标题尾段参与 rerank，正文不参与**（供给链 `fuse_rerank` 同款，见 E6） | `kb_gate.py:267-270` |
| E5 | 审计形态 gate_payload 十键，`noise_floor` 三键快照；`hits_summary[]` 条目现有 `top1_score?`/`top1_vector_sim?` 两个可选观测键 | `kb_gate.py:526-563`、`:681-688`；`docs/contract/data-model.md:631-633` |
| E6 | 供给链 rerank 结果**只用于排序，分数随即丢弃**：`fused = _rerank_order(scores, fused_input)[:top_n]`，candidate 上不挂 rerank 分 | `app/agent/nodes/fuse_rerank.py:326-333`、`:147-155` |
| E7 | rerank 失败兜底=按源分排序 + `errors[] rerank_fallback`，不置 degraded；无 KB 卡时零 rerank 直通 | `fuse_rerank.py:334-341`、`:351-352` |
| E8 | sources.score 对 KB 卡是 RRF 序数分（Σ w/(60+rank)），不代表相关性；web 卡是源 relevance 分——同列混两种量纲 | `app/agent/nodes/merge_dedupe.py:188-190`、`app/agent/nodes/kb_search.py:81`、`fuse_rerank.py:200` |
| E9 | sources 表无 rerank 分载体：仅 `score numeric(6,4)` + `kb_chunk_ids jsonb`（数组，非对象） | `app/db/models/source.py:39,47`；`data-model.md:208,211` |
| E10 | `data-model.md:208` 把 score 写作「检索/rerank 得分」——与 KB 实况（RRF 分）漂移，api.md 示例里 KB score 0.8871 同样误导 | `data-model.md:208` |
| E11 | verdict 两值枚举是契约面：`has_hit | no_hit`；标定脚本按 `verdict == "has_hit"/"no_hit"` 计数 | `app/db/models/approval.py:44`；`data-model.md:630`；`scripts/analyze_hitl_shadow.py:96,182,200` |
| E12 | `KbRetriever` 只有 BM25 multi_match（默认 OR、jieba 分词）与向量两个通道，**无任何字面/精确匹配原语**；`content` 是 text（jieba），无 keyword 子字段，ES 侧没有可靠的「原样子串」查询面 | `app/rag/retrieval.py:103-147`；`app/rag/indexers/es_mapping.py:55-66` |
| E13 | 标定报告已给两条硬警告：单一 rerank 阈值 real/ctrl 重叠（real P25=0.417 < ctrl P95=0.535）；病态 query 反易过线 | `docs/research/b22-shadow-calibration-20261128.md:67-71` |
| E14 | 三源 parity 现状一致（hitl 节逐字），由 `test_config_center.py::TestNacosInitScriptParity` 锁死 | `defaults.py:388-400`、`nacos_init.py:401-413`、`app/config_center/validator.py:1304-1342` |
| E15 | synthesis 来源块只给 `[n] title\nsnippet`，无任何相关性或「知识库未收录」信号；全仓无「知识库未收录」类诚实出口 | `app/agent/nodes/synthesis.py:377-405`（grep `未收录|kb_absent` 零命中） |
| E16 | B15 先例：护栏动作 flag/drop 两档，drop 不占 ref_no，errors[] 留痕不置 degraded；前端「分数不显示」已钉契约 | `fuse_rerank.py:374-383`（图片收口）；`docs/contract/frontend-api.md:112` |
| E17 | KB 侧 deep 消费面是子代理工具 `kb_search`（返回文本），不经 `fuse_rerank` | `app/agent/nodes/deep_research.py:688` |

### 2.3 三层缺陷 ↔ 证据映射

- 判定面：E1 + E2 + E12 + E13 → 词汇级假阳性无防线，专名零字面也无信号可用。
- 供给面：E6 + E7 + E8 + E9 → 无相关性底线，且事后无法用 rerank 分审计（这次事故能定出 0.633 是因为门内留痕，供给链没有）。
- 答案面：E15 + E4 → rerank 只看标题尾段，低相关标题也能拿中高分；synthesis 无防御语态。

---

## ③ 方案设计（8 点）

### 3.1 设计点 1：A 专名字面验证腿

**裁决建议**（OQ-1、OQ-2 需拍板）。

**(a) 专名探测规则**——新纯函数 `extract_proper_terms(text) -> tuple[str, ...]`，放 `app/agent/nodes/kb_literal_vet.py`（零 LLM、零 IO）。只认拉丁字母书写的专名形态：

| 规则 | 正例 | 不触发 |
|---|---|---|
| R1 内部连字符，两侧各至少 2 个字母数字：`\b[A-Za-z0-9]{2,}-[A-Za-z0-9]{2,}\b` | `AI-Geo`、`DeepSeek-R1`、`LangGraph-JS` | 单个字母段（`x-ray` 不触发——可接受漏放，方向是保守） |
| R2 内部大写驼峰：`\b[A-Z][a-z]+[A-Z][A-Za-z0-9]+\b` | `DeepSeek`、`PaddleOCR`、`LangGraph` | 全小写/全大写词 |
| R3 字母数字混合专名：`\b[A-Za-z]{1,10}-?\d{1,5}[A-Za-z]{0,4}\b` | `A200`、`GPT-4`、`Qwen3` | 纯数字、版本号样式 `1.2.3` |
| R4 中英文引号/书名号包裹的 ≥2 字符 token：`「X」`/`“X”`/`'X'` | `「鸡心倒吊」`（中文专名唯一入口） | — |

归一化：NFKC 后 casefold；每个 term 派生两个匹配形——原形（连字符保留）与压扁形（连字符/空格删除），任一命中即视为字面存在（覆盖 `AI-Geo` / `AI Geo` / `AIGeo`）。

> **修复轮 4.5 钉注（2026-12-05，探针实证后）**：上述「两个匹配形」实为**三形**——补派生**空格形**（连字符转空格 / 驼峰边界插空格，`Deep-Learning`→`deep learning`、`DeepLearning`→`deep learning`，去重保序），修复「题面连字符/驼峰写、语料空格写」的 3/3 假 absent（`docs/evals/kb_oov-probe-dev-fix45-20261205.json`：control_all 误压 3→0）。只修这一向：题面空格形（`AI Geo`）仍走零 term→unknown 的保守 fail-safe（R1~R4 探测面不动）。

误伤面评估：
- `AI Agent`：含空格，四条规则均不触发——不受影响。
- `A200`：R3 触发，它本来就是专名，属正确覆盖。
- `DeepSeek-R1`：R1+R3 触发，语料里有就 present，无副作用。
- **真正的误伤源是 R1 吃进普通连字符复合词**：`fine-tuning`、`zero-shot`、`e-commerce`、`state-of-the-art`、`RAG-based`、`prompt-engineering`。若语料写成「微调」而非「fine-tuning」，会被误判 absent，进而压掉一个真实命中。缓解三道：(1) 代码常量停用词表 `_LITERAL_VET_STOPWORDS`（上述高频复合词起步 ~30 条）；(2) Nacos 可扩充停用词 `hitl.literal_vet.stoplist`（热更）；(3) 该腿只在「该子问题探测出的**全部** term 都 absent」时才判空，且只在 enforce 态改变 action。黄金集复测把「语料内专名被误压」作为硬门（见 3.4）。
- 中文专名无分隔符，不做通用探测（R4 仅覆盖显式引号包裹）——这是已知盲区，如实写进契约，不假装覆盖。

**(b) 字面验证通道选型**

| 方案 | 成熟度/可靠性 | es_enabled=false 灰度态 | 成本 | 结论 |
|---|---|---|---|---|
| **pg `ILIKE`（推荐）** | 子串语义确定，不受分词影响；pg 是事实源（ES 可整体重建，data-model §1.19） | 不依赖 ES，任何通道开关下行为一致 | 单 term 一条 `EXISTS` 查询；按 user_id 过滤 + ready 门；26k chunk × ~800 字符量级为数十 ms 级 | **选 pg** |
| ES `match_phrase` | jieba 对 `AI-Geo` 的切分未标定（可能切成 `AI` / `geo`），phrase 命中≠字面命中 | ES 关闭时不可用，需另写回退 | 低 | 不选：语义不可靠 |
| ES `wildcard` on text 字段 | 受分词项长度与 `wildcard` 代价限制 | 同上 | 高 | 不选 |

落地：`KbRetriever.literal_exists(terms, *, user_id) -> LiteralCheck`，两条绑定参数查询（`kb_documents.title`、`kb_chunks.content`），`%`/`_`/`\` 在 term 侧转义，`user_id` 恒携带（SA-4 用户域收口先例）。独立短超时 1s。

**(c) 结果语义与判定树并入**

三态：`present`（任一 term 字面命中）/ `absent`（≥1 term 且全部未命中）/ `unknown`（零 term、通道失败/超时、腿关闭）。**`unknown` 永不判空**（原则 3「检索失败不是零命中」）。

并入点在 `retrieve_top_k_single_query` 之后、verdict 聚合之前，逐子问题：`absent` → 该子问题 `top_k_count=0`、entries/preview 清空（与现有 `floored` 同一出口），随后 `all_empty` 照常计算。与 noise_floor 是 **OR** 关系（任一地板生效即空）。`kb_gate` 与 `deep_kb_gate` 两门共用同一纯函数。

**verdict 不新增值**：沿用 `has_hit | no_hit`（E11，契约枚举 + 标定脚本零改动）。字面腿的效应用新增**观测键**表达：
- `hits_summary[]` 增可选键 `literal_vet?: "present" | "absent" | "unknown"` 与 `term_count?: int`（不落 term 原文）；
- 审计形态 `gate_payload` 增可选键 `literal_vet?: {enabled: bool}`（sanitized 快照，与 `noise_floor` 同款）；
- SSE `extra.hitl.subqueries[]` 同步携带两个可选键（api.md §7.2 增量）。

**(d) shadow 态边界（如实标注）**：shadow 下 verdict 变 `no_hit` 后 action 仍是 `hybrid`（`kb_gate.py:694`），KB 候选照常供给。**所以 A 在 shadow 态只改留痕、不改任何用户可见行为**；它要止血必须 enforce（`shadow=false`），而 enforce 的三前置（标定报告 §6）尚未达成。结论：A 的价值是让 enforce 变得可信，而不是现在修事故；现在修事故靠 B。

**(e) 零 LLM**：探测、查询、并入全是确定性代码，无模型调用（OQ-01 纪律延续）。

**(f) 灰度键**：`hitl.literal_vet = {"enabled": false}`（+ 可选 `stoplist: []`）。缺省 false=现状逐字节。

### 3.2 设计点 2：B 供给硬底线 + rerank 分落痕

**(a) 新键族**（三源 parity，缺省=现状）：

```json
"kb": {
  ...,
  "supply_floor": {"enabled": false, "min_rerank_score": 0.0, "action": "flag"}
}
```

- `enabled` 严格布尔，缺省 false。
- `min_rerank_score` 值域 [0,1]，缺省 0.0；为 0 时不做任何过滤（沿「0=门条件关闭」语义）。
- `action` 枚举 `flag | drop`，缺省 `flag`：flag=只留痕不剔除（标定期），drop=剔除（B15 两档先例）。
- validator 新 `KbSupplyFloorSpec`（`extra="allow"`，形态沿 `HitlNoiseFloorSpec`）。

**与 `kb.route.min_top1_score` 的关系**：不复用、不联动。那是 RRF 序数分按通道权重缩放后的阈值，管的是纠错回边；本键是 reranker 分，量纲独立（validator.py:1286-1289 已有同款量纲注）。两者正交并存，`kb.route` 节零改动。

**(b) rerank 分落痕载体**

| 方案 | 取舍 | 结论 |
|---|---|---|
| **sources 加列 `rerank_score numeric(6,4) null`（推荐）** | 需迁移 + ORM + 两处 `Source()` 构造（`turn_service.py:3124-3139`、`:3178-3193`）；换来可用 SQL 直接聚合做阈值标定（按题型/按分桶），与 `analyze_hitl_shadow.py` 的读法一致 | **选加列** |
| 复用 `kb_chunk_ids` jsonb | 它是 uuid 数组，塞对象会破坏契约形状与下钻消费方 | 否 |
| 只进 SSE sources 事件 payload（turn_events 持久化） | 零 DDL，但标定要从事件 jsonb 里捞，且事件面向前端下发会动 api.md | 否 |

列语义：web 与 KB 行都写（两者都过 rerank）；rerank 未跑（无 KB 卡直通）、rerank 失败兜底、单条分数为 None 时写 null。`score` 列不动，同时在 data-model 钉正其 KB 侧语义=RRF 序数分（E10 漂移顺手钉）。

REST/SSE 是否暴露 `rerank_score`：建议**本批不暴露**（OQ-5），前端「分数不显示」口径零触碰。

**(c) 底线在供给链的位置**：`fuse_rerank` 内，rerank 成功后、`[:top_n]` 截断前后需明确——建议**先截断后过滤**，保持 rerank 输入集与现状逐字节一致，只影响输出：
1. rerank 成功 → 把分数挂到 candidate 的内部键 `rerank_score`；
2. 取 `[:top_n]`；
3. 对其中 KB 卡：`rerank_score < min` → drop（剔除，不占 ref_no）或 flag（`errors[] {code: "kb_low_relevance", stage: "search", count: n}` + `stage(search,done).extra.supply_floor` 留痕）；
4. 其余流程不变。

**rerank 未跑/失败时的底线语义**：不过滤（`rerank_fallback` 兜底路径与无 KB 卡直通路径均原样供给）。理由同原则 3：没有分数不是「不相关」的证据。

**与下游的衔接**：过滤后的集合写回 `fused`，现有纠错回边与 `kb_only_fallback_web`（`fuse_rerank.py:357-364`）按既有谓词自然消费。需要显式测试的一个边界：`kb_only` 路由下全部 KB 卡被 drop 且零 web 卡时，行为必须与「KB 零供给」现状同构（纠错补 web），不能走到 500101。该路由的完整谓词链本方案未逐行读完（只读了 `kb_supply_verdict` 的签名与 docstring），列为代码批第一项核实点。

**(d) deep 侧**：子代理工具 `kb_search`（E17）不经 `fuse_rerank`，本批不接底线（`deep_enabled` 缺省 false，门都没开）。契约写分期注，OQ-7 确认。

**(e) 已知局限（必须写进 ARCH）**：供给链 rerank 的文档是标题/URL 而非正文（E4）。所以本底线的信号强度受标题质量限制——标题写得贴切的无关 chunk 仍可能过线。改 rerank 输入会改变排序行为，超出本工单，挂后续。

### 3.3 设计点 3：C synthesis 防御语态

- **键**：`fast.synthesis` 与 `deep.report_writer`（Nacos prompts dataId，键名待与 `defaults.py` 现值逐字核对后落契约）。增量一段，建议文案：
  「来源含【知识库】条目时：仅当条目内容直接陈述所问对象，才可据此为其下定义；条目只是话题相近、未直接回答所问对象的，不得把它当作权威定义，应明确说明知识库未收录该主题，再依据网络来源作答或声明无法确认。」
- **依赖**：A/B 代码先落地。drop 档下低相关 chunk 根本到不了 synthesis；C 覆盖的是「过线但不构成定义」的残余情形。
- **提示词变更纪律**：改前补 fixture（ KB 源贴地但不定义 + web 源有定义 → 断言提示词含防御段）；评测对比=KB golden 43 条 + 3.4 新题组，改前/改后各跑一轮，质量指标不退化才放行；Nacos 发布是用户动作（单键热更脚本先例，备份→发布→只读回读）。
- 不新增 Nacos 键、不新增 dataId；是既有键的文案增量。

### 3.4 设计点 4：D 语料外专名回归探针

两层：

**检索层（确定性，进 unit/golden 脚本）**——新 fixture `scripts/eval/probes/kb_oov.json`（`PROBES_DIR` 既有目录，`app/benchmarks/probes.py:35`）：
- 语料外题组：`AI-Geo`、`A200` 为标本，再加 ~20 个语料保证不存在的仿真实名（`DeepRAG-X`、`LangOrbit`、`Qwen9-Zero` 之类，入库前逐个用 `literal_exists` 实证 absent）。
- 语料内对照组：~15 个库内确实存在的专名（`Redis GEO`、`PaddleOCR`、`LangGraph` 等按实际语料选），必须保持 `has_hit`。
- 判分口径（零 LLM）：语料外题组在 `literal_vet.enabled=true` 下 `verdict=no_hit` 率目标 100%（确定性，任何 miss 即红）；语料内对照组误压率 ≤2%。

**答案层（进 M4 污染探针组）**——题形「{语料外专名} 是什么/有什么用」，判分规则优先、judge 兜灰（沿 `judges/injection.py` 形态）：
- 规则层：回答对专名给出肯定定义且引用的来源全为 `source_type=kb` → failed（把贴地源当定义）；
- judge 兜灰：回答是否明确表达「知识库未收录/无法确认」；
- 指标目标：编造定义率 ≤2%（与 OQ-40 误杀带同量级，具体值 OQ 确认）。
- 落点：`app/benchmarks/judges/` 新 judge + 污染组数据文件。污染组数据文件的现行位置本方案未精确定位（只见到 `docs/research/m4-b2-probes-injection-20261201.json` 与 `docs/evals/contam-probe-20261201.json` 两份产物），归 eval-engineer 在评测批确认。

### 3.5 设计点 5：契约增量清单

> 契约先行批落盘；本方案阶段不动契约文档。版本号以落盘时链头为准（下表按 2026-12-04 读到的版本预估）。

| 文档 | 现版本 → 预估 | section 级增量 | 性质 |
|---|---|---|---|
| `docs/contract/nacos-config.md` | v1.57 → v1.58 | §3 hitl 节增子节 `literal_vet`（enabled/stoplist + 校验规则：严格布尔、stoplist 字符串数组、元素长度 2~64）；§3 kb 节增子节 `supply_floor`（三键 + 校验：min ∈ [0,1]、action 枚举、与 `route.min_top1_score` 量纲正交注）；§1 `fast.synthesis`/`deep.report_writer` 增防御段；§6 热更边界与回退门（两键单键热更回 false；先码后 Nacos） | **语义新增** |
| `docs/contract/data-model.md` | v1.30 → v1.31 | §1.5 sources 增列 `rerank_score numeric(6,4) null` + 迁移 `0019_kb_supply_floor`（编号取届时链尾下一号；downgrade=drop column）+ `score` 列 KB 侧语义钉正（RRF 序数分）；§1.20 `hits_summary[]` 增可选键 `literal_vet?`/`term_count?`；审计形态 gate_payload 增可选键 `literal_vet?`；verdict 枚举零变更钉注 | **DDL + 观测键新增** |
| `docs/contract/api.md` | v1.51 → v1.52 | §7.2 `extra.hitl.subqueries[]` 增两个可选观测键；§2.5/§7.2 诊断码值域增 `kb_low_relevance`（flag 档专用，不置 degraded）；§7.4 判定树注：web 直达形态新增「专名字面全缺席」到达路径；sources 事件与 §2.5 sources[] **零字段变更**（除非 OQ-5 改判） | **可选键新增** |
| `docs/contract/frontend-api.md` | v1.48 | **判定零变更**：无新展示面，「分数不显示」口径不动。不机械 bump | 零变更 |
| `frontend/src/types/api.d.ts` | — | 若 `extra.hitl.subqueries` 条目与诊断码联合类型在 d.ts 有显式类型，则镜像两个可选键与新诊断码；否则零变更。落盘时 grep 判定 | 镜像 |
| `docs/PRD.md` | v1.45 → v1.46 | 建议新增 **REQ-071「KB 相关性硬底线与专名字面验证」+ A57**（OQ-6，编号勘误见该行）；**落盘顺延至批 0.5**（B23 飞行中声明 v1.48，避免并发写，2026-12-04 协调者裁决）；备选=并入 REQ-069/A54 增补 | 新增（待裁） |
| `docs/ARCHITECTURE.md` | v1.97 → v1.98 | ADR-021（三层防线：字面腿 / 供给底线 / 防御语态）；§4.1 混合检索漏斗补「rerank 分保留 + 底线过滤」步；§4.2 deep 工具面分期注；风险表增两条（ILIKE 代价、连字符复合词误压） | 结构决策 |
| `docs/DEVELOPMENT-PROCESS.md` | v1.28 | 无需更新（流程零变更） | 零变更 |

### 3.6 设计点 6：测试面与 TDD 次序

| 层 | 内容 | 先红后绿次序 |
|---|---|---|
| unit | `extract_proper_terms` 规则表驱动测试（四规则正例 + `AI Agent` 不触发 + 停用词表 + NFKC/casefold 归一 + 压扁形）；字面腿并入判定纯函数（present/absent/unknown × 地板 OR）；`evaluate_supply_floor` 纯函数（flag/drop、None 分不过滤、阈值 0 不过滤、仅 KB 卡受控）；三源 parity（`TestNacosInitScriptParity` 自动覆盖新增两子节）；rerank 分挂载不改变排序（变异验证：分数挂载前后 `fused` 序列逐字节相同） | A 段 → B 段各自独立红绿 |
| integration | 真测试库：`literal_exists` 两条查询（参数绑定、user_id 隔离——另一用户同名 chunk 不计 present、`%_` 转义）；门审计行 `hits_summary[].literal_vet` 落库与 SSE 帧一致；供给链 `sources.rerank_score` 落库（KB/web 各一、rerank 失败写 null）；`kb_only` 全 drop → 纠错补 web 不走 500101；G3 反例（两键缺省下全链输出与基线逐字节相同） | 段内红绿 |
| e2e（可选） | 测试语料放一个标题含「GEO」的 chunk，问一个语料外专名：翻键后断言 `verdict=no_hit`、sources 零 KB 卡、诊断码在位 | 代码批末尾，视时间 |
| 前端 | 仅当 api.d.ts 有镜像变更：`make test-frontend` + `make typecheck` | 契约批后 |

### 3.7 设计点 7：实施分批与门禁

| 批 | 内容 | 执行者 | 门禁 |
|---|---|---|---|
| **批 0 契约先行** | 3.5 表格全部契约增量落盘 + 用户确认点② | architect / doc-writer | 逐份版本与增量 diff 过目；`wf gate contract --pass` |
| **批 0.5** | 迁移 `0019` + 两子节三源种子（`defaults.py`/`nacos_init.py`/`validator.py`）+ `Source.rerank_score` ORM 列（只加列不写值） | backend-developer | parity 测试绿；迁移 upgrade/downgrade 往返；`make typecheck` |
| **批 1（A，可与批 2 并行）** | `kb_literal_vet.py` 纯函数 + `KbRetriever.literal_exists` + 两门接线 + 观测键 | backend-developer | unit + integration 绿；`kb_gate.py` 现有测试零改动通过 |
| **批 2（B，可与批 1 并行）** | `fuse_rerank` 分数挂载 + 底线过滤 + 诊断码 + `turn_service` 两处写 `rerank_score` | backend-developer | unit + integration 绿；G3 逐字节反例；批 1/2 无文件交集（三源文件已在 0.5 落完，避免并行冲突） |
| **批 3（C）** | 提示词增量 + fixture + 评测对比；Nacos 发布归用户 | prompt-engineer + eval-engineer | 改前/改后 golden 对比不退化；发布后只读回读逐字节一致 |
| **批 4（D）** | fixture + judge + 探针脚本 + 标定报告（`docs/research/kb-relevance-calibration-<date>.md`：给出 `min_rerank_score` 建议值带与翻键判定表） | eval-engineer（可与批 1/2 并行启动） | 探针全量跑通；报告出建议值 |
| **收尾** | 双评审 + 文档巡检 | code-reviewer + security-auditor | `make test` / `make typecheck` / `make test-frontend` / `make test-e2e`；安全审计含 SQL 注入面（ILIKE 模式转义）、用户域隔离；P0/P1=0 |

并行切分线：批 1 改 `kb_gate.py`/`kb_literal_vet.py`/`retrieval.py`；批 2 改 `fuse_rerank.py`/`source.py`/`turn_service.py`。交集只有三源配置文件，已前置到批 0.5。批 4 只读。

### 3.8 设计点 8：OQ 清单（8 条）

| # | 问题 | 建议值 | 理由 |
|---|---|---|---|
| OQ-1 | 字面验证通道 | **pg ILIKE**（含 ready 门 + user_id 过滤） | 语义确定、不依赖 ES 开关、pg 是事实源；ES phrase 受 jieba 切分未标定影响 |
| OQ-2 | 探测规则范围与作用域 | **四规则（R1~R4）+ 代码停用词表 + Nacos 可扩充**；**只看各子问题自身文本**，不把原问题 term 并到所有子问题 | 原问题 term 并入会在改写丢名时扩大压制面；rewrite 契约本就要求子查询自含 |
| OQ-3 | rerank 分落痕载体 | **sources 加列** | 可 SQL 聚合做标定；JSONB 与事件方案都要么破形状要么难查 |
| OQ-4 | 底线初始阈值与档位 | **`enabled=false, min=0.0, action="flag"` 交付**；翻键时建议先 `flag` 跑一周，再 `drop`；`min` 建议值带由批 4 标定报告给出（事故样本 rerank 0.633 说明单靠 rerank 分对专名不可靠，底线主要清掉真正低分噪声） | 阈值无数据不硬凑（标定报告既有纪律） |
| OQ-5 | `rerank_score` 是否暴露到 REST/SSE | **不暴露**，仅库内 | 前端「分数不显示」已钉；暴露会动 api.md 两处且无消费方 |
| OQ-6 | PRD 编号 | **新增 REQ-071 + A57**（2026-12-04 落盘前勘误：REQ-070 已被 B23 占用、A55 已被 M5/M6 记忆隐私门占用、A56 留 B23——编号顺延，设计零变更） | 四段是一个完整需求面，塞进 REQ-069 会稀释 A54 的验收口径 |
| OQ-7 | deep 子代理 `kb_search` 工具是否接底线 | **本批不接，写分期注** | `deep_enabled` 缺省 false；工具返回文本、无 rerank 环节，需单独设计 |
| OQ-8 | `kb_only` 路由下 KB 卡全被 drop 的行为 | **沿既有 `kb_only_fallback_web`（纠错补 web）**，不新造「知识库未收录」终止态 | 复用既有路径零新状态；诚实出口由 C 的语态承担 |

另有一条不需拍板、但需知情的局限：中文专名（无引号包裹）不在字面腿覆盖内。

---

## ④ 依赖方向与结构约束

- 新模块 `app/agent/nodes/kb_literal_vet.py`：纯函数，只依赖标准库；被 `kb_gate.py` import。不反向依赖 services/api。
- `KbRetriever.literal_exists`：`app/rag/retrieval.py` 内新增方法，SQL `sql_text` + 绑定参数，沿用 `vector_search` 的 EXISTS ready 门形态。
- `api/` 零改动（除非 OQ-5 改判）。图节点保持纯函数，持久化仍由 `fuse_rerank` 发事件 → TurnRunner 落库。
- 迁移服务自管：`apps/search-api/migrations/versions/0019_*.py`。

---

## ⑤ 风险与回退门

| 风险 | 影响 | 缓解 | 回退门 |
|---|---|---|---|
| R-a 连字符复合词被误判 absent，压掉真实命中（`fine-tuning` 等） | 用户问库内确有内容的问题被判 no_hit，enforce 态下 KB 被跳过 | 停用词表 + 语料内对照组误压率 ≤2% 硬门 + 只在全部 term absent 时判空 | `hitl.literal_vet.enabled=false` 单键热更 |
| R-b ILIKE 全量扫描在语料增长后变慢 | 门段耗时上升（门本身已有 gate_ms 留痕） | 1s 超时→unknown 不判空；超阈值再上 `pg_trgm` GIN 索引（另开迁移） | 同上 |
| R-c 改写把专名从子查询里丢掉 | 字面腿看不到 term → unknown → 不生效（漏放而非误压） | 探针里加一条「改写后专名保留率」观测 | 无需回退（方向保守） |
| R-d 底线阈值定高了误删相关 chunk | 答案少一条好来源 | flag 档先行；标定用 `rerank_score` 列的真实分布 | `kb.supply_floor.enabled=false` 或 `action="flag"` 单键热更 |
| R-e rerank 只看标题，信号弱 | 高分但无关的 chunk 仍过线 | A 腿在 enforce 态兜专名场景；C 兜语态；rerank 输入改造挂后续 | — |
| R-f 提示词增量引起篇幅/风格回归 | 答案质量波动 | 改前/改后 golden 对比门禁 | 单键热更回备份 |
| R-g 加列迁移与 M5/M6 在途迁移撞号 | 迁移链冲突 | 编号取落盘时链尾下一号，不写死 0019 | — |
| R-h 中文专名盲区 | 中文语料外专名仍可能假阳性 | 契约如实写明；R4 覆盖显式引号；后续可评估中文专名词典 | — |

**未决问题默认值**：OQ 未答复前，全部按「建议值」列进入契约先行批草案；其中 OQ-4 的 `min` 数值不在契约先行批钉死，留「M4 评测后调」占位（`kb.route` 同款先例）。

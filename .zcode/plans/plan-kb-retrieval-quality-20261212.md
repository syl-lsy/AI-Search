# KB 检索质量优化工单立项（2026-12-12）

`wf-level: T1 -- 纯后端检索管道与评测脚本改动（零前端零 DDL 零 SSE 面）；本计划含契约增量批且已先行落盘（nacos-config v1.68 / PRD v1.55 / ARCHITECTURE v1.111）`

- **需求溯源**：调研报告 `docs/research/retrieval-quality-optimization-20261209.md`（判定导向：三项直接落 + W0 前置 + 阈值联合重标定 + W0~W10 工单表）。
- **新 REQ**：**REQ-074**（grep 实证：PRD 内 REQ 编号最大占用 REQ-073，REQ-074 空闲；验收编号 A60 同样空闲——PRD 全文对 "A60" 零命中，2026-12-12 实测）。
- **OQ 命名空间**：`RQ-074-OQ-01~13`（工单内编号，沿 `hitl-OQ-01~18` / `img-OQ-01~14` / `zone-OQ-01~14` 计划文件独立命名空间先例，不占 PRD §9.1 全局 OQ 号、互斥不撞号）。**全部沿调研报告建议默认裁决并登记于本文 §4，供用户事后否决**（否决即回滚对应键/条目，契约增量随否决批钉正）。
- **契约版本基线（磁盘实测 2026-12-12，非凭记忆）**：nacos-config.md **v1.67** / PRD **v1.54** / ARCHITECTURE **v1.110** / api.md v1.62 / frontend-api.md v1.54 / data-model.md v1.40 / memory-api.md v1.12 / memory-data-model.md v1.11 / langfuse-webhooks.md v1.0（逐份 head 版本头 grep 实测）。

---

## 1. 背景：三个失败模式（本会话代码级实测证据）

判定窗口径声明：失败模式按「KB 检索链（kb_search → merge_dedupe → fuse_rerank，以及 B22 门的 kb_gate）的排序质量」界定（调研报告口径声明节）；现役黄金集（锚点 97/98/98、摘录 99/100/100，B19 报告 §1/§10.1）是「单锚点 + 融合后前 20 卡」口径、探针不含 rerank 段（报告 §1.3）——**三类失败模式在现役口径下不可见**，这是本工单把 W0 评测集列为前置门的直接原因。

### 失败模式①：跨文档字面噪声

- **rerank 输入只有标题**（本会话逐行实测）：
  - 供给链 `apps/search-api/app/agent/nodes/fuse_rerank.py:539-541`：`documents = [str(item.get("title") or item.get("url") or "") for item in fused_input]` ——正文不参与；该行对全部 `fused_input`（含 web 卡）生效。
  - 门内 `apps/search-api/app/agent/nodes/kb_gate.py:974`：`documents = [str(item.get("title") or item.get("url") or "") for item in subset]`（subset=`fused[:preview_rerank_cap]`，kb_gate.py:971-973）——门分区信号与供给排序信号同源同弱。
  - 项目已挂账：ARCHITECTURE ADR-021 后果段（ARCHITECTURE.md:1381）「rerank 吃标题非正文，标题写得贴切的无关 chunk 仍可能过线——改 rerank 输入超本工单，挂后续」——**本工单承接该挂账**。
- **无专名共现约束**：BM25 默认 OR、无 `minimum_should_match`（报告 §1.2 环节 a，`rag/retrieval.py:62,202-215`）；问「A200 这个产品长什么样」时他文档标题含「长什么样」的 chunk 可吃到字面分，且 `heading_path^2` 把文档题名命中放大到该文档全部 chunk（报告 §1.2 环节 b）。
- **事故先例**：AI-Geo 词汇级假阳性（trace 3c6683a5，ARCHITECTURE.md:1375）——rerank 0.633 仍拦不住标题级假阳性，证明标题 rerank 拦不住词汇级噪声。
- **积木齐备**：`extract_proper_terms` R3 规则抓 `A200` 类字母数字专名（`kb_literal_vet.py:115-117`，报告 §4.1）；`literal_match_forms` 派生连字符/空格/驼峰变体（:194-229）；`_entry_haystack` 已定义条目匹配文本=content+title+heading（`kb_gate.py:457-463`，本会话实测）。

### 失败模式②：caption chunk 被挤出 top-k

- **同父路径归并互斥**（本会话实测 `apps/search-api/app/agent/nodes/merge_dedupe.py:198-209`）：`rrf_fuse_kb` 归并键=`(kb_doc_id, heading_path[:-1])`（去叶端父路径），cards 降序遍历、同前缀首见即留、后见 `continue` 丢弃——同父的兄弟块（含图片 caption chunk）在 rerank **之前**就互斥，每组只留 1 张卡。
- **设计意图与副作用**：测试注释原文「同父不同叶（同章下子节）按 plan 字面仍归并（来源池不丢——卡级收敛）」（`test_nodes_search.py:707-711`，本会话实测）；调研原始意图是「多改写 query 命中同章节多 chunk → 收敛」（报告 §1.2），但对「同节 caption 是答案素材」场景是结构性副作用。
- **caption 正文通常不含实体字面**：BM25 只靠标题链里的题名吃到分，输在 RRF 段就到不了 rerank；rerank 又只看标题（模式①），双重不可见（报告 §1.2 / §8.2）。

### 失败模式③：同节不同块

- **归并是互斥而非扩展**（merge_dedupe.py:200-209 实测）：幸存卡不带同节兄弟块；检索层图片挂接只有两条路径（caption chunk 自身 / `kb_images.parent_node_id==候选 node_id`，`rag/retrieval.py:363-449`），无同节文本扩展（报告 §1.2）。
- **门内 preview 只取头部**（kb_gate.py:971-973 实测）：`cap = max(1, int(preview_rerank_cap))`、`subset = fused[:cap]`（preview_count 缺省 3，nacos-config §3 hitl 节）——同节补充块进不了门内 preview。

### 评测盲区（模式①③在现役指标下完全不可见）

- `literal_hit_in_entries` 现为「条目拼接后单 bool」（本会话实测 `kb_gate.py:478-515`：`:495-497` 把全部条目 haystack `"\n".join` 成单串、`:515` 返回单 bool）——只能判「这一组里有没有命中」，量不出「哪一条被字面噪声污染」；W3 需重构为逐条目。
- 黄金集判定窗=融合后前 20 卡、探针明确「rerank 未启用」（B19 报告 §4）——任何 rerank/过滤/归并改动在现役口径下不可见（报告 §0.4）。

---

## 2. 范围

**随本工单**：W0 评测前置 + W1/W2/W3 三项改动 + W10 三键族联合阈值重标定。

| 项 | 内容 | 关键点 |
|---|---|---|
| **W0 分意图检索评测小集** | 60~100 题、三切片（近重复文档消歧 / 依赖上下文块 / 多块支持证据）+ 噪声负样本；分级标签（答案块/支持块/无关，三级）；探针输出**分阶段**（单通道→融合后→归并后→rerank 后→底线过滤后）× MRR/nDCG@10/recall@k/噪声率；配对检验（N=100 时 2~3 题差异不足以过显著性检验，必须配对）；另跑归并影响面只读 SQL（`GROUP BY kb_doc_id, heading_path[:-1]` 组内规模分布 + `meta ? 'image_id'` 组内名次分布，报告 §1.2） | 判定纪律：确定性判定优先（node_id/字符串包含），LLM 评审仅主观项且成对交换位置各评一次（报告 §6 位置偏差坑）；复跑现役黄金集数字须与 B19 一致（97/98/98、99/100/100）作为校准门 |
| **W1 rerank 输入=标题+正文截断** | 独立开关 `kb.rerank_input ∈ {title, title_content}`（缺省 `title`=现状逐字节）；`title_content` 态下 KB 卡文档改「标题链 + 正文前 N 字符」（`kb.rerank_content_max_chars` 缺省 400）；**两消费点同批改**（fuse_rerank.py:539-541 + kb_gate.py:974，防「门按标题分分区、供给按正文分排序」两套口径——报告 §5.3②）；**web 卡维持 title**（RQ-074-OQ-03） | 网关 `/rerank` 入参现仅 `{"model","query","documents"}`（fuse_rerank.py:170-178 实测）——instruction 透传不做（Qwen3-Reranker 自述省略指令损失 1%~5%，留观察线不随本批）；rerank 时延探针先行（R-c） |
| **W2 同章节归并改组内保留 + 兄弟挂接** | `merge_dedupe.py:198-209` 归并段改造：组内保留前 N 张（`kb.merge_group_keep` 缺省 1=现状）+ `kind=image` caption 豁免互斥（`kb.merge_image_exempt` 缺省 false）+ 幸存卡按 `(kb_doc_id, 完整 heading_path)` 挂接同节兄弟块（优先 caption）作为附件随卡进 synthesis（`kb.sibling_attach_max` 缺省 0=不挂接；**附件不新增 sources 卡、不占 ref_no、SSE 零新事件**） | G059 收敛面不得倒退、黄金集 floor 不破为回归硬门（R-a）；组内保留 N=2~3 由 W0 评测定值（报告 §8.3）；门内 preview/zone 输入随归并变化 → 同一 shadow 窗口重标定 |
| **W3 片段级专名必现（先降权后剔除）** | 复用 `extract_proper_terms`/`literal_match_forms`/`_entry_haystack` 纯函数积木；`literal_hit_in_entries` 重构为逐条目（kb_gate.py:478-515 单 bool→逐条目 bool）；`kb.literal_boost` 子节（`enabled` 缺省 false / `action ∈ {demote, drop}` 缺省 demote）；落地位置=merge_dedupe 的 RRF 之后、`kb_fuse_top_k` 截取之前（报告 §4.1）；**安全侧**：子查询零 term / term 未检查 / `literal_vet.state != present` → 不生效（「失败不是零命中」纪律） | 零 LLM 零 IO（REQ-071「判定零 LLM」纪律同族）；term 作用域沿 REQ-071 OQ-2（只看子问题自身）；先降权（demote）标定后再转 drop |
| **W10 三键族联合阈值重标定** | `hitl.noise_floor.rerank_top1_min` / `hitl.zones.pure_kb_min·gray_min` / `kb.supply_floor.min_rerank_score` 三键族全部定义在 rerank 分上（defaults.py:428/447/469-475 实测：supply_floor min=0.0、noise_floor rerank_top1_min=0.0、zones 种子 0.95/0.80/0.70；运行点 pure 0.42/gray 0.80/floor 0.44 属运行态热更）——W1/W2/W3 任一翻键都改 rerank 分与门内 preview 分布 | **同一 shadow 窗口一次重标定，不做三次**（报告 §9 实施顺序建议）；用 `scripts/analyze_hitl_shadow.py` 重出分位表；**新分位表落档后才允许翻键（次序硬门）**；翻键动作归用户 |

**明确不随本工单（报告判定「不值」或依赖未满足，如实登记防范围蠕变）**：W4 caption 上下文前缀（依赖 W2 + ES mapping bump 契约增量批，按 W0 数据另立项）；W5 rerank 窗口加深 30→50（只随批次 2 做时延探针——`kb_fuse_top_k`/`max_rerank_candidates` 为既有热更键零代码，翻键与否按探针+W0 数据归用户）；W6 视觉意图信号；W7 查询侧 `text_type=query` 探针；W8 rrf_k/type_weights 消融；W9 ES 侧词项约束。**明确不立项**（报告 §9）：HyDE、step-back prompting、更多查询变体、LLM listwise reranker、推理型 reranker、ColBERT/三路混合、RAPTOR 摘要树、通用 MMR、多模态向量替代 caption。

---

## 3. 批次划分

| 批次 | 内容 | DoD |
|---|---|---|
| **批次 0 评测集（前置门）** | W0 小集标注入库（`resources/` 数据 + `scripts/` 探针扩展，只读不改生产行为）+ 分阶段指标输出 + 归并影响面只读 SQL + 现役黄金集复跑校准 | ①黄金集复跑数字与 B19 一致（97/98/98、99/100/100）；②新集基线落档（分阶段×分切片指标表）；③影响面 SQL 结果落档（扁平文档占比/caption 组内名次——报告 Q-1）；④与批次 1 可并行开发、但批次 1 的**效果判定**依赖本批产出 |
| **批次 1 三项改动 + 双评审** | W1（两消费点+开关+截断长度）+ W2（归并组内保留+豁免+挂接）+ W3（字面必现逐条目+降权/剔除）；TDD 红绿循环、三源 parity（defaults.py / scripts/nacos_init.py / validator.py 逐字一致，沿 KbImageSpec parity 先例）；时延探针（rerank 变长文档 2s 包络） | ①全键缺省态全链输出逐字节现状（G3 形态锁死测试）；②unit/integration 全绿 + typecheck 0 + 覆盖率 ≥80；③双评审（代码评审 + 安全审计）P0/P1=0；④黄金集 floor 不破、G059 不倒退 |
| **批次 2 shadow 跑批与校准** | 三键控灰度下 shadow 跑批（`kb.rerank_input=title_content` 等翻键由**用户**按 W10 分位表执行；shadow 期观测 rerank 分分布/门分区/供给底线信号）→ `analyze_hitl_shadow.py` 重出三键族分位表 → 一次联合重标定落档 → 翻键次序与运行点裁决归用户 | ①shadow 分位表落档；②P50 不退化（rerank 变长文档时延在 2s 包络内）；③W0 近重复消歧噪声率 / 多块支持切片改善判定；④新分位表落档后才翻键（W10 次序硬门） |

---

## 4. OQ 裁决表（RQ-074-OQ-01~13，全部沿调研报告建议默认，供用户事后否决）

| 编号 | 问题 | 采纳的默认裁决（依据） |
|---|---|---|
| RQ-074-OQ-01 | 工单范围与实施顺序 | 沿报告 §9 实施顺序建议：W0 立即启动 → W1/W2/W3 并行开发、放**同一 shadow 标定窗口**验证（避免三次重标定）→ W10 → 翻键 → 再按 W0 数据决定 W4/W5/W6 取舍；本工单范围=W0+W1+W2+W3+W10，W4~W9 不随本工单立项 |
| RQ-074-OQ-02 | W1 键名与缺省值 | `kb.rerank_input ∈ {title, title_content}` 缺省 `title`（=现状逐字节 G3）；`kb.rerank_content_max_chars` 缺省 **400**（值域 100~4000；报告 §9 W1「标题链+正文前 N 字符」形态，N 首选 400——800 字符 chunk 的半窗，时延与信息量折中，可热更调） |
| RQ-074-OQ-03 | web 卡是否一并吃正文（报告 Q-2：fuse_rerank.py:539-541 对全部 fused_input 生效） | **web 卡不纳入**：`title_content` 只对 KB 卡生效、web 卡维持 title——影响面收窄在 KB 三失败模式，web 卡正文（snippet）参与 rerank 的时延面与收益面未评估；扩大留观察线随 W0 数据另议 |
| RQ-074-OQ-04 | W2 键名与缺省值 | `kb.merge_group_keep` 缺省 **1**（=现状每组仅留最高分 1 张逐字节）；`kb.merge_image_exempt` 缺省 **false**（caption 参与互斥=现状）；`kb.sibling_attach_max` 缺省 **0**（不挂接=现状）；三键缺省全=现状逐字节 G3；组内保留 N=2~3 待 W0 评测定值（报告 §8.3） |
| RQ-074-OQ-05 | W2 附件挂接形态 | 幸存卡挂同节兄弟块（优先 caption）作为附件随卡进 synthesis：**不新增 sources 卡、不占 ref_no、SSE 零新事件**；条数上限= `kb.sibling_attach_max`、单附件字符上限=代码常量（配置三分法：纯逻辑阈值收敛常量模块，报告 §8.3 + Lost in the Middle 上下文膨胀风险 R-a） |
| RQ-074-OQ-06 | W3 键名与缺省值 | `kb.literal_boost.enabled` 缺省 **false**；`kb.literal_boost.action ∈ {demote, drop}` 缺省 **demote**（先降权到窗口尾部、标定后热切 drop——报告 §4.1「先降权后剔除、沿 B15 与 supply_floor 两档先例」；命名用 demote 而非 flag，因其语义是真实重排而非仅留痕）；`literal_vet.state==present` 前置、零 term 不生效（安全侧，报告 §4.1） |
| RQ-074-OQ-07 | W3 term 作用域 | 沿 REQ-071 OQ-2 现行口径：只看子问题自身抽 term，逐子查询独立判定（报告 §8.1 W3 依赖列） |
| RQ-074-OQ-08 | 三键族重标定窗口 | W1/W2/W3 共用**一个** shadow 标定窗口、一次重标定（报告 §9「放进同一份 shadow 标定窗口里一起验证，避免三次重标定」）；工具复用 `scripts/analyze_hitl_shadow.py`；新分位表落档前禁止翻键（次序硬门） |
| RQ-074-OQ-09 | rerank 时延护栏 | 时延探针先行（rerank_timeout_s=2 现状不变，超时回落按源分排序现状不变——fuse_rerank.py:550-566 兜底路径逐字节）；变长文档（400 字符×30 条）实测 2s 包络后再谈翻键；窗口加深（W5）不随本批、只留探针结论（报告 §5.3③/R-c/W5 行） |
| RQ-074-OQ-10 | W0 小集形态 | 60~100 题、三切片+负样本、分级标签三级、分阶段指标（单通道→融合后→归并后→rerank 后→底线过滤后）MRR/nDCG@10/recall@k/噪声率、配对检验、判定窗覆盖到 rerank 之后（报告 §6/W0 行）；影响面 SQL 随批执行 |
| RQ-074-OQ-11 | 归并改造回归硬门 | G059 收敛面不倒退 + 黄金集 floor 不破（97/98/98、99/100/100）+「同章节归并」设计目的（章节不刷屏）保留——组内保留 N 而非取消归并（报告 R-a 缓解列） |
| RQ-074-OQ-12 | 灰度策略总则 | 三项改动**全部键控灰度**（七新键缺省全=现状逐字节 G3，翻键才启用）；本工单**无任何无键纯行为改动**（评测集为只读脚本、不触生产路径）——「随批生效+单 commit revert 回退」条款本工单不触发（如有否决后的形态变更再登记） |
| RQ-074-OQ-13 | 评测集数据落点与判定纪律 | ~~数据集入 `resources/`（沿黄金集 xlsx 先例）~~ **〔2026-12-12 评审 P3-2 登记改口：实落 `docs/evals/retrieval-quality-w0-20261212.csv`（与黄金集 xlsx 的 resources/ 先例不一致；docs/ 整树被 .gitignore 排除、数据集不入版本库——复跑时按本行新落点找，勿按旧登记）；探针/评分脚本入 `scripts/` 已兑现（scripts/eval/retrieval_quality_scorer.py + scripts/validate_w0_evalset.py）〕**；确定性判定优先（node_id/字符串包含），LLM 评审仅主观项且成对交换位置各评一次（报告 §6 位置偏差纪律）；pooling 口径：各被比较系统 top-k 取并集后判定，新增候选块进人工复核队列（报告 §6 枚举开销坑） |

---

## 5. 每项改动的灰度策略

**总则（ask 钉定）**：enforce 面已上线（REQ-073 zones 双轴运行点 / supply_floor / literal_vet 均为运行态键，归用户管理）——本工单**优先键控灰度**：新 Nacos 键缺省=现行为逐字节 G3，翻键才启用；无键纯行为改动须在 OQ 表显式登记「随批生效+单 commit revert 回退」。

| 改动 | 灰度形态 | 缺省态语义 | 回退门 |
|---|---|---|---|
| W1 rerank 输入 | **键控**：`kb.rerank_input`（缺省 `title`）+ `kb.rerank_content_max_chars`（被 rerank_input 门控，键缺省存在但 title 态不消费） | 逐字节现状 G3（documents=「title or url」两消费点同形） | `kb.rerank_input=title` 单键热更回现状；生效边界=轮次发起时快照（OQ-11 同源） |
| W2 归并组内保留 | **键控**：`kb.merge_group_keep`（缺省 1）+ `kb.merge_image_exempt`（缺省 false）+ `kb.sibling_attach_max`（缺省 0） | 逐字节现状 G3（每组 1 张、caption 参与互斥、零挂接） | 三键各自单键回缺省；G059/floor 回归硬门在翻键前复跑 |
| W3 专名必现 | **键控**：`kb.literal_boost.enabled`（缺省 false）+ `kb.literal_boost.action`（缺省 demote） | 逐字节现状 G3（字面腿只在 gate zones 阶梯 step1 既有面，融合段零新增行为） | `enabled=false` 单键回现状；demote→drop 热切沿 B15 flag→drop 先例 |
| W0 评测集 | 不触生产行为（只读探针脚本+数据集），无灰度问题 | — | — |

**「随批生效+单 commit revert 回退」登记核查**：本工单三项改动均有键控开关，**不存在无键纯行为改动**，该条款零触发（RQ-074-OQ-12 已登记核查结论）。

**翻键动作次序（归用户，批次 2 末段）**：批次 1 落码（缺省态）→ shadow 跑批观测 → W10 分位表落档 → 用户按运行点裁决逐键翻（先码后 Nacos——沿 REQ-073 v1.53 翻键次序先例）；**禁 FORCE 全量重发**（会冲 REQ-073 双轴运行点 0.42/0.70 等运行态手动键——hotswap 先例）。

---

## 6. 契约落盘记录（本批已先行落盘，2026-12-12）

| 契约 | 版本 | 变更 |
|---|---|---|
| `docs/contract/nacos-config.md` | v1.67 → **v1.68** | §3 `kb` 节新增「检索质量优化键组」（七键：`rerank_input` / `rerank_content_max_chars` / `merge_group_keep` / `merge_image_exempt` / `sibling_attach_max` / `literal_boost.enabled` / `literal_boost.action`）+ 校验规则 + 回退门，全部缺省灰度安全；配置三分法判定=AI 行为类运行时热更 → Agent Spec kb 节（spec dataId），零新 dataId |
| `docs/PRD.md` | v1.54 → **v1.55** | §4.5 新增 REQ-074（含验收 A60 六条 GWT）+ 版本行 + 变更管理表行 |
| `docs/ARCHITECTURE.md` | v1.110 → **v1.111** | §4.1 新增「KB 检索质量优化注」（rerank 输入形态/归并组内保留/专名必现/重标定前置四段）+ ADR-021 后果段补承接注（「改 rerank 输入挂后续」→ REQ-074 承接）+ 版本行 |

**零变更判定（其余契约，本批逐一判定不动、不机械 bump）**：

- `api.md` / `frontend-api.md` / `src/types/api.d.ts`：**零变更**——W2 附件只进 synthesis 上下文（图内 state 面）、W3 demote/drop 只改 fused 排序成分，均零 SSE 事件、零 REST 端点、零 errors[] 新码（沿用既有 kb_low_relevance 类留痕面不扩）；rerank_score 落库面 v1.32 已在。
- `data-model.md`：**零变更**——零 DDL、零表结构、零审计 payload 新键（W10 重标定只动运行态阈值键值，不动 gate_payload 形态）。
- `memory-api.md` / `memory-data-model.md` / `langfuse-webhooks.md`：**零变更**——记忆线与本工单零交集。
- ES mapping：**零变更**（W1 只改 rerank 输入装配、不建索引；W4 caption 前缀的 mapping bump 属被排除范围）。

---

## 7. 树状态登记（ask 所述事实 vs 实测）

- **ask 所述**：「工作树有 M6 修复批 8 文件未提交（defaults.py/nacos_init.py 等，与本工单将触碰的文件重叠）」。
- **实测（2026-12-12 本会话）**：`git status --porcelain` 输出为空（**工作树 clean**）；`git show --stat 7004bee`（"feat: M6 finished"，2026-12-12 08:12）实证 M6 修复批 8 文件**已入库**：defaults.py / nacos_init.py / consolidate.txt / exception/memory.py / schemas/memory.py / memory_extraction_service.py / test_mb4_extraction_pipeline.py×2 + AGENTS.md；随后 4a7d4a4（"chore: add document"）仅 AGENTS.md 一行。
- **结论**：重叠冲突担忧按实测解除（批次 1 触碰 defaults.py/nacos_init.py/validator.py/merge_dedupe.py/fuse_rerank.py/kb_gate.py 时基线为干净树）；**提交拆分仍归用户**（本工单交付后停工作区改动状态、AI 零 git 写操作，沿 Git 提交分工硬规范）。
- **版本面注（本批实测补充）**：`.gitignore:2` 为 `docs/*`（行首注释=「用户裁决 2026-11-05：docs/ 仅本地保留，不上传 GitHub」）——**docs/ 整树（含三份契约与本计划引用的全部文档）不入版本库**，`git ls-files docs/` 零命中；契约版本演进以盘上文件为准、git 层面不可见属预期形态。本批 git 可见面仅一件：新增未跟踪文件 `.zcode/plans/plan-kb-retrieval-quality-20261212.md`（`git check-ignore` exit=1，未被 ignore、是否入库归用户裁决）。

---

## 8. 门禁与测试策略

- **TDD 红绿循环**（全栈规范）：三项改动逐项先出红测试——W1 形态锁死（缺省 title 逐字节 + title_content 装配断言，两消费点各锁）+ 时延探针工件；W2 归并组内保留/豁免/挂接纯函数测试（沿 test_nodes_search.py:692-721 归并测试族扩展）+ G059 对照用例；W3 逐条目重构变异验证（demote 排序/ drop 剔除/零 term 不生效/state!=present 不生效 四臂）。
- **三源 parity**：defaults.py / scripts/nacos_init.py / validator.py 逐字一致，parity 测试锁死（KbImageSpec 先例）；校验值域=契约 §3 v1.68 行字面。
- **门禁四段**：`make test`（unit+integration）+ `make typecheck` + 覆盖率双端 ≥80 + 黄金集 floor 复跑（97/98/98、99/100/100）；批次 1 另加双评审（代码评审 + 安全审计——检索降权/剔除面按「失效不是零命中」纪律审）。
- **已知环境性红甄别先例沿用**：searxng 真源瞬态等单跑绿甄别口径不变。

---

## 9. 风险登记（沿调研报告 §10，映射到本工单）

| 报告编号 | 风险 | 本工单缓解 |
|---|---|---|
| R-a | 归并改造回归（G059/章节刷屏） | 组内保留 N 而非取消；G059+黄金集 floor 硬门（OQ-11）；先只豁免 kind=image |
| R-b | rerank 输入变更连锁（三组阈值在 rerank 分上） | 独立开关 + shadow + 统一一次重标定（W10，OQ-08） |
| R-c | rerank 时延 | 时延探针先行（OQ-09）；`rerank_timeout_s=2` 包络不变、超时回落现状 |
| R-d | 专名必现误伤（中文无引号盲区/改写丢词/别名语料） | `state==present` 前置；先 demote 后 drop；专名保留率探针随 W0 |
| R-f | 评测小集主观性 | 判定规则先成文；确定性优先；配对检验；pooling 并集判定（OQ-13） |
| R-g | 外部证据可迁移性 | 只作方向性证据，本项目结论以 W0 实测为准（三篇多查询/融合文献均为单来源不同域） |

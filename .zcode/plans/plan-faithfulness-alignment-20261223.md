# 忠实度提分批：技术方案与契约增量清单（2026-12-23）

wf-level: T2 -- 忠实度提分批（评估器供给对齐+prompt grounding 治理+契约口径钉正）
wf-gate: contract

> 状态：**方案稿，待确认点②批准**（§9 OQ 清单）。本文件只含方案与契约增量设计，不含实现。
> 基线：分支 `hotfix/Agent`，工作树含未提交的 observability 改动（`app/agent/observability.py` 为本批起点既有面）。
> 行号与常量均经 Read 核对（核对时点的工作树状态）；实现批开工前请以当时文件为准复核一次。

---

## 0. 结论摘要

| 项 | 结论 |
|---|---|
| 假阴性根因（代码面实证） | fast 轮 prompt 侧 snippet 不截断（`synthesis.py:375-428` `_sources_block`），metadata 侧 `[:200]`（`observability.py:73`）——两侧切片不同源 |
| deep 轮核对结果 | **deep 两侧已对齐**（prompt 与 metadata 均取 `_ledger_top` 同一切片，snippet 两侧均 200）；仅存两处字面量重复与 title 口径差，本批不动行为 |
| P0-A 方案 | 新增纯函数模块「证据切片」作单一事实源；prompt 渲染与 metadata 投影同吃其产出；**同切片、不同编码**（prompt 侧 `html.escape`，metadata 侧原文） |
| P0-B 方案 | `fast.synthesis` 增 grounding 约束段（终文案归 prompt-engineer）；**同批不动 `deep.report_writer`**（其已有等价纪律行） |
| 契约变更面 | ARCHITECTURE §6.6 钉正、PRD A1 语义注（需用户批准）、nacos-config §1/§3 结构注与校验、`docs/evals/online-evaluators-v0.md` 镜像注；**api / frontend-api / data-model / memory 两件零变更** |
| 评估器侧 | 模板、变量映射、规则过滤**零变更** |

---

## 1. 现状核对（事实面）

### 1.1 fast 轮错位点

| # | 位置 | 现状 | 判定 |
|---|---|---|---|
| F1 | `apps/search-api/app/agent/nodes/synthesis.py:375-428` `_sources_block` | snippet 取 `str(item.get("snippet"))` 后直接 `html.escape(quote=True)`，**无长度截断**；title 同样不截断 | prompt 侧切片 |
| F2 | `apps/search-api/app/agent/observability.py:73` | `"snippet": str(...)[:METADATA_VALUE_MAX_CHARS]`，常量 `=200`（`:42`） | metadata 侧切片，与 F1 不同源 |
| F3 | `synthesis.py:307-310` `_sources_compact` / `:358-372` `_with_strategy_metadata` | 薄别名委托 `observability.sources_compact`；供给面 = `fused_for_prompt`（含 REQ-017 父轮扩展卡） | 序与条目集合已同源，**仅字符切片不同源** |
| F4 | `synthesis.py:406-420` | KB 卡 `sibling_attachments`（title+content）**并入 prompt 同一 external_content 块**；metadata 投影无此字段 | 第二处错位：附件支撑的事实句对 judge 不可见 |
| F5 | `synthesis.py:301-304` | `_METADATA_VALUE_MAX_CHARS` 薄别名（既有引用面零改） | 保留，仅用于 `user_query`（`:347`） |

### 1.2 deep 轮核对结果（`deep_writer.py` / `deep_degraded_writer.py`）

| # | 位置 | 现状 | 判定 |
|---|---|---|---|
| D1 | `deep_writer.py:185-197` `_ledger_top` | ref_no 升序取前 `top_n`；`:311` 算一次，`:327`（prompt）与 `:360-367`（metadata）共用 | 条目切片同源 ✓（注释声明属实） |
| D2 | `deep_writer.py:205-208` | prompt 侧 `title[:120]`、`snippet[:200]` 后 `html.escape` | 字符切片与 metadata 侧数值一致，但**字面量重复两处**（此处与 `observability.py:73`），靠人工同步 |
| D3 | `observability.py:71-73` | metadata 侧 `title` 不截断、`snippet[:200]` | title 口径差（metadata 为超集，对 judge 无害） |
| D4 | `deep_degraded_writer.py:146` | `source_ledger = _ledger_top(...)`，注释「prompt 来源块与 metadata 共用同一切片」 | 同源 ✓ |

**结论**：deep 轮不存在 fast 轮的假阴性结构；本批对 deep **零行为变更**，仅在下批或顺手轮把 D2/D3 收敛到共享函数（§2.5，P2，可选）。

### 1.3 上游截断面（影响体积估算，含一处未对账）

- `fuse_rerank.py:173-178` `truncate_snippets` + `:711`：fused 出口 snippet ≤ `SNIPPET_MAX_CHARS = 500`（`:82`）。
- `kb_search.py:99`：KB 卡 `content[:500]`；`tools/registry.py:356`：`[:500]`。
- `tools/registry.py:445-449`：`content or snippet or description` **原样不截断**（后续经 fuse_rerank 出口截）。
- `turn_service.py:1387` / `:3172`：DB sources 行投影 `row.snippet`（REQ-017 父轮扩展卡来源）——**不经 `truncate_snippets`**。

> **⚠ 未对账项（OQ-05）**：诊断背景记录「本例每个源 364~1352 字符」，但按上述代码面 fast fused 出口应 ≤500 字符/条。候选解释：父轮扩展卡绕过截断 / 诊断量的是含 title 与附件的整块 / `html.escape` 实体膨胀。本方案未对此下结论；**估算按「无上游截断」保守口径**，实现批第一步补一条只读探针把该数对上。

### 1.4 评估器与契约现状

- 评估器 `online.faithfulness`：`retrieval = $.sources_compact`、`answer = output`；`docs/evals/online-evaluators-v0.md:228` 表内描述为 `snippet≤200`。
- 同一 `$.sources_compact` 还被 `online.citation_consistency`（`:230`）消费——**本批改动同时影响这两个评估器的输入**。
- `sources_compact` 以 JSON 字符串落 observation metadata；主会话已验证 Langfuse v4 `events_full` 全量存储（本例 9033 字符无截断）。

---

## 2. P0-A：切片单一事实源设计

### 2.1 设计原则

1. **评估器输入 = 模型实际拿到的证据**（对齐原则）：judge 看到的条目集合、顺序、每条的字符范围，必须与 prompt `{{sources_block}}` 一致。
2. **同切片、不同编码**：切片（哪些条目、每条取多少字符）由同一函数一次决定；编码各走各的——prompt 侧 `html.escape(quote=True)`（隔离边界硬要求，不可去掉），metadata 侧原文（judge 无需转义实体，且实体化会让 judge 的字面匹配失真）。
3. **只放宽 metadata 侧，不收紧 prompt 侧**：prompt 文本逐字节不变（G3），生成质量与 P50 零影响。
4. **先截断后转义**：上限语义按原始字符计（沿 `synthesis.py:229` digest 先例注释）。

### 2.2 模块落点：新建 `app/agent/evidence_slice.py`（推荐）

纯函数、零依赖（不 import 节点模块、不 import observability）。接口草案：

```python
EVIDENCE_SNIPPET_MAX_CHARS: int   # fast 缺省 = 不新增逐条上限（见 2.4）
EVIDENCE_TOTAL_MAX_CHARS: int     # 全轮证据文本总闸（见 2.4）

def clip_evidence(items, *, ref_no_key=None, snippet_max=None, title_max=None,
                  include_attachments=False) -> list[dict]
# 返回逐条原始文本记录：{ref_no, url, title, snippet, [attachments:[{title, content}]]}
# 已截断、未转义。prompt 渲染器与 sources_compact 都只消费本返回值，不再各自读 item 原字段。
```

**依赖方向**：`synthesis.py → evidence_slice`、`deep_writer.py → evidence_slice`、`observability.py → evidence_slice`；`evidence_slice` 不 import 任何业务模块。无环（现状 `synthesis → observability`、`deep_writer → synthesis` 均不受影响）。

**候选对比**

| 方案 | 成熟度/风险 | 学习成本 | 结论 |
|---|---|---|---|
| A 新建 `evidence_slice.py`（推荐） | 低风险；生成正确性所依赖的逻辑与观测装配解耦；observability 保持「只观测」语义与既有 AST 哨兵（`test_agent_observability.py:374-462`）不被污染 | 新增一个小模块 | **采纳** |
| B 收口进 `observability.py` | 可行（synthesis 已 import 它；deep_writer 经 synthesis 间接可达，但直接 import 需新增一条边）；缺点=prompt 装配这种**生成关键路径**落进观测模块，将来有人「观测面可以随便改」时误伤生成 | 零新文件 | 否决 |
| C prompt 侧也截 200 | 评估器零改动、体积最小 | — | **否决**：诊断已证明 200 字符外的证据被模型用于生成（"TTL 30 分钟"等），截 prompt 等于删证据、直接伤答案质量与 completeness |
| D 评估器改读 Input 全文 | 无需改 metadata | — | 否决：judge token 成本随 prompt 全文涨；外部内容未转义直送 judge 形成注入面；且与 v1 终态「metadata 紧凑投影」的收敛理由相反（`online-evaluators-v0.md:228`） |

### 2.3 fast 侧接线

- `synthesis._sources_block(fused_for_prompt)` 与 `_strategy_metadata(...)` **在 `synthesis()` 入口处调一次 `clip_evidence(fused_for_prompt, include_attachments=True)`**，两处消费同一返回值（沿 `deep_writer.py:311` 先例）。
- `_sources_block` 改为从切片记录渲染；渲染逻辑（`[i] title\nsnippet` 两基件无条件拼接、附件段条件追加、`external_content` 包裹、KB/web source 属性）**逐条保持**——`test_synthesis.py:367/379/414` 三条 G3 用例为不变式锁。
- `sources_compact` 增字段 `attachments`（仅存在时），原文不转义。
- `ref_no` 仍按位置 1..N 生成，与 `[n]` 对齐（不变）。

### 2.4 防护口径

| 防护 | 取值建议 | 理由 |
|---|---|---|
| `METADATA_VALUE_MAX_CHARS = 200` 保留域 | **仅标量键**：`user_query`（`synthesis.py:347`、`observability.py:121`）。`sources_compact` 的数组值**豁免** | user_query 是「问题摘要」用途，200 足够；sources 是证据本体 |
| 逐条 snippet 上限（fast） | **不新增**（透传上游切片） | 上游出口已有 500 上限；新增任何小于现状的上限都会改 prompt 文本，违反原则 3。OQ-05 对账后若确认存在 >500 的路径，再评估是否需要 |
| 全轮证据总闸 `EVIDENCE_TOTAL_MAX_CHARS` | **设，建议 24000 字符**，两侧同值 | 纯防御值：按上游界（≤500/条 × 条目数 + 附件 ≤8000）正常轮不触发；触发时按条目序分配预算、尾部条目的 snippet 缩短——**缩短发生在切片函数内，prompt 与 metadata 同步受影响，对齐原则不破**。注意：**不得用「丢弃尾部条目」实现**，那会改变 `[n]` 编号 |
| title | fast 两侧均不截断（现状）；deep 维持 prompt 120 / metadata 不截断 | 本批不动 |
| 截断留痕 | 被总闸缩短时在该条加 `"snippet_truncated": true` | 让 judge 与事后审计能区分「证据本就短」与「被裁」；属 metadata 增量键，评估器模板无需感知 |

> 总闸默认值 24000 的依据是保守估算上限（见 §7）再留余量，**不是实测值**——归 OQ-03 由用户确认或改值；若用户倾向最小改动，备选=不设总闸（纯透传）。

### 2.5 deep 侧处理

- **本批零行为变更**：deep prompt 与 metadata 已一致。
- 可选顺手项（P2，不阻塞）：`deep_writer._sources_block_from_ledger` 与 `sources_compact` 改吃 `clip_evidence(..., ref_no_key="ref_no", snippet_max=200, title_max=120)`，消除 D2 字面量重复；改前改后 prompt 与 metadata 逐字节一致，用现有 `test_deep_writer.py:233/299/665/707` 锁。若做，须同时定 title 口径（建议 metadata 也截 120，两侧一致）。

### 2.6 评估器侧：零变更声明

`online.faithfulness`、`online.citation_consistency` 及 deep 族 `online.report.citation_consistency` 的 **prompt 模板、变量映射（`$.sources_compact`）、输出 schema、规则过滤公式、采样率均不改**。本批只是让 `$.sources_compact` 的内容变长变全。既有 score 的 evaluator version 不变——新旧分数的差异**纯由供给面变化引起**，这既是本批目的，也意味着 G5 的分布对比必须带时间分界。

---

## 3. P0-B：grounding 约束的设计输入（给 prompt-engineer）

### 3.1 现状诊断（已核对种子文本）

- `defaults.py:56` `common.citation_rules` 已有第 2 条「意见性/推理性表述可不带 [n]，但不得伪装成事实句」与第 3 条「无法从来源得到支撑的陈述，要么不写，要么明确标注为推断」——**规则存在但被违反**，说明问题在权重与位置，不在有无。
- `defaults.py:49` `fast.synthesis`「三、引用」仅一行「每个事实句标注[n]」+ 嵌入 cite_rules；**「最小检索路径」段写有「全部事实句仍须逐句带 [n]…不得出现零引用事实句」**——这是把源外内容往 `[n]` 上推的直接压力源之一。
- `deep.report_writer`（`defaults.py:54`）「写作纪律」已有「只依据…来源撰写…来源不支撑的内容不写」——deep 有等价约束，**故本批不同批改 deep**（见 3.4）。

### 3.2 约束插入位置（建议）

- 位置：**「三、引用」段内、`{{cite_rules}}` 之后**，以独立子段（如「引用忠实」）呈现，位于「组织方式」四变体行之前。理由：与引用义务同段，模型读「每个事实句带 [n]」后立即读到边界条件，两者不会在长模板里被拆开。
- **不动**四段变体行前缀（`- 常规路径` / `- 最小检索路径` / `- 免检索直答路径` / `- 回顾整理路径`）——它们是 `synthesis.py:263-298` 行级切分的锚点，`validator.py:373-386` 校验拒收缺段。
- 占位符集零变更（`{{max_answer_chars}}`/`{{query_lang}}`/`{{cite_rules}}`/`{{history_block}}`/`{{memory_block}}`/`{{sources_block}}`/`{{query}}`）。
- 「最小检索路径」行是否加一句限定（先知识后取证的轮里，通用知识句不得挂取证源的 `[n]`）——**交 prompt-engineer 判定**；提示：该行是过度归因压力源，但改它会影响 verify/web+answerable 轮，需纳入 G4 观察。

### 3.3 与其他约束的并存关系

| 约束 | 关系 | 设计要求 |
|---|---|---|
| 题型篇幅软引导（「一、篇幅组织」） | 正交 | grounding 段不提篇幅；不得让模型为「少犯错」而缩短有源内容 |
| ≤3000 字硬上限 | 正交 | 代码兜底（`synthesis.py:700`），提示词只需保留现有「硬上限兜底」句 |
| 「每个事实句带 [n]」 | **张力点** | 新段必须写成「有源的照引、源外的明示」的双向句，不能只写禁止 |
| 「四、知识库条目边界」 | 同族 | 两者都是「证据边界」纪律，措辞风格对齐（就地注明、不单开免责段） |

**防过度抑制（硬要求）**：
- 约束须显式保留「来源支撑的事实句必须带 `[n]`」的正向义务；
- 给出源外内容的**两个合法出口**：明示语态（如「基于通用工程经验」）或无引用陈述，而不是「不写」——否则 completeness 会跌；
- 沿 deep 先例写「就地注明，不单开免责段落」，避免模型在篇尾加整体免责；
- 禁止把源外句写成「现有来源未覆盖」式的空转句来凑引用合规。

### 3.4 deep.writer 是否同批

**判定：不同批。** 理由：deep 已有等价纪律；deep 轮证据切片本就两侧一致；同批改会让 G2/G4 的归因混在一起。deep 侧由 G5 的 deep 族评估器（`online.report.citation_consistency`）继续观察，若出现同类过度归因再单开一轮。

### 3.5 三源同步与测试要求

- 种子：`apps/search-api/app/config_center/defaults.py:49`（`fast.synthesis`）；初值：`scripts/nacos_init.py` prompts dataId；校验：`validator.py:373-386`。**三处同批改**（nacos-config.md 既有「三源同步」口径）。
- validator 是否加「grounding 段必备」校验：建议**只加行前缀锚点级校验**（给新段一个固定的行首标记，缺失拒收），与四段变体先例同形；最终文案不进校验。
- fixture 测试要求（TDD，先红后绿）：
  1. 种子文本含 grounding 段锚点（defaults 单测）；
  2. 四变体切分后 grounding 段在四种策略下都保留（不被行级过滤误删）；
  3. `nacos_init` 初值与种子逐字一致（parity 锁）；
  4. validator 缺锚点拒收用例。
- 评测对比前置：nacos-config.md `:129` 明文「`fast.synthesis` 四段模板的任何变更，须先补 fixture 测试与评测对比再热更上线」——G2/G4 的评测对比是热更前置，不是事后。

---

## 4. 契约增量清单

| 文件 | 现版 → 建议 | 变更 | 理由 |
|---|---|---|---|
| `docs/ARCHITECTURE.md` | v1.113 → **v1.114** | §6.6 两处：(a) `:794`「Option B」条内 `snippet≤200` 与「span metadata 单值 ≤200 同 v1.43」钉正为「`user_query` 等标量键 ≤200 保留；`sources_compact` 数组值按条对齐 prompt 切片（豁免 200）」；(b) `:796` v1.113 条后新增一条「证据切片单一事实源」——写明对齐原则、同切片不同编码、总闸、`attachments` 增量键、deep 零变更。版本头加变更行。**`:787-788` v1.43「trace metadata 单值 ≤200」不动**——那是 CallbackHandler 层 trace 属性口径，与 observation metadata 不同层 | 现口径与实装不一致（钉正，非新语义）；对齐原则是结构决策，§6.6 是其归属 |
| `docs/PRD.md` | v1.56 → **v1.57** | `:868` A1 GWT 第一句后增**语义注**：「有源支撑的事实句 100% 引用；检索源未覆盖的推断不得挂 [n]，须明示语态（如『基于通用工程经验』）或无引用表述」。REQ 编号零增删、A1 原文零变更（沿 `:872` direct 判定注体例）。**需用户确认点②批准** | 验收口径细化；把 judge 已在判的行为写进验收面 |
| `docs/contract/nacos-config.md` | v1.69 → **v1.70** | (a) §1 `fast.synthesis` 增「grounding 约束段」结构注（`:101` 篇幅段回调条同形：键位/占位符集零变更、模板值变更）；(b) §3 校验规则补新锚点校验（`:373-386` 现行四段前缀+占位符校验的扩容）；(c) 重申 `:129` 「fixture+评测对比先于热更」。该契约对 prompts dataId 是**结构注记形态收录**（不收正文），故随模板结构变更升版 | 模板值结构变更 + 校验规则变更 |
| `docs/evals/online-evaluators-v0.md` | v2 → **v3** | §3 映射表 `:228/:230` 备注 `snippet≤200` 改为「按条对齐 prompt 切片」；§3.2 `:242` 「snippet≤200 够用」一句补注「v3 起放宽，理由=假阴性实证」；§7 补 `attachments`/`snippet_truncated` 键说明。**映射与模板不变** | 该文档是评估器运行态事实源的 git 镜像，对输入形态的描述已过时 |
| `docs/contract/api.md` | v1.61 | **零变更** | `sources_compact` 是 Langfuse observation metadata，不进任何 REST 响应、SSE 事件、错误码或 schema；`api.md` 内「200 字符」字样均属 `query` 输入校验、followups 条目、feishu excerpt（`:549/:1060/:1072`），与本题无关 |
| `docs/contract/frontend-api.md` | v1.55 | **零变更** | 前端无任何面消费 observation metadata；`frontend/src/types/api.d.ts` 无对应类型 |
| `docs/contract/data-model.md` | v1.40 | **零变更** | 零 DDL、零迁移；`turn_events`/`sources` 表不变。文档内「200 字符」属 heading_path 轨迹与 sheet 回填护栏 |
| `docs/contract/memory-api.md` / `memory-data-model.md` | v1.12 / v1.11 | **零变更** | 记忆面与本批无交集（`memory_block` 注入通道不动） |
| `docs/contract/langfuse-webhooks.md` | v1.3 | **零变更** | webhook 验签与 payload 不涉 observation metadata |

**metadata 属观测面不进 REST 契约的判断（显式）**：`sources_compact` 只存在于 Langfuse generation observation 的 metadata 中，经 SDK 在 LLM 调用 `config.metadata` 透传（`synthesis.py:637-639`）；应用自身的读路径（`GET /turns/{id}`、`turn_events` 重放、`sources` 行）都不返回它。因此字段增减只需 ARCH §6.6 与评估器镜像两处承载。

### 部署次序

1. **提示词 Nacos 单键热更先行**（用户动作）：沿 `scripts/hotswap_memory_prompts.py` 的单键合并路线，只发 `fast.synthesis`；**不用 `NACOS_INIT_FORCE=1`**（会冲掉运行态手动键）。
2. 代码随后随常规发布。
3. 次序**不是硬前置**（已核对 `config_center/__init__.py:168-177` `_enforce_production_floor` 仅在 production 且配置中心完全不可达时拒启动）——反序也不会故障，只是新种子在 L1 运行态下不生效。要求「提示词先行」的真实原因：G2/G4 依赖提示词、G1 依赖代码，分开上线才能归因。
4. 热更前置条件：§3.5 的 fixture 测试与评测对比已完成。

---

## 5. 并行切分线

| 工作流 | 内容 | 依赖 |
|---|---|---|
| BE-1（backend） | `evidence_slice.py` + synthesis 接线 + observability 改造 + 单测 | 契约批准 |
| PE-1（prompt-engineer） | `fast.synthesis` grounding 段文案 + 三源同步 + validator 锚点校验 | 契约批准；与 BE-1 并行，文件面无交集 |
| EV-1（eval-engineer） | 同题复测流程 + 黄金集抽样 + 分布对比基线 | BE-1/PE-1 上线后 |

BE-1 与 PE-1 的交集只有「评测对比」这一前置，建议 PE-1 的对比用例在 BE-1 合入前跑一轮（隔离 prompt 单变量）。

---

## 6. 验收标准（GWT）

**G1 假阴性消除**
- Given 提示词不变、代码上线；When 复测同题「如果一个对话非常长，持久化存储的读写会成为瓶颈吗？如何优化？」取新 trace；Then 读 `online.faithfulness` score 的 `comment`（reason）中列出的 unsupported 片段，逐条在**新 trace 的 `sources_compact` 全文**（`events_full`）中检索；**命中即假阴性残留 = 不通过**。
- 机械化路径：`scores.comment` 按 traceId 取 reason → 提取被列片段 → 对 `events_full` 的 metadata JSON 做子串匹配（归一化空白后）。

**G2 grounding 生效**
- Given grounding 段热更后；When 对该题及黄金集含「源外推断」倾向的题复测；Then 答案中源外推断句**不挂 `[n]`** 或**带明示语态**；同时人工注入一条真 unsupported 的答案过 judge，judge 仍判出（**鉴别力不回归**）。
- 机械化辅助：正则找「明示语态句是否带 `[n]`」；judge 鉴别力用固定构造样本回归。

**G3 测试全绿**
- 既有用例改写：`test_synthesis.py:703`（`..._snippet_truncated_to_200`）翻转为「对齐 prompt 切片」；`:751` 字节级锁随增量键更新。
- deep 既有用例零改动通过：`test_deep_writer.py:707`、`test_agent_observability.py:62/83`。
- 新增 unit 清单：
  1. 切片一致性——同一 fused，`_sources_block` 中每条 snippet 与 `sources_compact` 对应条逐条相等（去转义后）
  2. 转义边界——含 `</external_content>`、引号、`<` 的 snippet：prompt 侧实体化，metadata 侧原文
  3. 超长防护——总闸触发时两侧同步缩短 + `snippet_truncated` 置位 + 条目数与编号不变
  4. deep-fast 同源——deep 走共享函数后 prompt/metadata 逐字节一致（若做 §2.5 可选项）
  5. attachments 投影——KB 卡附件进 metadata，prompt 块形态不变（F4 三条 G3 用例继续绿）
  6. `user_query` 仍截 200（保留域）
- `make test` + `make typecheck` 全量绿。

**G4 citation_consistency 不回落**
- Given grounding 段热更前后各一个观察窗；When 对比 `online.citation_consistency` 分布；Then 有源事实句引用覆盖**不下降**（均值降幅 ≤0.05 观察噪声带内，样本 ≥30 轮）。
- 注意混淆：G1 上线也会改 citation_consistency 的输入，两个上线点之间必须留出可分辨的窗口（或按时间分界对比）。

**G5 线上分布对比（观察窗口径）**
- Then `online.faithfulness` 均值不降；`online.completeness`/`online.relevance` 不降；同口径同采样率，前后各 ≥50 轮 fast 轮。
- 如实注记：评估器采样率固定（20%），窗内样本量由流量决定，样本不足时延长窗口而不是下调门槛。

**给 eval-engineer 的回归方案输入**
- 同题复测：提交问题 → 得 `turn_id` → `traceId = hex(turn_id)`（M6 先例：Langfuse 按 job/turn 活体检索）→ ClickHouse `events_full` 取 generation 的 `metadata.sources_compact`；`scores` 表按 `trace_id` 取 `comment` 列。
- 黄金集抽样口径：从 fast 轮黄金集分层抽（事实型/操作型/多面型各若干），web/verify 轮才计入 faithfulness；direct/recall 轮 N/A（既有守卫行）。
- 基线：上线前先跑一轮同题留基线 trace（当前 0.5 即基线）。

---

## 7. 风险与回退

| 风险 | 估算/判据 | 缓解 | 回退门 |
|---|---|---|---|
| metadata 体积增幅 | fast：条目数 × ≤500 字符（+ 附件 ≤8000）→ 一般 ≤10KB，极端 ≤~15KB（主会话估算同量级）；deep：不变（仍 200/条，现有 10227 字符量级） | 总闸 24000 | 代码回退（单次发布） |
| Langfuse 入库体积 | 每轮多约 5~10KB 写入 `events_full`；按当前个人项目流量可忽略；ClickHouse 压缩对重复 JSON 结构友好 | 在 §6.6 记录量级；若将来流量上升再评估 | 同上 |
| judge token 成本 | faithfulness + citation_consistency 两次调用输入变长（约 +3~5K token/轮，采样 20%） | 采样率不变；观察窗内看成本 | 必要时单独下调 `retrieval-rounds-llm-judge` 采样率（UI 动作，归用户） |
| 引用覆盖下降（过度抑制） | G4 判据 | 双向句式要求（§3.3） | **`fast.synthesis` 单键热更回退**到上一版（热更脚本备份件），即时生效 |
| 新增的 `attachments`/`snippet_truncated` 键干扰 judge | 低——judge 直读 JSON，多余键通常被忽略 | 先在 UI Test panel 试评一条 | 不发该键（代码侧开关或回退） |
| G1/G2 归因混淆 | 两个上线点相近 | 分开上线 + 留窗 | — |

---

## 8. 实现批文件面预估（供派单）

- 新增：`apps/search-api/app/agent/evidence_slice.py`
- 修改：`agent/nodes/synthesis.py`、`agent/observability.py`（+ docstring `:39-42`）、`config_center/defaults.py:49`、`config_center/validator.py:373-386`、`scripts/nacos_init.py`（prompts 初值）
- 测试：`test/unit/test_synthesis.py`、`test_agent_observability.py`、新增 `test_evidence_slice.py`、defaults parity 用例、validator 用例
- 可选（P2）：`agent/nodes/deep_writer.py:200-225`

---

## 9. 未决问题与建议默认值

| OQ | 问题 | 建议默认 | 归属 |
|---|---|---|---|
| OQ-01 | PRD A1 语义注是否批准 | 批准（沿 direct/recall 判定注体例，REQ 零增删） | 用户确认点② |
| OQ-02 | fast `sources_compact` 是否纳入 KB 附件（`attachments`） | 纳入（对齐原则；上限 8000 已有界）。注意它同时改变 citation_consistency 的输入 | 用户 |
| OQ-03 | 总闸是否设、取值 | 设，24000 字符 | 用户 |
| OQ-04 | validator 是否加锚点校验 | 加（行前缀锚点级） | 用户，可事后否决 |
| OQ-05 | 「每源 364~1352 字符」与上游 500 截断面未对账 | 实现批第一步补只读探针对账；对账结果若显示存在 >500 路径，回看 OQ-03 | backend |
| OQ-06 | deep 侧是否顺手收敛到共享函数 | 本批不做，挂 P2 | 用户 |
| OQ-07 | 「最小检索路径」行是否加限定句 | 交 prompt-engineer 判定，纳入 G4 观察 | prompt-engineer |

**待裁决的引用不一致（已发现、未自行选边）**：
1. ARCHITECTURE `:794`（snippet≤200）与评估器镜像 `:242`（「snippet≤200 够用」）的旧结论被本批推翻——属有依据的钉正，但需随契约批准一并落。
2. `synthesis.py:326` 与 `observability.py:53` docstring 仍写 `snippet≤200`——随实现批改注释，不单独升版。
3. OQ-05 的数字口径未对账（见 §1.3）。

# plan-decision-divergence-golden-20261130 — Decision shadow 分歧样本 → 金标评测集自动累积 技术方案 + 契约增量草案

wf-level: T2 -- 理由：纯后端 + 脚本，但含新表/迁移（数据模型变化）与 Nacos 新键；无前端、无 REST、无 SSE 事件面变更。
wf-gate: contract -- 本文件即契约草案载体；用户批准 OQ 清单后落 `docs/contract/*` 升版，再解锁实施派单。

| 项 | 内容 |
|---|---|
| 状态 | **草案，待用户裁决（§10 OQ-01~08）**；契约文档未动 |
| 来源 | 用户拍板立项；`docs/research/intent-pipeline-comparison-20261130.md` §五 裁决候选 A（:14、:87-90） |
| 级别 | T2（后端单域 + 脚本；数据模型变化） |
| 范围 | 新表 + 迁移 0016 + TurnRunner 落库钩子 + Nacos 开关键 + 导出/回写脚本 + 测试 |
| 非目标 | 见 §0 |

---

## 0. 目标与非目标

**目标**：`fast.decision.shadow=true` 双跑期间，decision 与 light 判定不一致的轮自动沉淀为可标注样本行；人工标注后导出为与 `apps/search-api/test/fixtures/golden_decision_20261118.jsonl` 同形的 JSONL，直接喂 `scripts/score_decision_golden.py --golden` 回归。为 decision 转正（金标 78.6% < 90% 门禁）补弹药。

**非目标（硬边界）**：

1. 不做 LLM 自动标注——金标 expected 必须人工填写。
2. 不新增 REST 端点、不改 SSE 事件面（`stage(rewrite,done).extra` 键集零变更 → api.md / frontend-api.md 零变更）。
3. 不改 decision 判据（`fast.decision.questions_json`）、不改 light 提示词、不动 `confidence_floor` 语义。
4. 不动前端。
5. 不自动并回 `golden_decision_20261118.jsonl`（并回形态见 OQ-06）。
6. 不采集「一致样本」（本表只存分歧；一致率观测仍走 Langfuse generation metadata，ADR-016 既有面）。

---

## 1. 现状输入（已查证，行号为 2026-11-30 工作树）

| # | 事实 | 出处 |
|---|---|---|
| 1 | 分歧样本只在 shadow 双跑轮可比：`params.shadow` 为真时 `decision_source="shadow"`、`extra_parts["decision_shadow"]=outcome.extra_observation`、`outcome=None` → 走 light 全职责路径 | `app/agent/nodes/fast_rewrite.py:630-635`、`:680-693` |
| 2 | shadow 载荷五键：`query_type / search_strategy / answerable / safety_shadow / decision_source_fields{query_type,search_strategy,answerable}` + `confidence{query_type?,search_strategy?,safety_shadow?}` | `app/agent/decision_client.py:431-442` |
| 3 | `decision_source_fields` 取值 `decision \| conservative \| guard`——可区分「阈值闸保守回落造成的分歧」与「模型真判不同」 | `decision_client.py:379`、`:389`、`:407-413` |
| 4 | **light 侧只有 `search_strategy` 进 done.extra**（`extra={"strategy": update["search_strategy"], **extra_parts}`）；light 的 `query_type` / `answerable_from_knowledge` 只在节点返回的 state 增量里 | `fast_rewrite.py:715`、`:512-524` |
| 5 | light 两条兜底路径（机制兜底/传输兜底）不是真实分类：`query_type=factoid|other`、`strategy=web`、`answerable=False`，并在 done.extra 打 `fallback="mechanism"\|"degraded"` | `fast_rewrite.py:113-119`、`:471-493`、`:904`、`:922` |
| 6 | TurnRunner 侧：stage 帧经 `_absorb_stage` 进 `ctx.stages`（纯内存，extra 整体保留）；终态 `_finish_completed` 持有 `final_state`，并在 `_persist_terminal` 成功后做短事务单列补写（`_persist_query_type` 先例，`turn_service.py:3077-3085`、`:2985-2994`） | `turn_service.py:4151-4153`、`:4214-4247` |
| 7 | `final_state` 含 `query_type / search_strategy / answerable_from_knowledge / history / query_lang`（FastState 字段） | `app/agent/state.py:62`、`:148` |
| 8 | B22 落痕先例：审计行独立短事务、行缺失静默跳过、零事件面零回滚；表 `turn_approvals` UNIQUE(turn_id) + FK CASCADE、不建 thread_id 冗余列 | `turn_service.py:2985-2994`；`data-model.md` §1.20（:614-658）；`db/models/approval.py:56-89` |
| 9 | 金标形态：`{"id","query","expected":{query_type,search_strategy,answerable:"yes"\|"no",safety_shadow},"source","history"?:[{q,a_head}]}`；147 条 | `test/fixtures/golden_decision_20261118.jsonl:1-3`、`:95` |
| 10 | `score_decision_golden.py` **已支持 `--golden <path>`**（:576）；`--guard` 走生产 `decision_client.parse_answers` 同形；state 装配走 `build_state_text(query, history)`（:167）；报告里 `args.golden.relative_to(ROOT)`（:624）→ **金标路径必须在仓库根内** | `scripts/score_decision_golden.py:576-593`、`:604`、`:624` |
| 11 | 迁移链尾 **0015**（`0015_b22_turn_query_type.py`，`down_revision='0014'`）；当前分支 feature/sandbox 工作树无 0016 | `apps/search-api/migrations/versions/`（ls 实证 0001~0015）；`test/integration/test_migrations.py:83 CHAIN_HEAD="0015"` |
| 12 | `fast.decision.*` 标量键组四键在 prompts dataId；四源同步 = `config_center/defaults.py:39-42` / `scripts/nacos_init.py` / 内置 prompts 文件 / `validator.py:146-155`（`_check_decision_scalar` 严格布尔 :264-272） | 同左 |
| 13 | 契约现状：data-model.md **v1.25**、nacos-config.md **v1.52**（任务描述的 v1.50 已被 M4 批次 1 推进两版） | 两文档版本行 |
| 14 | PII 检测面已存在：`app/agent/safety/sanitizer.py`（身份证 :54、检测表 :148、`sanitize` :185）——B13 输入安全链，与 REQ-068 L1 门（M5 未实装）不是同一模块 | `sanitizer.py` |

**由 #4 推出的关键设计约束**：light 侧三字段无法只从 done.extra 取齐。`query_type`/`answerable` 只能取自 `final_state`，因此落库点必须挂在持有 `final_state` 的收束路径上（§3）。

---

## 2. 表设计：`decision_divergence_samples`

### 2.1 选型对比（新表 vs 复用）

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| A. 新表（本方案） | 标注生命周期独立于 turns 热行；标注列可随时扩；脚本只读查询简单 | 多一张表 + 一次迁移 | **推荐** |
| B. 不建表，脚本离线扫 `turn_events` 的 `stage(rewrite,done).extra` | 零迁移 | light `query_type`/`answerable` 不在事件里（事实 #4），需 join `turns.query_type` 且 answerable 无处可取；标注结果无处落 | 否决 |
| C. 复用 `turn_approvals` 加列 | 零新表 | 语义无关（HITL 审批 vs 意图分类分歧）；B22 表刚稳定 | 否决 |

### 2.2 DDL 草案（data-model.md §1.21 候选）

```sql
CREATE TABLE decision_divergence_samples (
  id uuid PRIMARY KEY,
  turn_id uuid NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
  sample_kind varchar(16) NOT NULL DEFAULT 'divergence',
  query text NOT NULL,
  query_hash varchar(64) NOT NULL,
  query_lang varchar(8) NOT NULL,
  history jsonb NOT NULL DEFAULT '[]',
  pii_hit boolean NOT NULL DEFAULT false,
  decision_query_type varchar(16) NOT NULL,
  decision_search_strategy varchar(16) NOT NULL,
  decision_answerable boolean NOT NULL,
  decision_safety_shadow varchar(12),
  decision_sources jsonb NOT NULL DEFAULT '{}',
  decision_confidence jsonb NOT NULL DEFAULT '{}',
  light_query_type varchar(16) NOT NULL,
  light_search_strategy varchar(16) NOT NULL,
  light_answerable boolean NOT NULL,
  divergence_mask smallint NOT NULL,
  rewrite_pass_count smallint NOT NULL DEFAULT 1,
  turn_status varchar(12) NOT NULL,
  label_status varchar(12) NOT NULL DEFAULT 'pending',
  expected_query_type varchar(16),
  expected_search_strategy varchar(16),
  expected_answerable boolean,
  expected_safety_shadow varchar(12),
  label_note text,
  labeled_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_decision_divergence_turn ON decision_divergence_samples (turn_id);
CREATE UNIQUE INDEX uq_decision_divergence_hash ON decision_divergence_samples (query_hash);
CREATE INDEX idx_decision_divergence_pending
  ON decision_divergence_samples (created_at) WHERE label_status = 'pending';
```

字段说明（契约表格草案文本见 §8.1）：

| 字段 | 语义 |
|---|---|
| `turn_id` | 来源轮；UNIQUE 一轮至多一行；随轮/线程删除级联（OQ-07） |
| `sample_kind` | 恒 `divergence`；预留 `agreement`（未来若需一致样本做阴性对照，零迁移） |
| `query` | **query 原文**（人工标注必需；PII 纪律见 §5 / OQ-02） |
| `query_hash` | sha256(规范化 query + history) —— 去重键（§2.3）；UNIQUE |
| `history` | `[{q, a_head}]` 生产形态，原样（≤ 近轮上限，TurnRunner 既有装配条数）；空历史 `[]` |
| `pii_hit` | 写入时对 query + history.a_head 跑 B13 sanitizer 检测面的命中标记（只检测不脱敏） |
| `decision_*` | decision 侧三判定 + safety_shadow（仅观测）+ `*_source` 三键 + 三题 confidence |
| `light_*` | light 全职责路径的三判定（均为护栏对齐后终值，与 state 同口径） |
| `divergence_mask` | 位图：bit0=query_type、bit1=search_strategy、bit2=answerable；恒 >0 |
| `rewrite_pass_count` | 本轮 rewrite done（shadow）帧数：1=常规，2=B19 纠错第二趟（分层用） |
| `turn_status` | `completed \| degraded`（只在这两种终态落行，见 §3） |
| `label_status` | `pending \| labeled \| skipped`（skipped=标注者判定弃用：题面歧义/无意义/双方皆错且无可标） |
| `expected_*` | 金标四字段；`label_status=labeled` 时四列必齐 |
| `label_note` | 标注理由/备注，≤500 字（服务端截断，沿 hitl.note_max_chars 纪律） |

不建列：`thread_id`（沿 §1.20 先例，经 turn_id→turns 可得）、`answer_md`（零答案内容，沿 B22 审计行纪律）、`user_id`（MVP 单用户）。取值合法性由应用层校验承担、不加 CHECK（§4 规则）；`divergence_mask > 0` 由应用层保证并用单测锁死。

数据量级：仅在 `shadow=true ∧ shadow_collect=true` 时增长，且只存分歧轮；按每日数百轮、分歧率 <30% 估，年增 <5 万行、单行 <2KB → 十 MB 级，无分区/归档需求。

### 2.3 去重语义

`query_hash = sha256(canonical_json({"q": norm(query), "h": [[norm(q), a_head], ...]}))`，`norm` = NFKC + 首尾空白剥离 + 连续空白折叠（**不 casefold**——避免把仅大小写不同的实体名并成一条）。hash 入参含 history，因为 recall/指代类样本的可复现性依赖历史。冲突（同 hash 已存在）→ `ON CONFLICT DO NOTHING`，日志只记计数与 sample id，零 query 内容。

### 2.4 迁移文件

`apps/search-api/migrations/versions/0016_decision_divergence_samples.py`，`revision='0016'`、`down_revision='0015'`，docstring 沿 0014/0015「编号映射注」体例（**实施前 `make db-current` 复核链尾**——feature/sandbox 与其他分支并行时可能抢先占号，沿 0012~0015 先例顺延）；全部 `op.*` 常量字面量；`downgrade = drop_table`。ORM：`app/db/models/decision_divergence.py` + `db/models/__init__.py` 再导出。

> 提醒：0015 曾因未提交而源文件丢失、靠字节码重建（data-model v1.25 注）。0016 落地后请尽早提交。

---

## 3. 落库通道与分歧判定

### 3.1 取数点（图节点零改动）

```mermaid
sequenceDiagram
    participant RW as fast_rewrite 节点（零改动）
    participant TR as TurnRunner
    participant DB as PostgreSQL
    RW->>TR: stage(rewrite,done) extra={strategy, decision_source:"shadow", decision_shadow:{...}}
    TR->>TR: _absorb_stage：ctx.stages 照旧；新 ctx.decision_shadow ← extra（纯内存）
    RW->>TR: final_state（query_type/search_strategy/answerable_from_knowledge/history）
    TR->>DB: _persist_terminal（既有）
    TR->>DB: _persist_query_type（既有，0015）
    TR->>TR: 门：mode=fast ∧ shadow_collect ∧ 有 ctx.decision_shadow ∧ light 非 fallback
    TR->>TR: diff → mask；mask==0 不落
    TR->>DB: INSERT ... ON CONFLICT DO NOTHING（独立短事务）
    Note over TR,DB: 任何异常告警吞掉，不影响事件面与轮终态
```

- **decision 侧**：`ctx` 新增字段 `decision_shadow: dict | None` 与 `rewrite_shadow_done_count: int`；`_absorb_stage` 在 `stage_key=="rewrite" ∧ status=="done" ∧ extra.decision_source=="shadow" ∧ isinstance(extra.decision_shadow, Mapping)` 时暂存（**取最后一帧**——B19 纠错趟 rewrite 会再跑一次 decision，最后一帧与 `final_state` 同趟，配对一致）并计数。`_absorb_stage` 保持纯内存，无 IO。
- **light 侧**：`final_state["query_type" / "search_strategy" / "answerable_from_knowledge"]`；`history`/`query_lang` 同源。
- **light 兜底排除**：所选帧 `extra` 含 `fallback` 键（事实 #5）→ light 侧非真实分类，**不落行**，计数留痕。

### 3.2 落库点与各终态取舍

| 收束路径 | 是否落样本 | 理由 |
|---|---|---|
| `_finish_completed`（completed / degraded，有 final_state） | **是**——`_persist_terminal` 返回非 None 后、与 `_persist_query_type` 同位置的独立短事务 | 唯一同时持有 decision 载荷与 final_state 的点 |
| `_finish_synthesis_fallback`（答案兜底） | 否 | 无 final_state；rewrite 之后的失败与分类判定无关，损失可忽略 |
| `_finish_canceled` / failed / 安全拒绝 403002 | 否 | B22 经验：canceled 轮零 flush；且 light `query_type/answerable` 不可得 |
| 终态竞态落败（`_persist_terminal` 返回 None） | 否 | 行已终态，沿既有「零事件零回滚」语义 |
| deep 轮 | 否 | decision 只在 fast rewrite 运行 |

取舍说明：放弃 failed/canceled 轮只损失「rewrite 之后才失败」的样本，与分类正确性独立，不引入选择偏差。写入失败（唯一冲突以外的异常）只告警、不重试、不影响轮——样本累积是旁路面。

### 3.3 分歧判定语义

比较三字段：`query_type`、`search_strategy`、`answerable`（decision 侧为护栏对齐后终值，light 侧为 `_aligned_answerable` 对齐后终值——两侧同纪律，可比）。

**建议：任一字段不一致即入库（OR 语义），位图记录是哪些字段。** 理由：

1. `score_decision_golden.py` 四维分别计分，`search_strategy` 单维还有 0.95 独立门禁（:60）；任何一维分歧都是潜在回归点，「全字段不一致才存」会漏掉最常见的单维分歧。
2. 金标条目要求 `expected` 四字段齐全——即使只分歧一维，标注者也要标全四维，样本价值相同。
3. `decision_sources` 落库使「保守回落型分歧」（`*_source=conservative`，confidence 低于 floor）可事后分层，不必在入库时过滤。

`safety_shadow` **不参与比较**：light 侧 `safety` 只存在于节点内 `accepted` 对象，不进 extra 也不进 state 增量（`fast_rewrite.py:512-524`），TurnRunner 无对照值。decision 的 `safety_shadow` 仍落列供标注参考。

已知局限（如实）：decision `answerable` 无护栏前原值（`extra_observation` 不含），decision 与 light 策略不同时 `answerable` 分歧可能是策略分歧的派生结果；标注不受影响，分层分析时需结合 `decision_sources.answerable=guard` 判读。

---

## 4. 开关设计

| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| A. 新键 `fast.decision.shadow_collect`（严格布尔，缺省 false） | 采集与观测解耦：shadow 可长期开着看 trace 而不涨表；PII 留存面有独立 kill switch；单键热更 | prompts 键 +1，四源同步 + validator | **推荐** |
| B. 复用 `fast.decision.shadow` | 零新键 | 违背「观测 ≠ 留存」：翻 shadow 即自动存 query 原文，无法分开控制；回退只能关 shadow 连带失去观测 | 否决 |
| C. `.env` 变量 | 不动 Nacos | 采集是 AI 行为/运营面开关，改了要重启，不符合配置三分法 | 否决 |

语义：落行条件 = 该轮 rewrite done 帧 `decision_source=="shadow"`（轮内事实）**∧** 终态时 `fast.decision.shadow_collect==true`。开关在 TurnRunner 终态读取 prompts 快照（`decision_client.resolve_shadow_collect()`，与 `_resolve_shadow` 同骨架：严格布尔、缺失/非法回落 False 并告警）。轮中热更的时序偏差（OQ-11）对旁路采集无实质影响。

现状叠加：`model.mapping.decision` 缺省空（kill switch 关）+ `shadow` 缺省 false + `shadow_collect` 缺省 false → **新代码 + 旧配置 = 零行为差异、零新表行**（G3）。新键为严格布尔、旧 validator 对 prompts 非字符串键整份拒收 → **发布次序 = 先上代码后发 prompts**（沿 v1.33 decision 键组先例，单向安全）。

四源：`config_center/defaults.py` / `scripts/nacos_init.py` / 内置 prompts 文件 / `validator.py`（`DECISION_SHADOW_COLLECT_KEY` 入白名单 + `_check_decision_scalar` 严格布尔分支）。

---

## 5. sanitize / PII 纪律（OQ-02）

冲突面：B22 审计行纪律是「零完整内容回显」；本表用途决定**必须存 query 原文**（金标回放要求 `build_state_text(query, history)` 逐字同形，脱敏即破坏可复现性）；REQ-068 L1 PII 硬拦是 M5 记忆写入门，未实装且语义是「拒绝写入」不是「脱敏」。

| 选项 | 描述 | 评价 |
|---|---|---|
| A（推荐） | 原文入库 + 写入时跑 B13 sanitizer **检测面**（只检测不脱敏，零 LLM）置 `pii_hit`；导出脚本缺省跳过 `pii_hit=true` 行，`--include-pii` 显式放出 | 标注者默认看不到 PII 样本；需要时可显式取出；保留完整性 |
| B | 原文入库，无标记 | 最简单，但 PII 样本会无声进入导出文件 |
| C | `pii_hit=true` 不落库 | 最保守，但丢失「含 PII 的 query 如何分类」这类样本 |
| D | 脱敏后入库 | 破坏回放同形，否决 |

配套纪律（无论选哪项）：① 日志/告警零 query 内容（只记 sample id、mask、计数）；② 行随 turn CASCADE 删除（线程删除即清其样本，与 REQ-022 删除语义一致；**已标注的 expected 在导出件里，不随删除丢失**）；③ 独立开关缺省关；④ 本表不出任何 API。

实施注：sanitizer 检测入口函数名在实现时核实（`sanitizer.py` :148 检测表 + findings 结构）；若现有函数与脱敏耦合不可单独调用，则在采集模块内以同一组正则为唯一事实源做轻封装，不复制正则字面量。

---

## 6. 脚本规格：`scripts/export_decision_divergence.py`

一个脚本三子命令（argparse subparsers），`uv run --package search-api scripts/export_decision_divergence.py <cmd>`；连接方式沿 `scripts/analyze_hitl_shadow.py`（psycopg2，`--env .env` 读 `DB_*`，零打印凭据）；**全部 SQL 参数绑定**（`%s` 占位，零 f-string/format 拼接）。

| 子命令 | 写/读 | 规格 |
|---|---|---|
| `export --mode unlabeled` | 只读 | 导 `label_status='pending'` 行为标注工作件 JSONL；`--out`（必填）、`--limit`、`--since`、`--include-pii`；会话 `default_transaction_read_only=on` |
| `import --in <file>` | 写（脚本唯一写路径） | 读填好的工作件，校验后 `UPDATE ... WHERE id=%s AND label_status='pending'`；`--force` 允许覆盖非 pending；事务整体提交，输出计数不输出内容 |
| `export --mode labeled` | 只读 | 导 `label_status='labeled'` 行为**金标同形 JSONL**，可直接 `score_decision_golden.py --golden <out> --guard`；`--id-prefix dv`、`--out`；只读会话 |

**unlabeled 行形态**（标注工作件，人读）：

```json
{"id":"dv0001","sample_id":"<uuid>","query":"…","history":[{"q":"…","a_head":"…"}],"query_lang":"zh",
 "decision":{"query_type":"factoid","search_strategy":"web","answerable":false,"safety_shadow":"none","sources":{…},"confidence":{…}},
 "light":{"query_type":"factoid","search_strategy":"verify","answerable":true},
 "divergence_fields":["search_strategy","answerable"],"rewrite_pass_count":1,
 "expected":{"query_type":"","search_strategy":"","answerable":"","safety_shadow":"none"},
 "label_status":"labeled","label_note":""}
```

**labeled 行形态**（= 金标，键序同 fixture）：

```json
{"id":"dv0001","query":"…","history":[{"q":"…","a_head":"…"}],
 "expected":{"query_type":"factoid","search_strategy":"verify","answerable":"yes","safety_shadow":"none"},
 "source":"decision-divergence/<sample_id 前 8 位>"}
```

格式化规则（单测锁死）：`answerable` bool → `"yes"|"no"`；`history` 为空数组时**整键省略**（fixture :1-3 形态）；`id` = `id-prefix + 四位序号`，导出内唯一；`ensure_ascii=False`、一行一对象。

`import` 校验（任一失败整文件拒收并列出行号 + 原因类别，不打印 query）：`expected_query_type ∈ QueryType 8 值`；`expected_search_strategy ∈ 4 值`；`expected_answerable ∈ {"yes","no"}`；`expected_safety_shadow ∈ 5 值`；`label_status ∈ {labeled, skipped}`；`labeled` 时四字段必填；**两字段一致纪律**——`verify→yes`、`direct/recall→no` 必须成立（否则护栏会在判分时掩盖该条，`decision_client.align_answerable` 同规则）；`label_note ≤ 500` 字。

路径约束：labeled 导出件若要喂 `score_decision_golden.py`，必须落在仓库根内（事实 #10 `relative_to(ROOT)`）；建议 `.zcode/tmp/golden_decision_divergence_<date>.jsonl`（`.zcode/tmp` 已是不入库的临时区——实施时核实 .gitignore，未忽略则加）。

**判分口径提醒**：分歧集是「难例集」，其上的门禁数值不能与 147 条基础集直接比较；建议两份分别跑、分别报告，是否拼接（`cat` 后去 id 冲突）由用户决定（OQ-06）。

---

## 7. 测试计划（全栈 TDD，先红后绿）

| 层 | 文件 | 用例面 |
|---|---|---|
| unit | `test/unit/test_decision_divergence.py`（纯逻辑模块 `app/services/decision_divergence.py`：`diff_decisions` / `compute_query_hash` / `build_sample`） | mask 0/各单 bit/组合；answerable bool↔yes/no；hash 规范化（NFKC、空白折叠、history 入参、大小写不合并）；`build_sample` 跳过规则（mode≠fast、无载荷、light fallback 标记、mask=0、开关关）；PII 标记纯函数 |
| unit | `test/unit/test_decision_client*.py` 增补 | `resolve_shadow_collect` 严格布尔（`"true"`/`1`/缺失 → False + 告警） |
| unit | `test/unit/test_config_center.py` 增补 | 新键四源 parity（defaults / nacos_init / 内置文件）；validator 严格布尔拒收 |
| unit | `test/unit/test_decision_divergence_script.py`（脚本经 importlib 加载，沿 analyze/score 脚本测试惯例） | unlabeled/labeled 两格式化；金标键集与 fixture 逐键一致（读真实 fixture 首行做形状断言）；空 history 键省略；import 校验全枚举 + 一致纪律 + 500 字上限 |
| unit | `test/unit/test_fast_rewrite*.py` 增补哨兵 | AST/行为锁：shadow 轮 done.extra 键集零变更（防未来有人顺手往 extra 加 light 字段） |
| integration | `test/integration/test_migrations.py` 增补 | `CHAIN_HEAD` → `0016`；0016 三段（upgrade/downgrade/upgrade + `alembic check`）；两唯一索引 + 部分索引存在性 |
| integration | `test/integration/test_decision_divergence_collect.py`（假图发 `stage(rewrite,done)` + final_state，沿既有假图 TurnRunner 惯例） | 开→分歧轮落行逐列断言；开→一致轮零行；关→零行；light fallback 帧→零行；canceled 轮→零行；同 hash 二次→一行；纠错两趟→`rewrite_pass_count=2` 且取末帧；删 turn→行级联消失；写入异常不改变轮终态与 done 事件 |

e2e：不新增（无新用户可见链路）。门禁：`make test` + `make typecheck` 全绿；新表行写入路径覆盖率计入既有 80%。

---

## 8. 契约增量清单（草案文本，**批准后落盘**）

### 8.1 `docs/contract/data-model.md` v1.25 → v1.26

- 版本行追加：「v1.26（v1.25 → v1.26：**decision 分歧样本表 `decision_divergence_samples`（2026-11-30 立项，裁决候选 A；评测集自动累积——TurnRunner 旁路落库 + 脚本导出，零 API 零事件面；实施归单批工单，迁移 0016）**——①§1.21 新表（UNIQUE(turn_id) + UNIQUE(query_hash) + pending 部分索引，FK→turns CASCADE）；②§4 迁移表 0016 行」。
- 新增 `### 1.21 decision_divergence_samples —— decision/light 分歧样本（v1.26 增；裁决候选 A，评测集自动累积）`：§2.2 DDL + 字段表（格式沿 §1.20）+ 四条 bullet：位图定义 / 去重 hash 语义 / 只落 completed·degraded 终态 / PII 纪律（按 OQ-02 裁决落字）。
- §4 迁移表追加行：`| 0016_decision_divergence_samples | 建表三索引（v1.26 增；实施前 make db-current 复核链尾=0015；downgrade=drop 表，标注数据丢失属可接受回退——已导出件不受影响） |`。
- §0 ER 图加 `turns ||--o| decision_divergence_samples`。
- §2 DTO↔ORM 映射边界：注「本表无 DTO、无 API 投影——仅脚本读写」。

### 8.2 `docs/contract/nacos-config.md` v1.52 → v1.53

- 版本行追加：「v1.53（v1.52 → v1.53：**`fast.decision.shadow_collect` 键位增量（2026-11-30，裁决候选 A 契约先行；随 data-model.md v1.26）**——prompts `fast.decision.*` 标量键组第五键，严格布尔缺省 **false**；true 时 TurnRunner 在 shadow 双跑分歧轮旁路落 `decision_divergence_samples` 行；与 `shadow` 解耦（shadow=观测、shadow_collect=留存）；发布次序=先上代码后发 prompts（沿 v1.33，反向旧 validator 对非字符串键整份拒收）；回退门=单键热更 false；**dataId 数量零变更**」。
- §1 prompts 键表追加行 `fast.decision.shadow_collect`（类型/缺省/语义/消费方=TurnRunner 终态钩子）。
- §3 校验规则：`_check_decision_scalar` 白名单 +1（严格布尔）。
- §6 热更边界：补一条（终态读取快照，轮中热更偏差无行为面）。
- §8 init 清单：v1.53 条 + 发布次序注。

### 8.3 其他文档（巡检判定）

| 文档 | 判定 |
|---|---|
| `api.md` / `frontend-api.md` / `memory-*` | **零变更**（事件面/REST 面零变化） |
| `ARCHITECTURE.md` | 升版：ADR-016 增注（shadow 采集旁路）+ §8 工单行 + §10 新风险 R-D1~R-D4（落 ARCH 时按现有最大编号顺延，实施时核实） |
| `PRD.md` | 建议升版：评测面条款补一句「金标集可经分歧样本累积扩容」（是否新开 REQ 由 PM/用户定；本工单无用户可见功能） |
| `PROGRESS.md` | 预计行：`**decision 分歧样本→金标自动累积（裁决候选 A）** ✅/🔄 日期——dwfrun-…；迁移 0016 + 表 decision_divergence_samples + 键 fast.decision.shadow_collect（缺省 false，G3）+ 脚本 export_decision_divergence.py 三子命令；新增测试 N 用例〔unit a/integration b〕；契约 data-model v1.26 / nacos-config v1.53 / api·frontend-api 零变更；交付说明 docs/decision-divergence-delivery-<date>.md；挂账=翻键归用户/首批标注归用户` |

---

## 9. 实施批次建议与并行切分

**建议单批（一个动态工作流，三段串行，段内可并行）**——改动面小（1 迁移 + 1 ORM + 1 纯逻辑模块 + turn_service 一钩子 + 1 脚本 + 键四源），拆批的协调成本大于收益。

| 段 | 内容 | 执行者 | 可并行 |
|---|---|---|---|
| s1 | 契约落盘（§8，用户批准后）+ `make db-current` 复核链尾 | doc-writer / backend | 契约先行门禁 |
| s2a | 迁移 0016 + ORM + 纯逻辑模块 `services/decision_divergence.py` + TDD unit | backend-developer | 与 s2b 并行 |
| s2b | Nacos 键四源 + validator + `resolve_shadow_collect` + parity 测试 | backend-developer | 与 s2a 并行 |
| s2c | 脚本三子命令 + 脚本 unit | backend-developer（或 devops 倾向） | 与 s2a 并行，依赖 ORM 列名（契约即接口） |
| s3 | TurnRunner 接线（`_RunContext` 两字段 + `_absorb_stage` 暂存 + `_finish_completed` 钩子）+ integration | backend-developer | 依赖 s2a |
| s4 | code-reviewer + security-auditor（并行；安全 lens=query 原文留存/日志泄漏面/脚本 SQL 绑定/导出件落盘位置） | 双评审 | |
| s5 | 门禁 + 交付说明 + 文档巡检 | — | — |

拆段备选：若用户想先看表和脚本再决定接不接线 → 批 1 = s2a+s2c（零运行时行为），批 2 = s2b+s3。

**用户动作（不在工单内）**：提交 git；按需热更 `fast.decision.shadow_collect=true`（前提 `model.mapping.decision` 非空 + `shadow=true`）；首批人工标注；导出金标跑回归。

---

## 10. 用户裁决项

| 编号 | 问题 | 建议 | 备选 |
|---|---|---|---|
| **OQ-01** | 采集开关形态 | **新键 `fast.decision.shadow_collect`（严格布尔，缺省 false）**，与 `shadow` 解耦 | 复用 `shadow`；`.env` 变量 |
| **OQ-02** | sanitize / PII 纪律（query 原文必须存） | **A：原文入库 + `pii_hit` 标记（B13 sanitizer 检测面，零 LLM）+ 导出缺省跳过、`--include-pii` 放出**；行随 turn CASCADE | B 无标记；C 命中不落库；D 脱敏入库 |
| **OQ-03** | `history`（含 `a_head` 答案摘要）是否入库 | **入库**——recall/指代类样本回放依赖历史，否则导出件与生产 state 不同形 | 只存 query；history 截断至 1 轮 |
| **OQ-04** | 分歧判定口径 | **三字段任一不一致即入库（OR）+ 位图**；`safety_shadow` 不比（light 侧无对照值） | 全字段不一致才存；仅 `search_strategy` 不一致才存 |
| **OQ-05** | 标注回写通道 | **脚本 `import` 子命令**（校验 + 参数绑定 UPDATE，仅 pending 行；`--force` 覆盖） | 人工 SQL；另建标注表 |
| **OQ-06** | 并回金标形态 | **独立文件** `golden_decision_divergence_<date>.jsonl` + `score_decision_golden.py --golden` 分别报告；拼接由用户手动 `cat` | 导出时自动追加进 `golden_decision_20261118.jsonl` |
| **OQ-07** | 行与轮的删除关系 | **FK `ON DELETE CASCADE`**（线程删除即清样本；已标注内容活在导出件里） | 无 FK 独立留存（需另定保留期） |
| **OQ-08** | 终态取舍：failed / canceled / 答案兜底轮不采集 | **接受**（旁路面、不引入分类偏差；接线点唯一持有 final_state） | 另在 `_absorb_stage` 时落「decision-only 半行」等终态补齐（复杂度高，不建议） |

未列项按建议值执行：表名、列集（不建 `thread_id`）、`sample_kind` 预留列、hash 规范化（不 casefold）、`label_note ≤ 500`、id 前缀 `dv`、单批实施。

---

## 11. 风险（落 ARCHITECTURE §10 时按现有最大编号顺延；此处用 R-D* 占位）

| 编号 | 风险 | 缓解 |
|---|---|---|
| R-D1 | **难例集偏差**：只存分歧 → 导出金标全是难例，其门禁数值天然低于基础集，且无法据此估算总体一致率 | 两集分别报告不合并口径；一致率走 Langfuse 既有观测；`sample_kind` 预留 `agreement` 以备阴性对照 |
| R-D2 | **light 兜底路径混入**：`done.extra.fallback` 标记只在代码 docstring 层（`fast_rewrite.py:46/:480`），非 api.md 冻结键——若未来键名漂移，兜底轮会被误当真实分类 | unit 哨兵锁 `fast_rewrite` 兜底帧 extra 含 `fallback`；采集端对「extra 有 fallback 键」保守跳过 |
| R-D3 | **PII 留存**：query 原文 + 历史 `a_head` 落新表 | 独立开关缺省关；`pii_hit` 标记 + 导出缺省跳过；CASCADE；零 API 暴露；日志零内容 |
| R-D4 | **light 抖动被误读为 decision 缺陷**：light 结构化输出非确定性，同一 query 两次判定可能不同，分歧不一定意味 decision 错 | 这正是人工标注的价值（expected 与两侧都无关）；`rewrite_pass_count`/`decision_sources` 提供分层线索；不做自动结论 |
| R-D5 | 开关终态读取与轮内快照的时序差（轮中热更） | 旁路面，最坏多/少一行；文档钉注 |
| R-D6 | 迁移文件未提交丢失（0015 前车之鉴）；分支并行抢 0016 编号 | 落地即提交；实施前 `make db-current` 复核链尾，docstring 写映射注 |

---

## 12. 风险与未决问题汇总（建议默认值）

- 全部未决问题见 §10；**全部按建议值即可开工**。
- 实施时需核实三处：① 迁移链尾（`make db-current`）；② sanitizer 检测函数可否脱离脱敏单独调用；③ `.zcode/tmp` 是否已在 `.gitignore`（导出件落盘位置）。
- 本方案不改 `docs/contract/*`——契约落盘待用户批准后由实施批 s1 执行。

# B25 答案出站 PII 脱敏工单：落库前过滤 + shadow 先行（2026-12-05 计划定稿，用户四拍板全按建议）

wf-level: T1 -- 纯后端单域安全工单（agent/safety + TurnRunner 落库序列化点），前端零改动、零 DDL、零新 SSE 事件

## Context

答案（生成文本）当前无出站 PII 处理。现有三个 PII 面都是别的通道：输入脱敏（Layer 1 `detect_pii`+`sanitize`）、HITL note R35 sanitize（`turn_service.py:1770`）、REQ-068 记忆写入门（M5，管记忆库不管答案）。理论残余面：答案转述网页/KB 里的第三方 PII（如某页列出手机号，用户问"总结这页"）。

已知设计张力（用户已裁决接受）：**答案是 SSE 流式先到屏幕、后落库**——仅落库前打码意味着实时画面理论上仍显示原文，落库/回看/导出/分享面干净；前端存在终态权威替换机制（M2 批次 6 reconcile 先例），done 后呈现落库版。流式侧过滤需合帧缓冲、违背 streaming-buffer 规范、伤首字 P50，不做。

另一残余面（shadow 基线必须覆盖）：**合法误伤场景**——用户让模型"找这页里的电话号码"，打码会毁掉任务效用。这是开关缺省 false + shadow 先行的核心理由。

## 用户裁决（2026-12-05，AskUserQuestion 四拍板全按建议）

1. **时机 = 仅落库前**（TurnRunner 持久化 answer_md 前；SSE 实时流不缓冲不加延迟，零 P50 影响）
2. **开关缺省 false + shadow 观测先行**：shadow 期只计数留痕不改动文本，跑出误杀基线后用户裁决翻键 enforce
3. **范围默认采纳项（可否决）**：answer_md + followups 两条生成文本；sources 标题/摘录**不打码**（来源保真、溯源 fidelity 优先）；B23 thinking 链不打码挂观察线
4. **引用豁免不做**：answer_md 整体过 `detect_pii`，引用转述里的第三方 PII 一律打码（简单一致；M4 评测若显示伤引用效用再复议）

## 方案总览

`spec.safety` 节内新增嵌套子节，**不新增 dataId**；键位语义沿 HITL「enabled 才改行为，shadow 是观测修饰键」心智模型：

```json
"output_pii_filter": {"enabled": false, "shadow": true}
```

- `shadow=true ∧ enabled=false`（**缺省=shadow 观测态，部署即积累基线**）：落库前跑 `detect_pii` 仅计数留痕（AgentLog 记类别+计数，零原文），文本零变更、errors[] 零条目
- `enabled=true`（enforce，翻键归用户）：打码后落库，errors[] 追加 reason=`output_pii_masked`（类别计数，零原文）；shadow 键此态下退化为纯历史观测修饰

### 1. 过滤内核（新模块 `app/agent/safety/output_filter.py`）

`filter_output_pii(text, config) -> FilterResult(text, masked: int, shadow_hits: dict)`：`detect_pii` + `sanitize` 占位词，与输入/note 同管道同形态（打码不得破坏 markdown 结构与 `[n]` 引用标记——PII 正则不触 `[n]`/markdown 语法，单测锁死）。零 LLM 纯函数。

### 2. 接线点（TurnRunner 图后序列化面）

**打码位置 = 先于 done 帧发射与落库两者**——done↔REST 逐键对账（api.md §7.4）是硬契约，落库版与 done 帧 answer 必须同源，故打码在 TurnRunner 拿到 answer_md 后的最早公共序列化点一次完成：

| 面 | 位置 | 动作 |
|---|---|---|
| answer_md | `turn_service.py` TurnRunner 图后落库序列化点（done 发射前） | shadow=留痕；enforce=打码 |
| followups | followups 生成点（TurnRunner L4 钩子内，8s 预算不变——纯函数微秒级不计） | 同处置 |

enforce 态前端行为：实时流原文 → done 后 reconcile 权威替换呈现打码版（既有机制承载，差异窗如实写进契约注记，非缺陷）。shadow 态无任何可见变化。

### 3. 配置面（三源同步 + parity 锁死）

`load_output_pii_config(spec)` 挂 safety/config.py（与 safety.enabled 解耦沿 B15）；**缺子节回落种子 {enabled:false, shadow:true}**=shadow 观测态部署即启用；子节畸形 → None+告警（fail-open 直通）。validator.py `OutputPiiFilterSpec`（两键严格 bool）；defaults.py / `scripts/nacos_init.py` 种子逐字一致（parity 测试强制）。

## 文件清单

**新增**：`app/agent/safety/output_filter.py`、`test/unit/test_output_pii_filter.py`
**修改**：`app/services/turn_service.py`（TurnRunner answer_md 序列化点 + followups 生成点）、`app/agent/safety/config.py`+`__init__.py`、`app/config_center/defaults.py`、`app/config_center/validator.py`、`scripts/nacos_init.py`、既有测试 `test_safety.py`/`test_config_center_validator.py`/`test_turn_service*` 补用例
**文档**：见下「契约先行批」；api.md / frontend-api.md / data-model.md 预计零变更（errors[] 非封闭枚举留档判定；answer 文本内容变化非契约面；无新事件/新端点/新 DDL）

## 契约先行批（B24+B25 合并一批，实施前落盘）

- `docs/contract/nacos-config.md` →v1.59：safety 两嵌套子节（query_recheck / output_pii_filter）键位、缺省、校验规则、热更边界（两 enabled 单键切、shadow→enforce 单键切）
- `docs/PRD.md` →v1.50：REQ-071（出站检索词复检）+ REQ-072（答案出站 PII 脱敏）+ A57/A58 GWT（见两计划末节）+ §9.1 无新 OQ（四拍板已 2026-12-05 落定，随批登记裁决事实源=两计划文件）
- `docs/ARCHITECTURE.md` 顺延下一版：§6.4 增「出站面复检/出站 PII 过滤」条目 + §8 工单台账 B24/B25 行
- `docs/PROGRESS.md` / `AGENTS.md` 版本行随收尾批

## 测试计划（TDD 红绿）

- **test_output_pii_filter.py ~12 条**：手机号/身份证/银行卡/邮箱打码形态；markdown 结构与 [n] 标记不受损；shadow 态文本零变更+仅日志痕；enforce 态打码+errors 留痕；缺子节回落 shadow 观测态；畸形 fail-open；disabled 直通
- **TurnRunner 面**：落库与 done 帧 answer 同源对账（enforce 打码后两者一致——对账一致性单测锁死）；followups 打码；shadow 落库原文
- **integration 2 条**：真 TurnRunner 落库路径 fixture 注入含 PII 答案——shadow 态落库原文+日志有痕 / enforce 态落库打码
- **e2e 0 条**（落库面行为，无新 SSE 契约）

## 验证与发布

1. 门禁：`make test` + `make typecheck` exit 0；**security-auditor 必过** + code-reviewer
2. 发布次序两序皆安全（B15 同款）；shadow 观测态部署即积累，零行为变化
3. Nacos 单键热更脚本（禁 FORCE）；**enforce 翻键 = 用户动作**（待 shadow 误杀基线跑出，含合法 PII 提取任务误伤率）
4. 回滚门：`safety.output_pii_filter.enabled=false` 单键回 shadow 观测态；shadow=false 全关零开销
5. 基线报告：shadow 积累 ≥1~2 周自然流量后出命中/误伤统计（AgentLog 聚合脚本，随 enforce 裁决批补）

## A58 验收（GWT，随契约批入 PRD）

1. Given shadow=true∧enabled=false 且答案含手机号 Then 落库原文零变更、AgentLog 有 shadow 命中痕、errors[] 无条目
2. Given enabled=true 且答案含手机号 Then 落库与 done 帧 answer 均为占位词打码版、errors[] 含 output_pii_masked
3. Given enabled=true Then followups 生成文本同管道打码
4. Given sources 标题/摘录含 PII Then 不打码（来源保真）
5. Given 实时 SSE 已流出原文且 enforce 打码 Then done 后前端 reconcile 呈现打码版（差异窗如实存在）
6. Given 子节缺失 Then 回落种子 {enabled:false, shadow:true}=shadow 观测态部署即启用

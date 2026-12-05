# B24 出站检索词复检工单：改写面 query 安全复检（2026-12-05 计划定稿，用户四拍板全按建议）

wf-level: T1 -- 纯后端单域安全工单（agent/safety + 三个检索接线点），前端零改动、零 DDL、errors[] 非封闭枚举沿 B15 先例

## Context

输入安全 Layer 1（`safety_check` 主图首节点，B13）在改写**前**对原始 query 做词表+PII+grey 三层；但改写产物（LLM 生成）不经任何复检直接出站到搜索引擎：

- fast rewrite 子问题（2~3 条，`RewriteOutput` schema 约束）
- deep planner 子问题（经 `deep_research.py:616` `web_search` 闭包出站）
- deep_supplement 补搜查询（`deep_supplement.py:287` 检索面）

理论残余面：改写幻觉把 Layer 1 已脱敏内容"复原"、或把历史/记忆块内容带入 sub-query。本项目 LLM 工具实参面仅 query/url 两类（`registry.py:477-517`），url 已有 url_guard SSRF 全判据——**query 面补上这道即出站面闭环**。

已核实非缺口：kb_search 本地库查询不复检（用户裁决：召回优先 + 原始 query 已过 Layer 1 脱敏）；fast 模型零自由 tool-calling（固定管线）；兜底路径产物（rewrite 机制兜底 = 原 query 切分）已干净，复检无差别过一遍幂等零害。

## 用户裁决（2026-12-05，AskUserQuestion 四拍板全按建议）

1. **范围 = 全改写面**：fast rewrite 子问题 + deep planner 子问题 + deep_supplement 补搜查询；kb_search 查询不复检
2. **处置 = 单条丢弃留痕**：PII 命中 → sanitize 占位词后继续检索（与 Layer 1 PII 语义一致）；词表硬命中（danger/profanity/privacy/politics）→ 丢弃该条子问题 + errors[] 留痕，其余子问题继续（**不拒整轮**）；全部丢弃 → 落既有零源分流（SynthesisError 零源轮语义既有覆盖）
3. **开关缺省 enabled=true 部署即启用**（默认采纳项，沿 B15「缺子节回落种子」先例；与 B25 缺省 false 的不对称是有意为之——B24 只改出站检索词，不改用户可见产物）

## 方案总览

`spec.safety` 节内新增嵌套子节，**不新增 dataId**：

```json
"query_recheck": {"enabled": true}
```

### 1. 复检内核（新模块 `app/agent/safety/query_recheck.py`）

`recheck_queries(queries: list[str], config) -> RecheckResult(kept: list[str], dropped: int, sanitized: int)` 纯函数：逐条 `scan_lexicon` + `detect_pii`（与 Layer 1 同源同判据）；词表硬命中按 safety_check 同款类别优先级（danger > profanity > privacy > politics）判丢；PII 命中走 `sanitize` 占位词（与 `turn_service._sanitize_note` 同管道）。零 LLM 零网络，微秒级。复检**先于出站调用**（脏 query 不出站，自然不会有脏候选——先于 `filter_candidates` 的候选过滤）。

### 2. 接线三点（出站搜索引擎前）

| 面 | 位置 | 动作 |
|---|---|---|
| fast 扇出 | `web_search.py` queries 消费处（扇出前，2s 同源重试共用已复检 query） | kept 用于出站；丢弃条 errors[] 留痕 |
| deep web_search 闭包 | `deep_research.py:616` 入参 query（`resolve_tool_scope` 桩化判定**之后**——桩化路径不触真调用） | 命中同处置 |
| deep 补搜 | `deep_supplement.py:287` 检索面查询构造处 | 同处置 |

观测纪律：`errors[]` 追加 reason ∈ {`query_pii_sanitized`, `query_dropped`}（非封闭枚举，B15 先例判定留档沿用）；AgentLog 只记类别+计数，**零 query 原文**；不置 degraded。stage 事件若展示 queries 展示复检后值（实现期核对 api.md §7.4 是否展示，展示则契约注记一并钉）。

### 3. 配置面（三源同步 + parity 锁死）

`load_query_recheck_config(spec)` 挂 safety/config.py（与 safety.enabled 解耦沿 B15：enabled=false 只关输入安全链不打灭本机制）；缺子节回落 defaults.py 种子（=部署即启用）；子节畸形 → None+告警（fail-open 直通）。validator.py `QueryRecheckSpec`（enabled 严格 bool）；defaults.py / `scripts/nacos_init.py` 种子逐字一致（parity 测试强制）；新键名不得含 key/secret/token/password（validator 密钥嗅探）。

## 文件清单

**新增**：`app/agent/safety/query_recheck.py`、`test/unit/test_query_recheck.py`
**修改**：`app/agent/nodes/web_search.py`、`app/agent/nodes/deep_research.py`、`app/agent/nodes/deep_supplement.py`、`app/agent/safety/config.py`+`__init__.py`、`app/config_center/defaults.py`、`app/config_center/validator.py`、`scripts/nacos_init.py`、既有测试 `test_safety.py`/`test_config_center_validator.py`/`test_web_search*`/`test_deep_research.py` 补用例
**文档**：随契约先行批（见 B25 计划「契约先行批」节）：nacos-config.md（safety.query_recheck 子节）/ PRD.md（REQ-071 + A57）/ ARCHITECTURE.md（§6.4 增条 + §8 台账 B24 行）；api.md / frontend-api.md / data-model.md 预计零变更（errors[] 非封闭枚举留档判定）

## 测试计划（TDD 红绿）

- **test_query_recheck.py ~14 条**：PII sanitize 继续出站；词表四类别丢弃；PII+词表混合（词表压 PII）；空列表/全丢 → kept=[]；disabled 直通逐字节；缺子节回落启用；畸形子节 fail-open；AgentLog 零原文断言
- **接线点**：fast 扇出前复检（mock rewrite 产物注入脏 query，断言出站调用实参为脱敏值+丢弃不出站）；deep 闭包桩化路径不触复检、真调用路径触；supplement 同；零源分流语义回归
- **integration 1-2 条**：真 fast 图 + monkeypatch rewrite 产物 → 轮正常收束、errors[] 留痕形态
- **e2e 0 条**（确定性行为，无新 SSE 契约）

## 验证与发布

1. 门禁：`make test` + `make typecheck` exit 0（仓库根跑）；**security-auditor 必过**（安全敏感底线 2）+ code-reviewer（T1 收尾门禁）
2. 发布次序两序皆安全（B15 结论同款：新键旧代码 extra=allow 不读 / 新代码缺键回落种子）；推荐先码后 Nacos——代码上线即启用
3. Nacos 发布**禁 NACOS_INIT_FORCE**（B12 教训），走单键热更脚本四步带差异护栏（仿 hotswap_fast_synthesis.py）；凭据用户注入
4. 回滚门：`safety.query_recheck.enabled=false` 单键热更零重启，回落逐字节现状

## A57 验收（GWT，随契约批入 PRD）

1. Given enabled=true 且改写产物含一条带手机号子问题 When 扇出前复检 Then 该条以占位词脱敏文本出站、轮正常完成、errors[] 含 query_pii_sanitized
2. Given 产物含一条 danger 词表硬命中子问题 Then 该条不出站、其余子问题照常检索、errors[] 含 query_dropped、不置 degraded
3. Given 全部子问题被丢弃 Then 落既有零源分流收束
4. Given deep planner/supplement 产物出站 Then 同 GWT#1/#2 形态（web 闭包与补搜面对称覆盖）
5. Given kb_search 查询 Then 不复检（本地库召回优先）
6. Given enabled=false Then 零扫描零留痕（现状逐字节）

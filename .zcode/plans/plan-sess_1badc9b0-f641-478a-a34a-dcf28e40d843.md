wf-level: T1 -- 纯文档结构工程（AGENTS.md 联邦化重写+全仓建卡），零代码零契约变更

# AGENTS.md 分层联邦化：根级重写 + 全仓目录建卡

## Context

根 `AGENTS.md` 现 84 行 / ~101KB（约 3.3 万 token），每次会话全量加载。「当前阶段」进度叙事占 ~70% 且与 `docs/PROGRESS.md` 重复；领域规则（后端分层/前端约定/部署坑）混在根级，进入具体目录工作时上下文信噪比差。

目标：改为**分层联邦**——根级只留「项目总结 + 全局铁律 + 卡片导航索引」，每个（非排除）目录一张 AGENTS.md 管好自己那一层；子卡只写增量不复制全局。已确认决策：
- 排除面：临时/产物目录（logs、tmp、out、data、notebooks、resources、test-results、coverage、dist）+ 工具自带（node_modules、.venv、.langgraph_api、.mimosa、.zcode、缓存类）+ gitignore 排除目录（见 `.gitignore`）——一律不建卡
- 其余源码/配置/文档目录全覆盖；≤6 文件的微小目录用 8~15 行薄卡
- 旧进度叙事压缩成里程碑状态表，细节指向 `docs/PROGRESS.md`（不归档，信息本就在 PROGRESS）

## 设计规则（写进根级，作为后续维护依据）

1. **单卡职责**：本目录是什么（1~2 行）→ 目录地图（表格）→ 本目录硬规则（编号条目，只写增量）→ 改动流程/命令（如有）
2. **不复制**：全局铁律只在根级一份（安全/密钥、配置三分法、TDD+覆盖率门禁、契约冻结与冲突优先级、git 分工、命令从根跑、文档巡检）；子卡引用不重复
3. **冲突优先级**：根级「全局铁律」> 子卡 > 上级一般约定
4. **体量红线**：根级 ≤12KB；服务/工程总纲卡 ≤6KB；域卡 ≤3KB；薄卡 ≤1.5KB
5. **内容必须实证**：每张卡从真实代码/文件头 docstring 摘录约定（本仓大量「文件头即规范」），禁止通用样板话
6. **维护规则**（新增，写入根级+DEV）：新建目录必须同步建卡；每批交付巡检的盘点基线纳入「受影响目录的 AGENTS.md」

## 建卡清单（~75 张，按派单批次分组）

**W1 root+docs（6）**：`/AGENTS.md`（重写）、`docs/`、`docs/contract/`（契约纪律重点卡）、`docs/design/`、`docs/evals/`、`docs/research/`（后三张薄卡）。注：docs/* 本地不入库（gitignore 卡片在根级导航注明）

**W2 后端核心（15）**：`apps/search-api/`（服务总纲：分层铁律/依赖方向/版本锁定/langgraph.json）、`app/`（入口装配+子域索引）、`app/api/`、`api/v1/`、`api/internal/`、`app/schemas/`、`app/services/`（BaseService 范式/短事务）、`app/db/`、`db/models/`、`app/core/`、`core/logger/`、`core/middleware/`（注册表顺序）、`app/config_center/`（Nacos 降级阶梯/热更/密钥）、`app/exception/`（三步注册）、`migrations/`

**W3 后端 agent 域（14）**：`apps/`（薄）、`app/agent/`（图编排 ADR-012 总纲）、`agent/graphs/`、`agent/nodes/`、`agent/tools/`、`agent/tools/travel/`、`agent/safety/`、`agent/memory/`、`agent/prompts/`（三层解析/Nacos 键）、`agent/context/`、`agent/skills/`、`app/rag/`、`app/benchmarks/`（SQL 收口 mirror.py）、`app/crons/`、`app/utils/`（后四张薄卡）

**W4 前端（24）**：`frontend/`（工程总纲）、`frontend/public/`（薄）、`src/`（入口+全局约定）、`src/api/`（唯一出口 client.ts）、`src/components/`、`components/{answer,common,markdown,library,memory,search,threads,icons}/`（8 张，answer 中卡其余薄）、`src/views/`、`src/stores/`、`src/sse/`（L1~L15 指针）、`src/types/`（api.d.ts 冻结镜像+盲区纪律）、`src/router/`、`src/i18n/`、`src/mocks/`、`src/composables/`、`src/constants/`、`src/utils/`、`src/styles/`（后七张薄卡）

**W5 测试+部署+脚本（20）**：`apps/search-api/test/`（三层纪律）+`test/{unit,integration,e2e}/`（3 薄）、`frontend/test/`（四层）+`test/{unit,component,integration,e2e}/`（4 薄）、`frontend/probes/`（薄）、`deploy/`（compose 铁律/端口表/mount 坑）+`deploy/{es,litellm,minio,nacos,postgres,sandbox,searxng}/`（7 薄，坑知识下沉到这里）、`scripts/`、`scripts/eval/`、`scripts/infra_smoke/`（薄）

## 根级重写大纲（~12KB）

1. 项目一句话 + 技术栈一行
2. **卡片导航树**：每张卡「路径 — 一句话职责」全列（根级核心职责）
3. 里程碑状态表（M1~M7 各一行带注记状态 + 当前阶段 3~5 行）→ 细节指 `docs/PROGRESS.md`
4. 全局铁律（上文设计规则第 2 条清单 + 新维护规则）
5. 命令速查（Makefile 表压缩版，从仓库根跑）
6. 文档地图（压缩版；注明 docs/ 仅本地）

关键内容迁移映射：compose/mount/端口坑 → deploy 卡；模型映射/降级链 → config_center + litellm 卡；版本锁定 → search-api 卡；SSE 协议 → src/sse + api 卡（指契约）；图编排 → agent/graphs 卡；前端类型防线/盲区纪律 → src/types + src 卡；巡检协议 → docs 卡；配置三分法/测试门禁/git 分工 → 根级保留。

## 执行步骤

1. 执行 `wf declare T1 --reason "纯文档结构工程"` 后开工
2. **并行 5 个 doc-writer**（W1~W5，文件集互斥零冲突）：每个拿到模板+清单+调研种子要点+实证要求（先读目标目录文件头/Makefile 再写）
3. 主会话汇总后跑**完整性断言**：`find` 全部非排除目录对照清单，缺卡补建（主会话发现遗漏仍派单，不直改）
4. **code-reviewer 轻审**全量 diff：无密钥泄漏、无契约漂移（与 docs/contract 矛盾即打回）、相对链接可达、与根级无矛盾、体量红线
5. 审查修复轮后收尾

## 验证

- 完整性：find 断言清单内目录 100% 有卡、排除目录 0 张卡
- 体量：`wc -c` 抽查红线（根 ≤12KB / 总纲 ≤6KB / 域卡 ≤3KB / 薄卡 ≤1.5KB）
- 内容抽查 3~5 张卡对照真实代码（如 src/sse 卡的 L1~L15、core/middleware 卡的注册顺序）
- code-reviewer 通过（无 P0/P1）

## 巡检与收尾（DEV §10.1）

- `docs/PROGRESS.md` +1 行（本批交付记录）
- `docs/DEVELOPMENT-PROCESS.md` v1.29：新增「目录级 AGENTS.md 联邦与维护规则」小节（建卡义务/优先级/体量红线）
- README.md / PRD / ARCHITECTURE / 契约七件：判定零变更（AGENTS.md 是 agent 治理面，不属冻结契约；巡检留痕）
- 收尾记录：按协议落全局记忆一条（工程结构决策）
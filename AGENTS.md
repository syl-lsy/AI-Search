# AGENTS.md — ai-search 项目联邦根（全局铁律与卡片导航）

类 Perplexity 的自建 AI 搜索引擎：快速模式（多源搜索→≤3000 字带引用综合回答，P50 ≤30s）+ 深度模式（deepagents 子代理并行研究→分节带引用报告）+ 个人知识库融合 + travel 旅游规划子图。技术栈：FastAPI + LangGraph + PostgreSQL/pgvector 后端 / Vue3 + Vite + Pinia 前端 / Nacos + LiteLLM + Langfuse 基建。

> 联邦结构：根（本文件）= 项目总结 + 全局铁律 + 卡片导航；每目录一张 `AGENTS.md` 管本层增量，子卡只写增量、不复制全局铁律。冲突优先级：根级「全局铁律」> 子卡 > 上级一般约定。

## AGENTS.md 卡片导航

> 维护：含代码/配置/文档内容且职责独立的目录须建卡；纯叶子目录（迁移版本 versions/、测试夹具 fixtures/、提示词模板分域子目录、插件资源等）不建卡，由上级卡目录地图登记一行覆盖；排除面（logs/tmp/out/data/notebooks/resources/test-results/coverage/dist/node_modules/.venv 等运行时与工具目录）不建卡；`docs/*` 经用户裁决仅本地保留不入库（.gitignore）；docs/ 五卡与契约文件仅在本地工作树存在，新 clone 缺席属预期，契约权威以本地 docs/contract/ 为准。

- `docs/AGENTS.md` — 文档体系总卡（分类/巡检协议）（本地，不入库）
  - `docs/contract/AGENTS.md` — 契约纪律（七件冻结契约/升版/零漂移终检）（本地，不入库）
  - `docs/design/AGENTS.md` — 视觉基准薄卡（设计稿/tokens）（本地，不入库）
  - `docs/evals/AGENTS.md` — 评测归档薄卡（基线/报告）（本地，不入库）
  - `docs/research/AGENTS.md` — 调研溯源薄卡（报告/证据目录）（本地，不入库）
- `apps/AGENTS.md` — apps 域薄卡
  - `apps/search-api/AGENTS.md` — 后端服务总纲（分层/依赖/版本锁定）
    - `apps/search-api/app/AGENTS.md` — 入口装配与子域索引
      - `apps/search-api/app/api/AGENTS.md` — 路由层（只做路由/校验/注入）
        - `apps/search-api/app/api/v1/AGENTS.md` — 对外 REST+SSE 端点
        - `apps/search-api/app/api/internal/AGENTS.md` — 内部端点
      - `apps/search-api/app/schemas/AGENTS.md` — Pydantic DTO（≠ORM）
      - `apps/search-api/app/services/AGENTS.md` — 业务层（BaseService/事务边界）
      - `apps/search-api/app/db/AGENTS.md` — 数据库引擎与会话
        - `apps/search-api/app/db/models/AGENTS.md` — ORM 模型
      - `apps/search-api/app/core/AGENTS.md` — 配置/日志/中间件
        - `apps/search-api/app/core/logger/AGENTS.md` — loguru 日志体系
        - `apps/search-api/app/core/middleware/AGENTS.md` — 中间件注册表与顺序
      - `apps/search-api/app/config_center/AGENTS.md` — Nacos 配置中心/降级阶梯
      - `apps/search-api/app/exception/AGENTS.md` — 统一异常与错误码
      - `apps/search-api/app/agent/AGENTS.md` — Agent 图编排总纲（ADR-012）
        - `apps/search-api/app/agent/graphs/AGENTS.md` — 主图壳与模式子图
        - `apps/search-api/app/agent/nodes/AGENTS.md` — 图节点（纯函数五步闭环）
        - `apps/search-api/app/agent/tools/AGENTS.md` — 工具集合
          - `apps/search-api/app/agent/tools/travel/AGENTS.md` — travel 旅游工具族
        - `apps/search-api/app/agent/safety/AGENTS.md` — 内容侧安全护栏
        - `apps/search-api/app/agent/memory/AGENTS.md` — 记忆注入/抽取
        - `apps/search-api/app/agent/prompts/AGENTS.md` — 提示词解析与 Nacos 键
        - `apps/search-api/app/agent/context/AGENTS.md` — 上下文装配与压缩
        - `apps/search-api/app/agent/skills/AGENTS.md` — agent 技能定义
      - `apps/search-api/app/rag/AGENTS.md` — 知识库 RAG 管线
      - `apps/search-api/app/benchmarks/AGENTS.md` — 评测执行管线
      - `apps/search-api/app/crons/AGENTS.md` — 定时任务
      - `apps/search-api/app/utils/AGENTS.md` — 通用工具
    - `apps/search-api/migrations/AGENTS.md` — Alembic 迁移
    - `apps/search-api/test/AGENTS.md` — 后端三层测试纪律
      - `apps/search-api/test/unit/AGENTS.md` — 单元测试（全 mock 零网络）
      - `apps/search-api/test/integration/AGENTS.md` — 集成测试（真依赖 .env.test）
      - `apps/search-api/test/e2e/AGENTS.md` — 端到端测试（真服务真库）
- `frontend/AGENTS.md` — 前端工程总纲
  - `frontend/public/AGENTS.md` — 静态资源薄卡
  - `frontend/src/AGENTS.md` — 入口与全局约定
    - `frontend/src/api/AGENTS.md` — 请求唯一出口 client.ts
    - `frontend/src/components/AGENTS.md` — 组件库总览
      - `frontend/src/components/answer/AGENTS.md` — 答案页组件族
      - `frontend/src/components/common/AGENTS.md` — 通用组件薄卡
      - `frontend/src/components/markdown/AGENTS.md` — markdown 渲染薄卡
      - `frontend/src/components/library/AGENTS.md` — 知识库组件薄卡
      - `frontend/src/components/memory/AGENTS.md` — 记忆管理组件薄卡
      - `frontend/src/components/search/AGENTS.md` — 搜索输入组件薄卡
      - `frontend/src/components/threads/AGENTS.md` — 会话组件薄卡
      - `frontend/src/components/icons/AGENTS.md` — 图标 sprite 薄卡
    - `frontend/src/views/AGENTS.md` — 页面视图
    - `frontend/src/stores/AGENTS.md` — Pinia store 划分
    - `frontend/src/sse/AGENTS.md` — SSE 客户端生命周期
    - `frontend/src/types/AGENTS.md` — api.d.ts 冻结镜像+盲区纪律
    - `frontend/src/router/AGENTS.md` — 路由懒加载薄卡
    - `frontend/src/i18n/AGENTS.md` — 国际化薄卡
    - `frontend/src/mocks/AGENTS.md` — mock fixtures 薄卡
    - `frontend/src/composables/AGENTS.md` — 组合式函数薄卡
    - `frontend/src/constants/AGENTS.md` — 常量薄卡
    - `frontend/src/utils/AGENTS.md` — 工具函数薄卡
    - `frontend/src/styles/AGENTS.md` — 样式与 tokens 薄卡
  - `frontend/test/AGENTS.md` — 前端四层测试纪律
    - `frontend/test/unit/AGENTS.md` — 前端单元测试薄卡
    - `frontend/test/component/AGENTS.md` — 组件测试薄卡
    - `frontend/test/integration/AGENTS.md` — 联装测试薄卡
    - `frontend/test/e2e/AGENTS.md` — playwright e2e 薄卡
  - `frontend/probes/AGENTS.md` — 探针脚本薄卡
- `deploy/AGENTS.md` — 部署总纲（compose 铁律/端口表/mount 坑）
  - `deploy/es/AGENTS.md` — Elasticsearch 配置薄卡
  - `deploy/litellm/AGENTS.md` — LiteLLM 网关配置薄卡
  - `deploy/minio/AGENTS.md` — MinIO 配置薄卡
  - `deploy/nacos/AGENTS.md` — Nacos 配置薄卡
  - `deploy/postgres/AGENTS.md` — PostgreSQL 配置薄卡
  - `deploy/sandbox/AGENTS.md` — OpenSandbox 配置薄卡
  - `deploy/searxng/AGENTS.md` — SearXNG 配置薄卡
- `scripts/AGENTS.md` — 运维/开发脚本
  - `scripts/eval/AGENTS.md` — 评测脚本
  - `scripts/infra_smoke/AGENTS.md` — 基建 smoke 脚本

## 里程碑状态

| 里程碑 | 范围 | 状态 |
|---|---|---|
| M1 | 主图壳+fast 五节点+SSE+前端骨架 | ✅ 2026-11-13 带注记退出 |
| M2 | deep 子图（research/reflect/supplement/writer/导出/快照） | ✅ 2026-11-22 带注记退出 |
| M3 | 个人知识库（归一化/逐级切分/ES BM25/混合检索/Library/溯源下钻） | ✅ 2026-11-27 带注记退出 |
| M4 | 评测线（四套基线/线上评估器）+沙箱产物链+多模态 vision+HITL KB 审批门 | ✅ 2026-12-02 带注记退出 |
| M5 | 记忆短期通道+隐私分级门+性能达标 | ✅ 2026-12-07 带注记退出 |
| M6 | 记忆抽取管道（八步管线/控制面/编辑门控/MDQ-3） | ✅ 2026-12-12 带注记退出=MVP 形态闭环 |
| M7 | 对话内文件生成 | ✅ 2026-12-24 带注记退出=M1~M7 全部退出 |

当前阶段（~2026-12-31，分支 `feature/travel-agent`）：
- 记忆注入域修复包全交付（盘点型问答三点根治，ADR-025，2026-12-24；`docs/memory-inject-delivery-20261224.md`）
- travel 旅游规划子图进行中（批次 0~4 闭环——批次 4=四专家+统筹+conflict 引擎+writer 真件+域卡持久化，关闸态交付；`docs/travel-b4-delivery-20261231.md`）
- filegen 意图调优线收口（候选 v2 已合入仓库三源+无键资产，2027-01-01，A62② HEAD 红清偿；证据在 `docs/research/filegen-intent-tuning-20261231/`）
- 细节与在途挂账一律见 `docs/PROGRESS.md`。

## 全局铁律

1. **安全与密钥**：密钥只进 `.env`（Nacos 拒收疑似密钥字段）；外部内容进上下文一律 `<external_content>` 包裹 + 内容侧护栏（SSRF `url_guard` + 注入过滤，见 `apps/search-api/app/agent/safety/AGENTS.md`）；前端 markdown 过 DOMPurify、协议白名单 http/https；上传类型白名单 + 20MB 上限；全部 host 端口绑 127.0.0.1。
2. **配置三分法**：改了要重启 → `.env`；改了要不重启生效 → Nacos 五 dataId；敏感 → 永远 `.env`；代码常量仅纯逻辑值（枚举/纯前端阈值）。代码裸密钥/裸端口/裸提示词/裸模型名 = 违规。
3. **契约冻结**：`docs/contract/` 七件是字段/事件/表结构唯一权威，禁止私改；变更走增量 diff + 同步所有受影响方（含 `frontend/src/types/api.d.ts` 镜像）+ 升版本。冲突优先级：PRD 验收口径与契约 > ARCHITECTURE > DEVELOPMENT-PROCESS。
4. **TDD 全栈**：先写测试再实现（红→绿→重构）；AI 图节点一个一个闭环（写测试→实现→接图→Studio/Langfuse 观察→验收），禁止批量写节点；后端三层（unit 全 mock / integration 真依赖 `.env.test` / e2e 真服务）、前端四层；覆盖率双端 ≥80%（e2e 不计）；全量 `make test` + `make typecheck` 绿才算完成，不接受只跑增量。
5. **git 分工**：AI 不执行任何 git 写操作（commit/push/stash/branch），完成后停在工作区改动状态并报告清单；git 仅只读诊断。
6. **一切命令从仓库根跑**：`.env` 的 env_file 相对运行时 cwd 解析；compose 必须走 `make infra-*`（已封装 `--project-directory .`）。
7. **文档巡检**：每闭环一个环节（批次/工单）必盘点受影响文档 → 逐份判定更新或「无需更新」（留理由）→ 当批更完不留待办 → 留痕 `docs/PROGRESS.md`；巡检未做不算收尾完成；禁止机械 bump 版本号。细则见 `docs/AGENTS.md`。
8. **AGENTS.md 联邦维护**：含代码/配置/文档内容且职责独立的目录须建卡（纯叶子目录如 datasets/probes/judges/indexers/normalizers/handler、提示词模板分域子目录、插件资源等不建卡，由上级卡目录地图登记一行覆盖）；每批巡检的盘点基线纳入「受影响目录的 AGENTS.md」；体量红线：根 ≤12KB / 总纲 ≤6KB / 域卡 ≤3KB / 薄卡 ≤1.5KB，超红线即拆分或下沉。
9. **分层依赖方向**：`api/ → services/ → agent/ → config_center/`，agent 永不 import api；`core/` 横切；细节见 `apps/search-api/AGENTS.md`。

## 命令速查（均从仓库根跑）

| 类 | target（`make <target>`） |
|---|---|
| 基建 | `preflight` `infra-up` `infra-down` `infra-ps` `infra-logs` `smoke-infra` `nacos-init` |
| 开发 | `dev`(:8300) `dev-frontend`(:5173) `studio`(:2024) |
| 测试 | `test` `test-unit` `test-integration` `test-e2e` `test-frontend`（`-unit`/`-component`/`-integration`）`test-changed` |
| 检查 | `typecheck` `typecheck-backend` `build-frontend` `audit` `agents-drift` |
| 数据库 | `db-migrate` `db-current` `db-upgrade` `db-downgrade` `kb-es-backfill` |
| 评测 | `eval-sync` `eval-run` `eval-report` `eval-contam` `eval-judge-probe` `eval-probes` |

## 文档地图（版本号一律见各文件头）

| 文档 | 管什么 |
|---|---|
| `docs/PRD.md` | 做什么：REQ / 验收 / 里程碑 |
| `docs/ARCHITECTURE.md` | 怎么实现：拓扑 / ADR / 风险 |
| `docs/DEVELOPMENT-PROCESS.md` | 流程与门禁 |
| `docs/PROGRESS.md` | 进度活文档 |
| `docs/contract/` | 七件冻结契约 |
| `docs/design/` | 视觉基准（`tokens.css`） |
| `docs/research/` | 调研溯源 |

`docs/*` 仅本地保留不入库（`.gitignore`）。

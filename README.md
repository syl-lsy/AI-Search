# ai-search

类 Perplexity 的自建 AI 搜索引擎：快速模式（多源搜索 → ≤3000 字上限内带引用综合回答，篇幅按题型软引导，P50 ≤30s）+ 深度模式（deepagents 子代理并行研究 → 分节带引用报告），支持个人知识库融合（飞书导入/本地上传 → 知识库+网络并行检索，引用分【网络】/【知识库】徽标、切片可溯源下钻、知识库图片可检索出图〔灰度缺省关，翻键归用户〕），全程引用可溯源、成本可观测。

> 当前阶段（2026-12-24）：**M1~M6 六个里程碑全部退出（均带注记达成：M1/M2/M4/M5/M6 已定性确认——M4 经 2026-12-02、M5 经 2026-12-07、M6 经 2026-12-12 用户终局确认；M3 为判定提案，终局定性待用户确认）；M7（对话内文件生成）批次 2/3∥4/5 全交付、退出门判定 2026-12-24 完成——判定面 24 行（A61 九条/A62 七条/A63 八条）= FAIL 0 / 带注记 17 / PASS 7，「FAIL=0 才可退出」自动达成条件满足，退出判定提案=带注记达成（终局定性归用户确认=确认点③）**。M7 交付面（使用者视角）：对话里说「帮我生成一个 PDF/Word/Excel」→ 答案尾部出现生成文件区（生成中 spinner → 成功卡片/失败态可读原因，可下载，与产物区并存）· 意图判定与检索策略正交（明示请求才触发、误触发对照集 0/36 硬门 PASS）· 文件生成轮抑制追问（成功失败都不发 followups）· fast/deep 双图同链、白名单三源相交 fail-closed（pdf/docx/xlsx 一期 seed，类型通道通用化热更）、单文件 ≤8MB/每轮 ≤3 · 双灰度缺省关（`file_gen.fast_enabled`/`deep_enabled` 缺省 false+shadow=true=现状行为逐字节零变化）。判定要点：A62② 硬门按批次 5 对照集复判判定（46 题真 light 复跑误触发 0/36、批次 3 误判题 4/4 翻绿；**Nacos 运行态仍为旧教形=部署次序欠账，单键热更归用户**）· A61⑧ 独立性能口径=降级记录（PRD v1.60 钉值批明示——钉值维持、chat-standard 补测工单归用户，light 直调不可达实证在案）· 终审 19 条 P0/P1=2 已清偿（含 frontend-api v1.58 fileGenActive 判据契约钉正防 shadow 轮 followups 误杀）· 契约零未处置漂移（api v1.65/data-model v1.43/frontend-api v1.58/PRD v1.60）。判定留档 `docs/m7-exit-20261224.md`（对标 m5-exit/m6-exit 形态；性能报告 `docs/perf-sampling-m7.md`）。**归用户动作清单（U1~U7）**：①切 `SANDBOX_IMAGE=opensandbox-python-node-docs:1.2` → e2e 全链翻绿复验；②Nacos 发布（prompts 四键+spec `file_gen` 节）+`fast.rewrite` 单键热更（**禁 FORCE 全量重发**，先码后 prompts）；③灰度翻键 shadow→fast_enabled→deep_enabled → playwright 真跑+A62⑥ 剔除复测；④chat-standard 补测（A61⑧ 正式判定前置）；⑤真机活体走查「帮我生成一个 PDF」全链（三文档读回/中文渲染人工抽检/下载 sha256/沙箱会话取证）；⑥工作树提交（多批累积）；⑦字体权威供给通道——带注记 17 项挂退出档 §6 处置线不阻断不沉默。历史判定：M1 `docs/m1-exit-batch8.md` · M2 `docs/m2-exit-batch7-20261121.md` · M3 `docs/m3-exit-batch7-20261126.md` · M4 `docs/m4-exit-batch4-20261202.md`（性能 `docs/perf-sampling-m4.md`）· M5 `docs/m5-exit-20261206.md` · M6 `docs/m6-exit-batch7-20261210.md`。M4 交付面（使用者视角）：代码执行沙箱产物链（OpenSandbox :8801，deep 轮可生成图表等产物并在答案区面板查看/下载）· 评测回归管线与四套基线留档（Chinese-SimpleQA 90% / WebWalkerQA 中文子集 12% / BrowseComp-ZH 10% / DeepResearch Bench=深研成本基线）· 多模态附图提问（≤3 张内联图，图外前置转写后全链吃文字）· 后续提问建议（followups）转正为正式功能 · 飞书多空间自动同步 · KB 语料条件化 HITL 审批门全工单（`hitl.enabled`/`deep_enabled` 缺省 false=现状行为逐字节，翻键归用户）。M5/M6 记忆线交付面（使用者视角）：记忆双开关与显式「记住」指令写入 · 无痕模式（无痕轮零记忆读写、聊天记录照常保留）· 记忆管理页 /memory（列表/语义检索/编辑/冲突裁决/导出）· 后台自动整理任务可观测（触发方式/状态/每条变更理由/token 成本）· 答案区「已应用 N 条个人记忆」胶囊可展开溯源 · 隐私分级门（敏感信息显式指令硬拦，扩至全部写入路径）· 归档软失效防误删。需求 / 架构 / 契约 / 流程以 `docs/` 冻结文档为准（docs/ 仅本地保留不入库），进度实况见 `docs/PROGRESS.md`，工作区约束见 `AGENTS.md`。

## 快速开始

```bash
cp .env.example .env            # 配置见 .env.example；容器侧密钥由 gen_env 生成（见下），上游 API Key 自填
cp .env.test.example .env.test  # integration/e2e 测试凭证（不入库，缺凭证用例按需 skip）
uv sync                         # Python 依赖（uv workspace，Python 3.12）
pnpm install                    # 前端依赖（pnpm workspace；前端批次 7 已落位，make dev-frontend 前必跑）
```

## 前端（批次 7 已落位）

```bash
cp frontend/.env.example frontend/.env   # 可选：模板默认直连后端 http://127.0.0.1:8300（CORS 已放行 :5173 两个 origin）
make dev-frontend                        # Vite :5173（/api 代理 → http://127.0.0.1:8300）
```

- `frontend/.env` 的 `VITE_API_BASE_URL`：未设/留空 = 同源相对路径走 Vite dev proxy（推荐 dev 形态，无需 CORS）；直连 = 填后端 origin，改端口须同步后端 `CORS_ORIGINS`。仅 `VITE_` 前缀变量暴露给客户端（唯一读取处 `frontend/src/api/client.ts`）。
- 前端测试：`make test-frontend`（unit/integration/component 三层 + 80% 覆盖率门禁）；e2e（playwright，真服务）运行期间 `make dev` + `make dev-frontend` 双服务须在跑。**流式 e2e 已于批次 8 摘牌复跑全绿**（2026-11-13，四页主链路 + A13/A26/A27/A28 全过，判定截图见 `docs/design/e2e-batch8/`）——此前 skip 挂牌的根因是本机系统代理未对 127.0.0.1/localhost 加 bypass，非项目缺陷；本机若复现同症状，先查代理 bypass 再怀疑链路。

## S0 基础设施栈（批次 1 已闭环）

`deploy/docker-compose.yml`，12 个服务（含 searxng 备源与 elasticsearch 全文索引，见下方备源组件段）全部绑 127.0.0.1：

| 组件 | 宿主端口 | 说明 |
|---|---|---|
| postgres(pgvector) | 15432 | 三库 ai_search / langfuse / litellm（`deploy/postgres/init.sh`） |
| nacos v3.2.4 | 8081 / 8849 / 9849 | 控制台 http://127.0.0.1:8081/（无 /nacos 路径，ADR-013）/ HTTP OpenAPI / gRPC；五 dataId 配置中心 |
| minio | 9100 / 9101 | S3 API / 控制台 http://127.0.0.1:9101（三桶 + SA） |
| langfuse（web + worker + clickhouse） | 3100 | http://127.0.0.1:3100（LLM 观测与 M4 评测载体） |
| litellm | 4100 | 模型网关（DB 模式，九别名 + 定价 / fallback 链 / OTel） |
| redis | 16379 | 共享缓存（litellm `REDIS_DB=1` 索引隔离复用） |
| crawl4ai | 11235 | 自部署读取备胎（`url_reader_backup`，MCP `/mcp/sse`） |
| opensandbox | 8801 | 代码沙箱（M4 启用） |
| elasticsearch 8.4.1 | 19200 | KB BM25 全文索引（自建 jieba 镜像 `ai-search/elasticsearch-jieba:8.4.1`；M3 批次 4/B18 落地；**xpack basic auth 已开启**——.env `ES_USERNAME=elastic`/`ES_PASSWORD` 必填，缺则 compose 拒起；`make kb-es-backfill` 回填/重建/审计，`kb.es_enabled` 灰度开关） |

备源组件（批次 4 已落地）：SearXNG :18080（镜像锁 tag `2026.9.8-3fdc6d753`；`make infra-up` 起栈自启，需 .env `SEARXNG_SECRET`——该版本镜像对默认 secret_key 硬拒绝启动）；接入性验证 PASS（延迟 P50 1.32s / P95 3.02s，显著优于 AnySearch 实测 5.9~7.9s；上游引擎 CAPTCHA/限流残余风险与回退门 `searxng.enabled=false` 见 ARCHITECTURE §10 R12）。批次 5（2026-11-11）起标准 `make dev` 形态下链首**真装载**（`.env` 的 `SEARXNG_*` 经 `McpCredentialSettings` 生效——此前后端未声明三字段导致 `.env` 有值但 wrapper 装不上，降级链退化为 AnySearch 独担；缺口已修），且 Nacos 运行时 mcp.json 已发布 v1.18（六源含 searxng、anysearch 降为次级）。

### 起栈流程（顺序执行，全部从仓库根跑）

```bash
make preflight                            # 端口空闲前置检查（仅起栈前跑；起栈后跑必假阳性）
python3 scripts/infra_smoke/gen_env.py    # 生成 .env 容器侧密钥（自动回填 <GEN> 占位）
# 上游密钥人工填 .env 的 <secret> 占位（Tavily / BoCha / AnySearch、智谱 / 百炼等，脚本不代填）
make infra-up                             # 起栈（compose --project-directory . -f deploy/docker-compose.yml）
NACOS_INIT_USER=<管理员> NACOS_INIT_PASS=<密码> make nacos-init   # 五 dataId 初始化（覆写保护默认开，AI 不经手）
make smoke-infra                          # 八组件逐一 smoke（postgres/nacos/minio/langfuse/litellm/sandbox/crawl4ai/elasticsearch）
```

初始化细节（Nacos 鉴权与只读账号、dataId 顺序）见 `AGENTS.md`「S0 基建 UI 初始化 checklist」与 `docs/s0-batch1-handoff.md`。

> **升级既有部署（非首次起栈）的部署次序【B9 起硬前置】**：新代码的 prompts 校验会拒收 Nacos 上的旧版（v1.19 及更早）`ai_search.agent.prompts` 文本——dev 环境回落 L4 内置 v1.20 正文、代码部署即启用免检索直答（direct）；**production 环境 L4 回落触发 `_enforce_production_floor` 拒绝启动**。故生产升级须**先向 Nacos 发布含 v1.20 内容的 prompts（`NACOS_INIT_FORCE=1` + 管理员凭据）再部署代码**（反向无害：旧代码 + 新 prompts 忽略未知字段、行为不变）。机制与回退门见 `docs/contract/nacos-config.md` v1.21 §1/§8。

## 常用命令（make，一律从仓库根跑）

| 命令 | 作用 |
|---|---|
| `make dev` | 后端 uvicorn 热重载 :8300 |
| `make dev-frontend` | 前端 Vite :5173（批次 7 已落位；启动与环境变量说明见上方「前端」节） |
| `make studio` | LangGraph Studio 开发期图观测（langgraph dev :2024；`STUDIO_LANGFUSE=1` 门控下 run 落自托管 Langfuse 散点 trace〔无 session/thread 关联，仅调试观测〕；`LANGSMITH_TRACING=false` 显式导出——不上报 LangSmith；图调试流程见 `docs/DEVELOPMENT-PROCESS.md` §5.3） |
| `make test` | 质量门禁：后端 unit+integration + 前端三层，双端各 80% 覆盖率（e2e 不计） |
| `make test-unit` / `make test-integration` / `make test-e2e` | 后端分层单跑（读 `.env.test`，缺凭证用例按需 skip） |
| `make test-frontend` | 前端三层一次跑全（unit/integration/component，含 80% 覆盖率门禁） |
| `make test-frontend-unit` / `-integration` / `-component` | 前端分层单跑 |
| `make test-changed` | 按 git 变更跑关联测试（开发期快速回归，非 git 仓库明确报错） |
| `make kb-es-backfill` | KB ES 存量回填/重建/审计（M3 批次 4/B18；缺省 backfill 幂等；`ARGS="--mode rebuild"` 删索引重建、`ARGS="--mode audit"` 只读核对，`--purge-orphans` 清孤儿） |
| `make typecheck` | 前端 vue-tsc 全量静态检查 + 后端段（链式调 `typecheck-backend`） |
| `make typecheck-backend` | 后端正式门禁：pyright basic + ruff（B1 钉版 pyright==1.1.414 / ruff==0.17.4） |
| `make build-frontend` | 前端生产构建（vue-tsc + vite build → `frontend/dist/`；批次 9 安全审计 R2 生产 CSP 形态核对入口——产物 script 应全为 src 外链） |
| `make audit` | 依赖 CVE 机扫双通道（前端 `pnpm audit` 官方源 + 后端 pip-audit 环境审计；任一通道非零退出即整体 FAIL 不吞错——周期性手动门禁，首跑基线见 `docs/security-audit-m1-batch8.md` §五.4） |
| `make db-migrate message="…"` | 生成 alembic 迁移（autogenerate；产物人工核对契约 DDL） |
| `make db-upgrade` / `make db-downgrade version=-1` | 迁移升级 / 降级 |
| `make infra-up` / `infra-down` / `infra-ps` / `infra-logs` | S0 基建栈起停 / 状态 / 日志（停栈保留数据卷） |
| `make preflight` / `make smoke-infra` / `make nacos-init` | 起栈前置检查 / 七组件 smoke / 五 dataId 初始化 |

## 里程碑路线（M1/M2，状态见 `docs/PROGRESS.md`）

批次 0 工程骨架 ✅ → 批次 1 S0 基建+接入性验证 ✅ → 批次 2 B1 底座 ✅ → 批次 3 B2 线程轮次（桩主图）✅ → 批次 4 B3 主图壳+fast 五节点 ✅ → 批次 5 S2 SSE 联调 ✅ → 批次 6 后端综合验证 ✅ → 批次 7 前端 F1 ✅ → 批次 8 M1 综合测试与退出 ✅ → **M1（快速模式）已退出**（带注记达成，判定见 `docs/m1-exit-batch8.md`）→ 批次 9 M1 后专项（synthesis 提速+e2e 摘牌 / rerank 兜底语义归位 / CSP 对齐+依赖机扫通道）✅；M2 深度模式：批次 0 基线收口与版本护栏 ✅ → 批次 1 B4 底座 ✅ → 批次 2 planner+research ✅ → 批次 3 reflect+supplement+guards ✅ → 批次 4 writer/finalize/degraded_writer+导出链+deep 整图收口 ✅ → 批次 5 REQ-017 深度后追问+deep regenerate+deep SSE 联调 ✅ → 批次 6 前端 deep 交付 ✅（B12 recall 工单 ✅ / B13 输入安全 ✅ / B14 历史装配脱敏 ✅ / B15 安全护栏 ✅ 独立插队）→ **批次 7 M2 综合测试与退出 ✅ → M2（深度模式）已退出**（带注记达成，判定见 `docs/m2-exit-batch7-20261121.md`）；之后 M3 知识库（**已立项+第一阶段+第二阶段全闭环 2026-11-23**〔设计稿过审+基建验证，报告 `docs/research/m3-phase2-verification-20261122.md`〕；批次 1~6 ✅ 2026-11-23~26 → **批次 7 M3 综合测试与退出 ✅ 2026-11-27 → M3 已退出**（带注记达成——提案，判定见 `docs/m3-exit-batch7-20261126.md`））；M4 沙箱·评测·多模态：立项 ✅ → 批次 0 探针 ✅ → 批次 1 沙箱产物链 ✅ → 插队三工单（多空间同步/HITL 重选/decision 金标）✅ → 批次 2 评测回归 ✅ → 批次 3 多模态输入 ✅ → **批次 4 M4 综合测试与退出 ✅ 2026-12-02 → M4 已退出**（带注记达成——提案，判定见 `docs/m4-exit-batch4-20261202.md`）/ M5·M6 记忆（M5 已退出带注记达成 2026-12-07，判定 `docs/m5-exit-20261206.md`；M6 批次 5/6/7 全交付、退出门判定 2026-12-10 完成——★2026-12-12 用户终局确认带注记达成正式退出，判定 `docs/m6-exit-batch7-20261210.md`）/ **M7 对话内文件生成**（立项+批次 0 探针+批次 1 契约先行+确认点②钉正批 2026-12-23 → 批次 2 后端核心链路 B24 ✅ → 批次 3∥4 触发判定与抑制 REQ-076 ∥ 前端生成文件区 F7 ✅ 2026-12-24 → **批次 5 综合测试与退出判定 ✅ 2026-12-24**——判定面 24 行=FAIL 0/带注记 17/PASS 7，退出判定提案=带注记达成〔终局定性归用户确认〕，判定 `docs/m7-exit-20261224.md`、性能 `docs/perf-sampling-m7.md`）。

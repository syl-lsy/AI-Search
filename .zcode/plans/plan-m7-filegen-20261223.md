# M7 对话内文件生成——批次 2~5 实施计划（2026-12-23）

wf-level: T3 -- 文件生成实现批（fast/deep 双图+前后端+沙箱面；契约已落盘并经确认点②批准）
wf-gate: contract

## Context

用户在对话里说「帮我生成一个PDF文件」时，fast 图目前只会输出文字教程——没有文件产物通道。经完整 T3 管道（立项 `docs/m7-initiation-20261223.md` → 确认点① OQ-53~67 → UI 设计稿/契约批/批次 0 探针三线并行 → 确认点②+类型通用化修正 → 钉正批落盘（typecheck 0）→ designReview 过审），剩余实现为批次 2~5。执行载体：动态工作流（`/workflow 开始计划`），批次 2 为首个 run，批次 3∥4 经尾 hole 续接。

**冻结基线**：契约 PRD v1.59 / api v1.64 / data-model v1.42 / nacos-config v1.72 / frontend-api v1.57 / ARCHITECTURE v1.116 / api.d.ts v1.64 镜像；REQ-075~077 / A61~A63；OQ-53~74 全裁决；设计稿 `docs/design/07-file-gen.html` v1.1（D1~D13）过审；探针 `docs/research/m7-probe-filegen-20261223.md` PASS。

**核心裁决**：类型通用统一通道（有效白名单三源相交：`allowed_types` Nacos 热更 seed=[pdf,docx,xlsx] ∩ 类型注册表〔代码常量：扩展名→MIME+魔数〕∩ `guide_{kind}` 键在位，任缺即 `type_not_allowed`）；fast=synthesis 后独立 `file_gen` 节点（子图内条件边，主图零改动）、deep=planner 并列信号+报告完成后生成；存储=本机沙箱产物目录+FileResponse 直流（无 MinIO）；单文件 ≤8MB/每轮 ≤3/七值失败子因/不置 degraded/auto_retry 1；追问抑制按意图；`file_kind` 开放字符串 ≤32；灰度 shadow→fast→deep。

## 批次 2 —— 后端核心链路（B24）

1. **迁移 0025**：content_type varchar(64)→120（OQ-70）+ artifacts.turn_id FK NO ACTION→CASCADE（治 delete_thread 先删 turns 撞 FK 预存缺陷）+ 删线程沙箱目录 best-effort 清理（OQ-71）
2. **收集层**：新 `app/agent/tools/file_gen_collect.py`——类型注册表常量+白名单过滤+魔数嗅探+两段式 CJK 命名+上限对齐（复用 `_harvest`/`sanitize_artifact_basename`，code_exec.py:525/:255）
3. **登记参数化**：`register_code_artifacts`（code_exec.py:651，artifact_type 硬编码 :686）增参缺省不变
4. **fast file_gen 节点+图+State**：新 `fast_file_gen.py`（对标 deep_code_exec.py:214-338）；fast.py synthesis 出口条件边；FastState+MainState 同名投影键（test_stub_graphs.py 键锁同步）；节点名 file_gen 不触 never_mounts_code_exec 哨兵
5. **TurnRunner**：done_business 增可选 artifacts[]（:3785-3813）；asyncio.timeout reschedule（stage(file_gen,running)→+turn_extra_timeout_s）；followups 抑制机制（should_generate_followups :138 增意图条件）
6. **deep 接线**：PlannerOutput 增 needs_file_gen/file_kind（:131-159）；deep 图 file_gen 节点（报告完成后、失败不阻断沿 REQ-023）
7. **配置三源+prompts 接线**：defaults.py/nacos_init.py/validator.py 三源 file_gen 节九键+allowed_types（FileGenSpec 校验域 max_file_mb 1~8 超值回落告警）；prompts 四键 .txt+BUILTIN_PROMPT_FILES+双字面量三源 parity

并行线：prompt-engineer 蒸馏四键（script_writer+guide_pdf/docx/xlsx，配方=探针报告：Noto Sans SC TTF+canvas_basefontname 覆写）；镜像工程师 Dockerfile.python-node-docs 正式化 1.2 tag（库锁版 reportlab==5.2.0/python-docx==1.2.0/openpyxl==3.1.5+字体 sha256 钉版+pip 官方源）。

## 批次 3 —— 触发判定与抑制（REQ-076）

rewrite 双 schema（RewriteOutput/RewriteSlimOutput）双模板增字段+判定段；意图落痕 stage extra.file_gen_intent；fast 条件边接意图信号；deep guards 第四出口；followups 抑制接 intent 源；eval-engineer ≥30 题对照集（零误触发硬门 A62②）+ shadow 标定；e2e 第二实例范式（:18001 + NACOS_SERVER_ADDR=127.0.0.1:1）。

## 批次 4 —— 前端生成文件区（F7，可与批次 3 并行）

6 个语义色 token 收编 tokens.css（暗色 :root+浅色组补值）；guards.ts ARTIFACT_TYPES+file_gen+isArtifactBrief；turn.ts 三字段（fileGenState/generatedFiles/fileGenActive）+done/reconcile 双源（失败原因读 errors 非文案解析；5 处 TurnState 测试工厂同步）；artifact.ts markArtifactsLocally（门控翻转缺口治本，先翻转后刷新+tid 竞态保护）；ArtifactPanel 过滤 file_gen（rows/visible/计数）；TurnBlock 落位（:262 正文后 AnswerActions 前）+FollowupChips 互斥（!fileGenActive）+Timeline i18n；GeneratedFileZone 四态+通用兜底卡组件（专属=文字徽标+6 token，兜底=i-file+扩展名徽标中性 token；下载 href 按 DOWNLOAD_PATH_PATTERN 构造，等价 download_path 语义；不做 blob/createObjectURL）；i18n answer.fileGen* zh/en+failed.register_error；四层测试+fixture 四态样例。

## 批次 5 —— 综合测试与退出判定

全量门禁 → 双评审（code-reviewer+security-auditor 沙箱威胁面专项 R-h）→ performance-optimizer 独立口径钉值回填 PRD 5.1+P50 剔除复测（A62⑥）→ eval-engineer 对照集复跑 → 契约零漂移终检六件+镜像 → A61~A63 核销 → docs/m7-exit-*.md+perf-sampling-m7.md+PROGRESS/README 巡检 → 确认点③。

## 工作流拓扑

```
future A 提示词工程师（四键蒸馏）──┐
future B 镜像工程师（1.2 tag）────┤
future C 后端主实现（7 单元串行，  │
  单元⑦ join A）────────────────┘→ 批次 2 门禁（world.run: make test+typecheck，红→甄别回喂修复 ≤4 轮）
  → 双评审（代码评审员∥安全审计员）→ P0/P1 修复 ≤3 轮 → 交付巡检（docs/m7-b2-delivery-20261223.md+PROGRESS）
  → 尾 hole「批次3∥4启动决策」→ 批次 3∥4 → 批次 5 → 退出
```

## 归用户动作（不阻断开发）

Nacos 发布（prompts 四键+spec file_gen 节，禁 FORCE）；SANDBOX_IMAGE 切 1.2 tag；字体上游权威源获取（deploy/sandbox/fonts/，比对 sha256 d9505691…c6d1c7）；灰度翻键 shadow→fast_enabled→deep_enabled。

## 验证

批次 2/3：TDD 红绿留痕+world.run 门禁（make test/make typecheck）全绿；批次 4 加 make test-frontend；批次 5 全量门禁+真机活体验收（「帮我生成一个 PDF」全链走查）+A61~A63 逐条核销。每批交付说明落 docs/，评审 P2/P3 留档不沉默，工作树改动归用户提交。

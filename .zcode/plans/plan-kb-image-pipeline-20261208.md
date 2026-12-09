# 方案：KB 图片管线工单（飞书 image(27) 全链，T2 契约先行段）

- 状态：**方案草案，待用户裁决**（零代码改动、零冻结契约文档改动；本文全部「建议值」均未生效，契约增量以提案形式列于 §8，批准后由契约批落盘升版）
- 日期：2026-12-08
- 级别与路线：T2 跨域功能（后端摄取 + 检索 + SSE 事件 + 前端消费面）——architect 出契约与模型 → 前后端并行 → test-engineer → code-reviewer + security-auditor
- 路径简写：`app/` = `apps/search-api/app/`，`fe/` = `frontend/src/`
- 工单内 OQ 命名空间 `img-OQ-NN`（沿 hitl-OQ 先例，不占 PRD OQ 号；落 PRD 时取届时下一空号）

**证据口径**：标 `文件:行` 的均为本次实际读过；标「未读/未核实」的是我没打开、实施前须复核的点。性能与数据量数字凡未标注来源的都是**待测估算**，不是实测值。

---

## 0. 结论先行

1. **主会话给的两条现状前提需要纠正，它们直接改变 A、B 的候选集：**
   - **M4 产物链并不存在「沙箱↔MinIO 机械」。** 实装形态是：沙箱 `deny-all` 出网（`app/agent/tools/code_exec.py:341-348`）→ 后端经 SDK `read_bytes` 收割 → 写**本机目录** `./data/sandbox`（`code_exec.py:570-573`）→ 下载端点是 200 FileResponse 读本机文件（`app/services/artifact_service.py:247-282`）。M4 交付说明自己钉过「本机映射目录为事实源——原直传 MinIO 表述作废」（`docs/m4-b1-delivery-20261130.md:41`，OQ-38）。全仓唯一在用的 presign 先例是快照查看（10 分钟，`artifact_service.py:321-327`）。**所以 B 没有「复用」选项，只有新通道。**
   - **「图片子管线四点契约 2026-11-23 已批」在盘上找不到落点。** 对 `docs/` 全量 grep `VLM|图片子管线|image_chunk|kb_images|parent_node_id` 零命中（ARCHITECTURE / PRD / data-model / api 均无）。四点我只当作**用户已口头裁决的事实**接受，但它们没有任何冻结文本可引用——须随本工单契约批**首次落盘**（img-OQ-13）。
2. **沙箱出网策略是整条链的硬前置。** 现有沙箱创建恒带 `NetworkPolicy(default_action="deny", egress=None)`（评审 F4【high】修复，因活体实证无策略时沙箱可直达宿主全栈）。图片管线要求沙箱对外通信，必须开**带放行规则的**出网策略——这与 F4 的方向相反，是本工单最大的安全面，不是实现细节（§3.A/§3.B、§9）。
3. **A/B 推荐同一套解读下的「中继形态」：沙箱是下载与上传动作的发起方和全部字节的落地点/解析方，后端只做凭证代理 + 流式中继（零落盘、零解码），凭证零入沙箱。** 但这一形态下，沙箱发出的 TCP 连接对端是后端而不是飞书/MinIO——**它是否满足用户「下载与上传必须在 OpenSandbox 内执行」的字面义，我不能替用户认定**，列为 img-OQ-01（最高优先裁决点），并给出严格字面形态作对照包（§3.A 表后「两个满足形态」）。
4. **C 推荐后端图片代理端点（200 流式）而非 presigned URL**，理由是契约事实而非偏好：`images` 事件 payload 落 `turn_events` 且 §2.5 `images[]` 由其重建（api.md v1.24 注），回看/重放/导出要求 URL **长期稳定**，10 分钟 presign 在结构上不满足。
5. **D 推荐「caption 作为常规 chunk 进检索池」**：零新检索通道、零新节点，kb_search/融合/rerank/供给底线/字面腿全部自动生效；答案出图走既有 `images` 事件加可选键 `origin:"kb"`，web 语义零破坏、发射点仍唯一（`fuse_rerank.py:574`）、「轮内至多一次」不变量不变。
6. **E 三段独立灰度键，缺省全 false = 逐字节现状**：`kb.image.enabled`（摄取）/ `text_enabled`（文本化与 caption chunk）/ `answer_enabled`（答案出图）。另有一条容易被忽略的 G3 约束：**图片状态必须排除在 `document_content_hash` 清单之外**，否则回填结果会扰动同步 diff 判定（`import_worker.py:1556-1559` 已记录过同类死循环）。
7. **一个隔离面上的坑，方案已在设计内闭合**：OQ-32 维持「PaddleOCR 进程内」意味着后端进程要解码不可信图片字节——这会把沙箱隔离在最后一步打穿。解法不是推翻 OQ-32，而是让沙箱**先做解码校验 + 重编码净化**，后端 OCR/VLM 永远只吃净化件（§3.F、img-OQ-03/09）。

---

## 1. 背景与用户裁决

### 1.1 已定裁决（方案硬约束）

| # | 裁决 | 对方案的约束 |
|---|---|---|
| U1 | 2026-12-08：KB 静态资源一律落 MinIO；**下载与上传必须在 OpenSandbox 隔离环境内执行**；用户听取「后端直连下载更简」后明确否决 | 不设「后端直连」为主路径；关闭态不是「后端直连」而是「不下载」（=今天的占位符行为） |
| U2 | 范围：本批 = 飞书图片全链；本地文件（docx/pdf/md）内嵌图片提取挂下一批 | `feishu_mapper.py:687` 的 image(27) 是唯一入口；`markdown_mapper.py:365` 的 markdown.image 仅留分期注 |
| U3 | 解析位置默认维持 M3 OQ-32（PaddleOCR 本地 CPU 进程内；VLM=GLM 视觉走 API 网关） | 列 img-OQ-03 供确认点②复核，方案按「维持」设计 |
| U4 | 图片子管线四点（2026-11-23 口头批）：GLM-5.3-flash 视觉模型 / VLM 兼分类 / `parent_node_id` 父子引用 / VLM 兜底 | 盘上零落点（§0.1）；按已裁决事实设计，随契约批首次落盘 |
| U5 | 契约冻结纪律：本段不改 `docs/contract/*`；增量以 delta 提案入本方案 | §8 |

### 1.2 目标

- G1：飞书文档内的图片被取回、落 MinIO、可被文本检索命中、可在答案中展示
- G2：不可信图片字节的下载、解码、校验、规范化全部发生在沙箱；主凭证不出后端
- G3：三个灰度键缺省 false 时，IR / ir.json / `parse_meta` / `kb_chunks` / ES 索引 / SSE 事件面**逐字节等于今天**
- G4：任一环节失败都不使文档 failed、不使轮次 degraded

### 1.3 全链一览（建议形态，P-中继）

```mermaid
sequenceDiagram
    participant W as import_worker
    participant DB as PostgreSQL
    participant S as OpenSandbox(每文档一个)
    participant R as 后端中继端点 /internal/kb-image
    participant F as 飞书 API
    participant M as MinIO
    participant T as image_text(OCR/VLM)

    W->>DB: 建 kb_images 行(status=pending, 票据哈希, TTL)
    W->>S: 创建沙箱(出网仅放行中继端点) + 写入固定脚本 + 任务清单
    loop 每张图
        S->>R: GET /{ticket}/raw
        R->>F: medias/{token}/download (后端持 tenant token)
        F-->>R: 字节流
        R-->>S: 字节流(计数上限, 零落盘)
        S->>S: 魔数嗅探→解码校验→重编码净化→尺寸/sha256
        S->>R: PUT /{ticket}/content (规范化件)
        R->>M: 流式 put_object
    end
    S-->>W: stdout=清单 JSON(零凭证)
    W->>DB: 回填 IR meta(placeholder=false) + parse_meta 计数
    W->>M: ir.json
    Note over W,T: 文档行建成→流水线 chunking 段
    W->>M: 读净化件字节(不解码)
    W->>T: PaddleOCR(进程内) → 空则 VLM(base64 data URL)
    W->>DB: caption chunk(meta.image_id)
```

---

## 2. 现状点位映射

### 2.1 摄取侧

| 点位 | 现状 | 证据 |
|---|---|---|
| image(27) 映射 | IR 占位节点：`{raw_type:"feishu.image", placeholder:true, image_token}`；注释写「素材下载入 MinIO 后 worker 回填 meta.minio_key」 | `app/rag/feishu_mapper.py:687-702` |
| 落桶通道 | `store_image_material` / `image_material_object_key` 已写好，键 `kb/{user}/{doc}/img/{block_id}.{ext}`，ext 白名单六值，block_id 字母数字白名单；**生产零调用**（docstring 自挂「评审 P3 接线挂账」） | `app/rag/feishu_client.py:744-800` |
| 素材下载 | `drive.v1.media.download`，SDK 整读进 bytes（`_read_download_stream`，带 max_bytes）——**非流式** | `feishu_client.py:701-713` |
| 回填先例 | `backfill_sheet_placeholders`：装配后、切分前同步回填；幂等=非 placeholder 跳过；失败保留占位不算文档失败；结果进 `parse_meta.feishu.sheet_backfill` | `app/rag/import_worker.py:423-478`、`:1578-1582`、`:1632-1634` |
| 同步 diff 风险 | `_build_docx_tree` docstring：重拉侧缺回填段则含 sheet 块文档两侧 hash 恒异 → 每轮同步恒判「变更」级联重导死循环 | `import_worker.py:1550-1559` |
| 调度原语 | `TokenBucket` 已有（飞书限流） | `import_worker.py:481` |
| 桶与写入 | `bucket_kb`=`ai-search-kb`；`put_kb_object`（`asyncio.to_thread` + 建桶幂等） | `app/rag/storage.py:105-121`、`:178-197`；`core/config.py:146` |

### 2.2 沙箱侧（M4 批次 1）

| 点位 | 现状 | 证据 |
|---|---|---|
| 生命周期 | 每次执行一沙箱，create→写脚本→跑→收割→destroy（finally 恒销毁） | `code_exec.py:420-521` |
| **出网** | `NetworkPolicy(default_action="deny", egress=None)`，无放行规则全拒 | `code_exec.py:322-355` |
| server 配置 | `network_mode="bridge"`；`[egress]` 代理镜像 `opensandbox/egress:release-1.1.0`；drop caps / no_new_privileges / pids_limit 三项纪律不得移除 | `deploy/sandbox/opensandbox_config.toml:25-53` |
| 产物事实源 | 本机目录，非 MinIO（见 §0.1） | `code_exec.py:570-573` |
| 连接总闸 | `.env SANDBOX_ENABLED` + `SANDBOX_IMAGE` + API key（SecretStr） | `core/config.py:215-236` |

**未核实**：opensandbox 1.1.1 `NetworkPolicy.egress` 放行规则的确切 schema（我没找到本地 site-packages 副本）——批 0 探针第一项。

### 2.3 检索与答案侧

| 点位 | 现状 | 证据 |
|---|---|---|
| KB 候选投影 | `_candidate_from_row` 十一键，无任何图片字段 | `app/agent/nodes/kb_search.py:69-86` |
| kb_chunks.meta | 七键契约 `{node_id, heading_path, loc, references, raw_type, char_start, char_end}` | data-model §1.8（任务给定，本次未逐字复读） |
| 唯一发图点 | `fuse_rerank` 尾部 `select_images(fused, images_raw)`，`IMAGES_MAX_COUNT=3`；条目 `url` 恒在、`source_url/title/width/height` 可省 | `fuse_rerank.py:93`、`:351`、`:372-387`、`:574` |
| images 落库 | 事件入 turn_events 落库子集，§2.5 `images[]` 由其重建 | api.md v1.24 注（grep 命中） |
| 前端镜像 | `SseImagesEvent { images: TurnImageItem[] }` | `fe/types/api.d.ts:1136-1139` |
| 图片 URL 护栏 | B15 url_guard 消费面含「fuse_rerank 图片 url/source_url 收口」 | nacos-config §3 v1.37 |
| 模型/prompt | `model.mapping.vision`=chat-multimodal-glm（M4 批次 3）；`vision` 节五键；`chat-multimodal-glm` low 档运行态网关未装载（AGENTS.md 记录） | nacos-config §3 `vision` 节 |

### 2.4 契约版本基线（本次实读）

| 文档 | 任务给定 | 实读 | 说明 |
|---|---|---|---|
| api.md | v1.56 | v1.56 | 一致 |
| data-model.md | v1.33 | v1.33 | 一致 |
| nacos-config.md | v1.62 | v1.62 | 一致 |
| **frontend-api.md** | v1.51 | **v1.52** | **不一致**——文件版本行为 v1.52（M6 批次 5 前端消费面登记，2026-12-07）。本方案按 **v1.52 → v1.53** 顺延；请主会话核对 |
| ARCHITECTURE.md | v1.105 | v1.105 | 一致；ADR 最大号 021、风险最大号 R49 |
| PRD.md | v1.50 | 未读版本行 | REQ 最大号 071、A 最大号 A57、OQ-51 待表态 |
| 迁移链 | — | 尾号 0021（`0020_kb_rerank_score` / `0021_kb_literal_trgm`） | 建议号 **0022**，实施时以 `alembic heads` 为准 |

---

## 3. 架构决策 A~F

> **统一解读原则（供 img-OQ-01 裁决）**：我把「下载/上传在沙箱内执行」拆成三个可分别验证的性质——
> **(a) 动作发起方**：HTTP 请求由沙箱内进程发出；**(b) 字节处置**：落盘、解码、校验、规范化只在沙箱；**(c) 连接对端**：TCP 直连飞书/MinIO。
> 「严格字面」= a+b+c；「隔离实质」= a+b。c 与「主凭证不出后端」在飞书侧**不可兼得**（见 A），在 MinIO 侧可借 STS 兼得（见 B）。

### A. 沙箱内下载的凭证通道

背景事实：飞书素材下载需要在请求头携带 `tenant_access_token`——**应用级、全局作用域、有效期约 2 小时、无法收窄到单文档单素材**（后者为飞书平台特性，批 0 复核）。我未找到飞书为 docx 图片素材提供免 token 预签名下载 URL 的证据；若批 0 探针证实存在，候选 A3 升为最优。

| 候选 | 形态 | 凭证是否入沙箱 | 作用域/时效 | 安全评估 |
|---|---|---|---|---|
| **A1 凭证换取** | 沙箱脚本持任务票据调后端 `…/lease` 换取 `{feishu_base, tenant_access_token}`，再**直连飞书**下载 | **是** | 入沙箱的是应用级 token（≈2h，全应用可读范围）；票据本身单次、短时效，但换出的凭证不继承这些限制 | 最坏情形明确：沙箱内图片解码器被利用 → 攻击代码拿到全局 token → 可读该飞书应用可访问的**全部**文档。出网放行还得对飞书域开 443 |
| **A2 中继（推荐）** | 沙箱脚本持票据 `GET /internal/kb-image/{ticket}/raw`；后端校验票据后以自有 token 请求飞书，**流式**转发字节给沙箱；零落盘、零解码 | **否** | 票据单次、TTL=沙箱生命周期+裕量、绑定单一 `(user, doc, image)` 行；目标 URL **只从 DB 行 + settings 构造，永不取自请求** | 解码器被利用后攻击者手里只有一张已用/将过期的票据，能拿到的只是它本就该拿的那张图。后端是字节**过道**而非**落点**。代价：不满足性质 c |
| **A3 飞书预签名/临时 URL** | 后端换取一次性临时下载 URL 交给沙箱，沙箱直连 | 否 | 由飞书决定 | 理论最优（a+b+c 全满足且凭证不入沙箱），但**存在性未证实**——批 0 探针项 P0-3，证伪则除名 |

**推荐 A2**，理由按权重排序：
1. 它把「凭证不出后端」做成了**结构性保证**而不是靠沙箱不出事来保证的**概率性保证**。用户要沙箱隔离的动机正是「假设不可信字节会打穿解析方」；A1 在这个假设成立时恰好交出最贵的东西。
2. 出网放行面最小：沙箱只需可达后端中继端点一个 host:port，不需要对飞书域开放。
3. A1 的残余风险无法用工程手段收窄（token 作用域是飞书定的），A2 的代价只是「连接对端是后端」，可以交给用户裁决。

**不推荐 A1 作为缺省**；若用户坚持严格字面且 A3 证伪，A1 是唯一路径，此时必须接受并书面记录「沙箱逃逸 = 飞书应用级凭证泄露」这一风险，且建议配套：每文档专用短寿命沙箱、脚本固定不可由模型生成、token 不落 env 而经 stdin 传入、沙箱销毁即轮换不了 token 的事实如实写明（飞书 tenant token 无法主动吊销——批 0 复核）。

**票据设计（A2/B2 共用）**：
- 32 字节随机，DB 只存 `sha256(ticket)`；校验用恒定时间比较
- 绑定 `kb_images` 行；**状态机约束用途**：`GET …/raw` 仅 `status=pending` 可用一次 → 翻 `fetched`；`PUT …/content` 仅 `status=fetched` 可用一次 → 翻 `stored`（行锁 + compare-and-set，防重放与乱序）
- TTL = `sandbox_timeout_s + 60s`（代码常量公式，非 Nacos 键）；过期/已用一律 404（不区分原因，不泄漏状态）
- 中继端点挂 `/internal/` 前缀：`/api/` 成功信封中间件不包裹（`core/middleware/response.py` 逃逸面同款考虑）；**票据是唯一鉴权因子**，端点无用户会话——与既有「审批端点无认证」同属公网前阻断项，须登记「反代层禁公网暴露 `/internal/`」
- 字节上限：中继边转发边计数，超过 `max_image_mb + 1MB` 即中断连接
- 日志：只记 `image_id` / 字节数 / 异常类名；**票据、token、含票据的 URL 一律不入日志**

### B. 沙箱→MinIO 上传通道

先回答任务书的问题：**「后端 harvest 落 MinIO」不满足字面义**。M4 的 harvest 是后端把字节整读进自己内存再写本机盘（`code_exec.py:570-573`），MinIO 的 PUT 完全由后端发出——性质 a、b、c 全不占，它就是用户否决的「后端直连」换了个说法。本方案不把它列为候选。

| 候选 | 形态 | 满足性质 | 需要的新机械 | 评估 |
|---|---|---|---|---|
| **B1 沙箱直写 + STS** | 沙箱持票据换取 MinIO STS 短时凭证，自己 `PUT` 到指定对象键 | a+b+c（严格） | MinIO 专用子账号 + `AssumeRole` 内联会话策略（限定单对象键或单文档前缀）；新 `.env` 两键（STS 账号 AK/SK）；沙箱出网放行 MinIO `host:9100` | 凭证入沙箱但**可收窄到单对象**、TTL 分钟级——泄露的影响面是「覆盖/读取一张图」。合规性最好；依赖 STS 可用性（批 0 探针 P0-2），且 compose 里 MinIO 的凭据形态（root 还是子账号）我没读 |
| **B2 中继上传（推荐，与 A2 成套）** | 沙箱 `PUT /internal/kb-image/{ticket}/content`，后端边收边 `put_object`（已知长度流式上传）到 MinIO | a+b（隔离实质） | 无新凭据；复用 A 的出网放行；新增流式上传路径 | 后端字节过道、不落盘不解码。与 A2 同一套解读、同一组端点、同一条出网规则——系统里只有**一种**「沙箱如何与外界交换字节」的形态，认知与审计成本低 |
| **B3 混合：A2 下载 + B1 上传** | 下载走中继（token 不可收窄），上传走 STS（可收窄） | 上传严格、下载实质 | 两套机械都要建；出网放行两个对端 | 安全属性最好——「不可收窄的凭证不进沙箱，可收窄的凭证进沙箱」原则很干净；但工程量约等于 A2+B1 之和，收益只在上传一侧的字面合规 |

**推荐 B2**（即整体包 P-中继），理由：
- 若 img-OQ-01 用户接受「隔离实质」解读，P-中继是工程量与攻击面都最小的，且与 A2 天然成套。
- 若用户要求上传严格字面，**升级路径是 B3 而不是推倒重来**：A2 中继下载原样保留，只把 `PUT …/content` 的后端实现换成「签发 STS 凭证」并在沙箱脚本里加一段直传。因此本方案把 B2 设计成可被 B1 替换的接缝（上传器接口 `ImageUploader`，中继实现与 STS 实现各一）。
- B1 独立做全套没有意义——下载侧仍然只能中继（除非 A3 成立）。

**对用户裁决字面义的如实声明**：在 B2 下，MinIO 收到的 PUT 由后端进程发出。后端在此过程中对字节做的全部操作是：读前 16 字节比对魔数、累计字节数、透传。**如果用户对「上传」的要求是「PUT 必须由沙箱发出」，B2 不满足，须选 B3**——这一点我不会用「实质等价」来替代用户判断。

### C. 答案侧供图 URL

| 候选 | 形态 | 稳定性 | 鉴权/越权 | 缓存 | 评估 |
|---|---|---|---|---|---|
| **C1 presigned URL** | 下发 MinIO 预签名 GET（快照先例 10 分钟） | **不稳定**——落 turn_events 后回看必过期；`<img>` 无法在 403 时换头重签 | URL 即凭证；任何拿到历史事件的人在其有效期内可读 | 浏览器默认缓存 | 结构性不满足「images 落库重建」契约。若要做需额外「过期刷新端点」+ 事件里存对象键而非 URL → 实际上就变成了 C2 |
| **C2 后端代理端点（推荐）** | `GET /api/v1/kb/images/{image_id}` → 归属校验 → 从 MinIO 流式回给浏览器 200 | 稳定相对路径，落库/重放/导出/回看全部一致 | 走 `get_current_user` + `kb_images.user_id` 归属；越权与不存在同码 404001（`get_turn_detail` / `open_download` 同口径） | `ETag=sha256` + `Cache-Control: private, max-age=86400, immutable`（`image_id` 每次导入新生成，内容不变性成立） | 沿 §5.3「302 预签名或 200 流式择一、项目落 200」先例；多一跳后端但图片是小对象、个人部署量级无压力（待测） |
| **C3 302 → presign** | 端点每次鉴权后 302 到新鲜 presign | 稳定 | 鉴权在端点；但 presign 落地后仍是 bearer | 302 不缓存 | 浏览器须能直连 MinIO `:9100`（当前绑 127.0.0.1，个人部署可行；CSP `img-src` 已含 http:/https:）；MinIO 地址暴露给浏览器。比 C2 多一个外部可达性依赖，收益只是省一跳 |

**推荐 C2**。补充约束：
- 响应头固定：`Content-Type` 取自 `kb_images.content_type`（六值白名单，**不取自 MinIO 对象元数据**）、`X-Content-Type-Options: nosniff`；路由层自设 `request.state.is_stream=True` 逃逸成功信封（`artifacts.py:55` 同款）
- `image_id` 是 uuid，对象键由服务端从行读取——**请求中不存在任何用户可控的路径/键片段**，路径穿越面为零
- **原始图与净化件哪个给浏览器看**：见 F 与 img-OQ-09
- 图片代理失败不影响轮次：前端按「图片加载失败」降级渲染占位，不触 toast、不触 reconcile

### D. 图片 chunk 检索形态与答案出图

**D-1 检索形态**

| 候选 | 形态 | 改动面 | 评估 |
|---|---|---|---|
| **D1 caption 作为常规 chunk（推荐）** | 图片节点产出一个 `kb_chunks` 行：`content` = caption（+OCR 文本），`heading_path` 继承最近标题，`meta` 加可选第八键 `image_id` | chunker 发射 + ES/向量索引**零改动**（普通行）；kb_search / RRF / rerank / `supply_floor` / `literal_vet` / 字面腿全部自动生效 | 图片文本与正文在同一相关性尺度上竞争，由 rerank 统一裁决；caption 是 VLM 生成的不可信文本，走**既有** KB 上下文安全接线（`<external_content>` 包裹 + injection 过滤）零新增面 |
| **D2 独立图片通道** | 单独的图片索引 + 单独的召回 + 单独的融合入口 | 新检索函数、新融合逻辑、新灰度键、新测试面；与三道相关性防线（ADR-021）全都要重新对接 | 无证据表明图片需要不同的检索算法；本质是把同一份 caption 放进另一个池子，只增加维护面 |

**推荐 D1**。图片本体信息（对象键、尺寸、sha256）不进 `meta`，放 `kb_images` 表，`meta.image_id` 只是外链——保持 `kb_chunks.meta` 瘦且七键契约只做**可选键增量**。

**父子引用（U4 第三点的落法，语义待确认 img-OQ-11）**：`kb_images.parent_node_id` = 图片块在 IR 树中的父块节点 id。它服务两件事：①caption chunk 的 `node_id` 是图片节点自身，`parent_node_id` 让命中图片时能定位上下文；②答案出图的第二条触发路径（下）。

**D-2 命中后进答案的通道**

| 候选 | 形态 | 对既有契约的影响 | 评估 |
|---|---|---|---|
| **D-a 扩展既有 `images` 事件（推荐）** | `select_images` 的输入多一类描述符：来自 KB 候选的 `image` 描述符；条目加可选键 `origin:"kb"`（**缺省省略=web，既有消费方零感知**）+ `ref_no`（指向该 KB 来源卡的编号） | 事件类型零新增；发射点仍唯一（`fuse_rerank.py:574`）；「轮内至多一次」「≤3 张」「无图不发」三条不变量原样 | web 与 KB 图在同一列表里竞争 3 个名额。排序规则需钉：建议 **KB 图优先于 web 次级池**（KB 图是用户自己的语料、相关性经 rerank 背书；web 池本就是殿后补位，`fuse_rerank.py:382`），但 web 主序图（来自 fused 候选的）与 KB 图同按 fused 序 |
| **D-b 仅来源卡下钻** | 不动 SSE；KbChunkDrilldown 弹层里展示图片 | SSE 零变更 | 保守，但「答案出图」的产品诉求（任务书原文）落空——用户要看见图，而不是先点开来源卡 |
| **D-c 答案 markdown 内嵌** | synthesis 提示词让模型输出 `![](...)` | 动 synthesis 提示词、动 `[n]` 引用一致性校验、DOMPurify 图片协议白名单、3000 字上限计入方式 | 模型可能编造/漏写图片引用，图片是否出现变成非确定的；与「下游不信任模型输出」纪律相悖。否决，留档 |

**推荐 D-a + D-b**：SSE 事件承载出图；下钻弹层对图片 chunk 同步展示原图（否则溯源下钻看到一行 caption 文本却看不到图，体验断裂）。

**出图触发路径（img-OQ-04）**：
- 路径 ①：图片 chunk **自身**命中并进入 fused → 出图（确定要做）
- 路径 ②：图片的**父节点/邻近文本 chunk** 命中，图片 chunk 自身未命中 → 是否带出该图片？对「图表 + 一段解释文字」这种最常见的文档结构，只做 ① 会系统性漏图（解释文字被命中、图表的 caption 没被命中）。**建议做**，范围钉死为「`kb_images.parent_node_id` == 命中 chunk 的 `node_id`」，不扩展到兄弟块以外

**url_guard 的交接**：KB 条目的 `url` 是同源相对路径，B15 url_guard 的消费面写明覆盖「fuse_rerank 图片 url/source_url 收口」。相对路径过不了「scheme ∈ {http,https}」校验——实施时须让 `select_images` 对 `origin=kb` 描述符**不调用 url_guard**（它不是外部 URL，没有 SSRF 面），并用测试锁死「web 描述符路径仍必过 url_guard」。这是对安全护栏消费面的一个显式豁免，须进安全审计清单。`select_images` 现有实现对相对路径的行为我未读（`fuse_rerank.py:351-420` 只读了 grep 命中行），实施前复核。

### E. 失败语义与灰度

**三段独立灰度**（均挂 Agent Spec `kb.image` 节；缺省 false；关闭=对应段落不存在）：

| 键 | 管什么 | false 时 |
|---|---|---|
| `enabled` | 摄取：建行、开沙箱、下载、落桶、IR meta 回填 | 不建行、不开沙箱、出网策略不变、占位符与今天逐字节一致 |
| `text_enabled` | OCR + VLM → caption chunk | 已有图片行不出 chunk（图片不可被文本检索，但下钻可见） |
| `answer_enabled` | KB 图进 `images` 事件 | `select_images` 不接收 KB 描述符，事件面逐字节现状 |

依赖关系：`text_enabled=true` 而 `enabled=false` 无意义（没有图片行）→ 软校验告警不拒收（沿 `retry.connection` 软校验先例）；`answer_enabled` 同理。

**失败语义矩阵**（统一原则：图片是文档的附属物，任何图片级失败都不上调为文档级或轮次级失败）：

| 阶段 | 失败 | 图片终态 | 文档/轮次影响 | 留痕 |
|---|---|---|---|---|
| 摄取 | `kb.image.enabled=false` | 占位（现状） | 无 | 无（配置关=静默，沿 A5 口径） |
| 摄取 | `SANDBOX_ENABLED=false` 而图片键开 | 全文档图片保持占位 | 文档照常 ready | `parse_meta.feishu.image_backfill: {enabled:true, sandbox:"disabled", stored:0, failed:N}` + AgentLog warning 一次 |
| 摄取 | 沙箱创建失败/不可达 | 同上 | 同上 | `failed.sandbox_unavailable` |
| 摄取 | 中继下载失败（飞书 4xx/5xx/超时/票据过期） | `status=failed` | 无 | `failed.download_failed`（不落飞书错误原文，只落类名与状态码） |
| 摄取 | 沙箱内校验失败（魔数不符/超限/解码失败/净化后为空） | `status=failed` | 无 | `failed.image_invalid` |
| 摄取 | 上传失败（MinIO 不可用/中继中断） | `status=failed` | 无 | `failed.store_failed` |
| 摄取 | 单文档超 `max_images_per_doc` | 超出部分保持占位 | 无 | `truncated: N` |
| 文本化 | OCR 失败 | VLM 兜底；VLM 也失败 → `text_status=failed`，**不出 chunk** | 文档照常 ready | `parse_meta.feishu.image_text: {done, empty, failed}` |
| 文本化 | OCR 空 + VLM 空 | `text_status=empty`，不出 chunk | 无 | 同上 |
| 文本化 | VLM 输出结构非法/超长 | 截断到 `caption_max_chars`；结构非法重试 1 次后按失败 | 无 | 同上 |
| 答案 | 图片代理 4xx/5xx/网络 | — | **不置 degraded、不进 errors[]**（展示失败不是检索/生成失败） | 前端控制台级；服务端访问日志 |
| 答案 | caption 命中但图片行 `status!=stored` | 不出该图 | 无 | 无 |

**同步 diff 约束（G3 之外最容易被漏的一条）**：`document_content_hash` 的清单必须**排除图片节点的 caption/meta**，只取正文叶子文本与标题结构。否则：(i) 回填成功/失败会让同一文档两次拉取得到不同 hash → 每轮同步恒判「变更」；(ii) 关闭态与开启态对同一文档算出不同 hash。`_build_docx_tree` 的 docstring 已经为 sheet 回填记录过完全相同的坑。**未读** `document_content_hash` 与 chunker 对 image 节点的现行处理，实施前必须复核并写测试锁死。

**存量文档**：灰度开启前已导入的文档，其图片行不存在、占位符仍在。`backfill` 的幂等判据是 `placeholder is True`，所以**只有该文档被重新拉取时才会回填**；而 hash 排除图片后这些文档不会被判定为变更 → 存量文档默认**永不回填**。是否提供显式回填入口见 img-OQ-06。

### F. 解析位置与隔离闭环（OQ-32 复核 + 沙箱内处理内容）

| 候选 | 形态 | 隔离 | 评估 |
|---|---|---|---|
| **F1 维持 OQ-32（推荐）** | 沙箱内：下载→魔数嗅探→`Pillow` 完整解码校验→**重编码净化**（剥 EXIF/XMP/ICC、剥尾随数据、消 polyglot、长边缩到 VLM 上限）→产出「净化件」上传。后端：PaddleOCR 进程内吃**净化件**；VLM 吃净化件的 base64 data URL | 后端与浏览器都只接触净化件；恶意载荷在沙箱内被解码器首次触碰 | OQ-32 的裁决原样保留（PaddleOCR 仍在后端进程内、CPU），只是把它的输入换成已净化的字节。代价：MinIO 存两份（原图 + 净化件）；沙箱基线镜像须带 Pillow（批 0 探针 P0-4，否则需派生镜像 tag） |
| **F2 OCR 进沙箱** | PaddleOCR 装进沙箱镜像，OCR 在沙箱内跑 | 最彻底 | 镜像体积大增（Paddle + 模型）、每文档冷启动成本高、与 M3 已验收的 OCR 通道（`kb.normalizer.ocr_engine`）形成两套实现、OCR 质量闭环（工单 D）要重做。M3 的扫描件 PDF 路径本来就是后端进程内解码不可信文档——现状风险已被接受，F2 只对图片这一类做更严处理，不成比例 |
| **F3 OCR 也走 VLM** | 不做本地 OCR，全部由 VLM 读图 | 后端零解码 | 违背 U3/U4（VLM 是「兜底」不是「主路」）；API 成本随图片数线性增长；OQ-25 用户已钉 PaddleOCR |

**推荐 F1**。它同时回答了「原图给不给浏览器看」（img-OQ-09）：**净化件供展示与 OCR/VLM；原图是否保留待裁决**——建议保留原图（审计与将来重处理用），但展示、检索、导出一律只用净化件。

**沙箱脚本纪律**：
- 脚本是**项目内置的固定模板**，不是模型生成的代码（与 code_exec 的根本区别：code_exec 跑 LLM 写的代码所以必须 deny-all；图片脚本是我们自己写的，所以可以给一条出网放行）——须用测试锁死「图片沙箱路径的出网放行**只含中继端点一个对端**」且「code_exec 路径的创建调用**永远不带 egress 规则**」（AST 哨兵，沿 B15 registry 哨兵先例）
- 任务清单经 `files.write_file` 写入（零 shell 内插，`code_exec.py:358-360` 同款）
- stdout 只输出清单 JSON（block_id/状态/字节数/宽高/sha256）；脚本内所有异常只打印**类名**，不打 message（http 客户端异常 message 常含带票据的 URL）
- 后端对回传清单**不信任**：宽高/字节数/sha256 以中继上传时后端自己计算的值为准（字节数、sha256 后端在流式上传中本就能算；宽高由沙箱报告但后端用它前做值域校验，仅用于展示不用于任何安全判定）

---

## 4. 项目结构增量与依赖方向

```
apps/search-api/app/
├── api/
│   ├── internal/kb_image.py        # 中继端点（/internal 前缀，票据鉴权，零用户会话）——路由+校验，无业务
│   └── v1/kb_images.py             # GET /kb/images/{image_id} 图片代理——路由层，业务在 service
├── services/kb_image_service.py    # 票据签发/校验/状态机、流式中继下载、流式上传、图片读取
├── rag/
│   ├── image_backfill.py           # IR 图片占位回填编排（backfill_image_placeholders，sheet 同构）
│   ├── image_sandbox.py            # 图片作业沙箱客户端：固定脚本模板、出网放行、清单解析
│   ├── image_text.py               # OCR→VLM 兜底 → caption（结构化输出+校验层）
│   └── feishu_client.py            # 增流式下载变体（现 _read_download_stream 为整读）
├── agent/nodes/
│   ├── kb_search.py                # 候选投影加可选 image 描述符
│   └── fuse_rerank.py              # select_images 接 KB 描述符（origin=kb）
└── config_center/                  # defaults.py / validator.py 三源同步（+ scripts/nacos_init.py）
```

**依赖方向**（无环）：`api/internal` → `services.kb_image_service` → `{rag.feishu_client, rag.storage, db.models}`；`rag.import_worker` → `rag.image_backfill` → `rag.image_sandbox`；`rag.pipeline` → `rag.image_text` → `agent.llm`（仅模型调用构造）；`agent.nodes.*` → `db.models.kb_images`（只读）。**`services.kb_image_service` 不得 import `rag.image_sandbox`**（中继端点对沙箱一侧无感知，只认票据）；`agent` 永不 import `api`（既有铁律）。

**前端**：`fe/api/kb.ts` 增图片 URL 构造函数（请求唯一出口纪律）；`fe/types/api.d.ts` 的 `TurnImageItem` 加 `origin?`/`ref_no?`；图片区渲染组件与 `KbChunkDrilldown` 各加 KB 分支。视觉细节归 ui-designer（img-OQ-10）。

---

## 5. 批次拆分与门禁

| 批 | 内容 | DoD | 门禁 |
|---|---|---|---|
| **批 0 探针**（零契约、零生产代码） | P0-1 opensandbox `NetworkPolicy.egress` 放行规则 schema；沙箱→中继端点可达；**其余出网仍被拒**（回归 F4 的活体探针）<br>P0-2 沙箱→MinIO 可达 + STS `AssumeRole` 可用性（仅 B1/B3 需要）<br>P0-3 飞书 docx image token 的 medias 下载形态（含 wiki 托管文档的路由参数）；**是否存在免 token 临时下载 URL**（决定 A3 生死）<br>P0-4 沙箱基线镜像 Pillow 在位性；缺则派生镜像方案与 tag<br>P0-5 GLM-5.3-flash caption 探针：≥20 张真实语料图（图表/截图/照片/流程图分层），thinking low，测时延 P50/P95、token 成本、结构化输出合法率<br>P0-6 PaddleOCR CPU 单图时延基线<br>P0-7 单文档沙箱作业冷启动时延基线<br>P0-8 tenant_access_token 是否可主动吊销（A1 风险评估输入） | 报告 `docs/research/kb-image-probe-202612xx.md`；每个探针 PASS/FAIL/N.A. 明判；A/B 候选按探针结果收敛 | 无代码门禁；探针脚本不入生产路径 |
| **批 1 契约先行** | 本方案经确认点②批准 → 契约批落盘 §8 五份 + PRD 增量（REQ/A/OQ）+ ADR-022 | 五份契约零漂移互检；`api.d.ts` 镜像随批落型；新 Nacos 键三源同步（parity 测试红→绿） | `wf gate contract --pass` 后才解锁开发派单；typecheck 0 |
| **批 2 后端摄取** | 迁移 0022（`kb_images`）+ ORM；票据签发与状态机；中继两端点；图片沙箱客户端（固定脚本+出网放行+AST 哨兵）；`backfill_image_placeholders` 接入 `_build_docx_tree`；IR meta 回填；`parse_meta.feishu.image_backfill`；图片代理端点；流式下载变体 | `kb.image.enabled=false` 黄金测试：既有飞书导入夹具的 IR/ir.json/`parse_meta` 逐字节不变；票据重放/乱序/过期/跨行使用全部拒绝的负向测试；出网放行只含一个对端 + code_exec 路径 deny-all 不变（AST 哨兵）；integration：真沙箱+真 MinIO+假飞书（`resolver` 注入缝） | `make test` **后端段** exit 0；`make typecheck` 0；后端覆盖率 ≥80%；沙箱残留容器为零（destroy finally 验证） |
| **批 3 文本化与检索面**（可与批 4 前端段并行） | `image_text`（OCR→VLM 兜底，结构化输出+校验层+截断）；caption chunk 发射（`meta.image_id` 可选第八键、`parent_node_id`）；hash 排除图片清单；`kb_search` 候选加 `image` 描述符；`select_images` 接 KB 描述符 + url_guard 豁免与锁死测试；Nacos 提示词新键 `kb.image_caption` | `text_enabled=false` 时 `kb_chunks`/ES/向量索引逐字节不变；caption 过 injection 过滤与 `<external_content>` 包裹的接线测试；路径①/②出图测试；`answer_enabled=false` 时 SSE 事件逐字节不变；存量飞书导入测试零改动通过 | 后端段 `make test` exit 0；typecheck 0；覆盖率 ≥80%；KB 双通道性能不回归（caption chunk 入池后黄金集复测 97/98/98 持平——同语料下） |
| **批 4 答案面与前端** | `api.d.ts` 镜像（已随批 1 落型，此处为消费接线）；图片区渲染 `origin=kb` 分支（同源 URL、KB 条目点击行为、加载失败占位）；`KbChunkDrilldown` 图片 chunk 展示；回看/刷新恢复/重放下 KB 图一致 | `origin` 缺省时渲染逐字节现状（web 图零回归）；KB 图 404 降级不触 toast/reconcile；导出报告对 KB 图的处理按 img-OQ-08 裁决 | `make test-frontend` exit 0（三层覆盖率 ≥80%）；vue-tsc 0；playwright 相关用例 |
| **批 5 测试收口** | e2e：真飞书测试文档（含图）→ 摄取 → 检索命中 → 答案出图全链；双评审 + 安全审计（§9 清单）；性能抽样（导入时延增量、图片代理 P95、KB 检索不回归）；文档巡检（DEV §10.1）+ 交付说明 + PROGRESS | 安全审计 P0/P1=0；三键全关时端到端黄金对比逐字节；翻键后活体探针留档 | `make test` 两段**分别**看退出码（后端 pytest ‖ 前端 vitest，门禁必须分层）；`make test-e2e` 0；`make typecheck` 0；双端覆盖率 ≥80%；环境性红须单跑回执 + 改动面零交集甄别 |

**图内节点闭环纪律**：本工单**不新增图节点、不动图拓扑**（改动全在 `kb_search`/`fuse_rerank` 现有节点内部与图外），DEV §5「节点一个一个闭环」在此的落法是「批 3 的两个节点改动各自先写红测试再改」。

**并行切分线**：批 1 契约冻结后，批 3（后端）与批 4（前端）并行——边界是 `images` 事件条目的两个可选键 + `GET /kb/images/{image_id}` + §4.6 下钻的 `image` 可选块。批 2 是批 3 的前置（没有图片行就没有 caption chunk），但批 2 的图片代理端点可与批 3 并行。

---

## 6. OQ 清单（需用户裁决，按优先级）

| 编号 | 开放问题 | 建议默认值 | 不裁决的后果 |
|---|---|---|---|
| **img-OQ-01** | **「下载与上传在沙箱内执行」的解读**：是否接受「隔离实质」（动作由沙箱发起、字节只在沙箱落盘/解码/规范化，后端仅流式中继）作为满足裁决？ | 接受——但**这是用户裁决的释义问题，不由架构师认定** | 批 1 契约无法冻结，A/B 全部悬空 |
| **img-OQ-02** | **通道包选择**：P-中继（A2+B2）/ P-严格（A1+B1，须接受全局 token 入沙箱）/ P-混合（A2 下载 + B1 STS 上传，上传严格字面） | P-中继；若用户要求上传严格字面则 P-混合；P-严格仅在用户明确接受 token 入沙箱风险时 | 同上 |
| **img-OQ-03** | **OQ-32 解析位置复核**：维持 PaddleOCR 后端进程内（吃净化件）/ 改 OCR 进沙箱 / 改 OCR 全走 VLM | 维持（F1），输入换成沙箱净化件 | 批 0 探针范围不定 |
| img-OQ-04 | 答案出图触发路径：仅图片 chunk 自身命中 / 父节点文本 chunk 命中也带出其下图片 | 两者都做，②范围钉死为 `parent_node_id` 直接子图 | 「图+解释文字」结构系统性漏图 |
| img-OQ-05 | OCR 与 VLM 分工阈值：OCR 优先、VLM 兜底的触发条件 | OCR 文本 < 30 个有效字符（去空白）→ VLM；两者都有时 caption = VLM 概述 + OCR 文本拼接（各受上限约束）。「VLM 兼分类」的具体类别集（图表/截图/照片/流程图…）由批 0 探针给出建议后定 | caption 质量无法调优 |
| img-OQ-06 | 存量文档回填：不回填 / 提供显式回填脚本（`make kb-image-backfill`，遍历含 image 占位的 ready 文档重跑回填）/ 重新导入 | 本批不做，挂账；脚本归后续工单 | 存量图片永不进检索池，用户体感为「开了没效果」 |
| img-OQ-07 | 摄取同步点：worker 内同步回填（导入变慢、ir.json 一次成型）/ 文档 ready 后异步回填（ir.json 需二次写、hash 与回填次序更复杂） | 同步（sheet 回填同构，最简单）；批 0 冷启动时延若 >10s/文档则复议 | 批 2 结构不定 |
| img-OQ-08 | `images` 事件 KB 条目键形态与边界：`origin`+`ref_no` 两个可选键是否足够；KB 图是否进「导出报告」；KB 图与 web 图的 3 个名额排序规则 | 两键足够；**不进导出**（导出是 markdown 报告，外链同源图片路径离开服务即失效——如实注记而非嵌入 base64）；KB 图优先于 web 次级池 | 批 1 契约无法定稿 |
| img-OQ-09 | 原图 vs 净化件：是否保留原图；展示/OCR/VLM 用哪份 | 保留原图（审计）；展示与解析一律用净化件 | 批 2 存储布局不定 |
| img-OQ-10 | 前端 KB 图的视觉落点（答案图片区内 / 来源卡内 / 仅下钻弹层）是否需要 ui-designer 出设计稿 | 需要增量设计稿（新展示面）；本方案不定视觉 | 前端段无法开工 |
| img-OQ-11 | `parent_node_id` 语义确认：图片 → 其 IR 父块；还是 caption chunk → 邻近文本 chunk | 前者（图片行的属性），后者由前者派生 | 批 3 DDL 与路径②不定 |
| img-OQ-12 | caption 是否进历史装配/父轮上下文（命中图片 chunk 时其文本会作为普通 KB 片段进入 synthesis 上下文） | 进——它就是常规 chunk，无特殊处理 | 无（建议即默认） |
| img-OQ-13 | **四点契约补录**：GLM-5.3-flash / VLM 兼分类 / `parent_node_id` / VLM 兜底在盘上零落点，是否随本工单契约批首次落文并视作当时的批准内容 | 是，落 ADR-022 | 契约终检时会被判「引用无源」 |
| img-OQ-14 | 飞书 file(23) 附件是否随本批一并走沙箱通道（现状后端直连下载 `import_worker.py:1661-1666`） | 不随本批（U2 范围裁决只含图片）；但如实指出它与 U1「下载必须在沙箱」字面冲突，挂下一批 | U1 裁决存在一处已知未覆盖面 |

---

## 7. 测试策略

### 7.1 分层

| 层 | 范围 | 手法 |
|---|---|---|
| **unit（全 mock，零网络）** | 票据签发/校验/状态机（重放、乱序、过期、跨行、恒定时间比较）；沙箱客户端 seam（`_create_sandbox`/`_write_file`/`_run_command`/`_destroy` 模块级函数 mock，沿 `code_exec.py:310-385` seam 先例）；出网放行规则构造；清单解析与不信任校验；`backfill_image_placeholders` 纯逻辑（幂等/计数/截断）；`image_text` 的 OCR→VLM 分流、截断、结构校验重试；`select_images` KB 描述符合并与 url_guard 豁免；`_candidate_from_row` 投影；`kb_images` 行 → SSE 条目 → `api.d.ts` 形状一致性（fixture） | 沙箱、MinIO、飞书 SDK、LiteLLM、PaddleOCR 全部注入假体 |
| **哨兵测试（AST/grep）** | ①图片沙箱创建的 egress 放行**只含**中继端点；②`code_exec._create_sandbox` 调用永不带 egress 规则；③生产代码无 `store_image_material`/中继下载以外的飞书素材直连调用点（U1 守门）；④日志调用点参数名不含 ticket/token | 沿 B15 `registry.read` AST 哨兵先例 |
| **G3 黄金测试** | 三键全关：既有飞书导入夹具 → IR、ir.json 字节、`parse_meta`、`kb_chunks` 行集、SSE 事件序列，与基线逐字节比对 | 基线夹具随批 2 落盘并锁死 |
| **integration（真依赖，读 `.env.test`）** | 真沙箱 + 真 MinIO + 假飞书（`DEFAULT_RESOLVER` 式注入缝）；真沙箱出网探针（放行对端可达、其他对端拒绝）；真 MinIO 流式上传后对象字节一致；真 PGL 行锁状态机并发（两请求同票据仅一个成功） | 缺沙箱/MinIO 凭证按需 skip 并挂牌 |
| **真模型（挂牌，非确定性证据）** | GLM-5.3-flash caption 合法率与时延；PaddleOCR 真图 | 沿「回答质量走评测线、与确定性测试互不充当证据」纪律；结论入批 0 探针报告 |
| **e2e** | 真飞书测试文档（含图）导入 → `kb_documents` ready + `kb_images` 全 stored → 提问命中 → SSE `images` 事件含 `origin:"kb"` 条目 → 图片代理 200 且字节 sha256 与行一致 → 刷新回看图仍在；关闭态全链对照 | 每用例自清理（B22 e2e 先例） |
| **前端四层** | unit：`TurnImageItem.origin` 判别、URL 构造；component：KB 图渲染、失败占位、点击行为、a11y；integration：事件派发→图片区；e2e：出图可见 | `origin` 缺省走既有分支的回归用例必须先红后绿 |

### 7.2 变异验证清单（防「测试过了但没测到」）

票据校验改成恒真 → 负向测试须红；出网放行列表追加一个对端 → 哨兵须红；hash 清单误纳入 caption → 同步 diff 测试须红；`select_images` 对 KB 描述符误调 url_guard → 出图测试须红；`answer_enabled` 判定删除 → SSE 逐字节测试须红。

---

## 8. 契约增量提案（delta，批准后由契约批落盘）

### 8.1 版本顺延建议

| 文档 | 现 | 建议 | 内容 |
|---|---|---|---|
| `docs/contract/api.md` | v1.56 | **v1.57** | images 条目两可选键；图片代理端点；§4.6 下钻 `image` 块；§6 总表 +1 |
| `docs/contract/data-model.md` | v1.33 | **v1.34** | §1.23 `kb_images` 表；§1.8 `meta` 第八可选键；§1.18 27 行状态修订；迁移 0022 |
| `docs/contract/nacos-config.md` | v1.62 | **v1.63** | `kb.image` 节；prompts `kb.image_caption` 键 |
| `docs/contract/frontend-api.md` | **v1.52**（任务给 v1.51，实读 v1.52） | **v1.53** | §3 images 行 KB 条目；§5 KbChunkDrilldown 图片块；§8.5/§4 端点镜像 |
| `docs/ARCHITECTURE.md` | v1.105 | **v1.106** | ADR-022；§4.1 漏斗图片注；§5 沙箱出网策略注；§10 R50~R54 |
| `docs/PRD.md` | v1.50 | v1.51 | REQ（取届时下一号，当前最大 071）/ A（当前最大 A57）/ OQ img-01~14 落表 |
| `fe/types/api.d.ts` | — | 随批 1 | `TurnImageItem` 加 `origin?`/`ref_no?`；新增 `KbImageRef`；§4.6 响应类型加 `image?` |

### 8.2 api.md delta（v1.57）

**① §7.2 `images` 事件条目增两个可选键**（键可省、缺省省略不置 null——沿 v1.12「键可省」裁决句式）：

| 键 | 类型 | 语义 |
|---|---|---|
| `origin?` | `"kb"` | 缺省（省略）= web 图，既有语义零变更。`"kb"`= 知识库图片（`kb.image.answer_enabled=true` 时可达） |
| `ref_no?` | int ≥1 | 仅 `origin:"kb"` 携带；指向同轮 `sources[]` 中该图片所属 KB 来源卡的 `[n]` 编号（该卡即图片 caption chunk） |

KB 条目的既有键取值约定：`url` = 同源相对路径 `/api/v1/kb/images/{image_id}`（恒在）；`width`/`height`/`title` 恒携带（尺寸来自解码、标题取 heading_path 尾段）；**`source_url` 省略**（无来源网页，不伪造）。

不变量复核：「至多一次」不变（发射点仍 `fuse_rerank` 尾部单点）；「≤3 张」不变（web 与 KB 合计）；「无图不发」不变；direct/recall 轮不发不变。

**② 新端点（§4.x，§6 总表取届时下一号）**：

```
GET /api/v1/kb/images/{image_id}
200  image/*（流式；ETag=sha256；Cache-Control: private, max-age=86400, immutable；
     X-Content-Type-Options: nosniff）
404  404001 —— 不存在 / 越权 / 非 stored 态，同码不泄漏存在性
```

- `image_id` uuid；对象键服务端自 `kb_images` 行读取；请求中无用户可控路径片段
- 鉴权沿 `get_current_user` + `user_id` 归属（与 KB 文档/下钻端点同口径）；MVP 无认证的现状与既有 KB 端点一致，归公网前阻断项，不因本端点新增风险等级
- 返回**净化件**（img-OQ-09 裁决前为建议值）

**③ §4.6 chunk 溯源下钻响应增可选块 `image?`**（仅 `meta.image_id` 存在的 chunk 携带）：

```json
"image": { "image_id": "uuid", "url": "/api/v1/kb/images/{image_id}", "width": 1200, "height": 800, "content_type": "image/png" }
```

`content` 字段对图片 chunk = caption 文本（照常返回，渲染口径不变）。

**④ 内部端点不入 api.md §6 总表**（非用户面 API），但须在 §8 安全节登记一条：`/internal/kb-image/{ticket}/raw`（GET）与 `/internal/kb-image/{ticket}/content`（PUT）为沙箱中继专用，票据鉴权、无用户会话、**禁止公网暴露**——列入公网前阻断项。

**⑤ 错误码**：零新增（图片代理只用 404001；摄取失败不透传到任何用户面端点）。

### 8.3 data-model.md delta（v1.34）

**① 新增 §1.23 `kb_images`**（迁移 `0022_kb_images`；downgrade=drop table）：

| 列 | 类型 | 约束/说明 |
|---|---|---|
| `id` | uuid | PK（= 对外 `image_id`） |
| `user_id` | uuid | not null；归属 |
| `doc_id` | uuid | not null，FK `kb_documents(id)` ON DELETE CASCADE（删文档级联删行；MinIO 对象清理随既有文档删除通道，实施前复核其覆盖 `img/` 前缀） |
| `node_id` | varchar(128) | not null；IR 图片节点 id |
| `parent_node_id` | varchar(128) | null；IR 父块节点 id（img-OQ-11） |
| `block_id` | varchar(64) | not null；飞书 block_id（对象键尾段） |
| `image_token` | varchar(128) | not null；飞书素材 token（仅服务端使用，任何响应面不投影） |
| `object_key` | text | null；净化件对象键 `kb/{user}/{doc}/img/{block_id}.{ext}` |
| `original_object_key` | text | null；原图对象键（img-OQ-09 裁决保留时启用，`…/img/{block_id}.orig.{ext}`） |
| `ext` / `content_type` | varchar(8) / varchar(16) | 净化件扩展名与 MIME（白名单六值） |
| `width` / `height` | int | null；净化件尺寸（沙箱报告，值域 1~16384） |
| `size_bytes` | bigint | not null default 0；净化件字节数（后端流式上传时自计） |
| `sha256` | char(64) | null；净化件摘要（后端自算） |
| `status` | varchar(16) | `pending` → `fetched` → `stored`；`failed` |
| `fail_reason` | varchar(32) | null；`sandbox_unavailable`/`sandbox_disabled`/`download_failed`/`image_invalid`/`store_failed`（封闭枚举，零飞书错误原文） |
| `text_status` | varchar(16) | `pending`/`done`/`empty`/`failed` |
| `text_source` | varchar(8) | null；`ocr`/`vlm`/`ocr_vlm` |
| `ocr_text` / `caption` | text | null；`caption` ≤ `caption_max_chars` |
| `chunk_id` | uuid | null，FK `kb_chunks(id)` ON DELETE SET NULL |
| `ticket_hash` | char(64) | null；票据摘要（不存明文） |
| `ticket_expires_at` | timestamptz | null |
| `created_at` / `updated_at` | timestamptz | — |

索引：`UNIQUE (doc_id, node_id)`（重入队幂等）；`UNIQUE INDEX ON (ticket_hash) WHERE ticket_hash IS NOT NULL`；`INDEX (user_id, doc_id)`；`INDEX (chunk_id)`；`INDEX (doc_id, parent_node_id)`（路径②带出查询）。`stored` 后 `ticket_hash` 置 null（票据不可再用于任何用途）。

**② §1.8 `kb_chunks.meta` 增第八个可选键**：`image_id?: string(uuid)`——仅图片 caption chunk 携带；七键契约零变更。

**③ §1.18 映射表 27 行修订**：「先占位；素材下载入 MinIO 后 worker 回填」→ 实态化：`kb.image.enabled=false` 时恒占位；`true` 时成功路径 `placeholder=false` + `minio_key`（净化件键）+ `width`/`height`/`content_type`；失败路径保持占位，计数进 `parse_meta.feishu.image_backfill`。

**④ `parse_meta.feishu` 增两个可选块**：`image_backfill?: {enabled: bool, sandbox?: "disabled", total, stored, failed: {<reason>: n}, truncated?: n}`、`image_text?: {done, empty, failed}`。

**⑤ 数据量级约束（估算，待批 0 实测）**：按 1024 文档、约 5% 含图、均 10 张估 ≈ 500~5000 行；净化件单张 ≤ 2MB → MinIO 增量 ≤ 10GB 量级。对设计无分页/分区压力；`kb_images` 不做分区。

### 8.4 nacos-config.md delta（v1.63）

**① Agent Spec 新节 `kb.image`**（置于 `kb` 节内；整节缺失=合法回落代码缺省；键级缺失同键回落；**节内键名不含 key/secret/token/password**——故无 `image_token` 类命名）：

| 键 | 类型/值域 | 缺省 | 语义 |
|---|---|---|---|
| `enabled` | 严格布尔 | **false** | 摄取总开关（建行/沙箱/下载/落桶/回填） |
| `text_enabled` | 严格布尔 | **false** | OCR+VLM → caption chunk |
| `answer_enabled` | 严格布尔 | **false** | KB 图进 `images` 事件 |
| `vlm_fallback_enabled` | 严格布尔 | true | OCR 不足时调 VLM（U4「VLM 兜底」） |
| `ocr_min_chars` | int 0~500 | 30 | OCR 有效字符数低于此值触发 VLM |
| `caption_max_chars` | int 100~2000 | 500 | caption 上限，超限截断 |
| `ocr_text_max_chars` | int 0~4000 | 1000 | chunk 内 OCR 文本上限 |
| `vlm_timeout_s` | int 5~120 | 30 | VLM 单调用包络 |
| `vlm_max_tokens` | int ≥256 | 1024 | VLM 输出预算 |
| `max_image_mb` | int 1~20 | 10 | 单图入站上限（中继与沙箱双重执行） |
| `max_images_per_doc` | int 1~1000 | 200 | 单文档处理上限，超出保持占位并计 truncated |
| `sandbox_timeout_s` | int 30~600 | 120 | 单文档沙箱作业窗 |

- 模型：复用 `model.mapping.vision`（GLM-5.3-flash，U4），零新别名；思考档复用 `vision.thinking` 语义（建议 low）
- OCR 引擎：复用 `kb.normalizer.ocr_enabled` / `ocr_engine`（不设第二套）
- **代码常量（不入 Nacos）**：票据 TTL 公式、票据字节数、中继字节裕量、净化件长边上限、答案图数上限（复用 `IMAGES_MAX_COUNT`）、单文档并发（=1）、重试次数
- **`.env` 新键（静态/部署绑定）**：`KB_IMAGE_RELAY_ORIGIN`（沙箱视角的后端中继源，缺省 `http://host.docker.internal:8300`）；若选 B1/B3 另加 MinIO STS 子账号 AK/SK 两键（SecretStr）
- 软校验：`text_enabled=true ∧ enabled=false` → WARN；`answer_enabled=true ∧ text_enabled=false` → WARN（不拒收）
- **三源同步**：`config_center/defaults.py` / `scripts/nacos_init.py` / `validator.py`（新 `KbImageSpec`）逐字一致，parity 测试锁死
- **发布次序**：先上代码后发 Nacos（两序皆安全：新代码+旧 spec=节缺失回落缺省即关；新 spec+旧代码=extra=allow 不读）
- **回退门**：三键各自单键热更回 false；`enabled=false` 只拦新导入，不删已有 `kb_images` 行与对象（已回填文档的 caption chunk 保留——如实注记：关闭不是「撤销」）
- 运行态翻键 = 用户动作

**② prompts dataId 新键 `kb.image_caption`**：caption 生成系统提示词（含「VLM 兼分类」的类别定义与结构化输出格式说明；占位符 `{{image_classes}}` 等）。零新 dataId。提示词发布归用户动作。

### 8.5 frontend-api.md delta（v1.53）

- §3 images 行：`origin:"kb"` 条目渲染口径（同源相对 URL 直接作 `src`；`ref_no` 存在时图片与来源卡 `[n]` 双向高亮沿既有联动；点击 KB 图 = 打开该来源卡的溯源下钻，**不新开外链**——无 `source_url`）；加载失败占位不触 toast
- §5 KbChunkDrilldown：响应含 `image` 块时在正文上方展示图片（`<img>`，`src` 取 `image.url`，懒加载，固定宽高比占位防 CLS）
- §8.5 / §4：`GET /kb/images/{image_id}` 镜像；URL 构造收敛到 `api/kb.ts` 唯一出口
- 导出：KB 图不进导出报告（img-OQ-08 建议值）
- §7 i18n：图片加载失败 alt 文案 zh/en 两键
- §8 类型盲区纪律适用：`origin` 为可选字面量联合，禁 `as` 断言

### 8.6 ARCHITECTURE.md delta（v1.106）

**ADR-022 KB 图片管线：沙箱内处置 + 后端凭证中继，caption 作为常规 chunk**（编号 grep 实证最大 ADR-021）——背景/决策（A2+B2、C2、D1+D-a、F1、三段灰度、hash 排除）/备选（A1 凭证换取、A3 预签名、B1 STS 直写、C1 presign、D2 独立通道、D-c markdown 内嵌、F2 OCR 进沙箱）/后果。

另：§5 沙箱行补「图片作业沙箱 = 固定脚本 + 单对端出网放行，与 code_exec 的 deny-all 并存」；§4.1 漏斗补图片描述符注；§10 新增风险：

| 编号 | 风险 | 缓解 |
|---|---|---|
| R50 | 图片作业沙箱的出网放行削弱 F4 deny-all 边界；放行规则写宽即重新暴露宿主全栈 | 放行只含中继端点单对端；AST 哨兵锁死；批 0 与每批 integration 复跑「其他出网仍拒」活体探针 |
| R51 | 中继端点票据是唯一鉴权因子且无用户会话；泄露即被人代理访问飞书（限定单一素材） | 票据单次、短 TTL、DB 存摘要、恒定时间比较、状态机绑定用途；日志零票据；公网前反代禁 `/internal/` |
| R52 | caption 是 VLM 生成的不可信文本，进检索池后可被文档内图片注入（图片内文字诱导 VLM 写出指令性 caption） | 走既有 KB 上下文安全接线（包裹 + injection 过滤）；caption 只作为检索与综合素材，不带工具语义；误判基线归 M4+ 观察线 |
| R53 | 图片回填扰动同步 diff（hash 恒异 → 级联重导死循环） | hash 清单排除图片；测试锁死 |
| R54 | 沙箱/PaddleOCR 解码器攻击面：净化前字节仅在沙箱内解码；PaddleOCR 吃净化件 | 沙箱 drop caps/no_new_privileges/pids_limit 三纪律不变；Pillow 版本锁定随依赖审计 |

---

## 9. 安全审计面清单（security-auditor 输入）

| # | 审计面 | 判据 |
|---|---|---|
| S1 | 沙箱出网策略 | 图片作业创建调用的放行规则恰为 `{中继端点 host:port}` 一项；`code_exec` 创建调用保持 `egress=None`；活体：沙箱内访问飞书域/MinIO/宿主其他端口全部被拒 |
| S2 | 中继端点鉴权 | 无票据/错票据/过期/已用/跨行/用途错序 → 全部拒绝且响应不区分原因；恒定时间比较；并发同票据仅一次成功 |
| S3 | 中继 SSRF | 目标 URL 只由 DB 行 `image_token` + settings `feishu.api_base` 构造；请求路径/头/体中的任何值都不进入目标 URL；`image_token` 入库前过格式白名单 |
| S4 | 凭证不泄漏 | tenant token、票据、含票据 URL 不出现在：应用日志、AgentLog、沙箱 stdout/stderr 回传（后端只消费类名）、异常 message、`parse_meta`、任何 API 响应；日志调用点 AST 哨兵 |
| S5 | 字节上限 | 中继下载超限中断；流式上传超限中断；沙箱内再次执行；后端全程不把整图读入内存（流式，`put_object` 已知长度） |
| S6 | 魔数与类型 | 后端校验前 16 字节与声明类型一致；`Content-Type` 只取白名单六值；`nosniff`；SVG 不在白名单（脚本执行面为零） |
| S7 | 图片代理越权 | 跨用户 `image_id` → 404001；非 stored 态 → 404001；请求中无路径/键可控片段 |
| S8 | `select_images` 的 url_guard 豁免 | 仅 `origin=kb` 描述符豁免，且其 `url` 由代码按固定模板生成（非来自检索行内容）；web 描述符路径 url_guard 调用不变（AST/单测双锁） |
| S9 | caption 注入面 | caption 进 synthesis 前过 injection 过滤与 `<external_content>` 包裹（接线测试）；caption 不进任何工具描述 |
| S10 | 票据生命周期 | TTL 公式 ≥ 沙箱最大生命周期；沙箱 destroy 在 finally；票据在 `stored/failed` 终态即置 null |
| S11 | 内部端点暴露 | `/internal/` 不入 OpenAPI 公开文档或标 internal；反代禁公网；登记公网前阻断项 |
| S12 | 级联删除 | 删文档 → `kb_images` 行级联 + MinIO 对象清理覆盖 `img/` 前缀（含 `orig.`） |
| S13 | 依赖 | 沙箱镜像 Pillow 版本与宿主侧依赖审计（`make audit`）；Pillow 解码器 CVE 面登记 |
| S14 | 配置 | `.env` 新键只存部署绑定值；Nacos 新节零密钥形态键名；三源 parity |

---

## 10. 分期注与不做清单

- **本地文件内嵌图片**（docx/pdf/md）：`markdown_mapper.py:365` 同为占位符——本批不展开。预留：`kb_images` 表对来源中立（`block_id` 列届时可放宽为「来源内定位串」），届时另立契约增量。
- **飞书 file(23) 附件**：现状后端直连下载（`import_worker.py:1661-1666`），与 U1 字面冲突但不在 U2 范围内——img-OQ-14。
- **图像内容安全审核**（R44 同源）：KB 图片像素不经审核直接进 VLM；个人自用部署沿 R44 的接受口径，归公网前治理批。
- **图片缩略图/图库浏览**：不做。
- **存量文档回填脚本**：不做，挂账（img-OQ-06）。
- **`doc_kind:url` 接线**等既有挂账：不碰。

---

## 11. 风险与未决问题（汇总，附建议默认值）

| # | 问题 | 建议默认值 |
|---|---|---|
| 1 | img-OQ-01/02 裁决释义与通道包未定——**阻塞批 1 契约冻结** | P-中继（A2+B2） |
| 2 | 飞书是否存在免 token 临时下载 URL 未证实 | 批 0 P0-3 探针；证伪则 A3 除名 |
| 3 | opensandbox egress 放行规则 schema 与 host.docker.internal 在 egress 代理下的解析行为未核实 | 批 0 P0-1 |
| 4 | 沙箱基线镜像是否带 Pillow 未核实 | 批 0 P0-4；缺则派生镜像新 tag（`SANDBOX_IMAGE` 是否需按作业区分——图片作业可自带独立 env 键 `KB_IMAGE_SANDBOX_IMAGE`，实施时定） |
| 5 | 冷启动时延：每文档一沙箱，创建开销可能使含图文档导入显著变慢 | 批 0 P0-7 实测；>10s/文档则复议 img-OQ-07 |
| 6 | caption 质量与成本：VLM 调用量 = 含图文档 × 图片数 | 批 0 P0-5 给出单图时延与 token 成本；`ocr_min_chars` 让纯文字截图走零 API 的 OCR 路径 |
| 7 | frontend-api 版本基线不一致（任务给 v1.51，实读 v1.52） | 以实读 v1.52 为准顺延 v1.53；请主会话核对 |
| 8 | `document_content_hash` 与 chunker 对 image 节点的现行处理未读 | 实施批 2 前复核，先写「hash 排除图片」红测试 |
| 9 | `select_images` 对相对路径与 url_guard 的现行行为未读 | 实施批 3 前复核 |
| 10 | MinIO 文档删除通道是否覆盖 `img/` 前缀未读 | 实施批 2 前复核，缺则补 |
| 11 | 四点契约盘上零落点 | img-OQ-13，随 ADR-022 首次落文 |
| 12 | `kb_documents` 删除对 ES 索引中 caption chunk 的清理 | 走既有通道（caption 是普通 chunk），复核即可 |
| 13 | `chat-multimodal-glm` low 档运行态网关未装载（AGENTS.md 记录） | caption 调用前须确认该别名在运行态可达，否则 text 段整体走 `vlm_failed`——批 0 探针顺带验证 |

---

## 12. 实施前须复核的未读点位（给后端执行者）

`app/rag/retrieval.py`（kb_chunks 行 → 通道行的投影，确认 `meta` 是否透传到检索结果）、`app/rag/chunker.py`（image 节点现行发射行为）、`document_content_hash` 实现、`app/rag/pipeline.py`（chunking 段插入点）、`app/agent/nodes/fuse_rerank.py:340-420`（`select_images` 全文）、`app/agent/nodes/merge_dedupe.py`（候选合并对新增键的透传）、`deploy/docker-compose.yml` MinIO 与 sandbox 段、`app/dependencies.py` `get_current_user`、`fe/components` 图片区与 `KbChunkDrilldown` 现有实现、KB 文档删除的对象清理通道。

---

*本文件为方案草案：零实现代码、零冻结契约改动、零 git 写操作。所有契约增量经确认点②批准后由契约批落盘升版。*

# tools — Agent 工具面（MCP 源注册表 + 工具封装 + 内容侧护栏接线）

> 上级：[../AGENTS.md](../AGENTS.md)｜根级：[../../../../../AGENTS.md](../../../../../AGENTS.md)
> 冲突优先级：根级「全局铁律」> 本卡 > 上级一般约定。

## 目录地图
| 文件/子目录 | 职责 |
|---|---|
| `registry.py` | MCP 源注册表 + 搜索链/读取链解析 + 熔断器 + guarded 源调用（schema_guard 双向） |
| `searxng_mcp.py` | 自研薄 stdio MCP wrapper（搜索兜底链首，扁平签名，仅暴露 search 类工具） |
| `url_reader.py` | 读取链消费 + `firecrawl_read` 工具（head 窗限幅、`<external_content>` 包裹） |
| `save_snapshot.py` | 网页快照工具（Firecrawl markdown → MinIO → snapshots 表，url_hash 幂等） |
| `deep_tools.py` | deep 子代理工具名集 `DEEP_TOOL_NAMES`（web_search/firecrawl_read/save_snapshot/kb_search） |
| `code_exec.py` | OpenSandbox 代码执行客户端 + 产物收割（深桩期零 SSE/零 DB） |
| `file_gen_collect.py` | 文件生成收集层（三源白名单/魔数嗅探/上限门控/两段式 CJK 命名，纯判定） |
| `travel/`（[子卡](travel/AGENTS.md)） | travel 工具通道：和风/高德/飞猪 + 护栏 + 发放工厂 |

## 硬规则
1. **链解析集中**：搜索链（语言门控 ∩ enabled ∩ 凭证在场 ∩ 熔断态 → 备位链 searxng→anysearch）与读取链（firecrawl→crawl4ai 条件装载）只在 `registry.py` 解析，轮启动冻结、轮内不切换；空链语义由调用方消费（搜索链空=500201，读取链空=跳过读原文）。
2. **fast 工具面白名单是物理性的**：`SEARCH_SOURCE_NAMES` 不含 firecrawl/crawl4ai，fast 图面模块零导入 url_reader/save_snapshot/deep_tools，由 AST 哨兵单测锁死。
3. **护栏收口**：`registry.read` 调用点只允许存在于 `url_reader.py` 与 `deep_research.py` 护栏面（AST 哨兵）；读页/图片/快照传参统一经 content_guard 校验，顺序锁 = 过滤先于转义包裹；命中只记 rule_id/host，零 payload 原文。
4. 凭据只经 `.env` settings 单例或子进程 env 指针注入，绝不进日志/异常/配置字面量/断言；错误文本含 URL query 时先脱敏后截断。
5. `guarded_source_call` 入参 pydantic 校验失败属编程错误不进熔断；出参归一失败计该源一次失败进熔断。
6. `code_exec` 沙箱出网 deny-all（无 egress）；`file_gen_collect` 白名单 = `allowed_types`（热更）∩ 代码注册表 ∩ `guide_{kind}` 三源相交，fail-closed。
7. 新增 MCP 源先改 Nacos mcp.json 契约与 `registry.py` 解析面，再补该源成功/失败/熔断单测（`test/unit/test_tools_*`、`test_url_reader.py`、`test_save_snapshot.py`）。

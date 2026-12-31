"""配置中心：BaseSettingsWithEnv 基类 + 按前缀分组子类与模块级单例。

组划分与 docs/ARCHITECTURE.md §7 .env 变量清单一一对应：无前缀=通用组，
DB_/MINIO_/NACOS_/LITELLM_/MCP 凭据组（无前缀）/LANGFUSE_/SANDBOX_/SSE_/KB_/LOG_
FEISHU_/ES_ 各一组；`db_settings` 等单例全局读取，业务代码禁止另建 Settings 实例
重复读环境。

compose 消费型变量**不在此声明**（注入对应容器、应用不读取，§7 例外清单）：
- NACOS_AUTH_* 四变量（注入 nacos 容器开启鉴权）；
- LITELLM_MASTER_KEY + LiteLLM DB 模式四变量 LITELLM_SALT_KEY/LITELLM_UI_USERNAME/
  LITELLM_UI_PASSWORD/LITELLM_DB_PASSWORD（注入 litellm 容器，ADR-014）；
- MINIO_ROOT_USER/MINIO_ROOT_PASSWORD（注入 minio 容器）、
  Langfuse 容器侧五件套与 AI_API_KEY（SALT/ENCRYPTION_KEY/NEXTAUTH_SECRET/
  DB_PASSWORD/AI_API_KEY）、ZHIPU_*/DASHSCOPE_*/OTEL_*/LANGSMITH_* 等上游组；
  （OPEN_SANDBOX_API_KEY 自 M4 批次 1 起移出本清单：双端共用密钥——compose ${VAR:?}
  注入 opensandbox server 容器 + 应用 SandboxSettings.open_sandbox_api_key 经
  X-API-Key 消费同一 .env 值，validation_alias 显式指名无前缀命中）；
- SEARXNG_SECRET（注入 searxng 容器 Flask secret_key，应用不读取；test_config.py
  按反例断言其不入 McpCredentialSettings）；
- ES_MEM_LIMIT（注入 elasticsearch 容器 mem_limit，应用不读取；M3 批次 4 B18；
  不变量「堆 ≤ mem_limit/2」——ES_JAVA_OPTS 512m 钉在 compose 侧，test_config.py
  按反例断言其不入 ESSettings）。
pydantic-settings 对未声明的环境变量按 extra="ignore" 忽略——勿按前缀全量声明进组
（单测 test_config.py 按 §7 例外清单逐组兜住）。

安全口径（项目通用纪律）：
- 密钥字段一律 SecretStr——repr/str/log/model_dump 全打码（**********），取值仅经
  get_secret_value()，且只在建立连接/拼请求头等必要出口处调用；
- 出站 URL 字段在配置层校验 scheme 必须 http/https（SSRF 面闸口）。出站请求目标
  仅取自部署配置（本文件各 *_BASE_URL/HOST），严禁以请求参数或用户输入为 URL 来源；
  第一方基建端点绑 127.0.0.1 属部署设计（ARCH §7），故此处不做内网地址拒绝。

配置三分法：改了要重启 → .env（本文件唯一读取处）；改了要不重启生效 → Nacos
（config_center，五 dataId 键位见 docs/contract/nacos-config.md）；与环境无关的
纯逻辑值 → 代码常量。密钥绝不入 Nacos。
"""
import re
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import AliasChoices, AfterValidator, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode


class BaseSettingsWithEnv(BaseSettings):
    # env_file 相对运行时 cwd 解析，所有命令统一从仓库根目录跑（Makefile 封装）
    # extra="ignore"：.env 中未被任何分组消费的变量（compose 消费型/上游上游组）不报错
    model_config = {"env_file": ".env", "extra": "ignore"}


# ---- 校验型注解（配置层是出站 URL 的唯一来源，scheme 在此收紧）----


def _validate_http_url(value: str) -> str:
    """http/https URL 校验；通过则原样返回（不归一化——保持 .env 原值供路径拼接）。"""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"必须是 http/https URL，得到：{value!r}")
    return value


def _validate_host_port(value: str) -> str:
    """host:port 形态校验（SDK 口径无 scheme，如 minio-py / nacos-server-addr）。"""
    host, sep, port = value.rpartition(":")
    if (
        not sep
        or not host
        or "/" in value
        or not port.isdigit()
        or not 1 <= int(port) <= 65535
    ):
        raise ValueError(f"必须是 host:port 形式（如 127.0.0.1:9100），得到：{value!r}")
    return value


HttpUrlStr = Annotated[str, AfterValidator(_validate_http_url)]
HostPortStr = Annotated[str, AfterValidator(_validate_host_port)]
Port = Annotated[int, Field(ge=1, le=65535)]


def _validate_optional_http_url(value: str) -> str:
    """空值放行（=未配置态，凭证门 false → 源不装载），非空走 http/https 校验。"""
    return _validate_http_url(value) if value else value


OptionalHttpUrlStr = Annotated[str, AfterValidator(_validate_optional_http_url)]


def _split_csv_list(value: object) -> object:
    """逗号分隔字符串 → 列表（剔除空段与首尾空格）；已是列表则原样放行。

    配合 NoDecode 使用：pydantic-settings 默认按 JSON 解析复杂类型，
    .env 约定为逗号分隔（CORS_ORIGINS / KB_ALLOWED_TYPES，§7），故关闭
    JSON 解析、在这里手工切分。
    """
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


# 通用配置（无前缀）：应用环境 / 服务绑定 / CORS 白名单 / MVP 默认用户
class CommonSettings(BaseSettingsWithEnv):
    app_env: Literal["dev", "production"] = "dev"  # production 隐藏 docs/redoc/openapi
    api_host: str = "127.0.0.1"  # 全部 host 端口绑 127.0.0.1（部署设计）
    api_port: Port = 8300
    cors_origins: Annotated[list[HttpUrlStr], NoDecode] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]  # 生产环境收敛为显式白名单（不接受 * 通配——每项都过 scheme 校验）
    default_user_id: str = "00000000-0000-4000-8000-000000000001"  # MVP 固定默认用户（启动幂等 seed）
    default_user_name: str = "Local"
    # 实时时间锚时区（REQ-078；app/agent/context/time_anchor.py 消费）——IANA 时区名，
    # 非法值回落 Asia/Shanghai 并告警（解析失败不阻断启动；改值需重启=部署绑定归 .env）
    timezone: str = "Asia/Shanghai"

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        return _split_csv_list(value)


# 数据库配置（DB_）：PostgreSQL + pgvector，连接池参数默认 10/5（§3.1 db/session.py）
class DBSettings(BaseSettingsWithEnv):
    host: str = "127.0.0.1"
    port: Port = 15432  # 规避本机 5432（compose 宿主映射端口）
    user: str = "ai_search"
    password: SecretStr = SecretStr("")
    name: str = "ai_search"
    pool_size: int = Field(default=10, ge=1)
    max_overflow: int = Field(default=5, ge=0)
    model_config = {"env_prefix": "DB_"}


# 日志配置（LOG_，见 app/core/logger/）
class LogSettings(BaseSettingsWithEnv):
    level: str = "INFO"  # 输出级别：TRACE / DEBUG / INFO / SUCCESS / WARNING / ERROR / CRITICAL
    file_dir: str = "logs"  # dev 环境 ERROR 日志目录（相对运行时 cwd，即仓库根）；生产只走 stdout
    slow_query_threshold: float = Field(default=200, ge=0)  # 毫秒：db/session.py 事件钩子慢查询阈值
    model_config = {"env_prefix": "LOG_"}


# MinIO 配置（MINIO_）：应用读六个——Service Account 凭据（DEV §3.2 ④，不使用 root 凭据）
class MinioSettings(BaseSettingsWithEnv):
    endpoint: HostPortStr = "127.0.0.1:9100"  # host:port 形态（minio SDK 无 scheme）
    access_key: SecretStr = SecretStr("")
    secret_key: SecretStr = SecretStr("")
    secure: bool = False
    bucket_snapshot: str = "ai-search-snapshots"
    bucket_kb: str = "ai-search-kb"
    model_config = {"env_prefix": "MINIO_"}


# Nacos 配置（NACOS_）：运行态客户端用专用只读账号（读+监听、无写权限，nacos-config.md §8）。
# 不声明 NACOS_AUTH_* 四字段——compose 消费型（注入 nacos 容器开启鉴权），勿按前缀全量声明
class NacosSettings(BaseSettingsWithEnv):
    server_addr: HostPortStr = "127.0.0.1:8849"  # SDK 填 host:port（不带 http:// 前缀与尾斜杠）
    namespace: str = "ai-search-dev"
    group: str = "ai-search"
    username: str = ""  # 运行时必填（如 ai-search-ro）；默认空仅为无 .env 时可导入，连接时 fail-fast
    password: SecretStr = SecretStr("")
    startup_timeout_s: int = Field(default=5, ge=1)
    snapshot_dir: str = "./data/nacos_snapshot"
    model_config = {"env_prefix": "NACOS_"}


# LiteLLM 网关（LITELLM_）：chat/vision/embedding/rerank 全走这里；
# master_key 与 DB 模式四变量为 compose 消费型（注入 litellm 容器，ADR-014），不声明
class LitellmSettings(BaseSettingsWithEnv):
    base_url: HttpUrlStr = "http://127.0.0.1:4100"
    api_key: SecretStr = SecretStr("")  # 静态 config 模式下与 Master Key 同值（.env 侧对齐）
    model_config = {"env_prefix": "LITELLM_"}


# 搜索/读取 MCP 凭据组（无统一前缀：字段名与环境变量名一一对应）。
# 源清单/路由在 Nacos，凭证在此（§7 组头注）；六源 = 主位 tavily/bocha/firecrawl
# + 备位 searxng（fallback_search 链首，v1.18）/ anysearch（fallback_search_secondary，
# R12）/ crawl4ai（url_reader_backup，R12）
class McpCredentialSettings(BaseSettingsWithEnv):
    mcp_tavily_url: HttpUrlStr = "https://mcp.tavily.com/mcp"
    tavily_api_key: SecretStr = SecretStr("")
    bocha_api_base: HttpUrlStr = "https://api.bochaai.com/v1"
    bocha_api_key: SecretStr = SecretStr("")
    bocha_mcp_transport: str = "stdio"  # 官方远程 MCP 可用后改 http（R1 锚定）
    bocha_mcp_command: str = "uvx"
    bocha_mcp_args: str = "bocha-search-mcp"  # R1 实测收敛；S1 装载时决定切分方式
    firecrawl_mcp_url: HttpUrlStr = "https://mcp.firecrawl.dev/mcp"
    firecrawl_api_key: SecretStr = SecretStr("")
    mcp_anysearch_url: HttpUrlStr = "https://api.anysearch.com/mcp"
    anysearch_api_key: SecretStr = SecretStr("")
    mcp_crawl4ai_url: HttpUrlStr = "http://127.0.0.1:11235/mcp/sse"
    crawl4ai_api_token: SecretStr = SecretStr("")
    # searxng 三件套（wrapper 子进程连接指针，nacos-config §2 searxng 条目；B3 R12 注
    # 遗留②接线缺口修复）：本组声明使 .env 值进 settings 单例，与子进程 env 指针注入
    # 同经 registry._resolve_pointer 统一收口。空默认=未配置态——三件套本身即 readiness
    # 门（区别于 bocha 命令的 R1 代码锚定：searxng 无独立 key，命令/参数在场即「凭证」），
    # 缺 .env 键时 credential_ready false → 备位链不预装载（降级链演练语义）。
    # SEARXNG_SECRET 为 compose 消费型（注入 searxng 容器 Flask secret_key，应用不读取，
    # §7 例外清单/.env.example 注），不声明。
    searxng_url: OptionalHttpUrlStr = ""  # 自部署环回（.env 定形 127.0.0.1:18080）；wrapper 经进程环境读取
    searxng_mcp_command: str = ""  # wrapper 入口（.env 定形值 uv，同 BOCHA_MCP_COMMAND 模式）
    searxng_mcp_args: str = ""  # wrapper 启动参数（registry stdio 分支按空白切分）
    # 和风天气通道（travel 批次 3，OQ-13——nacos-config §2 qweather 条目指针）：
    # 2024+ 新账号=专属主机 *.re.qweatherapi.com 形态，**必填无 devapi 回落**（探针
    # 实证 docs/research/travel-probe-amap-qweather-20261226.md）；空默认=未配置态
    # （双指针在场=就绪门 qweather_ready，qweather.py 消费）。
    qweather_api_url: OptionalHttpUrlStr = ""
    qweather_api_key: SecretStr = SecretStr("")
    # 高德 MCP 通道（travel 批次 3——nacos-config §2 amap 条目指针；REQ-079/ADR-026）：
    # AMAP_MCP_URL=端点指针（探针定案 streamable_http 形态 mcp.amap.com/mcp）；
    # AMAP_WEB_KEY=高德 Web 服务 key（与前端 JS API key 两类不同——立项 §3.7），
    # SecretStr=值绝不进日志/异常/配置字面量。key 经 URL query 串 ?key= 注入
    # （mcp.amap.com 形态、非 Authorization header）——脱敏盲区由
    # log_record.redact_secret_query + tools/travel/amap.py _sanitize_error_text
    # 收口（先掩码后截断）；credential_ready 就绪门=URL+key 双指针在场（registry）。
    amap_mcp_url: OptionalHttpUrlStr = ""
    amap_web_key: SecretStr = SecretStr("")
    # fliggy 飞猪AI 通道（travel 批次 3——nacos-config §2 fliggy 条目指针）：
    # fliggy_mcp_command/args=wrapper 启动指针（registry stdio spawn 消费；本组声明使
    # .env 值进 settings 单例、经 registry._resolve_pointer 统一收口——searxng 三件套
    # 同款机制；空默认=未配置态=就绪门）。flyai_cli_command/args=flyai-cli 启动指针
    # （wrapper 子进程经进程环境读取——registry 子进程 env 白名单注入面须显式声明该键
    # 才可达，SEARXNG_URL 同族；缺省 npx -y @fly-ai/flyai-cli 形态，值不硬编码进代码）。
    # flyai_api_key=可选增强（零配置可用——探针 verdict=PASS 零配置；SecretStr=值绝不
    # 进日志/异常/配置字面量，wrapper 侧异常出口另有密钥值抹除兜底）。
    fliggy_mcp_command: str = ""
    fliggy_mcp_args: str = ""
    flyai_cli_command: str = ""
    flyai_cli_args: str = ""
    flyai_api_key: SecretStr = SecretStr("")


# Langfuse 配置（LANGFUSE_）：本服务读六个——观测出口与 webhook 验签密钥（M4）；
# 容器侧五件套 + AI_API_KEY 为 compose 消费型，不声明（§7 组注）
class LangfuseSettings(BaseSettingsWithEnv):
    host: HttpUrlStr = "http://127.0.0.1:3100"
    public_key: str = ""  # pk-lf-：项目公开标识（Langfuse 客户端可见半钥），非密钥不上 SecretStr
    secret_key: SecretStr = SecretStr("")
    trace_retention_days: int = Field(default=7, ge=1)  # crons/trace_cleanup.py 分批删除过期 trace 的依据
    webhook_alert_secret: SecretStr = SecretStr("")  # 空值=拒绝校验而非放行（M4 落地）
    webhook_experiment_secret: SecretStr = SecretStr("")
    model_config = {"env_prefix": "LANGFUSE_"}


# OpenSandbox 配置（SANDBOX_，M4）：连接类变量 + 镜像（部署环境绑定）——运行参数归 Agent Spec 热调（§7）；
# OPEN_SANDBOX_API_KEY 为 compose 消费型，不声明
class SandboxSettings(BaseSettingsWithEnv):
    enabled: bool = False  # 实验功能硬口径：默认关闭
    api_base_url: HttpUrlStr = "http://127.0.0.1:8801"
    artifacts_dir: str = "./data/sandbox"
    # M4 批次 1 修复批（2026-11-30）：镜像名 env 化（SANDBOX_IMAGE）。缺省常量=
    # 基线镜像（与 code_exec.DEFAULT_SANDBOX_IMAGE 恒等，test_config 双源断言锁）；
    # 图表题需 matplotlib/numpy/pandas——用 deploy/sandbox/Dockerfile.python-node
    # 派生镜像并以 SANDBOX_IMAGE=opensandbox-python-node:1.1 覆盖（升级纪律：新 tag
    # 不覆盖 1.0，基线与派生并行，见该 Dockerfile 头注）。
    image: str = "opensandbox-python-node:1.0"
    # M4 批次 1（REQ-023 执行面）：OPEN_SANDBOX_API_KEY 翻转为双端共用密钥（compose
    # ${VAR:?} 注入 opensandbox server 容器 + 应用经 X-API-Key 消费同一 .env 值）；
    # validation_alias 显式指名——env_prefix 不前置（SANDBOX_API_KEY 前缀键不命中，
    # test_config.py test_sandbox_api_key_alias_read 反向锁定）。空缺省=未配置态
    # （integration 用例按此 skip）。SecretStr 全链路打码，取值仅限 X-API-Key 头出口。
    open_sandbox_api_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("OPEN_SANDBOX_API_KEY"),
    )
    model_config = {"env_prefix": "SANDBOX_"}


# SSE / 流式（SSE_）：事件 TTL 为滑动续期（每事件写入刷新，ADR-003 v1.7 增注）
class SseSettings(BaseSettingsWithEnv):
    event_ttl_minutes: int = Field(default=30, ge=1)
    heartbeat_seconds: int = Field(default=15, ge=1)
    buffer_max_events: int = Field(default=20000, ge=1)
    model_config = {"env_prefix": "SSE_"}


# 知识库（KB_）：embedding_dim 为 schema 常量，变更需迁移（§7 注）
class KbSettings(BaseSettingsWithEnv):
    max_file_mb: int = Field(default=20, ge=1)  # 上传白名单配套的 20MB 上限
    allowed_types: Annotated[list[str], NoDecode] = ["pdf", "md", "txt", "docx"]
    embedding_dim: int = Field(default=1024, ge=1)
    chunk_size: int = Field(default=800, ge=1)
    chunk_overlap: int = Field(default=120, ge=0)
    top_k_per_query: int = Field(default=8, ge=1)
    # pdf 书签大纲层级校正总开关（.env 档：改需重启；非 Nacos 键、零契约变更）。
    # true=装配前用书签钉正 heading 层级并写 parse_meta.heading_outline；
    # false=完全等价旧管线（跳过书签校正与序列清洗、不写该 parse_meta 键）——回退门。
    pdf_outline_correction: bool = True
    # pdf docling 输出多信号复核层总开关（工单 B，.env 档：改需重启；非 Nacos 键）。
    # true=docling 类型标签进 IR 前过排版事实复核门：非书签锚点 heading 降级当且
    # 仅当（盒高 <正文众数×1.05 且 非加粗 且 句末标点矛盾——含同名家族继承）；
    # 无矛盾证据尊重版面模型标签（真标题零误降方向）。formula/code 候选按盒高+
    # 字体名复核降级；含 Fix 2 提升通道的高度回落（字号死亡标本恢复提升能力）。
    # 写 parse_meta.heading_review。false=完全等价旧管线（零降级、零回落、不写
    # 该 parse_meta 键）——回退门。
    pdf_heading_review: bool = True
    # KB 图片管线批 2（REQ-072/A58；nacos-config §3 v1.63 `.env` 新键）：沙箱视角的
    # 后端中继源（.env 档：改需重启；非 Nacos 键、非密钥）。容器内访问宿主后端用
    # host.docker.internal，宿主直跑改 http://127.0.0.1:8300。只取 host 名进沙箱
    # egress 放行（NetworkRule 无端口粒度）。
    image_relay_origin: str = "http://host.docker.internal:8300"
    model_config = {"env_prefix": "KB_"}

    @field_validator("allowed_types", mode="before")
    @classmethod
    def _split_allowed_types(cls, value: object) -> object:
        return _split_csv_list(value)

    @model_validator(mode="after")
    def _check_chunk_overlap(self) -> "KbSettings":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("KB_CHUNK_OVERLAP 必须 < KB_CHUNK_SIZE（否则切片窗口不前进）")
        return self


# 飞书开放平台（FEISHU_，M3 批次 3 / B20；凭据只进 .env 禁入 Nacos——裁决 #8，
# Nacos 拒收疑似密钥字段）。app_id/app_secret 为 SecretStr：业务侧一律 get_secret_value
# 消费、零 str 化零打印（异常文本经 feishu_client.redact 脱敏）。space_id 已**停止
# 消费**（多空间工单 D4，2026-11-30——同步为全部可读空间自动遍历：manual=全空间、
# scheduled=存量空间 diff；绑定已设仍全空间遍历，RT-4 弃用回归锁；字段保留+.env
# 用户侧零破坏，删除待用户裁决）；api_base 沿 notebook
# FEISHU_API_BASE 形态（默认官方域名；出站 URL scheme 在配置层收紧——HttpUrlStr）。
class FeishuSettings(BaseSettingsWithEnv):
    app_id: SecretStr = SecretStr("")
    app_secret: SecretStr = SecretStr("")
    # 弃用注（多空间工单 D4）：FEISHU_SPACE_ID 停止消费——全空间自动遍历（2026-11-30
    # 用户裁决）；字段保留（.env 零破坏），删除待用户裁决
    space_id: str = ""
    api_base: HttpUrlStr = "https://open.feishu.cn"
    model_config = {"env_prefix": "FEISHU_"}


# Elasticsearch（ES_，M3 批次 4 / B18）：应用读五键（host/port/username/password/
# index_prefix）——rag/indexers/es_client.py 工厂经 es_settings 单例读；连接目标仅取
# 自部署配置（本组字段），不来自请求参数或用户输入（SSRF 面口径同模块 docstring）。
# ES_MEM_LIMIT 为 compose 消费型（注入容器 mem_limit，应用不读取）——沿
# SEARXNG_SECRET 例外清单先例，组注记、不声明字段。
# 开关不在 settings：kb.es_enabled 是 Nacos Agent Spec 键（pipeline.read_es_enabled，
# 非严格布尔缺省 false 灰度安全）——本组零开关键。六键全缺省=零 .env 可跑
# （新机器 cp .env.example .env 不填 ES_ 段即可起 ES 并跑通）。
class ESSettings(BaseSettingsWithEnv):
    host: str = "127.0.0.1"
    port: Port = 19200  # 9200+10000 惯例（postgres 15432 / redis 16379 同族）
    username: str = ""  # 空=不带 basic auth（compose 侧 xpack.security.enabled=false）
    password: SecretStr = SecretStr("")  # 与 username 成对；SecretStr 全链路打码
    index_prefix: str = "ai_search"  # 索引名前缀（data-model §1.19 {prefix}_kb_chunks）
    model_config = {"env_prefix": "ES_"}

    @field_validator("index_prefix")
    @classmethod
    def _validate_index_prefix(cls, value: str) -> str:
        # ES 索引名合法字符子集收紧：小写字母/数字/下划线
        #（防 \/*?"<>| 空格,# 等非法字符注入索引名）
        if not re.fullmatch(r"[a-z0-9_]{1,32}", value):
            raise ValueError(
                f"ES_INDEX_PREFIX 必须为小写字母/数字/下划线（1~32 位），得到：{value!r}"
            )
        return value


# ---- 模块级单例：业务代码 import 即用（与分组一一对应）----

common_settings = CommonSettings()
db_settings = DBSettings()
log_settings = LogSettings()
minio_settings = MinioSettings()
nacos_settings = NacosSettings()
litellm_settings = LitellmSettings()
mcp_settings = McpCredentialSettings()
langfuse_settings = LangfuseSettings()
sandbox_settings = SandboxSettings()
sse_settings = SseSettings()
kb_settings = KbSettings()
feishu_settings = FeishuSettings()
es_settings = ESSettings()

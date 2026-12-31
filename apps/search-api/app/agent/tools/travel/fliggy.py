"""fliggy 薄 stdio MCP wrapper——飞猪AI（flyai-cli）子进程桥接（travel 批次 3）。

契约溯源（冻结，不改语义）：
- nacos-config.md §2 `fliggy` 条目（v1.77 travel 批次 1 契约先行批）：`flyai-cli`
  （npm，stdout 单行 JSON）→ **自研薄 stdio MCP wrapper**（沿 `searxng_mcp.py` 先例——
  wrapper 为 registry 内一等 MCP 源，熔断/条件装载/降级披露全套复用）；
  `command_env=FLIGGY_MCP_COMMAND` / `args_env=FLIGGY_MCP_ARGS` 指向本模块入口
  （registry stdio spawn 指针，键面契约冻结）；`enabled=false` 灰度、翻键=用户动作；
- 立项 `travel-initiation-20261129.md` §3.2（四专家工具白名单 `fliggy_search`——
  交通/酒店/景点专家主源）/ §3.5 工具层-降级行（**畸形输出〔JSON 解析失败等〕同失败
  处置入降级链，2026-12-25 钉**——降级链 fliggy→web_search 通用搜索）/
  R-T1（stdout JSON 形态漂移风险=畸形输出失败处置 + 本模块 fixture 护栏单测）；
- 探针 `travel-probe-flyai-20261129.md` §3 包装层三约束：
  ①commander 静默忽略错误旗标（`--check-in` 被忽略致空输出）——**自校验参数后再透传**；
  ②stdout 单行 JSON 确认；POI description 极长——截断/URL 键保真控上下文预算；
  ③部署形态=CLI 启动指针经环境变量（缺省 `npx -y @fly-ai/flyai-cli`，本地安装后可换
  node 直启避免每轮冷启）；
- `spec.travel.tool_limits={"fliggy_search":10}`（nacos-config §3——每专家轮内调用
  上限，middleware/调用上限段消费，不在本模块）。

双层 spawn 结构（本模块=第二层；第一层 registry→本 wrapper 由 mcp.json fliggy 条目
stdio 指针承载，装载/熔断归 registry，本模块只做 CLI 桥接）：

    registry (MultiServerMCPClient, stdio)
      └─ FLIGGY_MCP_COMMAND + FLIGGY_MCP_ARGS → 本 wrapper（FastMCP stdio server）
           └─ 每次工具调用 spawn flyai-cli（FLYAI_CLI_COMMAND + FLYAI_CLI_ARGS）
                └─ stdout 单行 JSON → 信封判错/截断 → JSON 串返回

环境指针（wrapper 子进程经**进程环境**读取；mcp.json 不承载端点/命令值——§2「值只能
是指针」；registry stdio 分支经白名单环境 spawn，指针须由 registry 子进程 env 注入面
显式声明后可达——SEARXNG_URL 同族）：

    FLIGGY_MCP_COMMAND / FLIGGY_MCP_ARGS   wrapper 启动指针（registry stdio spawn 用）
    FLYAI_CLI_COMMAND / FLYAI_CLI_ARGS     flyai-cli 启动指针（.env 定形 npx 形态；
                                           值不硬编码进代码——本模块只读进程环境）
    FLYAI_API_KEY                          可选增强（零配置可用——探针 verdict=PASS
                                           零配置；**值只进 .env**，绝不进日志/异常/
                                           配置字面量——ADR-005）

失败语义（单测钉住 test_travel_fliggy_mcp.py）：
- 非零退出 / stdout 无合法单行 JSON（含空输出）/ CLI 包络超时 / 业务信封 status≠0
  → ToolError（MCP 层错误 → registry 熔断计数 → 降级链 fliggy→web_search）；
  畸形输出**不许静默透传**（立项 §3.5 工具层-降级行）；
- 入参自校验先行（探针约束①）：缺必填 / 跨命令参数 / 非法枚举 / 畸形日期一律
  ToolError 拒发（零 spawn）——CLI 对不认识/缺省的旗标静默忽略，包装层必须挡住，
  防静默空结果污染专家输出；
- 外部派生文本（stderr / 业务 message）进异常前经密钥值抹除 + sanitize_log_text
  净化（控制符剥除+限长——日志/异常脱敏纪律，ADR-005）。
"""

import asyncio
import contextlib
import json
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from app.core.logger import redact_secret_query, sanitize_log_text

# ── 代码常量（与环境无关的纯逻辑值，配置三分法归代码层）──

CLI_TIMEOUT_S: float = 25.0  # wrapper 侧 CLI 包络：registry timeout_s=30（nacos-config §2
#   fliggy 条目），贴边留 5s 裕量给 stdio 序列化与 spawn（searxng wrapper 先例同构；
#   探针实测最长命令 search-hotel 5.34s 含 npx 冷启，25s 充裕）
MAX_ITEMS: int = 10          # 嵌套列表条目上限（itemList/分段列表——上下文预算，探针约束②）
MAX_FIELD_CHARS: int = 400   # 单字符串值上限（POI 长描述数百字——截断，探针约束②）
MAX_URL_CHARS: int = 2000    # URL/图片键加宽帽（残余 #11——豁免保真+体量兜底兼得）
MAX_QUERY_CHARS: int = 512   # 文本入参 sanity 上限（ai-search 全句自然语言可较长）

mcp = FastMCP("fliggy_mcp")


# ── 8 命令面（flyai-cli 实测 4 主命令 + 上游 references 文档 4 次级命令；
#    真调补测归联调轮——探针 `travel-probe-flyai-20261129.md`）──


@dataclass(frozen=True)
class CommandSpec:
    """单命令参数面：required=缺即拒发；optional=旗标集（跨命令参数拒收）。"""

    required: tuple[str, ...]
    optional: tuple[str, ...]


#: search-flight / search-train 共享参数面（上游 references 两文档字段集逐字一致）
_FLIGHT_TRAIN_OPTIONAL: tuple[str, ...] = (
    "destination", "dep_date", "dep_date_start", "dep_date_end", "back_date",
    "back_date_start", "back_date_end", "journey_type", "seat_class_name",
    "transport_no", "transfer_city", "dep_hour_start", "dep_hour_end",
    "arr_hour_start", "arr_hour_end", "total_duration_hour", "max_price", "sort_type",
)

#: 8 命令注册表（字段名=snake_case 工具面；CLI 旗标=kebab-case 逐字段映射——
#: `_cli_flag`。required 集取自上游各命令文档「(required)」标注）
FLIGGY_COMMANDS: dict[str, CommandSpec] = {
    "search-flight": CommandSpec(("origin",), _FLIGHT_TRAIN_OPTIONAL),
    "search-train": CommandSpec(("origin",), _FLIGHT_TRAIN_OPTIONAL),
    "search-hotel": CommandSpec(
        ("dest_name",),
        ("key_words", "poi_name", "hotel_types", "sort", "check_in_date",
         "check_out_date", "hotel_stars", "hotel_bed_types", "max_price"),
    ),
    "search-poi": CommandSpec(("city_name",), ("poi_level", "keyword", "category")),
    "keyword-search": CommandSpec(("query",), ()),
    "ai-search": CommandSpec(("query",), ()),
    "search-marriott-hotel": CommandSpec(
        ("dest_name",),
        ("key_words", "poi_name", "hotel_brands", "hotel_name", "hotel_bed_types",
         "max_price", "sort", "check_in_date", "check_out_date"),
    ),
    "search-marriott-package": CommandSpec(("keyword",), ("sort_type",)),
}

#: 值域枚举（取自上游 references 各命令文档，非法值拒发防 CLI 静默忽略）
_SORT_ENUM = frozenset({"distance_asc", "rate_desc", "price_asc", "price_desc", "no_rank"})
_PACKAGE_SORT_TYPE_ENUM = frozenset({"price_asc", "price_desc"})  # marriott-package
_SEARCH_SORT_TYPE_ENUM = frozenset(set("12345678"))  # flight/train 排序码 1~8
_JOURNEY_TYPE_ENUM = frozenset({"1", "2"})  # 1=直达/直飞 2=中转/联程
_HOTEL_TYPE_ENUM = frozenset({"酒店", "民宿", "客栈"})
_BED_TYPE_ENUM = frozenset({"大床房", "双床房", "多床房"})
_HOTEL_STARS_ENUM = frozenset({"1", "2", "3", "4", "5"})
_POI_CATEGORY_ENUM = frozenset({
    "自然风光", "山湖田园", "森林丛林", "峡谷瀑布", "沙滩海岛", "沙漠草原",
    "人文古迹", "古镇古村", "历史古迹", "园林花园", "宗教场所", "公园乐园",
    "主题乐园", "水上乐园", "影视基地", "动物园", "植物园", "海洋馆", "体育场馆",
    "演出赛事", "剧院剧场", "博物馆", "纪念馆", "展览馆", "地标建筑", "市集",
    "文创街区", "城市观光", "户外活动", "滑雪", "漂流", "冲浪", "潜水", "露营", "温泉",
})

_DATE_FIELDS = frozenset({
    "dep_date", "dep_date_start", "dep_date_end", "back_date",
    "back_date_start", "back_date_end", "check_in_date", "check_out_date",
})
_TEXT_FIELDS = frozenset({
    "origin", "destination", "seat_class_name", "transport_no", "transfer_city",
    "dest_name", "key_words", "poi_name", "hotel_name", "hotel_brands",
    "keyword", "query", "city_name",
})
_HOUR_FIELDS: dict[str, tuple[int, int]] = {
    "dep_hour_start": (0, 23), "dep_hour_end": (0, 23),
    "arr_hour_start": (0, 23), "arr_hour_end": (0, 23),
}
_POSITIVE_INT_FIELDS = frozenset({"max_price", "total_duration_hour"})

#: 截断豁免键标记（键名含任一标记的字符串值不截断——jumpUrl/mainPic/detailUrl/picUrl
#: 等预订/图片链接必须保真，截断链接=坏预订入口；探针约束②）
_URL_PRESERVE_MARKERS: tuple[str, ...] = ("url", "pic")


def _cli_flag(field: str) -> str:
    """工具面 snake_case → CLI kebab-case 旗标（上游文档逐字段核对）。"""
    return "--" + field.replace("_", "-")


def _safe_text(raw: Any) -> str:
    """外部派生文本进异常前的脱敏出口（脱敏盲区单一收口）：FLYAI_API_KEY 值字面
    替换（CLI 回显盲区）→ URL query 盲区掩码（`log_record.redact_secret_query`——
    键值不在手也按密钥族参数名形态掩）→ 控制符剥除与限长（`sanitize_log_text`）。

    **次序铁律：先掩码后截断**（log_record.redact_secret_query docstring 同款；
    amap._sanitize_error_text 先例）——截断不得切进未掩码值：先 sanitize_log_text
    限长后替换会把跨界密钥的前缀残片留在输出（评审 P1 实证 'flyak-secr' 形态，
    经 ToolError→toolkit 降级臂 reason 注入模型上下文）。"""
    text = str(raw) if raw else ""
    secret = os.environ.get("FLYAI_API_KEY", "")
    if secret:
        text = text.replace(secret, "***")
    return sanitize_log_text(redact_secret_query(text))


def _cli_argv_prefix() -> list[str]:
    """flyai-cli 启动指针（wrapper 进程环境读取；缺失=快速失败指名变量，零 spawn）。"""
    command = os.environ.get("FLYAI_CLI_COMMAND", "").strip()
    if not command:
        raise ToolError(
            "FLYAI_CLI_COMMAND 未设置（wrapper 进程环境）——在 .env 配置 flyai-cli "
            "启动指针（缺省形态 npx，如 FLYAI_CLI_COMMAND=npx / "
            "FLYAI_CLI_ARGS=-y @fly-ai/flyai-cli）并重启后端"
        )
    args_text = os.environ.get("FLYAI_CLI_ARGS", "").strip()
    return [command, *args_text.split()]


def _child_env() -> dict[str, str]:
    """flyai-cli 子进程环境：wrapper 进程环境全量透传——FLYAI_API_KEY 在场即随行
    （可选增强，探针约束⑤），缺省零配置可用。"""
    return dict(os.environ)


def _split_enum_list(value: Any, allowed: frozenset[str], field: str) -> str:
    """逗号分隔枚举列表校验（hotel_stars/hotel_bed_types/hotel_types——逐项校验重组）。"""
    items = [part.strip() for part in str(value).split(",") if part.strip()]
    if not items:
        raise ToolError(f"{field} 不能为空")
    bad = [item for item in items if item not in allowed]
    if bad:
        raise ToolError(
            f"{field} 含非法值 {bad}（合法面：{sorted(allowed)}）——非法旗标会被 CLI "
            "静默忽略（探针实测），包装层拒发"
        )
    return ",".join(items)


def _validate_value(command: str, field: str, value: Any) -> str:
    """单字段值校验（自校验参数后再透传——探针约束①）：非法一律 ToolError 拒发。"""
    prefix = f"{command}.{field}"
    if field in _DATE_FIELDS:
        text = str(value).strip()
        try:
            datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            raise ToolError(
                f"{prefix} 日期格式须为 YYYY-MM-DD，收到：{_safe_text(value)}"
            ) from None
        return text
    if field == "sort":
        text = str(value).strip()
        if text not in _SORT_ENUM:
            raise ToolError(f"{prefix} 须为 {sorted(_SORT_ENUM)} 之一，收到：{_safe_text(value)}")
        return text
    if field == "sort_type":
        text = str(value).strip()
        allowed = (
            _PACKAGE_SORT_TYPE_ENUM if command == "search-marriott-package"
            else _SEARCH_SORT_TYPE_ENUM
        )
        if text not in allowed:
            raise ToolError(
                f"{prefix} 须为 {sorted(allowed)} 之一（{command} 面域），收到：{_safe_text(value)}"
            )
        return text
    if field == "journey_type":
        text = str(value).strip()
        if text not in _JOURNEY_TYPE_ENUM:
            raise ToolError(f"{prefix} 须为 1（直达/直飞）或 2（中转/联程），收到：{_safe_text(value)}")
        return text
    if field == "hotel_types":
        return _split_enum_list(value, _HOTEL_TYPE_ENUM, prefix)
    if field == "hotel_bed_types":
        return _split_enum_list(value, _BED_TYPE_ENUM, prefix)
    if field == "hotel_stars":
        return _split_enum_list(value, _HOTEL_STARS_ENUM, prefix)
    if field == "category":
        text = str(value).strip()
        if text not in _POI_CATEGORY_ENUM:
            raise ToolError(f"{prefix} 须为上游文档枚举值之一（单选），收到：{_safe_text(value)}")
        return text
    if field in _POSITIVE_INT_FIELDS:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ToolError(f"{prefix} 须为正数，收到：{_safe_text(value)}")
        return str(int(value))
    if field in _HOUR_FIELDS:
        low, high = _HOUR_FIELDS[field]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ToolError(f"{prefix} 须为 {low}~{high} 整数，收到：{_safe_text(value)}")
        return str(value)
    if field == "poi_level":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
            raise ToolError(f"{prefix} 须为 1~5 整数（景区等级），收到：{_safe_text(value)}")
        return str(value)
    # 文本族（含未列名的兜底面）：非空 + sanity 上限 + 旗标注入防护
    text = str(value).strip()
    if not text:
        raise ToolError(f"{prefix} 不能为空")
    if text.startswith("-"):
        # argv 旗标注入防护（盘点验收 P2 修复轮——安全 lens②）：文本值以 `-` 开头
        # 会在子进程 argv 里被 CLI 当旗标消费（commander 静默忽略未知旗标/误吞已知
        # 旗标——探针实测 --check-in 形态），包装层拒发
        raise ToolError(
            f"{prefix} 不接受以 - 开头的值（CLI 旗标注入防护——未知旗标会被静默忽略，"
            "包装层拒发）"
        )
    if len(text) > MAX_QUERY_CHARS:
        raise ToolError(f"{prefix} 超长（上限 {MAX_QUERY_CHARS} 字符）")
    return text


def _build_command_args(command: str, params: dict[str, Any]) -> list[str]:
    """命令参数段构造：先按 CommandSpec 自校验（探针约束①），后逐字段出旗标。

    argv 顺序=required → optional 按注册表序（确定性，测试可断言精确 argv）。
    """
    spec = FLIGGY_COMMANDS.get(command)
    if spec is None:
        raise ToolError(
            f"未知 fliggy 命令：{command}（合法面：{sorted(FLIGGY_COMMANDS)}）"
        )
    allowed = (*spec.required, *spec.optional)
    provided = {
        key: value for key, value in params.items()
        if value is not None and (not isinstance(value, str) or value.strip())
    }
    unknown = sorted(set(provided) - set(allowed))
    if unknown:
        raise ToolError(
            f"{command} 不接受参数 {unknown}——跨命令旗标会被 CLI 静默忽略"
            f"（探针实测 --check-in 形态），包装层拒发；{command} 合法面：{sorted(allowed)}"
        )
    missing = [name for name in spec.required if name not in provided]
    if missing:
        raise ToolError(
            f"{command} 缺必填参数 {missing}——CLI 对缺旗标静默空结果，必须自校验后透传"
        )
    argv: list[str] = [command]
    for field in allowed:
        if field in provided:
            argv.extend([_cli_flag(field), _validate_value(command, field, provided[field])])
    return argv


async def _spawn_cli(
    argv: list[str], env: dict[str, str]
) -> tuple[int, str, str]:
    """flyai-cli 子进程物理出口（单测缝——假体替换本函数，零真进程）。

    任何异常路径（含外层 asyncio.timeout 触发的取消）先 kill 再回抛——子进程不留僵尸。
    """
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout_bytes, stderr_bytes = await proc.communicate()
    except BaseException:  # noqa: BLE001 —— CancelledError/TimeoutError 均须先收尸再回抛
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        raise
    return (
        int(proc.returncode or 0),
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace"),
    )


def _parse_stdout(stdout: str) -> dict[str, Any]:
    """stdout 单行 JSON→dict（探针确认形态）：逐非空行取首个合法 JSON 对象。

    npx 前导噪音行（warning 等）解析失败自然跳过；**无任何可解析对象=失败形态**
    （空输出/畸形 JSON——立项 §3.5 畸形输出同失败处置，不许静默透传 R-T1 漂移嫌疑）。
    """
    for line in stdout.splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    raise ToolError(
        "flyai-cli stdout 无合法单行 JSON 对象（空输出/畸形 JSON=失败处置入降级链；"
        "R-T1 形态漂移嫌疑）——检查 flyai-cli 版本与命令旗标形态"
    )


def _truncate_value(key: str, value: Any) -> Any:
    """递归截断（探针约束②——控上下文预算）：字符串超长截断（URL/图片键宽帽
    MAX_URL_CHARS 豁免保真）；列表条目上限 MAX_ITEMS；映射逐键下钻。"""
    if isinstance(value, str):
        if any(marker in key.lower() for marker in _URL_PRESERVE_MARKERS):
            return value[:MAX_URL_CHARS]
        return value[:MAX_FIELD_CHARS]
    if isinstance(value, list):
        return [_truncate_value(key, item) for item in value[:MAX_ITEMS]]
    if isinstance(value, dict):
        return {sub_key: _truncate_value(sub_key, sub_value) for sub_key, sub_value in value.items()}
    return value


#: fliggy 命令 Literal（MCP schema 枚举面与运行时注册表同源——sorted(FLIGGY_COMMANDS)）
_FLIGGY_COMMAND = Literal[
    "ai-search", "keyword-search", "search-flight", "search-hotel",
    "search-marriott-hotel", "search-marriott-package", "search-poi", "search-train",
]


async def fliggy_search(
    command: _FLIGGY_COMMAND,
    origin: str | None = None,
    destination: str | None = None,
    dep_date: str | None = None,
    dep_date_start: str | None = None,
    dep_date_end: str | None = None,
    back_date: str | None = None,
    back_date_start: str | None = None,
    back_date_end: str | None = None,
    journey_type: int | None = None,
    seat_class_name: str | None = None,
    transport_no: str | None = None,
    transfer_city: str | None = None,
    dep_hour_start: int | None = None,
    dep_hour_end: int | None = None,
    arr_hour_start: int | None = None,
    arr_hour_end: int | None = None,
    total_duration_hour: int | None = None,
    max_price: int | None = None,
    sort_type: str | None = None,
    dest_name: str | None = None,
    key_words: str | None = None,
    poi_name: str | None = None,
    hotel_types: str | None = None,
    sort: str | None = None,
    check_in_date: str | None = None,
    check_out_date: str | None = None,
    hotel_stars: str | None = None,
    hotel_bed_types: str | None = None,
    hotel_brands: str | None = None,
    hotel_name: str | None = None,
    city_name: str | None = None,
    poi_level: int | None = None,
    keyword: str | None = None,
    category: str | None = None,
    query: str | None = None,
) -> str:
    """Search Fliggy travel inventory (flights/trains/hotels/POIs/keyword/AI search)
    by spawning the flyai-cli subprocess and returning its single-line JSON result.

    command selects the flyai CLI subcommand; each has its own parameter surface
    (extra params are rejected here — the upstream CLI silently ignores unknown
    flags, so this wrapper validates BEFORE spawning):

    - search-flight / search-train (required: origin) — destination, dep_date,
      dep_date_start/end, back_date, back_date_start/end, journey_type (1=direct,
      2=connecting), seat_class_name, transport_no, transfer_city,
      dep_hour_start/end, arr_hour_start/end (0-23), total_duration_hour,
      max_price (CNY), sort_type ("1"-"8": 3=price asc, 4=duration asc, 8=direct first)
    - search-hotel (required: dest_name) — key_words, poi_name, hotel_types
      (酒店/民宿/客栈), sort (distance_asc/rate_desc/price_asc/price_desc/no_rank),
      check_in_date, check_out_date, hotel_stars ("4,5"), hotel_bed_types
      (大床房/双床房/多床房), max_price
    - search-poi (required: city_name) — poi_level (1-5), keyword, category
      (single select, e.g. 自然风光/人文古迹/主题乐园/温泉); POI coords come from
      amap (Fliggy POI results carry no coordinates)
    - keyword-search / ai-search (required: query) — natural-language broad
      discovery (visa/cruise/SIM/group tour) and semantic travel search
    - search-marriott-hotel (required: dest_name) — key_words, poi_name,
      hotel_brands, hotel_name, hotel_bed_types, max_price, sort, check_in_date,
      check_out_date
    - search-marriott-package (required: keyword, single dimension) — sort_type
      (price_asc/price_desc)

    Dates use YYYY-MM-DD. Results keep the upstream envelope (status/message/
    systemMessage/data.itemList); item lists are capped and long prose truncated
    while booking URLs (jumpUrl/detailUrl) and picture URLs stay intact (wide
    2000-char cap). status not in (0, "0") — **missing status key included** —
    non-zero CLI exit, invalid/empty JSON output, or timeout raise a tool error
    (treated as source failure in the degradation chain — do not retry blindly;
    fall back to web search).

    Returns:
        str: JSON string (ensure_ascii=False) — the truncated upstream envelope.

    Error Handling:
        - FLYAI_CLI_COMMAND/FLYAI_CLI_ARGS missing → error naming the variable.
        - Param validation failures → error BEFORE spawning (no silent empty results).
        - Non-zero exit / malformed JSON / timeout / status missing or != 0 → error
          with sanitized stderr/message (secrets redacted, control chars stripped).
    """
    # 参数显式映射（残余 #8：不用 locals() 收集——消除「函数体前部零局部变量」
    # 隐含前提；argv 形态逐位不变）
    params: dict[str, Any] = {
        "origin": origin,
        "destination": destination,
        "dep_date": dep_date,
        "dep_date_start": dep_date_start,
        "dep_date_end": dep_date_end,
        "back_date": back_date,
        "back_date_start": back_date_start,
        "back_date_end": back_date_end,
        "journey_type": journey_type,
        "seat_class_name": seat_class_name,
        "transport_no": transport_no,
        "transfer_city": transfer_city,
        "dep_hour_start": dep_hour_start,
        "dep_hour_end": dep_hour_end,
        "arr_hour_start": arr_hour_start,
        "arr_hour_end": arr_hour_end,
        "total_duration_hour": total_duration_hour,
        "max_price": max_price,
        "sort_type": sort_type,
        "dest_name": dest_name,
        "key_words": key_words,
        "poi_name": poi_name,
        "hotel_types": hotel_types,
        "sort": sort,
        "check_in_date": check_in_date,
        "check_out_date": check_out_date,
        "hotel_stars": hotel_stars,
        "hotel_bed_types": hotel_bed_types,
        "hotel_brands": hotel_brands,
        "hotel_name": hotel_name,
        "city_name": city_name,
        "poi_level": poi_level,
        "keyword": keyword,
        "category": category,
        "query": query,
    }
    params = {key: value for key, value in params.items() if value is not None}
    argv = [*_cli_argv_prefix(), *_build_command_args(command, params)]
    try:
        async with asyncio.timeout(CLI_TIMEOUT_S):
            returncode, stdout, stderr = await _spawn_cli(argv, _child_env())
    except TimeoutError as exc:
        raise ToolError(
            f"flyai-cli 调用超时（>{CLI_TIMEOUT_S:g}s 包络）——失败处置入降级链"
            "（fliggy→web_search）"
        ) from exc
    except OSError as exc:
        # CLI 启动失败（命令不存在/权限——FileNotFoundError/PermissionError 族）：
        # 同失败处置转 ToolError 带可操作修复提示，不冒裸异常（searxng wrapper 先例）
        raise ToolError(
            f"flyai-cli 启动失败（{type(exc).__name__}）——检查 FLYAI_CLI_COMMAND/"
            "FLYAI_CLI_ARGS 指针与 CLI 本地安装（npm i -g @fly-ai/flyai-cli，"
            "或保持 npx 拉取形态）"
        ) from exc
    if returncode != 0:
        raise ToolError(
            f"flyai-cli 非零退出（exit code={returncode}）stderr: {_safe_text(stderr)} "
            "——失败处置入降级链（fliggy→web_search）"
        )
    payload = _parse_stdout(stdout)
    status = payload.get("status")
    # 残余 #6：status 不在 (0,'0')（含缺失/布尔 False）即同失败处置（对齐 R-T1
    # 畸形输出不许静默透传——无状态信封可能为上游形态漂移/截断残帧）。
    if isinstance(status, bool) or status not in (0, "0"):
        raise ToolError(
            f"flyai 业务失败 status={_safe_text(status)} message: "
            f"{_safe_text(payload.get('message'))}——失败处置入降级链"
        )
    return json.dumps(_truncate_value("data", payload), ensure_ascii=False)


# 工具注册：仅暴露 fliggy_search 一个查询类工具（spec.travel.tool_limits 同名面；
# 只读不预订——readOnlyHint=true；价格/余票实时变动 idempotentHint=false）
mcp.tool(
    name="fliggy_search",
    annotations=ToolAnnotations(
        title="Search Fliggy travel inventory (flyai-cli)",
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    ),
)(fliggy_search)


def main() -> None:
    """stdio 传输启动入口（python -m app.agent.tools.travel.fliggy）。"""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

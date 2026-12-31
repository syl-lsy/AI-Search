"""unit 层：fliggy 薄 stdio MCP wrapper（travel 批次 3——nacos-config.md §2 fliggy 条目注记）。

钉住的语义（冻结契约，逐条对应测试；契约溯源）：
- 仅暴露 fliggy_search 一个工具（spec.travel.tool_limits={fliggy_search:10} 同名面；
  readOnlyHint=true——查询类工具）；
- 8 命令面全覆盖（flyai-cli search-flight/search-train/search-hotel/search-poi/
  keyword-search/ai-search/search-marriott-hotel/search-marriott-package——探针①
  `travel-probe-flyai-20261129.md` 实测 4 主命令 PASS；次级 4 命令参数 schema 取自
  上游 references 文档，真调补测归联调轮）；
- 包装层三约束（探针 §3「包装层设计约束」）：①commander 静默忽略错误旗标——wrapper
  必须自校验参数后再透传（缺必填/跨命令参数/非法枚举一律 ToolError 拒发）；
  ②stdout 单行 JSON→dict；POI 长描述截断/URL 键保真控上下文预算；③空输出=失败；
- 失败形态四类（立项 §3.5 工具层-降级行 2026-12-25 钉：畸形输出同失败处置入降级链，
  不许静默透传）——非零退出 / JSON 解析失败〔含空输出/非 dict〕/ 超时 /
  业务信封 status≠0——全部 ToolError 且外部派生文本经 sanitize_log_text 净化；
- CLI 启动指针 FLIGGY_CLI_COMMAND/FLYAI_CLI_ARGS 从 wrapper 进程环境读取
  （缺省 npx -y @fly-ai/flyai-cli 形态、值不硬编码进代码——nacos-config §2
  command_env/args_env 指针机制同族）；指针缺失=快速失败（零 spawn 尝试）；
- FLYAI_API_KEY 可选增强：进程环境有值即透传子进程 env，缺省零配置可用（探针
  verdict=PASS 零配置）；key 值绝不进异常/日志面（ADR-005 密钥纪律）；
- 子进程 spawn 全 mock（_spawn_cli 测试缝，零真网零真进程——unit 层纪律；
  stdio 真子进程冒烟/真 CLI 联调归 integration 轮）。
"""

import asyncio
import json
from typing import Any

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from app.agent.tools.travel import fliggy

_SUCCESS_ITEM: dict[str, Any] = {
    "adultPrice": "¥400.0",
    "jumpUrl": "https://h5.m.fliggy.com/booking/xyz",
    "tags": ["价格最低"],
}
_SUCCESS_ENVELOPE: dict[str, Any] = {
    "status": 0,
    "message": "success",
    "systemMessage": "数据仅供参考",
    "data": {"itemList": [_SUCCESS_ITEM]},
}


def _fake_spawn(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
    capture: dict[str, Any] | None = None,
    delay: float = 0.0,
) -> None:
    """把模块子进程出口换到假体（零真进程；capture 记录 argv 与子进程 env）。"""

    async def _spawn(argv: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        if capture is not None:
            capture["argv"] = argv
            capture["env"] = dict(env)
        if delay:
            await asyncio.sleep(delay)
        return returncode, stdout, stderr

    monkeypatch.setattr(fliggy, "_spawn_cli", _spawn)


@pytest.fixture(autouse=True)
def _fliggy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI 启动指针三件套缺省形态（npx 形态=.env.example 定形值；API key 缺省无）。"""
    monkeypatch.setenv("FLYAI_CLI_COMMAND", "npx")
    monkeypatch.setenv("FLYAI_CLI_ARGS", "-y @fly-ai/flyai-cli")
    monkeypatch.delenv("FLYAI_API_KEY", raising=False)


# ── 工具面 ──


async def test_surface_only_fliggy_search_tool() -> None:
    """工具面唯一：仅暴露 fliggy_search 一个工具，readOnly=true（查询类）。"""
    tools = await fliggy.mcp.list_tools()
    assert [t.name for t in tools] == ["fliggy_search"]
    tool = tools[0]
    assert tool.annotations is not None and tool.annotations.readOnlyHint is True
    assert tool.description


async def test_tool_schema_flat_with_command_enum() -> None:
    """扁平 schema：command 顶层必填（8 值枚举），无 params 嵌套包装（searxng 先例）。"""
    tools = await fliggy.mcp.list_tools()
    schema = tools[0].inputSchema
    assert "command" in schema.get("properties", {})
    assert "command" in schema.get("required", [])
    assert schema["properties"]["command"]["enum"] == sorted(fliggy.FLIGGY_COMMANDS)
    assert "origin" in schema.get("properties", {})
    assert "params" not in schema.get("properties", {})


# ── 8 命令面：argv 构造（旗标 snake_case→kebab-case）──


async def test_search_flight_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    """search-flight：旗标构造 + npx 指针前缀；日期值透传。"""
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    out = await fliggy.fliggy_search(
        command="search-flight", origin="上海", destination="成都", dep_date="2026-12-10",
    )
    assert capture["argv"] == [
        "npx", "-y", "@fly-ai/flyai-cli", "search-flight",
        "--origin", "上海", "--destination", "成都", "--dep-date", "2026-12-10",
    ]
    assert json.loads(out)["data"]["itemList"][0]["jumpUrl"].startswith("https://")


async def test_search_hotel_kebab_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """search-hotel：snake_case 入参 → CLI kebab-case 旗标（dest_name/check_in_date）。"""
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    await fliggy.fliggy_search(
        command="search-hotel", dest_name="杭州", poi_name="西湖",
        check_in_date="2026-12-10", check_out_date="2026-12-12",
        hotel_stars="4,5", sort="rate_desc", max_price=800,
    )
    assert capture["argv"][3:] == [
        "search-hotel", "--dest-name", "杭州", "--poi-name", "西湖",
        "--sort", "rate_desc", "--check-in-date", "2026-12-10", "--check-out-date",
        "2026-12-12", "--hotel-stars", "4,5", "--max-price", "800",
    ]


async def test_search_poi_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    """search-poi：city_name 必填 + category/poi_level 透传（坐标归高德——探针分工）。"""
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    await fliggy.fliggy_search(
        command="search-poi", city_name="杭州", keyword="西湖", category="山湖田园", poi_level=5,
    )
    assert capture["argv"][3:] == [
        "search-poi", "--city-name", "杭州", "--poi-level", "5",
        "--keyword", "西湖", "--category", "山湖田园",
    ]


async def test_keyword_and_ai_search_query_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """keyword-search/ai-search：单 --query 旗标（自然语言）。"""
    for command in ("keyword-search", "ai-search"):
        capture: dict[str, Any] = {}
        _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
        await fliggy.fliggy_search(command=command, query="五一去杭州玩三天")
        assert capture["argv"][3:] == [command, "--query", "五一去杭州玩三天"]


async def test_marriott_pair_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    """search-marriott-hotel/package：品牌旗标与单维 keyword 旗标。"""
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    await fliggy.fliggy_search(
        command="search-marriott-hotel", dest_name="上海",
        hotel_brands="万豪酒店,喜来登", check_in_date="2026-03-20",
    )
    assert capture["argv"][3:] == [
        "search-marriott-hotel", "--dest-name", "上海",
        "--hotel-brands", "万豪酒店,喜来登", "--check-in-date", "2026-03-20",
    ]
    capture = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    await fliggy.fliggy_search(
        command="search-marriott-package", keyword="JW万豪", sort_type="price_asc",
    )
    assert capture["argv"][3:] == [
        "search-marriott-package", "--keyword", "JW万豪", "--sort-type", "price_asc",
    ]


@pytest.mark.parametrize(
    ("command", "kwargs"),
    [
        ("search-flight", {"origin": "北京", "destination": "上海", "dep_date": "2026-03-15"}),
        ("search-train", {"origin": "北京", "destination": "上海"}),
        ("search-hotel", {"dest_name": "杭州"}),
        ("search-poi", {"city_name": "杭州"}),
        ("keyword-search", {"query": "France visa"}),
        ("ai-search", {"query": "五一去杭州玩三天，预算人均2000"}),
        ("search-marriott-hotel", {"dest_name": "上海"}),
        ("search-marriott-package", {"keyword": "上海"}),
    ],
    ids=[
        "search-flight", "search-train", "search-hotel", "search-poi",
        "keyword-search", "ai-search", "search-marriott-hotel", "search-marriott-package",
    ],
)
async def test_all_eight_commands_minimal_call(
    monkeypatch: pytest.MonkeyPatch, command: str, kwargs: dict[str, Any],
) -> None:
    """8 命令面全覆盖：每命令最小合法调用走通（必填项齐=放行）。"""
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    out = await fliggy.fliggy_search(command=command, **kwargs)
    assert capture["argv"][:3] == ["npx", "-y", "@fly-ai/flyai-cli"]
    assert capture["argv"][3] == command
    assert json.loads(out)["status"] == 0


# ── 包装层约束①：自校验参数后再透传（commander 静默忽略旗标的对冲）──


async def test_missing_required_param_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺必填：search-flight 无 origin → ToolError 拒发（零 spawn——不静默透传 CLI）。"""
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", destination="成都")
    assert "origin" in str(ei.value)
    assert "argv" not in capture  # 未发子进程调用


async def test_foreign_param_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """跨命令参数拒收：search-poi 带 dest_name（hotel 族旗标）→ ToolError——
    CLI 会静默忽略不认识的旗标（探针实测 --check-in 被忽略致空输出），必须在包装层挡住。"""
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE))
    with pytest.raises(ToolError):
        await fliggy.fliggy_search(command="search-poi", city_name="杭州", dest_name="杭州")


async def test_bad_date_format_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """日期格式校验：非 YYYY-MM-DD 拒发（CLI 对畸形旗标静默 mishandle）。"""
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE))
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="上海", dep_date="12-10")
    assert "YYYY-MM-DD" in str(ei.value)


async def test_bad_sort_enum_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """枚举校验：hotel sort 非法值拒发。"""
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE))
    with pytest.raises(ToolError):
        await fliggy.fliggy_search(command="search-hotel", dest_name="杭州", sort="cheapest")


async def test_unknown_command_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """未知命令拒发：Literal schema 之外/运行时双保险。"""
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE))
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-cruise", keyword="x")
    assert "search-cruise" in str(ei.value)


async def test_poi_category_enum_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """search-poi category 限文档枚举（单选）——非法值拒发防静默空结果。"""
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE))
    with pytest.raises(ToolError):
        await fliggy.fliggy_search(command="search-poi", city_name="杭州", category="名山大川")


async def test_text_arg_dash_prefix_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """文本入参 `-` 前缀拒收（P2 修复轮——安全 lens② argv 旗标注入）：文本值以
    `-` 开头会在子进程 argv 里被 CLI 当旗标消费（commander 静默忽略未知旗标/
    误吞已知旗标——探针实测 --check-in 形态），包装层拒发且零 spawn。"""
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="--help")
    assert "-" in str(ei.value) and "旗标" in str(ei.value)
    assert "argv" not in capture  # 拒发零 spawn

    with pytest.raises(ToolError):
        await fliggy.fliggy_search(command="keyword-search", query="--version")
    with pytest.raises(ToolError):
        await fliggy.fliggy_search(command="search-flight", origin="上海", destination="-o/dev/null")

    # 合法值不受影响：非 `-` 开头文本照常透传
    out = await fliggy.fliggy_search(command="search-flight", origin="上海")
    assert json.loads(out)["status"] == 0


# ── 失败形态（畸形输出同失败处置入降级链——立项 §3.5）──


async def test_nonzero_exit_failure_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """非零退出：ToolError 且 stderr 净化（控制符剥除+限长），不向 registry 冒裸异常。"""
    _fake_spawn(monkeypatch, returncode=1, stderr="boom\r\n\tx1b[31mred\x1b[0m" + "x" * 500)
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="上海")
    msg = str(ei.value)
    assert "退出码 1" in msg or "exit" in msg.lower()
    assert "\r" not in msg and "\n" not in msg and "\t" not in msg
    assert len(msg) < 600


async def test_malformed_json_failure_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """JSON 解析失败（上游形态漂移嫌疑 R-T1）：ToolError——不静默透传畸形串。"""
    _fake_spawn(monkeypatch, stdout='{"status": 0, "data": {"itemList": [trunc')
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="上海")
    assert "json" in str(ei.value).lower()


async def test_empty_stdout_failure_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """空输出=失败（探针实测旗标被忽略致空输出的形态——ToolError 防空结果污染专家）。"""
    _fake_spawn(monkeypatch, stdout="")
    with pytest.raises(ToolError):
        await fliggy.fliggy_search(command="search-flight", origin="上海")


async def test_non_dict_json_failure_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """合法 JSON 但非对象（裸数组/标量）：信封形态不符 → ToolError。"""
    _fake_spawn(monkeypatch, stdout='["unexpected", "shape"]')
    with pytest.raises(ToolError):
        await fliggy.fliggy_search(command="search-flight", origin="上海")


async def test_timeout_failure_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """超时：CLI 包络超时 → ToolError（真子进程 kill 归 _spawn_cli 生产路径）。"""
    monkeypatch.setattr(fliggy, "CLI_TIMEOUT_S", 0.05)
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), delay=1.0)
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-hotel", dest_name="杭州")
    assert "超时" in str(ei.value) or "timeout" in str(ei.value).lower()


async def test_spawn_oserror_is_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI 启动失败（命令不存在/权限——FileNotFoundError 等 OSError 族）：转 ToolError
    带可操作修复提示，不向 registry 冒裸异常（searxng wrapper 失败语义先例）。"""

    async def _spawn_fail(argv: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        raise FileNotFoundError(2, "No such file or directory", "npx")

    monkeypatch.setattr(fliggy, "_spawn_cli", _spawn_fail)
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="上海")
    msg = str(ei.value)
    assert "启动失败" in msg
    assert "FLYAI_CLI_COMMAND" in msg


async def test_status_nonzero_failure_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """业务信封 status≠0：ToolError 且 message 净化（外部派生文本不进日志面原文）。"""
    _fake_spawn(
        monkeypatch,
        stdout=json.dumps({
            "status": 500,
            "message": "upstream boom\r\nkey=FLYAK-must-not-leak",
            "data": {"itemList": []},
        }),
    )
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="上海")
    msg = str(ei.value)
    assert "500" in msg
    assert "\r" not in msg and "\n" not in msg


async def test_missing_status_key_is_failure_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """残余 #6：信封缺 status 键=（含缺失）不在 (0,'0') → ToolError 同失败处置
    （对齐 R-T1 畸形输出风险——不许静默放行无状态信封入模型上下文）。"""
    _fake_spawn(
        monkeypatch,
        stdout=json.dumps({"message": "no status here", "data": {"itemList": []}}),
    )
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="上海")
    msg = str(ei.value)
    assert "status" in msg
    assert "失败处置入降级链" in msg


async def test_status_string_zero_is_success_form(monkeypatch: pytest.MonkeyPatch) -> None:
    """status="0" 字符串形态仍属成功域（(0,'0') 两形态之一）。"""
    envelope = {"status": "0", "message": "success", "data": {"itemList": []}}
    _fake_spawn(monkeypatch, stdout=json.dumps(envelope))
    out = await fliggy.fliggy_search(command="search-flight", origin="上海")
    assert json.loads(out)["status"] == "0"


# ── 成功路径与上下文预算（探针约束②③）──


async def test_success_passthrough_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    """status=0：信封透传（data/message/systemMessage 保真，中文不转义）。"""
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE))
    out = await fliggy.fliggy_search(command="search-flight", origin="上海", destination="成都")
    payload = json.loads(out)
    assert payload["status"] == 0
    assert payload["message"] == "success"
    assert payload["systemMessage"] == "数据仅供参考"


async def test_item_list_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    """itemList 上限截断（上下文预算——探针：包装层截断控预算）。"""
    envelope = {
        "status": 0,
        "data": {"itemList": [{"name": f"item{i}", "jumpUrl": "https://x/y"} for i in range(30)]},
    }
    _fake_spawn(monkeypatch, stdout=json.dumps(envelope))
    out = await fliggy.fliggy_search(command="search-flight", origin="上海")
    assert len(json.loads(out)["data"]["itemList"]) == fliggy.MAX_ITEMS


async def test_long_prose_truncated_urls_preserved(monkeypatch: pytest.MonkeyPatch) -> None:
    """长散文截断（POI description 数百字——探针实测）而 URL/图片键保真（预订链接不可断）。"""
    long_desc = "很长的景点描述" * 200  # 1200 字
    envelope = {
        "status": 0,
        "data": {"itemList": [{
            "description": long_desc,
            "jumpUrl": "https://h5.m.fliggy.com/booking/xyz?q=1",
            "mainPic": "https://img.alicdn.com/pic.jpg",
        }]},
    }
    _fake_spawn(monkeypatch, stdout=json.dumps(envelope))
    out = await fliggy.fliggy_search(command="search-poi", city_name="杭州")
    item = json.loads(out)["data"]["itemList"][0]
    assert len(item["description"]) == fliggy.MAX_FIELD_CHARS
    assert item["jumpUrl"] == "https://h5.m.fliggy.com/booking/xyz?q=1"
    assert item["mainPic"] == "https://img.alicdn.com/pic.jpg"


async def test_url_fields_capped_at_wide_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """残余 #11：URL/图片键豁免不再零帽——加宽帽 MAX_URL_CHARS=2000 保真且防
    上游可控超长 URL 直进模型上下文。"""
    long_jump = "https://h5.m.fliggy.com/booking/" + "a" * 2500
    long_pic = "https://img.alicdn.com/pic/" + "b" * 2100
    envelope = {
        "status": 0,
        "data": {"itemList": [{"jumpUrl": long_jump, "mainPic": long_pic}]},
    }
    _fake_spawn(monkeypatch, stdout=json.dumps(envelope))
    out = await fliggy.fliggy_search(command="search-flight", origin="上海")
    item = json.loads(out)["data"]["itemList"][0]
    assert len(item["jumpUrl"]) == fliggy.MAX_URL_CHARS == 2000
    assert len(item["mainPic"]) == fliggy.MAX_URL_CHARS == 2000
    assert item["jumpUrl"].startswith("https://h5.m.fliggy.com/booking/")  # 前缀保真


async def test_explicit_param_collection_no_locals_and_argv_stable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """残余 #8：参数收集改显式映射（消除 locals() 隐含前提——函数体前部新增局部
    变量即静默混入 params 的脆弱模式）；argv 构造逐位不变。"""
    import ast
    import inspect

    source = inspect.getsource(fliggy.fliggy_search)
    tree = ast.parse(source)
    has_locals_call = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "locals"
        for node in ast.walk(tree)
    )
    assert not has_locals_call  # 显式参数映射，无 locals() 收集

    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    await fliggy.fliggy_search(
        command="search-flight", origin="上海", destination="成都",
        dep_date="2026-12-10", max_price=800, sort_type="3",
    )
    assert capture["argv"][3:] == [
        "search-flight", "--origin", "上海", "--destination", "成都",
        "--dep-date", "2026-12-10", "--max-price", "800", "--sort-type", "3",
    ]


# ── CLI 启动指针与 FLYAI_API_KEY（ask ②⑤）──


async def test_missing_cli_pointer_fast_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    """FLYAI_CLI_COMMAND 缺失：快速失败指名变量，零 spawn 尝试。"""
    monkeypatch.delenv("FLYAI_CLI_COMMAND", raising=False)
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="上海")
    assert "FLYAI_CLI_COMMAND" in str(ei.value)
    assert "argv" not in capture


async def test_flyai_api_key_injected_into_child_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """FLYAI_API_KEY 可选增强：进程环境有值 → 子进程 env 透传（值不进异常/日志）。"""
    monkeypatch.setenv("FLYAI_API_KEY", "flyak-test-injection-value")
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    await fliggy.fliggy_search(command="search-flight", origin="上海")
    assert capture["env"]["FLYAI_API_KEY"] == "flyak-test-injection-value"


async def test_flyai_api_key_absent_usable(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺省零配置可用：FLYAI_API_KEY 不在场 → 子进程 env 无该键，调用照常成功。"""
    capture: dict[str, Any] = {}
    _fake_spawn(monkeypatch, stdout=json.dumps(_SUCCESS_ENVELOPE), capture=capture)
    out = await fliggy.fliggy_search(command="search-flight", origin="上海")
    assert "FLYAI_API_KEY" not in capture["env"]
    assert json.loads(out)["status"] == 0


async def test_api_key_never_leaks_into_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """密钥纪律：失败路径（非零退出）异常文本不含 key 值（即使 CLI 把它回显进 stderr）。"""
    monkeypatch.setenv("FLYAI_API_KEY", "flyak-secret-never-leak")
    _fake_spawn(
        monkeypatch,
        returncode=2,
        stderr="auth failed with FLYAI_API_KEY=flyak-secret-never-leak at apihost",
    )
    with pytest.raises(ToolError) as ei:
        await fliggy.fliggy_search(command="search-flight", origin="上海")
    assert "flyak-secret-never-leak" not in str(ei.value)


# ── 脱敏出口次序铁律（先掩码后截断——评审 P1#1 修复轮）──


async def test_safe_text_masks_secret_before_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    """密钥跨限长截断边界（部分泄漏形态）：先掩码后截断，零密钥前缀残留。

    回归形态（评审复验探针 probe_repro3）：stderr=padding(185)+" key="+secret(32)
    +" tail"——密钥起点 190 落在 200 限长内、终点越界；先截断后替换会把密钥前缀
    'flyak-secr' 留在输出（经 ToolError→toolkit 降级臂 reason 注入模型上下文）。
    与 log_record.redact_secret_query docstring 次序铁律、amap._sanitize_error_text
    先例同款（先掩码后截断——截断不得切进未掩码值）。
    """
    secret = "flyak-secret-never-leak-abcdefg"
    monkeypatch.setenv("FLYAI_API_KEY", secret)
    stderr = "x" * 185 + " key=" + secret + " tail"  # 密钥起点=190 < 200 < 终点=222
    text = fliggy._safe_text(stderr)
    assert len(text) <= 200  # 限长仍生效
    assert secret not in text  # 全值不泄漏
    assert secret[:5] not in text  # 跨界截断产生的密钥前缀残片（部分泄漏形态）不残留
    assert "***" in text  # 掩码在位
    assert " tail" in text  # 密钥之后的尾部文本保留（截断只按限长不丢尾部）


async def test_safe_text_masks_secret_query_blind_spot(monkeypatch: pytest.MonkeyPatch) -> None:
    """URL query 盲区：键值不在手也按密钥族参数名形态掩值（amap._sanitize_error_text
    同族——redact_secret_query 消费；非密钥参数逐字保留）。"""
    monkeypatch.delenv("FLYAI_API_KEY", raising=False)
    text = fliggy._safe_text(
        "request failed: https://api.example.com/v1?city=hangzhou&token=s3cr3tvalue"
    )
    assert "s3cr3tvalue" not in text
    assert "token=***" in text
    assert "city=hangzhou" in text  # 非密钥参数逐字保留

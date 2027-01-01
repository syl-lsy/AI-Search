"""unit 层：travel.expert.* 五键 + travel.writer.system 教形定稿 fixture（travel 批次 4——种子内容锁面）。

契约锚点（钉定书 docs/research/travel-b4-interface-sheet-20261231.md §6.1/§6.2/§十.8；
nacos-config.md §1 v1.77 expert 五键登键骨架——键值「批次 4 定稿」钉字）：
- 键位：travel.expert.orchestrator/transport/hotel/attraction/dining（v1.77 登键，
  键值批次 4 prompt-engineer 编译定稿）+ travel.writer.system（批次 4 新增键）；
- 占位符集（fail-fast 渲染面，单测锁死）：
  - expert 四专家 = {brief_block}（DynamicPromptMiddleware 每请求 resolve+render
    轮内快照渲染面——钉定书 §3.3 #4）；
  - orchestrator = {brief_block, domains_block}（钉定书 §四 装配形态钉字）；
  - writer = {trip_plan_json, brief_block, conflicts_block, data_sources_block,
    max_chars}（钉定书 §6.1 契约钉死，intake_parse 先例）；
- 领域规则要点（本文件锁「要点子串在场」而非文案逐字——文案可经 Nacos 热更打磨，
  要点不得缺席）：钉定书 §3.2/任务面四域规则逐条编译进 prompt；
- schema 对齐：expert prompt 输出 schema 载体的字段名与 app/schemas/trip.py 卡模型
  camelCase 序列化别名同源（由模型字段面派生断言——schema 演进时本测试红、
  prompt 须同步改，不硬编码字段名副本）；
- 三源 parity：defaults.py PROMPTS_CONFIG ≡ scripts/nacos_init.py（TestNacosInit
  ScriptParity 整份 equality 兜底 + 本文件显式定位）≡ app/agent/prompts/travel/*.txt
  （test_prompts.test_defaults_prompts_match_builtin_files 整面兜底 + 本文件显式定位）。

fixture 边界：本文件只锁文本面与 schema 对齐（fixture 与种子同批编写）；真模型行为
证据（四域卡产出质量/溯源对覆盖率/重派决策正确率）归批次 7 travel golden 集+LLM
judge，不充当本文件证据；**LLM 全 mock——本文件零 LLM 调用、零网络**。
"""

import importlib.util
import re
from pathlib import Path

import pytest

from app.agent.prompts import (
    BUILTIN_PROMPT_FILES,
    load_builtin_prompt,
    render_prompt,
)
from app.config_center.defaults import PROMPTS_CONFIG

#: 六键 → 内置文件相对路径（钉定书 §九 A 路新建文件清单）
EXPERT_KEYS: dict[str, str] = {
    "travel.expert.orchestrator": "travel/expert_orchestrator.txt",
    "travel.expert.transport": "travel/expert_transport.txt",
    "travel.expert.hotel": "travel/expert_hotel.txt",
    "travel.expert.attraction": "travel/expert_attraction.txt",
    "travel.expert.dining": "travel/expert_dining.txt",
    "travel.writer.system": "travel/writer_system.txt",
}

#: 占位符集契约面（钉定书 §6.1 / §3.3 #4 / §四）
EXPERT_PLACEHOLDERS = {"brief_block"}
ORCHESTRATOR_PLACEHOLDERS = {"brief_block", "domains_block"}
WRITER_PLACEHOLDERS = {
    "trip_plan_json",
    "brief_block",
    "conflicts_block",
    "data_sources_block",
    "max_chars",
}

_DOMAIN_TEXTS = {
    key: PROMPTS_CONFIG["prompts"][key]
    for key in ("travel.expert.transport", "travel.expert.hotel", "travel.expert.attraction", "travel.expert.dining")
}
_ORCHESTRATOR_TEXT = PROMPTS_CONFIG["prompts"]["travel.expert.orchestrator"]
_WRITER_TEXT = PROMPTS_CONFIG["prompts"]["travel.writer.system"]

_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def _placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER_RE.findall(text))


def _load_nacos_init_module():
    """按 test_config_center.TestNacosInitScriptParity 同款方式加载 scripts/nacos_init.py。"""

    script_path = Path(__file__).resolve().parents[4] / "scripts" / "nacos_init.py"
    spec = importlib.util.spec_from_file_location("nacos_init_travel_experts_parity", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # 脚本有 __main__ 守卫，导入不触发发布
    return module


# ---- ① 键位与注册（钉定书 §6.1/§6.2/§九） ----


def test_expert_keys_registered_in_builtin_files() -> None:
    """六键全部登记 BUILTIN_PROMPT_FILES 且指向钉定书 §九 A 路新建文件。"""
    for key, relative in EXPERT_KEYS.items():
        assert BUILTIN_PROMPT_FILES.get(key) == relative, f"{key} 未注册或路径漂移"


def test_defaults_prompts_have_six_travel_keys() -> None:
    """defaults.py PROMPTS_CONFIG 六键在场且为字符串值（expert 五键补值 + writer 新键）。"""
    for key in EXPERT_KEYS:
        value = PROMPTS_CONFIG["prompts"].get(key)
        assert isinstance(value, str) and value.strip(), f"{key} 缺种子值"
        # 键头沿 intake_parse 先例：键名自述（Nacos 控制台审计可读）
        assert key in value, f"{key} 种子缺键名自述头"


# ---- ② 占位符集锁死（fail-fast 渲染契约面） ----


@pytest.mark.parametrize(
    "key",
    ["travel.expert.transport", "travel.expert.hotel", "travel.expert.attraction", "travel.expert.dining"],
)
def test_expert_placeholder_set_locked(key: str) -> None:
    """expert 四专家占位符集恰为 {brief_block}（DynamicPromptMiddleware 渲染面）。"""
    assert _placeholders(PROMPTS_CONFIG["prompts"][key]) == EXPERT_PLACEHOLDERS


def test_orchestrator_placeholder_set_locked() -> None:
    """orchestrator 占位符集恰为 {brief_block, domains_block}（钉定书 §四 装配钉字）。"""
    assert _placeholders(_ORCHESTRATOR_TEXT) == ORCHESTRATOR_PLACEHOLDERS


def test_writer_placeholder_set_locked() -> None:
    """writer 占位符集恰为钉定书 §6.1 五变量（intake_parse 先例——契约钉死集）。"""
    assert _placeholders(_WRITER_TEXT) == WRITER_PLACEHOLDERS


@pytest.mark.parametrize(
    ("key", "variables"),
    [
        ("travel.expert.transport", {"brief_block": "目的地=杭州；日期=2027-05-01~05-03"}),
        ("travel.expert.hotel", {"brief_block": "目的地=杭州；预算=5000"}),
        ("travel.expert.attraction", {"brief_block": "目的地=杭州；主题=亲子"}),
        ("travel.expert.dining", {"brief_block": "目的地=杭州；饮食忌口=无"}),
        ("travel.expert.orchestrator", {"brief_block": "…", "domains_block": "- transport: missing"}),
        (
            "travel.writer.system",
            {
                "trip_plan_json": "{}",
                "brief_block": "…",
                "conflicts_block": "（无）",
                "data_sources_block": "1. https://example.com 示例",
                "max_chars": "16000",
            },
        ),
    ],
)
def test_travel_prompts_render_cleanly(key: str, variables: dict[str, str]) -> None:
    """全变量渲染后零残留占位符（单花括号 JSON schema 示例不受 Jinja2 子集影响）。"""
    rendered = render_prompt(load_builtin_prompt(key), variables)
    assert not _PLACEHOLDER_RE.findall(rendered), f"{key} 渲染残留占位符"


# ---- ③ 领域规则要点子串在场（锁要点不锁文案——钉定书 §十.8） ----


class TestTransportDomainRules:
    def test_roundtrip_legs_required(self) -> None:
        """往返双腿必齐 + outbound/return 枚举值在位。"""
        text = _DOMAIN_TEXTS["travel.expert.transport"]
        assert "outbound" in text and "return" in text
        assert "双腿" in text  # 双腿必齐要点（往返两卡缺一即不合法）

    def test_booking_window_rule(self) -> None:
        """预订窗口约束要点（只推可订窗口内班次、状态无证据不编造）。"""
        text = _DOMAIN_TEXTS["travel.expert.transport"]
        assert "预订窗口" in text or "开售" in text

    def test_arrival_and_return_anchors(self) -> None:
        """到达向前锚（recommendedArrival）+ 返程向后锚（hardCutoff）双锚字段名在位。"""
        text = _DOMAIN_TEXTS["travel.expert.transport"]
        assert "recommendedArrival" in text
        assert "hardCutoff" in text
        assert "向前锚" in text and "向后锚" in text

    def test_multi_carrier_baggage_rule(self) -> None:
        """多承运人行李规则要点（行李额因承运人而异、不跨承运人套用/不编造）。"""
        text = _DOMAIN_TEXTS["travel.expert.transport"]
        assert "行李" in text


class TestHotelDomainRules:
    def test_progressive_search(self) -> None:
        """渐进搜索要点（先宽后窄，禁止跳过粗筛直编）。"""
        assert "渐进搜索" in _DOMAIN_TEXTS["travel.expert.hotel"]

    def test_hardware_freshness_rule(self) -> None:
        """硬件新鲜度要点：品牌认知≠翻新证据——翻新类表述须有来源证据。"""
        text = _DOMAIN_TEXTS["travel.expert.hotel"]
        assert "翻新" in text
        assert "品牌" in text

    def test_dual_source_cross_check(self) -> None:
        """双源交叉验证要点 + 单源不得表述成已验证。"""
        text = _DOMAIN_TEXTS["travel.expert.hotel"]
        assert "双源" in text
        assert "单源" in text


class TestAttractionDomainRules:
    def test_booking_lead_time(self) -> None:
        """预订提前量要点：mustBookBy 有证据才填、无证据标未验证。"""
        text = _DOMAIN_TEXTS["travel.expert.attraction"]
        assert "提前" in text
        assert "mustBookBy" in text

    def test_timed_entry_and_last_entry(self) -> None:
        """定时入场/最后入场运营规则要点。"""
        text = _DOMAIN_TEXTS["travel.expert.attraction"]
        assert "入场" in text

    def test_exactly_one_lead_anchor_per_day(self) -> None:
        """每日恰一主锚要点（lead_anchor 对位、禁止并列双主锚）。"""
        text = _DOMAIN_TEXTS["travel.expert.attraction"]
        assert "主锚" in text
        assert "恰一" in text

    def test_seasonal_closure_rule(self) -> None:
        """季节闭园要点（闭园/停开须来源核实、核实不到如实标注）。"""
        assert "闭园" in _DOMAIN_TEXTS["travel.expert.attraction"]

    def test_weather_hints_channel(self) -> None:
        """weatherHints 经 travel_weather 工具取得（统筹折叠进逐日天气的唯一来源）。"""
        text = _DOMAIN_TEXTS["travel.expert.attraction"]
        assert "weatherHints" in text
        assert "travel_weather" in text


class TestDiningDomainRules:
    def test_operating_status_strict_no_fabrication(self) -> None:
        """营业状态强制验证（Strict 层禁编造）：verified 无核实即 false、closedDays 无据不编。"""
        text = _DOMAIN_TEXTS["travel.expert.dining"]
        assert "营业状态" in text
        assert "verified" in text
        assert "closedDays" in text

    def test_four_required_fields(self) -> None:
        """四必填字段要点：name/city/address/operatingStatus。"""
        text = _DOMAIN_TEXTS["travel.expert.dining"]
        assert "name" in text and "city" in text and "address" in text
        assert "operatingStatus" in text
        assert "必填" in text

    def test_signature_dish_first(self) -> None:
        """签名菜优先要点（signature 有来源才填）。"""
        text = _DOMAIN_TEXTS["travel.expert.dining"]
        assert "signature" in text
        assert "签名菜" in text

    def test_specialty_eight_fields(self) -> None:
        """特产 8 字段要点（whereToBuy 真实可购地点）。"""
        text = _DOMAIN_TEXTS["travel.expert.dining"]
        assert "whereToBuy" in text
        assert "特产" in text

    def test_xiaohongshu_indirect_channel(self) -> None:
        """小红书内容经搜索通道间接检索（travel-OQ-1 本期不接小红书 MCP）。"""
        text = _DOMAIN_TEXTS["travel.expert.dining"]
        assert "小红书" in text
        assert "web_search" in text


class TestCommonExpertDisciplines:
    @pytest.mark.parametrize(
        "key",
        ["travel.expert.transport", "travel.expert.hotel", "travel.expert.attraction", "travel.expert.dining"],
    )
    def test_provenance_pair_forced(self, key: str) -> None:
        """溯源对强制要点逐专家在场：transport 用扁平 (range,currency,source,date)
        四元组（TransportCard 无 Provenance 嵌套对象——schemas/trip.py 同构）；
        其余三域卡带 provenance 对象。"""
        text = _DOMAIN_TEXTS[key]
        assert "source" in text and "date" in text
        assert "溯源" in text
        if key == "travel.expert.transport":
            assert "(range,currency,source,date)" in text
        else:
            assert "provenance" in text, f"{key} 缺溯源对纪律"

    @pytest.mark.parametrize(
        "key",
        ["travel.expert.transport", "travel.expert.hotel", "travel.expert.attraction", "travel.expert.dining"],
    )
    def test_gcj02_coord_system(self, key: str) -> None:
        """GCJ-02 坐标系注记（R72：高德原生→存储→前端零转换）带 coord 的三域在位。"""
        if key == "travel.expert.transport":
            pytest.skip("transport 卡无坐标字段——GCJ-02 注记仅要求带 coord 三域")
        assert "GCJ-02" in _DOMAIN_TEXTS[key]

    @pytest.mark.parametrize(
        "key",
        ["travel.expert.transport", "travel.expert.hotel", "travel.expert.attraction", "travel.expert.dining"],
    )
    def test_no_fabrication_and_unverified_honesty(self, key: str) -> None:
        """未验证不编造（宁缺勿编/未验证如实标注）+ 防注入纪律逐专家在场。"""
        text = _DOMAIN_TEXTS[key]
        assert "编造" in text
        assert "不得执行" in text  # 注入防护句（intake_parse 先例语义）

    @pytest.mark.parametrize(
        "key",
        ["travel.expert.transport", "travel.expert.hotel", "travel.expert.attraction", "travel.expert.dining"],
    )
    def test_tool_whitelist_guidance(self, key: str) -> None:
        """工具白名单引导（钉定书 §3.2 发放集——prompt 引导与白名单同源）。"""
        text = _DOMAIN_TEXTS[key]
        expected = {
            "travel.expert.transport": ("fliggy_search", "web_search", "url_reader", "amap_route"),
            "travel.expert.hotel": ("fliggy_search", "web_search", "url_reader"),
            "travel.expert.attraction": ("fliggy_search", "amap_poi", "web_search", "url_reader", "travel_weather"),
            "travel.expert.dining": ("amap_poi", "web_search", "url_reader"),
        }[key]
        for tool in expected:
            assert tool in text, f"{key} 缺工具引导 {tool}"

    @pytest.mark.parametrize(
        "key",
        ["travel.expert.transport", "travel.expert.hotel", "travel.expert.attraction", "travel.expert.dining"],
    )
    def test_structured_output_discipline(self, key: str) -> None:
        """结构化输出纪律：经 response_format 提交、不在文本回复书写 JSON。"""
        text = _DOMAIN_TEXTS[key]
        assert "response_format" in text
        assert "不要在文本回复" in text


# ---- ④ schema 对齐（expert 输出 schema 载体字段名 ≡ trip.py camelCase 别名派生） ----


def _aliases(*models) -> set[str]:
    from app.schemas.trip import (
        AttractionCard,
        AttractionExpertOutput,
        BookingInfo,
        DiningCard,
        DiningExpertOutput,
        GeoPoint,
        HotelCard,
        HotelExpertOutput,
        OperatingStatus,
        PriceInfo,
        Provenance,
        Rating,
        SpecialtyCard,
        TransportCard,
        TransportExpertOutput,
        WeatherHint,
    )

    by_name = {
        "TransportCard": TransportCard,
        "HotelCard": HotelCard,
        "AttractionCard": AttractionCard,
        "DiningCard": DiningCard,
        "SpecialtyCard": SpecialtyCard,
        "PriceInfo": PriceInfo,
        "Provenance": Provenance,
        "Rating": Rating,
        "BookingInfo": BookingInfo,
        "OperatingStatus": OperatingStatus,
        "GeoPoint": GeoPoint,
        "WeatherHint": WeatherHint,
        "TransportExpertOutput": TransportExpertOutput,
        "HotelExpertOutput": HotelExpertOutput,
        "AttractionExpertOutput": AttractionExpertOutput,
        "DiningExpertOutput": DiningExpertOutput,
    }
    names: set[str] = set()
    for name in models:
        model = by_name[name]
        for field_name, field in model.model_fields.items():
            names.add(field.serialization_alias or field_name)
    return names


@pytest.mark.parametrize(
    ("key", "models"),
    [
        ("travel.expert.transport", ("TransportExpertOutput", "TransportCard", "PriceInfo", "Provenance")),
        (
            "travel.expert.hotel",
            ("HotelExpertOutput", "HotelCard", "PriceInfo", "Provenance", "Rating", "BookingInfo", "GeoPoint"),
        ),
        (
            "travel.expert.attraction",
            ("AttractionExpertOutput", "AttractionCard", "WeatherHint", "PriceInfo", "Provenance", "Rating", "BookingInfo", "GeoPoint"),
        ),
        (
            "travel.expert.dining",
            ("DiningExpertOutput", "DiningCard", "SpecialtyCard", "OperatingStatus", "PriceInfo", "Provenance", "Rating"),
        ),
    ],
)
def test_expert_output_schema_aligned_with_trip_models(key: str, models: tuple[str, ...]) -> None:
    """expert prompt 的 schema 载体字段名与 trip.py 模型 camelCase 序列化别名同源——
    模型字段面派生断言（schema 演进本测试红 → prompt 同步改，双源漂移即拦）。"""
    text = _DOMAIN_TEXTS[key]
    missing = _aliases(*models) - set(re.findall(r"\w+", text))
    assert not missing, f"{key} 输出 schema 缺模型字段名（camelCase 别名）：{sorted(missing)}"


# ---- ⑤ orchestrator 要点（钉定书 §四 装配语义 + 契约 v1.77 骨架） ----


class TestOrchestratorKeyPoints:
    def test_funnel_and_dispatch(self) -> None:
        """职责收敛：骨架 → task 并行派发四专家 → 收结构化行 → 汇总。"""
        text = _ORCHESTRATOR_TEXT
        assert "task" in text
        assert "骨架" in text
        for expert in ("transport", "hotel", "attraction", "dining"):
            assert expert in text, f"orchestrator 缺专家 {expert} 派发指引"

    def test_redispatch_criteria_and_cap(self) -> None:
        """反思重派判据提示 + 机械上限兜底（redispatch_max）+ 固定拒绝注应对。"""
        text = _ORCHESTRATOR_TEXT
        assert "重派" in text
        assert "redispatch_max" in text
        assert "上限" in text
        assert "未验证" in text

    def test_no_fabrication_and_fs_scope(self) -> None:
        """零编造 + 工具面收窄（task/read_file）+ 预算收尾引导。"""
        text = _ORCHESTRATOR_TEXT
        assert "read_file" in text
        assert "编造" in text
        assert "收尾" in text

    def test_exactly_one_lead_anchor_and_archetypes(self) -> None:
        """骨架纪律：每日恰一主锚 + archetype 六值。"""
        text = _ORCHESTRATOR_TEXT
        assert "lead_anchor" in text or "主锚" in text
        for archetype in ("arrival", "city", "day-trip", "weather-buffer", "food-day", "departure"):
            assert archetype in text, f"orchestrator 骨架缺 archetype {archetype}"


# ---- ⑥ writer 要点（钉定书 §八 六段骨架 + 引用纪律） ----


class TestWriterKeyPoints:
    def test_six_section_skeleton(self) -> None:
        """表格骨架六段按序：概要/交通/住宿/逐日/预算/提醒与未验证。"""
        text = _WRITER_TEXT
        assert "概要" in text
        assert "交通" in text and "双腿" in text
        assert "住宿" in text
        assert "逐日" in text
        assert "预算" in text
        assert "提醒" in text and "未验证" in text

    def test_citation_discipline(self) -> None:
        """[n]↔数据源编号表（refNo）内联引用纪律 + 越界编号禁令。"""
        text = _WRITER_TEXT
        assert "[n]" in text
        assert "refNo" in text

    def test_unverified_and_conflict_marking(self) -> None:
        """未验证/冲突如实标注（disclosures ⚠ 面，不隐瞒不美化）。"""
        text = _WRITER_TEXT
        assert "disclosures" in text
        assert "⚠" in text

    def test_length_soft_cap_and_single_source(self) -> None:
        """篇幅软引导（{{max_chars}}）+ TripPlan JSON 唯一事实源。"""
        text = _WRITER_TEXT
        assert "{{max_chars}}" in text
        assert "唯一事实源" in text

    def test_trip_plan_root_aliases_referenced(self) -> None:
        """writer 引用的 TripPlan 根级别名（disclosures 标注面）在位；来源编号面经
        refNo 对位（数据源块由代码侧从 TripPlan.dataSources 渲染后注入，writer 文面
        以 refNo/编号表为对位语义——钉定书 §八）。"""
        assert "disclosures" in _WRITER_TEXT
        assert "refNo" in _WRITER_TEXT


# ---- ⑦ 三源 parity（显式定位；整面由既有 parity 测试兜底） ----


@pytest.mark.parametrize("key", sorted(EXPERT_KEYS))
def test_nacos_init_seed_parity(key: str) -> None:
    """三源之二：nacos_init.py 投影同步（整份 equality 由 TestNacosInitScriptParity 兜）。"""
    module = _load_nacos_init_module()
    script_text = dict(module.DATA_IDS)["ai_search.agent.prompts.json"]["prompts"][key]
    assert script_text == PROMPTS_CONFIG["prompts"][key], (
        f"{key}：nacos_init.py 种子与 defaults.py 漂移——教形定稿须两处逐字同步"
    )


@pytest.mark.parametrize("key", sorted(EXPERT_KEYS))
def test_builtin_file_parity(key: str) -> None:
    """三源之三：内置 txt ≡ defaults.py（整面由 test_defaults_prompts_match_builtin_files 兜）。"""
    assert load_builtin_prompt(key) == PROMPTS_CONFIG["prompts"][key], (
        f"{key}：内置文件与 defaults.py 漂移——教形定稿须三源逐字同步"
    )

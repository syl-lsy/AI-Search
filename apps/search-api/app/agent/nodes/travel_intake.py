"""travel_intake 真件（travel 批次 2 第二段——单 AI 节点，REQ-079/M8/ADR-026）。

intake 解析漏斗三层（nacos-config.md §3 :582 / §1 :184，立项 §3.9）：
- **L0 确定性抽取**：消费轮内 spec 快照 `spec.travel.intake.rules` 四组件
  （regexes/date_rules/city_lexicon/synonyms——条目形态 `<field_key>::<payload>`，
  代码侧注册表解析，判定逻辑入代码、规则内容入 Nacos〔OQ-6 口径〕）——零成本零
  幻觉先行；**L0 全命中（pending 为空）→ 免 L1**（零 LLM 调用）。
- **L1 结构化解析**：`travel.intake.parse` 提示词（per-round 读轮内快照——render/
  resolve_prompt 管道，热更仅对新轮生效）+ `build_light_model().with_structured_
  output(method="function_calling", include_raw=True)`（fast_rewrite 先例同款）+
  `structured_reasoning.unwrap_structured` 解包。输出形态=契约钉定：intent 四态
  `new_trip|correction_explicit|correction_ambiguous|non_travel` + 20 字段逐字段
  confidence + missing_fields + assumptions。
- **L2 灰区判定**：`confidence < spec.travel.intake.confidence_floor`（缺省 0.70）
  的字段一律视为缺项进 missing_fields（反编造铁律同构）。**missing_fields 权威=
  代码侧按注册表序重算**（未命中 ∪ 低置信），不采信 L1 自报值（防双源漂移）。

守门（PRD A67 末条）：intent=non_travel → 不进规划管道——节点产出守门文案
answer_md，条件边 `route_after_intake` 直达 END（orchestrate/conflict/write 结构性
不出现）。守门文案为代码常量模板（话术归提示词线批次定稿）。

批次 2 直通形态（api.md §7.4 :1425 / PRD A66）：**缺项不挂起不问询**——complete
仅快照标注（挂起门 intake_requested/awaiting 归批次 5），missing_fields 仅节点内
产出供单测断言面。LLM 失败兜底：回落 L0 结果 + errors[] 留痕
（`{"stage":"intake","reason":"intake_parse_failed"}`，诊断码非封闭枚举沿
vision_failed 先例），不终止直通形态、不置 degraded。

GENERATION metadata 投影（PRD A73，intake 归批次 2）：L1 调用 config 经
`observability.merge_config_metadata` 浅拷贝合并 `mode="travel"` 根键 +
`intake_brief_compact`（L0 阶段摘要 JSON）；**不发 eval_* 键**（评估键族归
travel_writer/orchestrate 批次 4）。

stage 帧：running 归 TurnRunner 图前发布（first_stage_key_for_mode——M2 批次 1
plan 先例），节点内发 `stage(intake, done)` 配对。
"""

import asyncio
import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END
from pydantic import BaseModel, Field

from app.agent.guards import ensure_not_canceled, llm_timeout_s
from app.agent.graphs.signals import emit_stage
from app.agent.nodes.fast_rewrite import build_light_model
from app.agent.observability import merge_config_metadata
from app.agent.prompts import render_prompt, resolve_prompt
from app.agent.structured_reasoning import unwrap_structured
from app.agent.tools.registry import SearchChain
from app.core.logger import AgentLog

__all__ = [
    "ASSIST_ASSUMPTION_MARKER",
    "DEFAULT_INTAKE_CONFIDENCE_FLOOR",
    "DEFAULT_INTAKE_FIELDS",
    "DEFAULT_INTAKE_RULES",
    "IntakeParseOutput",
    "MISSING_DESTINATION_WRAPUP_MD",
    "build_assist_brief",
    "build_intake_requested_payload",
    "extract_l0",
    "registry_version_of",
    "render_intake_prompt",
    "resolve_intake_config",
    "route_after_intake",
    "travel_intake",
]

#: 代码内置字段注册表（20 项三档——nacos-config.md §3 :585-608 表镜像；
#: spec.travel.intake.fields 缺节回落值，parity 由单测锁 defaults 种子逐项一致）
DEFAULT_INTAKE_FIELDS: list[dict[str, Any]] = [
    {"key": "origin", "tier": 1},
    {"key": "destination", "tier": 1},
    {"key": "travel_dates", "tier": 1},
    {"key": "duration_days", "tier": 1},
    {"key": "party_size", "tier": 1},
    {"key": "budget", "tier": 1},
    {"key": "companions", "tier": 2},
    {"key": "transport_booked", "tier": 2},
    {"key": "hotel_booked", "tier": 2},
    {"key": "outbound_prep", "tier": 2},
    {"key": "transport_preference", "tier": 2},
    {"key": "self_drive", "tier": 2},
    {"key": "hotel_pref", "tier": 3},
    {"key": "themes", "tier": 3},
    {"key": "pace", "tier": 3},
    {"key": "dietary", "tier": 3},
    {"key": "spend_level", "tier": 3},
    {"key": "shopping", "tier": 3},
    {"key": "holiday_clash", "tier": 3},
    {"key": "trip_shape", "tier": 3},
]

#: 代码内置 L0 规则种子（nacos-config.md §3 :582「内容批次 2 真件落定稿」——与
#: defaults.py SPEC_CONFIG / scripts/nacos_init.py 双投影同源，parity 单测锁）。
#: 条目形态 `<field_key>::<payload>`：
#: - regexes：payload=Python 正则（须含命名组 ``v`` 承载字段值）；
#: - date_rules：payload=代码侧日期规则注册表名（`cn_range`/`cn_holiday`）；
#: - city_lexicon：payload=目标字段 key（词命中→该字段，词值=value）；
#: - synonyms：payload=`<归一值>`（别名命中→field_key=value）。
DEFAULT_INTAKE_RULES: dict[str, list[str]] = {
    "regexes": [
        "origin::从(?P<v>[\\u4e00-\\u9fa5]{2,6}?)(?:出发|启程|走)",
        "party_size::(?P<v>\\d+)\\s*(?:位|人|大|成)",
        "duration_days::(?P<v>\\d+)\\s*天",
        "budget::(?P<v>\\d+(?:\\.\\d+)?\\s*(?:万|元|块|k)|(?<=预算)\\s*\\d+(?:\\.\\d+)?)",
    ],
    "date_rules": ["travel_dates::cn_range", "travel_dates::cn_holiday"],
    "city_lexicon": [
        "北京::destination",
        "上海::destination",
        "杭州::destination",
        "成都::destination",
        "广州::destination",
        "西安::destination",
        "青岛::destination",
        "三亚::destination",
        "昆明::destination",
        "厦门::destination",
        "重庆::destination",
        "南京::destination",
    ],
    "synonyms": [
        "一家人::companions::family",
        "带孩子::companions::with_children",
        "带老人::companions::with_elderly",
        "亲子游::themes::family_trip",
        "自驾::transport_preference::self_drive",
        "自由行::trip_shape::free",
        "穷游::spend_level::budget",
    ],
}

#: L2 灰区单阈值内置缺省（nacos-config.md §3 :582 提案值 0.70；spec 缺键回落值）
DEFAULT_INTAKE_CONFIDENCE_FLOOR: float = 0.70

#: 「帮我建议」假设模式醒目标注锚（OQ-14——assumptions[] 醒目标注 + intake_resolved
#: timeout_assist 帧 brief 同源；turn_service 事件面共享本常量防两源漂移）
ASSIST_ASSUMPTION_MARKER = "帮我建议"

#: assist 兜底占位值（确定性模板——显式标注为系统建议，非检索事实；T5-A 服务层
#: timeout_assist 事件 brief 与节点复检共用）
ASSIST_VALUE_PLACEHOLDER = "（帮我建议：系统兜底，待你确认调整）"

#: 目的地键（assist 兜底跳过判据——目的地为空不可假设，OQ-14/G2）
_DESTINATION_KEY = "destination"

#: 「缺目的地未规划」收尾文案（G2 实施批评审钉字落地——确定性模板；轮 completed
#: 非 degraded、不重问不死循环；话术归提示词线批次定稿，本批以代码常量承载）
MISSING_DESTINATION_WRAPUP_MD = (
    "## 缺目的地未规划\n\n"
    "本轮未获得目的地信息——目的地为空时无法假设（反编造铁律），行程规划未进行。\n\n"
    "- 已问询一轮未获目的地，按「提问后继续」超时兜底收尾（不再重复提问）；\n"
    "- 请补充目的地后重新发起规划，出发地/日期等已收集信息将在线程 brief 中沿用。"
)

#: intake_requested fields[] 条目 type 缺省（注册表无 type 档——契约「档位/类型字面值
#: 不在此钉」：MVP 全 string 字段面，required=tier1）
_INTAKE_FIELD_DEFAULT_TYPE = "string"

#: L0 抽取超时包络（评审 P2 清偿②——运行面 ReDoS 第二道防线）：extract_l0 经
#: asyncio.to_thread+wait_for 执行，运营热更正则灾难回溯（validator 发布口静态
#: 拒收为第一道防线）即使漏网也不冻结事件循环；超时回落=L0 空、全 pending 进
#: L1（errors[] 留痕 intake_l0_timeout，直通形态不终止）。纯逻辑常量入代码。
#: **残余面如实登记（评审 R2-②，批次 7 安全审计/对抗探针登记指引——非缺陷）**：
#: wait_for 只解除 await、已 spawn 的 worker 线程不可取消——灾难回溯正则会在默认
#: 执行器 worker 里跑到自然结束（持续热更+恶意输入下每次超时轮泄漏一个 worker，
#: 同池还有 safety_check 内容护栏等 to_thread 消费方；safety_check Stage A 同款
#: 先例同残余）。可达前提=validator 启发式假阴与运行面同时漏网，威胁面=Nacos
#: 管理员误发（可信面非外部输入）——残余可接受。
_L0_EXTRACT_TIMEOUT_S: float = 2.0

#: 代码侧日期规则注册表（判定逻辑入代码——OQ-6；date_rules 条目 payload=注册表名）
_CN_RANGE_RE = re.compile(
    r"(?P<v>\d{1,2}月\d{1,2}[日号]\s*(?:[至到与和]|–|—|-|~)\s*(?:\d{1,2}月)?\d{1,2}[日号])"
)
_CN_HOLIDAY_RE = re.compile(r"(?P<v>五一|十一|春节|国庆|端午|中秋|清明|元旦|周末|暑假|寒假)")
_DATE_RULE_REGISTRY: dict[str, re.Pattern[str]] = {
    "cn_range": _CN_RANGE_RE,
    "cn_holiday": _CN_HOLIDAY_RE,
}

#: 非旅游守门文案（PRD A67 末条「澄清/建议切模式」——确定性模板；话术归提示词线
#: 批次定稿，本批以代码常量承载并单测锁关键词）
NON_TRAVEL_GUARD_REPLY = (
    "这是旅游规划模式，当前问题不属于行程规划需求，暂不进入行程编排。\n\n"
    "- 如果你想问一般问题，请切回**快速模式**（直达检索问答）或**深度模式**（深度研究报告）；\n"
    "- 如果其实是旅行相关但刚才没说清，请补充目的地、日期等出行信息后重新发起规划。"
)


class IntakeFieldValue(BaseModel):
    """单字段抽取值（契约 §1 :86 JSON 形态 `{"<key>":{"value","confidence"}}`）。"""

    value: str
    confidence: float = Field(ge=0.0, le=1.0)


class IntakeParseOutput(BaseModel):
    """travel.intake.parse 结构化输出（nacos-config.md §1 v1.77 输出面钉定）。

    `missing_fields` 为 L1 自报形态（契约 JSON 形态完整）——**L2 权威判定在代码侧**
    （confidence_floor 重算），本字段节点内不采信（防双源漂移，单测锁死）。"""

    intent: Literal["new_trip", "correction_explicit", "correction_ambiguous", "non_travel"]
    fields: dict[str, IntakeFieldValue] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


def resolve_intake_config(
    spec_payload: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, list[str]], float]:
    """轮内 spec 快照 → (fields 注册表, L0 rules, confidence_floor)。

    **整节替换语义（评审钉注——与「逐项回落」表述划清）**：`spec.travel.intake`
    节缺失/非 Mapping=整体回落代码内置缺省；节在但键缺失/形态非法=**该键整键替换**
    为内置缺省——`rules` 为 Mapping 但某组件缺失 → 该组件**空列表**（非逐组件回落
    内置种子）；`fields` 非空列表但全条目非法 → 注册表=[]（_tier1_complete 对空
    注册表视为齐备不阻塞）。发布侧 validator（rules 正则静态拒收/fields 逐项 key+
    tier 校验）为非法形态第一道拦截、生产可达性低；逐组件回落语义归批次 5 热更
    运维面另批裁决。返回值 fields 统一为 ``[{key, tier}]`` 形态（spec 值透传 or
    内置常量）；guard 不抛。
    """
    travel = spec_payload.get("travel") if isinstance(spec_payload, Mapping) else None
    intake = travel.get("intake") if isinstance(travel, Mapping) else None
    if not isinstance(intake, Mapping):
        return list(DEFAULT_INTAKE_FIELDS), dict(DEFAULT_INTAKE_RULES), DEFAULT_INTAKE_CONFIDENCE_FLOOR

    raw_fields = intake.get("fields")
    fields = (
        [{"key": str(f.get("key")), "tier": int(f.get("tier", 3))}
         for f in raw_fields
         if isinstance(f, Mapping) and f.get("key")]
        if isinstance(raw_fields, list) and raw_fields
        else list(DEFAULT_INTAKE_FIELDS)
    )
    raw_rules = intake.get("rules")
    rules = (
        {
            component: [str(item) for item in raw_rules.get(component) or []]
            for component in ("regexes", "date_rules", "city_lexicon", "synonyms")
        }
        if isinstance(raw_rules, Mapping)
        else dict(DEFAULT_INTAKE_RULES)
    )
    raw_floor = intake.get("confidence_floor")
    try:
        floor = float(raw_floor)  # type: ignore[arg-type]
        if not 0.0 < floor <= 1.0:
            raise ValueError
    except (TypeError, ValueError):
        floor = DEFAULT_INTAKE_CONFIDENCE_FLOOR
    return fields, rules, floor


def _strip_entry(entry: str) -> list[str]:
    return [part.strip() for part in entry.split("::")]


def extract_l0(
    query: str,
    rules: Mapping[str, Any],
    fields_registry: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """L0 确定性抽取（零 LLM）：四组件逐条消费，命中字段不互相覆盖（先到先得）。

    返回 ``(hit_fields, pending)``：hit_fields 值形态
    ``{"value","confidence":1.0,"source":"l0"}``；pending=注册表序的未命中 key 列表。
    坏条目（缺分隔符/坏正则/未注册日期规则名）跳过不崩（热更面防御）。

    防御规则（评审 R2 子串化——见下方 destination 子串化防御实作）：destination 词典命中词为 origin
    已命中值的**子串**时跳过（origin 带修饰语场景「北京」∈「北京的家里」同样防御——
    出发城市不误判为目的地以 confidence=1.0 落 brief）；origin 正则命中值做修饰语
    截断（「的」为边界：「北京的家里」→「北京」，截空回落原值）。canonical 场景
    （「从上海出发去杭州」不把上海误判为目的地）行为不变。
    """
    registry = fields_registry if fields_registry is not None else DEFAULT_INTAKE_FIELDS
    registry_keys = [str(f["key"]) for f in registry]
    hit: dict[str, dict[str, Any]] = {}

    def _put(key: str, value: str) -> None:
        if key in registry_keys and key not in hit and value:
            hit[key] = {"value": value, "confidence": 1.0, "source": "l0"}

    # ① regexes：`<key>::<pattern>`（命名组 v 承载值）
    for entry in rules.get("regexes") or []:
        parts = _strip_entry(str(entry))
        if len(parts) != 2:
            continue
        key, pattern = parts
        try:
            compiled = re.compile(pattern)
        except re.error:
            continue
        match = compiled.search(query)
        if match:
            try:
                value = str(match.group("v"))
                if key == "origin" and "的" in value:
                    # origin 修饰语截断（评审 R2：「北京的家里」→「北京」——「的」为
                    # 修饰边界，值保用户核心词面；destination 词典防御据此子串化生效；
                    # 截空回落原值防「从的出发」畸形）
                    value = value.split("的", 1)[0] or value
                _put(key, value)
            except (IndexError, KeyError):
                continue  # 无命名组 v（畸形热更条目）→ 跳过不崩

    # ② date_rules：`<key>::<注册表名>`
    for entry in rules.get("date_rules") or []:
        parts = _strip_entry(str(entry))
        if len(parts) != 2:
            continue
        key, rule_name = parts
        compiled = _DATE_RULE_REGISTRY.get(rule_name)
        if compiled is None:
            continue
        match = compiled.search(query)
        if match:
            _put(key, str(match.group("v")))

    # ③ city_lexicon：`<词>::<key>`（destination 防御：词典词为 origin 值子串即跳过——
    # 评审 R2 子串化：origin 带修饰语（「北京的家里」）时全等防御失效，「北京」∈
    # origin 值 → 跳过，出发城市不误判为目的地以 confidence=1.0 落 brief）
    for entry in rules.get("city_lexicon") or []:
        parts = _strip_entry(str(entry))
        if len(parts) != 2:
            continue
        word, key = parts
        if word and word in query:
            origin_value = str(hit.get("origin", {}).get("value") or "")
            if key == "destination" and origin_value and word in origin_value:
                continue
            _put(key, word)

    # ④ synonyms：`<别名>::<key>::<归一值>`
    for entry in rules.get("synonyms") or []:
        parts = _strip_entry(str(entry))
        if len(parts) != 3:
            continue
        alias, key, value = parts
        if alias and alias in query:
            _put(key, value)

    pending = [key for key in registry_keys if key not in hit]
    return hit, pending


def _render_registry(fields_registry: list[dict[str, Any]]) -> str:
    """字段注册表 → 模板清单文本（`key｜tier 档` 逐行）。"""
    lines = [f"{f['key']}｜tier{f['tier']}" for f in fields_registry]
    return "\n".join(lines)


def render_intake_prompt(
    *,
    query: str,
    l0_fields: Mapping[str, Mapping[str, Any]],
    pending_fields: list[str],
    fields_registry: list[dict[str, Any]],
    floor: float,
) -> str:
    """travel.intake.parse 模板渲染（占位符集契约钉死五件：{query, fields_registry,
    l0_extracted, pending_fields, confidence_floor}——单测锁死）。"""
    l0_text = (
        "\n".join(f"- {key}={str(fields['value'])}" for key, fields in l0_fields.items())
        if l0_fields
        else "（无）"
    )
    pending_text = "、".join(pending_fields) if pending_fields else "（无——全部字段已确定性命中，仅判定 intent）"
    return render_prompt(
        resolve_prompt("travel.intake.parse"),
        {
            "query": query,
            "fields_registry": _render_registry(fields_registry),
            "l0_extracted": l0_text,
            "pending_fields": pending_text,
            "confidence_floor": str(floor),
        },
    )


def _brief_compact(hit_fields: Mapping[str, Any], pending_count: int) -> str:
    """intake_brief_compact（A73 metadata）：L0 阶段摘要 JSON——命中 key 列表 +
    pending 计数（调用时点快照；紧凑、零字段值原文——值可能含用户隐私片段）。"""
    return json.dumps(
        {"l0": sorted(hit_fields.keys()), "pending": int(pending_count)},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def registry_version_of(fields_registry: list[dict[str, Any]]) -> str:
    """字段注册表代次指纹（brief.registry_version / intake_requested.registry_version
    同源消费）：``f<条目数>@<md5 前 8 位>``——内容敏感（热更即换代）、跨进程可复算
    （nacos-config.md :746 热更特例：在途挂起轮按挂起时快照判定）。"""
    canonical = json.dumps(
        [
            [str(entry.get("key") or ""), int(entry.get("tier") or 0)]
            for entry in fields_registry
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8]
    return f"f{len(fields_registry)}@{digest}"


def build_intake_requested_payload(
    *,
    fields_registry: list[dict[str, Any]],
    brief: Mapping[str, Any],
    missing_fields: list[str],
    expires_at: str | None = None,
) -> dict[str, Any]:
    """intake_requested 帧载荷组装（api.md §7.2 :1202 条目形状）。

    - fields[] 条目 {key, tier, type, required, value?, source?}——`value?/source?`
      仅已解析字段携带（缺项条目省略两键，键可省沿 v1.12 先例）；present 条目
      source 透传 brief 来源（extracted|user|assist）；
    - missing_fields=缺项键清单（挂起判据投影）；registry_version 与 brief 同源；
    - expires_at 仅「提问后继续」偏好开启时由调用方携带（关闭缺省键省略——OQ-14）。
    """
    raw_fields = brief.get("fields")
    fields_map = raw_fields if isinstance(raw_fields, Mapping) else {}
    entries: list[dict[str, Any]] = []
    for entry in fields_registry:
        key = str(entry.get("key"))
        item: dict[str, Any] = {
            "key": key,
            "tier": int(entry.get("tier") or 3),
            "type": _INTAKE_FIELD_DEFAULT_TYPE,
            "required": int(entry.get("tier") or 3) == 1,
        }
        present = fields_map.get(key)
        present_value = ""
        if isinstance(present, Mapping):
            present_value = str(present.get("value") or "").strip()
        if present is not None and present_value:
            item["value"] = str(present.get("value"))
            # source 契约面（api.md §7.2 fields[] source="extracted"）：L0/L1 解析源
            # 归一 extracted；user/assist（复检回挂轮透传）原样保留
            source = str(present.get("source") or "")
            item["source"] = (
                source if source in ("user", "assist") else "extracted"
            )
        entries.append(item)
    payload: dict[str, Any] = {
        "fields": entries,
        "missing_fields": list(missing_fields),
        "registry_version": str(
            brief.get("registry_version") or registry_version_of(fields_registry)
        ),
    }
    if expires_at is not None:
        payload["expires_at"] = str(expires_at)
    return payload


def build_assist_brief(
    brief: Mapping[str, Any], missing_fields: list[str]
) -> dict[str, Any]:
    """「帮我建议」假设模式 brief 合并（OQ-14 超时收尾共享面——节点复检与 T5-A
    服务层 timeout_assist 事件 brief 同源消费，防两源漂移）。

    - 缺项 tier1 键（**目的地除外**——目的地为空不可假设）填占位值 + source=assist；
    - assumptions[] 醒目标注（ASSIST_ASSUMPTION_MARKER 锚）；
    - 原有字段/来源零触碰（user 提交值不被覆盖）。
    """
    merged = dict(brief)
    fields = dict(merged.get("fields") or {})
    assumptions = [str(a) for a in (merged.get("assumptions") or [])]
    assisted: list[str] = []
    for key in missing_fields:
        if key == _DESTINATION_KEY or key in fields:
            continue
        fields[key] = {"value": ASSIST_VALUE_PLACEHOLDER, "source": "assist"}
        assisted.append(key)
    if assisted:
        assumptions.append(
            f"{ASSIST_ASSUMPTION_MARKER}兜底字段（超时自动收口，请复核调整）："
            + "、".join(assisted)
        )
    merged["fields"] = fields
    merged["assumptions"] = assumptions
    return merged


def _missing_fields_of(
    merged: dict[str, dict[str, Any]], fields_registry: list[dict[str, Any]], floor: float
) -> list[str]:
    """L2 权威重算：**第一档硬必答缺项清单**（tier1 未命中 ∪ 置信 < floor，注册表序）。

    语义钉定：missing_fields=complete=False 的原因清单（第一档缺项）——tier2/3 的
    「未命中」不是缺项（条件必答/偏好必答的适用性判定与问询表单归批次 5，本批无
    相关性判定通道）；批次 5 挂起表单的问询清单以本清单为核扩 tier2/3 适用项。
    """
    return [
        str(f["key"])
        for f in fields_registry
        if int(f["tier"]) == 1
        and ((key := str(f["key"])) not in merged or float(merged[key]["confidence"]) < floor)
    ]


def _tier1_complete(
    merged: dict[str, dict[str, Any]], fields_registry: list[dict[str, Any]], floor: float
) -> bool:
    """第一档硬必答齐备判定（complete 快照语义——批次 2 不挂起，仅标注）。"""
    tier1 = {str(f["key"]) for f in fields_registry if int(f["tier"]) == 1}
    return all(
        key in merged and float(merged[key]["confidence"]) >= floor
        for key in tier1
        if fields_registry  # 注册表空（畸形热更）→ 视为齐备不阻塞
    ) or not any(int(f["tier"]) == 1 for f in fields_registry)


def _has_execution_surface(config: RunnableConfig | None) -> bool:
    """真件执行面判据（批次 2 既有缝口径——orchestrate/writer 同源）：
    configurable.search_chain 为 SearchChain。关闸/无执行面（direct ainvoke/
    单测直调）=批次 2 直通退化形态，挂点不接（G3：test_travel_stub_graphs
    零改动保持绿的承载缝）。"""
    configurable = (config or {}).get("configurable") or {}
    return isinstance(configurable.get("search_chain"), SearchChain)


def _entry_is_missing(entry: Any) -> bool:
    """brief 字段条目缺值判据（复检面）：非 Mapping/空串值视为缺项（用户提交空串
    不算已答——反编造）。"""
    if not isinstance(entry, Mapping):
        return True
    return not str(entry.get("value") or "").strip()


def _recheck_registry(
    resume: Mapping[str, Any], current_registry: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """复检注册表取挂起时快照（K10 热更不回改在途表单）：intake_resume.registry_fields
    在场且形态合法 → 快照代次；否则回落当前注册表（事件载荷缺席防御）。"""
    snapshot = resume.get("registry_fields")
    if isinstance(snapshot, list) and snapshot:
        entries = [
            {"key": str(item.get("key")), "tier": int(item.get("tier") or 3)}
            for item in snapshot
            if isinstance(item, Mapping) and item.get("key")
        ]
        if entries:
            return entries
    return current_registry


async def _recheck_intake(
    state: Mapping[str, Any],
    config: RunnableConfig | None,
    *,
    resume: Mapping[str, Any],
    fields_registry: list[dict[str, Any]],
    floor: float,
    spec: Mapping[str, Any],
) -> dict[str, Any]:
    """intake 复检（intake_resume 在场——submit 复检/超时兜底/regenerate 重规划共用）。

    三臂（钉定书 §四.1/§四.6；OQ-14/G2）：
    - 过门：tier1 齐 → 无挂起键，orchestrate 续跑（regenerate=全量重规划，D1 注入
      缺失域由 orchestrate 分区承担）；
    - 仍缺（用户提交驱动）：再挂 intake_action="await" + intake_requested 载荷
      （行回 pending 重置归 TurnRunner open_intake——UNIQUE(turn_id) UPDATE 既有行）；
    - timeout_assist：assist 兜底继续（目的地跳过）；**目的地空不可假设 →
      「缺目的地未规划」completed 收尾**（intake_wrapup=True → route END 臂；
      不重问不死循环不置 degraded）。

    复检执行 TurnRunner 不发首 stage——节点自持 running/done 配对帧。
    """
    emit_stage("intake", "running")
    brief = state.get("travel_brief")
    brief = dict(brief) if isinstance(brief, Mapping) else {}
    recheck_registry = _recheck_registry(resume, fields_registry)
    fields = dict(brief.get("fields") or {})
    missing = [
        str(entry["key"])
        for entry in recheck_registry
        if int(entry.get("tier") or 3) == 1
        and _entry_is_missing(fields.get(str(entry["key"])))
    ]
    timeout_assist = resume.get("timeout_assist") is True
    brief["registry_version"] = str(
        brief.get("registry_version") or registry_version_of(recheck_registry)
    )
    update: dict[str, Any] = {"travel_brief": brief}
    if missing and timeout_assist and _DESTINATION_KEY in missing:
        # G2 落地面：目的地空不可假设 → 轮「缺目的地未规划」completed 收尾
        assumptions = [str(a) for a in (brief.get("assumptions") or [])]
        assumptions.append(
            "缺目的地未规划：目的地为空不可假设（超时兜底收尾，不重问）"
        )
        brief["assumptions"] = assumptions
        brief["missing_fields"] = missing
        update["intake_wrapup"] = True
        update["answer_md"] = MISSING_DESTINATION_WRAPUP_MD
        emit_stage("intake", "done")
        return update
    if missing and timeout_assist:
        brief = build_assist_brief(brief, missing)
        brief["complete"] = True
        brief["missing_fields"] = missing
        update["travel_brief"] = brief
        emit_stage("intake", "done")
        return update
    if missing:
        # 用户提交驱动复检仍缺 → 再挂（api.md §2.15 复检语义；非死循环——每轮
        # 挂起由用户主动提交触发；防死循环收口仅 timeout_assist 臂）
        brief["complete"] = False
        brief["missing_fields"] = missing
        update["travel_brief"] = brief
        update["intake_action"] = "await"
        update["intake_requested"] = build_intake_requested_payload(
            fields_registry=recheck_registry,
            brief=brief,
            missing_fields=missing,
        )
        emit_stage("intake", "done")
        return update
    brief["complete"] = True
    brief["missing_fields"] = []
    update["travel_brief"] = brief
    emit_stage("intake", "done")
    return update


async def travel_intake(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
    """travel_intake 真件节点（图 START 后首站；图前 stage(intake,running) 由
    TurnRunner 发布，节点内只发 done 配对帧）。

    批次 5 双门（钉定书 §三 A2）：tier1 缺 + 执行面在场 → 置挂起信号
    ``intake_action="await"`` + ``intake_requested`` 载荷（api.md §7.2 条目形状；
    route_after_intake 挂点臂 → intake_wait 空操作终结，TurnRunner 落 awaiting +
    turn_intakes 行）；intake_resume 在场 → 复检三臂（过门/再挂/超时兜底收尾）。
    批次 2 直通退化形态保留为关闸/无执行面路径（G3：test_travel_stub_graphs
    零改动保持绿）。

    返回增量：``travel_brief``（快照）恒有；``answer_md`` 仅 non_travel 守门/缺目的
    地收尾轮产出；``intake_action``/``intake_requested`` 仅挂起轮产出；``errors``
    仅解析失败轮产出（空列表零键——键可省先例）。
    """
    ensure_not_canceled(config)
    spec = state.get("spec")
    spec = spec if isinstance(spec, Mapping) else {}
    fields_registry, rules, floor = resolve_intake_config(spec)
    # 批次 5：复检通道（intake_resume 在场——确定性合并重检，零 L0/L1）
    # 「在场」= 非空 Mapping（空 dict 是 TurnRunner 逐轮初态重置值——须按常规轮
    # 走 L0/L1 抽取，不得误入复检臂）
    resume = state.get("intake_resume")
    if isinstance(resume, Mapping) and resume:
        return await _recheck_intake(
            state if isinstance(state, Mapping) else {},
            config,
            resume=resume,
            fields_registry=fields_registry,
            floor=floor,
            spec=spec,
        )
    query = str(state.get("query") or "")
    errors: list[dict[str, Any]] = []
    # L0 抽取超时包络（评审 P2 清偿②——safety_check Stage A 同款三层防线的运行面
    # 一层：to_thread+wait_for。热更正则灾难回溯漏过 validator 发布口时不冻结事件
    # 循环；超时/线程池异常统一回落 L0 空+全 pending 进 L1 兜底，直通形态不终止）
    try:
        l0_fields, pending = await asyncio.wait_for(
            asyncio.to_thread(extract_l0, query, rules, fields_registry),
            _L0_EXTRACT_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001 —— 超时/线程池异常统一回落（不崩不置 degraded）
        AgentLog(
            message=(
                f"travel_intake L0 抽取超时/异常（回落全 pending 进 L1）："
                f"{type(exc).__name__}"
            ),
            graph="travel",
            mode="travel",
        ).warning()
        errors.append({"stage": "intake", "reason": "intake_l0_timeout"})
        l0_fields, pending = {}, [str(f["key"]) for f in fields_registry]
    # L1 解析范围（评审钉注——两层语义分立）：**prompt 请求面**=第一档硬必答未命中项
    # （pending_tier1——tier2/3 的适用性/偏好抽取归批次 5 挂起表单通道，零成本先行
    # 最大化）；**输出接收面**=键在注册表 ∧ confidence≥floor ∧ 非 L0 已命中的全字段
    # （含 L1 自报 tier2/3——brief 富信息良性；_missing_fields_of 只判 tier1 不受影响）。
    pending_tier1 = [
        key
        for f in fields_registry
        if (key := str(f["key"])) in pending and int(f["tier"]) == 1
    ]

    intent: str = "new_trip"
    assumptions: list[str] = []
    parse_ok: bool | None = None  # None=免 L1（L0 直通）；True=L1 成功；False=L1 失败兜底
    l1_fields: dict[str, dict[str, Any]] = {}

    if pending_tier1:
        mapping = ((config or {}).get("configurable") or {}).get("model_mapping")
        chain = build_light_model(
            mapping if isinstance(mapping, Mapping) else None
        ).with_structured_output(
            IntakeParseOutput,
            method="function_calling",
            include_raw=True,
        )
        prompt_text = render_intake_prompt(
            query=query,
            l0_fields=l0_fields,
            pending_fields=pending_tier1,
            fields_registry=fields_registry,
            floor=floor,
        )
        call_config = merge_config_metadata(
            config,
            {
                "mode": "travel",
                "intake_brief_compact": _brief_compact(l0_fields, len(pending_tier1)),
            },
        )
        try:
            async with asyncio.timeout(llm_timeout_s(spec, "travel")):
                raw = await chain.ainvoke(prompt_text, config=call_config)
            parsed, _reasoning = unwrap_structured(raw)
        except Exception as exc:  # noqa: BLE001 —— 解析/传输失败统一回落 L0（直通形态不终止）
            AgentLog(
                message=(
                    f"travel_intake L1 解析失败（回落 L0 直通）：{type(exc).__name__}: "
                    f"{str(exc)[:500]}"
                ),
                graph="travel",
                mode="travel",
            ).warning()
            errors.append({"stage": "intake", "reason": "intake_parse_failed"})
            parse_ok = False
        else:
            intent = str(parsed.intent)
            assumptions = [str(a) for a in parsed.assumptions]
            parse_ok = True
            # L1 补 pending 字段（L0 已命中字段不覆盖——确定性优先，防御性过滤）；
            # **L2 灰区过滤在入口**：confidence < floor 的 L1 字段视为缺项不进 merged
            # （低置信值不落 brief.fields——反编造铁律，missing_fields 权威重算自然含之）
            for key, field_value in (parsed.fields or {}).items():
                if key in l0_fields or key not in {str(f["key"]) for f in fields_registry}:
                    continue
                confidence = float(field_value.confidence)
                if confidence < floor:
                    continue
                l1_fields[key] = {
                    "value": str(field_value.value),
                    "confidence": confidence,
                    "source": "l1",
                }

    merged: dict[str, dict[str, Any]] = {**l1_fields, **l0_fields}
    missing_fields = _missing_fields_of(merged, fields_registry, floor)
    # 契约形状归一（评审 P1-A——data-model §1.24 / api.md §2.5 brief.fields 条目
    # {value, source} 两键同形面，落库根修）：source 内部值 l0/l1 → extracted
    # （user/assist 复检透传原样保留——build_intake_requested_payload :448 事件侧
    # 同谓词）、confidence 内部键剥离（L2 灰区判定面已消费完毕——上方
    # _missing_fields_of/_tier1_complete 均在原始 merged 上判定）。归一后的
    # contract_fields 为 turn_intakes.brief 列 / intake_requested 帧 / 复检 state
    # 的单一事实源，下游读取面（REST 投影/ThreadIntakeBrief 校验）零 l0/l1 形态
    contract_fields: dict[str, dict[str, Any]] = {}
    for key, entry in merged.items():
        source = str(entry.get("source") or "")
        contract_fields[str(key)] = {
            "value": entry.get("value"),
            "source": source if source in ("user", "assist") else "extracted",
        }
    brief: dict[str, Any] = {
        "intent": intent,
        "fields": contract_fields,
        "missing_fields": missing_fields,
        "assumptions": assumptions,
        "complete": _tier1_complete(merged, fields_registry, floor),
        "parse_ok": parse_ok,
        "l0_only": not pending_tier1,
        # 批次 5 落库形态必带注册表版本（ARCH §4.4「brief 携带 registry_version」
        # 批次 5 登记注；turn_intakes.brief/intake_requested 帧同源）
        "registry_version": registry_version_of(fields_registry),
    }

    emit_stage("intake", "done")
    update: dict[str, Any] = {"travel_brief": brief}
    if intent == "non_travel":
        # PRD A67 末条：不进规划管道（route_after_intake 条件边直达 END——orchestrate/
        # conflict/write 结构性不出现）；守门文案经 answer_md 走正常 completed 终态。
        update["answer_md"] = NON_TRAVEL_GUARD_REPLY
    elif missing_fields and _has_execution_surface(config):
        # 批次 5 intake 门挂点（A2）：tier1 缺 + 执行面在场 → 挂起信号 + 载荷组装
        # （TurnRunner 消费 final_state 落 turn_intakes 行 + 发布 intake_requested；
        # 关闸/无执行面=批次 2 直通退化——G3 保持绿承载缝）
        update["intake_action"] = "await"
        update["intake_requested"] = build_intake_requested_payload(
            fields_registry=fields_registry,
            brief=brief,
            missing_fields=missing_fields,
        )
    if errors:
        update["errors"] = errors
    return update


def route_after_intake(state: Any) -> str:
    """travel_intake 出条件边（批次 5 三叉扩，钉定书 §三 A1）：

    - non_travel 或缺目的地收尾轮（intake_wrapup）→ END（不进规划管道——PRD A67
      末条 / OQ-14 G2「缺目的地未规划」completed 收尾同臂）；
    - intake_action="await"（tier1 缺 + 执行面挂点）→ ``intake_wait`` 空操作终结
      （先例 kb_gate approval_wait——图自然 END，TurnRunner 落 awaiting + 载荷后
      协程释放，两阶段执行）；
    - 过门 → travel_orchestrate（批次 2 直通形态含缺项轮保持：无执行面路径无
      挂起信号——G3 逐字节）。"""
    brief = state.get("travel_brief")
    intent = str(brief.get("intent") or "new_trip") if isinstance(brief, Mapping) else "new_trip"
    if intent == "non_travel" or state.get("intake_wrapup"):
        return END
    if str(state.get("intake_action") or "") == "await":
        return "intake_wait"
    return "travel_orchestrate"

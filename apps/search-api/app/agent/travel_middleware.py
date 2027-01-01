"""travel 专家 middleware 六件装配 + GENERATION 观测投影面（travel 批次 4——
钉定书 `docs/research/travel-b4-interface-sheet-20261231.md` §三.3/§七 落地；
本文件=§九所有权表 D 路「观测投影」唯一新建模块；REQ-079/M8/ADR-026）。

装配面（§3.3 六件，官方三件→自研三件；**先 resilience、再请求整形、后观测**——
观测置于 PII 之后保证 metadata 零 PII）：

    1. ModelRetryMiddleware(max_retries=expert.model_retry_max, on_failure="continue")
    2. ModelFallbackMiddleware(first_model, *chain_models)   # 链非空才装配（§十.5）
    3. ModelCallLimitMiddleware(run_limit=expert.max_model_calls, exit_behavior="error")
       ——抛出由 TravelExpertGate 捕获转 failed 占位卡（早于 600s 包络，立项 §3.5）
    4. DynamicPromptMiddleware（自研破局件）——create_agent `system_prompt` 构造期
       固定，本件 `awrap_model_call` 每请求 `resolve_prompt`+`render_prompt` 重渲：
       Nacos 提示词热更对新轮内后续请求零重启生效。`travel.expert.<role>` 五键注册
       （A 路批次 4）前调用=PromptRenderError→fail-soft 透传构造期 system_prompt
       （dev 不阻塞——§十「B/D 对键名仅字符串引用」），渲染成功即覆盖。
    5. PiiShellMiddleware（自研薄壳）——`awrap_tool_call` 入参 detect_pii+mask 后
       下传、出参 ToolMessage detect_pii+mask 留痕不静默（B15 哲学）；检测件单一
       事实源=`app/agent/safety/sanitizer.detect_pii`（B24/B25）。**不引官方
       PIIMiddleware 本体**（2026-12-26 三选一裁决）。
    6. TravelObservationMiddleware（自研）——`awrap_tool_call` 记录
       {tool, args≤120 截断, status: ok|empty|error|budget} → 轮内 recorder。

供料机制（§7.1 供料链）：TravelObservationMiddleware → 轮内 ToolCallRecorder
（显式注入 / configurable 键 `travel_tool_recorder` 注入——gate 装配闭包持有或
TurnRunner 注入）→ 投影函数 `tools_summary_compact` / `trip_plan_compact` /
（intake 侧复用 `travel_intake._brief_compact` 同源形态——零重复实现）→
`with_travel_writer_metadata`（`synthesis._with_strategy_metadata` 先例镜像：
先汇总后合并——GENERATION 发起时刻投影值已完备，规避中途改 config metadata 的
不可实现面）→ travel_writer 节点（C 路）发起 writer LLM 调用时消费；orchestrate
面 eval_plan 经既有 `observability.with_eval_metadata`（`eval_mode` 缺省取
`state["mode"]` 自动="travel"——observability.py 零改动）。

键名面（契约 §3.10 / ARCH §6.6 / api.d.ts 头注三面一致）：`mode="travel"` 根键 +
`tools_summary_compact`（JSON 串数组值豁免 200——sources_compact 先例；≤40 条
tool_limits 有界）+ `trip_plan_compact`（≤200 标量风格 JSON）+
`intake_brief_compact`；**空值省略键**（可省不置 null——v1.12 images 先例：
recorder 空 / plan 缺席 / brief 畸形时该键缺席，绝不写 None）。

依赖纪律（§十.1）：禁 import config_center 直读 SPEC_CONFIG——expert 五键缺省
一律本地常量回落（travel_intake.DEFAULT_* 先例）；sanitizer 纯函数零网络。
"""

import json
from collections.abc import Mapping
from typing import Any, Literal

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ModelFallbackMiddleware,
    ModelRetryMiddleware,
)
from langchain_core.messages import SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from app.agent.llm import build_chat_model
from app.agent.nodes.travel_intake import _brief_compact
from app.agent.observability import merge_config_metadata
from app.agent.prompts import PromptRenderError, render_prompt, resolve_prompt
from app.agent.safety.sanitizer import detect_pii, sanitize
from app.agent.tools.travel.guards import BUDGET_EXHAUSTED_NOTE, TRAVEL_ROLES
from app.core.logger import AgentLog, redact_secret_query

__all__ = [
    "DEFAULT_EXPERT_MAX_MODEL_CALLS",
    "DEFAULT_EXPERT_MODEL_RETRY_MAX",
    "DEFAULT_EXPERT_PII_GUARD_ENABLED",
    "DEFAULT_EXPERT_PII_GUARD_STRATEGY",
    "DynamicPromptMiddleware",
    "EXPERT_PROMPT_KEY_TEMPLATE",
    "PiiShellMiddleware",
    "TOOL_RECORDER_CONFIG_KEY",
    "TOOLS_SUMMARY_ARG_MAX_CHARS",
    "TOOLS_SUMMARY_MAX_ENTRIES",
    "ToolCallRecorder",
    "ToolCallStatus",
    "TravelObservationMiddleware",
    "assemble_expert_middleware",
    "travel_writer_metadata",
    "trip_plan_compact",
    "with_travel_writer_metadata",
]

# ── 代码常量（纯逻辑值入代码——配置三分法；数值与 defaults.py SPEC_CONFIG
#    spec.travel.expert 提案值同源，parity 由单测对账——§十.1 本地回落纪律）──

#: 专家模型重试上限缺省（spec.travel.expert.model_retry_max 提案值 2）
DEFAULT_EXPERT_MODEL_RETRY_MAX: int = 2

#: 专家模型调用上限缺省（spec.travel.expert.max_model_calls 提案值 25）
DEFAULT_EXPERT_MAX_MODEL_CALLS: int = 25

#: PII 护栏缺省开（spec.travel.expert.pii_guard_enabled 提案值 true）
DEFAULT_EXPERT_PII_GUARD_ENABLED: bool = True

#: PII 护栏策略缺省 mask（spec.travel.expert.pii_guard_strategy 提案值——唯一实装值；
#: 其余值=护栏旁路不伪装，防语义漂移）
DEFAULT_EXPERT_PII_GUARD_STRATEGY: str = "mask"

#: 专家提示词键模板（nacos-config §1 travel.expert.* 五键——A 路批次 4 注册）
EXPERT_PROMPT_KEY_TEMPLATE: str = "travel.expert.{role}"

#: tools_summary_compact 单条 args 截断上限（钉定书 §7.1「args(≤120 截断)」）
TOOLS_SUMMARY_ARG_MAX_CHARS: int = 120

#: tools_summary_compact 条目封顶（「≤40 条（tool_limits 有界）」——§7.1）
TOOLS_SUMMARY_MAX_ENTRIES: int = 40

#: trip_plan_compact 整串上限（§7.1「≤200 标量风格 JSON」——标量键适用 200 单值帽）
TRIP_PLAN_COMPACT_MAX_CHARS: int = 200

#: configurable 注入键（轮内 recorder 共享面——§7.1「configurable 注入 / gate 装配
#: 闭包持有」两形态之一；usage_collector 同缝先例）
TOOL_RECORDER_CONFIG_KEY: str = "travel_tool_recorder"

#: 观测状态四值域（钉定书 §3.3 #6：ok|empty|error|budget）
ToolCallStatus = Literal["ok", "empty", "error", "budget"]


# ── ToolCallRecorder（轮内工具调用记录面——观测投影单一数据源）──


class ToolCallRecorder:
    """轮内工具调用记录器（§7.1 供料链首环；每轮一实例、四专家共享——四专家各自
    独立工具表但投影聚合为单轮一份 `tools_summary_compact`）。

    - `record` 在记录侧统一执行三约束：URL query 密钥掩码（`redact_secret_query`，
      F4 评审修复）、args ≤120 截断（§7.1，先掩码后截断）与条目 ≤40 封顶
      （tool_limits 有界——超出保留先记录的前 40 条）；
    - `tools_summary_compact` 空记录返回 None（调用方省键不置 null——空值省略键）。
    """

    def __init__(self, *, max_entries: int = TOOLS_SUMMARY_MAX_ENTRIES) -> None:
        self._max_entries = max(1, int(max_entries))
        self._entries: list[dict[str, str]] = []

    def record(self, tool: str, args: str, status: ToolCallStatus) -> None:
        """记录一次工具调用（args 调用侧原文 → 此处统一脱敏截断；封顶后静默丢弃尾部）。

        F4 评审修复：先 `redact_secret_query` 掩 URL query 密钥盲区（`?key=/?token=`），
        后按 `TOOLS_SUMMARY_ARG_MAX_CHARS` 截断——次序铁律同 toolkit.py:419-424 先例
        （截断不得切进未掩码值）。
        """
        if len(self._entries) >= self._max_entries:
            return
        redacted = redact_secret_query(str(args))
        self._entries.append(
            {
                "tool": str(tool),
                "args": redacted[:TOOLS_SUMMARY_ARG_MAX_CHARS],
                "status": str(status),
            }
        )

    def entries(self) -> list[dict[str, str]]:
        """已记录条目副本（单测/诊断面）。"""
        return [dict(entry) for entry in self._entries]

    def tools_summary_compact(self) -> str | None:
        """`tools_summary_compact` 投影（JSON 串；数组值豁免 200——sources_compact
        先例；空记录 None=键省略）。"""
        if not self._entries:
            return None
        return json.dumps(self._entries, ensure_ascii=False, separators=(",", ":"))


# ── 投影函数（metadata 值装配——空值省略键口径）──


def trip_plan_compact(
    plan: Mapping[str, Any] | None, *, conflict_count: int = 0
) -> str | None:
    """`trip_plan_compact` 投影：≤200 标量风格 JSON 串。

    键面恰六标量（钉定书 §7.1）：``{"title","days","destination","budget_total",
    "overage_percent","conflict_count"}``——title/destination 为名面标量、days=天数、
    budget_total=budget.categories 金额和（camel `overagePercent` artifact 形态与
    snake `model_dump()` 形态两可）、overage_percent/conflict_count 数值标量。
    整串 >200 时渐进截断 title/destination（确定性收缩——200 单值帽铁律）。
    plan 缺席/非 Mapping/空 → None（键省略不置 null；投影零崩不伪造）。
    """
    if not isinstance(plan, Mapping) or not plan:
        return None
    title = str(plan.get("title") or "")
    days = plan.get("days")
    day_count = len(days) if isinstance(days, list) else 0
    destination = plan.get("destination")
    destination_name = (
        str(destination.get("name") or "") if isinstance(destination, Mapping) else ""
    )
    budget_total = 0.0
    overage_percent = 0.0
    budget = plan.get("budget")
    if isinstance(budget, Mapping):
        categories = budget.get("categories")
        amounts: list[float] = []
        if isinstance(categories, list):
            for item in categories:
                if not isinstance(item, Mapping):
                    continue
                try:
                    amounts.append(float(item.get("amount") or 0.0))
                except (TypeError, ValueError):
                    continue  # 畸形金额跳过（投影面不崩）
        budget_total = sum(amounts)
        try:
            overage_percent = float(budget.get("overage_percent") or budget.get("overagePercent") or 0.0)
        except (TypeError, ValueError):
            overage_percent = 0.0
    payload: dict[str, Any] = {
        "title": title,
        "days": day_count,
        "destination": destination_name,
        "budget_total": int(budget_total) if budget_total.is_integer() else round(budget_total, 2),
        "overage_percent": overage_percent,
        "conflict_count": max(0, int(conflict_count or 0)),
    }
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    while len(text) > TRIP_PLAN_COMPACT_MAX_CHARS and (title or destination_name):
        # 渐进截断两个长字符串标量（其余标量定长——骨架 <200 恒可容纳空串端态）
        if len(title) > len(destination_name):
            title = title[: max(0, len(title) // 2 - 1)]
        else:
            destination_name = destination_name[: max(0, len(destination_name) // 2 - 1)]
        payload["title"] = title
        payload["destination"] = destination_name
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return text


def travel_writer_metadata(
    state: Mapping[str, Any] | None,
    *,
    recorder: ToolCallRecorder | None = None,
    plan: Mapping[str, Any] | None = None,
    conflict_count: int | None = None,
    brief: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """travel_writer GENERATION metadata 键面装配（§7.1 四键；`mode` 根键恒发，
    三 compact 键空供给省略）。

    - `tools_summary_compact`：recorder 投影（空 recorder → 键缺席）；
    - `trip_plan_compact`：state.travel_plan 投影（缺席/畸形 → 键缺席）；
    - `intake_brief_compact`：复用 `travel_intake._brief_compact` 同源形态（§7.1
      「travel_writer 复用同源形态」——零重复实现）：brief.fields 命中键列表 +
      missing_fields 计数；brief 非 Mapping → 键缺席；
    - `conflict_count` 缺省 0（无冲突清单=零冲突，不缺键）。
    本函数只产 dict（`_with_strategy_metadata` 先例的 `_strategy_metadata` 对位）；
    config 合并走 `with_travel_writer_metadata`。
    """
    del state  # 键面形态对齐先例（state 形参保留给调用侧签名一致性；值面四键均不取自 state）
    metadata: dict[str, Any] = {"mode": "travel"}
    if recorder is not None:
        tools_summary = recorder.tools_summary_compact()
        if tools_summary is not None:
            metadata["tools_summary_compact"] = tools_summary
    trip_plan = trip_plan_compact(plan, conflict_count=conflict_count or 0)
    if trip_plan is not None:
        metadata["trip_plan_compact"] = trip_plan
    if isinstance(brief, Mapping):
        fields = brief.get("fields")
        missing = brief.get("missing_fields")
        if isinstance(fields, Mapping) or fields is None:
            missing_count = len(missing) if isinstance(missing, list) else 0
            metadata["intake_brief_compact"] = _brief_compact(
                fields if isinstance(fields, Mapping) else {}, missing_count
            )
    return metadata


def with_travel_writer_metadata(
    config: RunnableConfig | None,
    state: Mapping[str, Any] | None,
    *,
    recorder: ToolCallRecorder | None = None,
    plan: Mapping[str, Any] | None = None,
    conflict_count: int | None = None,
    brief: Mapping[str, Any] | None = None,
) -> RunnableConfig:
    """config 浅拷贝 + travel_writer 四键 metadata 合并（`synthesis.
    _with_strategy_metadata` 先例镜像：callbacks/configurable 原对象保留、既有
    metadata 键全部保留后叠加；原 config 不被原地改——委托
    `observability.merge_config_metadata`）。"""
    return merge_config_metadata(
        config,
        travel_writer_metadata(
            state,
            recorder=recorder,
            plan=plan,
            conflict_count=conflict_count,
            brief=brief,
        ),
    )


# ── PiiShellMiddleware（§3.3 #5 自研薄壳——不引官方 PIIMiddleware 本体）──


def _mask_text(text: str) -> str:
    """detect_pii + sanitize 组合（检测件单一事实源 sanitizer.py:139——B24/B25）。"""
    findings = detect_pii(text)
    return sanitize(text, findings) if findings else text


def _mask_value(value: Any) -> Any:
    """工具入参递归脱敏（str 命中面；Mapping/list 结构递归、其余标量原样）。"""
    if isinstance(value, str):
        return _mask_text(value)
    if isinstance(value, Mapping):
        return {str(key): _mask_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_value(item) for item in value]
    return value


def _mask_args_string(raw: str) -> str:
    """legacy str 形态 tool_call args 的保守脱敏（F3 评审修复）。

    - 可解析为 JSON 结构（对象/数组）→ 解析后走同一 ``_mask_value`` 管线并重序列化为
      str（保持 args 的 str 形态不变）；
    - 解析失败（非 JSON / 截断串）→ 整串按文本面 ``_mask_text`` 掩蔽可识别 PII 面
      （不猜结构、不原样外泄）；
    - 未命中任何 PII → 原串逐字节返回（调用侧据此零拷贝透传）。
    """
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return _mask_text(raw)
    if isinstance(parsed, Mapping):
        masked = _mask_value(dict(parsed))
    elif isinstance(parsed, list):
        masked = _mask_value(parsed)
    elif isinstance(parsed, str):
        masked = _mask_text(parsed)
    else:
        # 纯数字/布尔/空值等标量（如 "13800138000" → int）：不得因 json.loads 成功
        # 而原样返回——回落文本面掩蔽（P3-f 评审修复）
        return _mask_text(raw)
    if masked == parsed:
        return raw
    return json.dumps(masked, ensure_ascii=False)


class PiiShellMiddleware(AgentMiddleware):
    """travel 专家 PII 护栏薄壳（B13 sanitize 通道的专家工具面延伸；mask 留痕不
    静默——B15 哲学）。

    - **入参侧**：`awrap_tool_call` 先把 request args 内字符串递归脱敏（override
      重建 request）再下传——工具物理外呼收到的是已脱敏参数（PII 零出域），
      且下游观测件（#6 内层）记录到的 args 天然零 PII（§十.4 次序铁律的承载半边）；
      legacy str 形态 args（JSON 串）解析后走同一掩蔽管线（解析失败整串掩蔽），
      保持 str 形态下传（F3 评审修复）；
    - **出参侧**：ToolMessage 文本内容命中 PII → model_copy 覆写为占位词形态
      （留痕不静默：语义占位词在上下文中可见，工具结果照常回喂）；
    - 灰度面：``enabled=false`` 或 ``strategy != "mask"``（唯一实装策略）→ 完全
      旁路（不 override 不覆写——kill switch 与防策略语义漂移双重防线）；
    - 异常零吞：handler 异常原样上抛（本件只做文本面脱敏，不改变失败语义）。
    """

    def __init__(self, *, enabled: bool = DEFAULT_EXPERT_PII_GUARD_ENABLED, strategy: str = DEFAULT_EXPERT_PII_GUARD_STRATEGY) -> None:
        self.enabled = bool(enabled)
        self.strategy = str(strategy)

    @property
    def _active(self) -> bool:
        return self.enabled and self.strategy == "mask"

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        if not self._active:
            return await handler(request)
        raw_args = (getattr(request, "tool_call", None) or {}).get("args")
        if isinstance(raw_args, Mapping) and raw_args:
            masked_args = _mask_value(dict(raw_args))
            if masked_args != dict(raw_args):
                request = request.override(
                    tool_call={**request.tool_call, "args": masked_args}
                )
        elif isinstance(raw_args, str) and raw_args:
            masked_string = _mask_args_string(raw_args)
            if masked_string != raw_args:
                request = request.override(
                    tool_call={**request.tool_call, "args": masked_string}
                )
        result = await handler(request)
        if isinstance(result, ToolMessage) and isinstance(result.content, str):
            masked_content = _mask_text(result.content)
            if masked_content != result.content:
                result = result.model_copy(update={"content": masked_content})
        return result


# ── TravelObservationMiddleware（§3.3 #6 自研——观测投影供料件）──


def _classify_status(content: Any) -> ToolCallStatus:
    """ToolMessage 内容 → 四态（budget=固定引导注精确匹配——guards wrapper 与
    interceptor 两路径对超限拒绝同以 BUDGET_EXHAUSTED_NOTE 终态注回流）。"""
    if isinstance(content, str):
        if content == BUDGET_EXHAUSTED_NOTE:
            return "budget"
        if not content.strip():
            return "empty"
    return "ok"


class TravelObservationMiddleware(AgentMiddleware):
    """专家工具调用观测件（§7.1 供料链首环）。

    `awrap_tool_call` 每次工具调用记录 `{tool, args(≤120 截断), status}` 进轮内
    recorder；status 四态=ok|empty|error|budget（error 记录后原样上抛不吞错）。
    recorder 解析顺序：构造注入优先；None 时读 configurable `travel_tool_recorder`
    （TurnRunner 注入缝）；两者皆无（图外直调）→ 静默跳过（投影尽力语义，零崩）。
    """

    def __init__(self, recorder: ToolCallRecorder | None) -> None:
        self._recorder = recorder

    async def awrap_tool_call(self, request: Any, handler: Any) -> Any:
        recorder = self._resolve_recorder(request)
        tool_name = str((getattr(request, "tool_call", None) or {}).get("name") or "")
        args_value = (getattr(request, "tool_call", None) or {}).get("args")
        if isinstance(args_value, Mapping):
            args_text = json.dumps(dict(args_value), ensure_ascii=False, separators=(",", ":"))
        else:
            args_text = str(args_value or "")
        try:
            result = await handler(request)
        except BaseException:
            if recorder is not None:
                recorder.record(tool_name, args_text, "error")
            raise
        if recorder is not None:
            status: ToolCallStatus = "ok"
            if isinstance(result, ToolMessage):
                status = _classify_status(result.content)
            elif isinstance(result, Command):
                status = "ok"
            recorder.record(tool_name, args_text, status)
        return result

    def _resolve_recorder(self, request: Any) -> ToolCallRecorder | None:
        if self._recorder is not None:
            return self._recorder
        runtime = getattr(request, "runtime", None)
        config = getattr(runtime, "config", None)
        configurable = config.get("configurable") if isinstance(config, Mapping) else None
        candidate = configurable.get(TOOL_RECORDER_CONFIG_KEY) if isinstance(configurable, Mapping) else None
        return candidate if isinstance(candidate, ToolCallRecorder) else None


# ── DynamicPromptMiddleware（§3.3 #4 自研——Nacos 热更破局件）──


class DynamicPromptMiddleware(AgentMiddleware):
    """每请求 `resolve_prompt`+`render_prompt` 重渲 system prompt（create_agent
    `system_prompt` 构造期固定的破局件——§3.3 #4）。

    - 渲染成功 → `request.override(system_message=...)` 覆盖（Nacos 提示词热更对
      轮内后续请求零重启生效）；
    - 渲染失败（``PromptRenderError``：键未注册〔A 路五键落地前〕/ 缺变量〔热更
      占位符集漂移〕）→ fail-soft 透传：构造期静态 system_prompt 仍在（warning
      留痕），专家调用不破；
    - `variables` 为轮内快照占位符（§3.3「轮内快照占位符」——轮内定值，装配期
      传入；轮级新值随新轮新装配生效）。
    """

    def __init__(self, prompt_key: str, variables: Mapping[str, str] | None = None) -> None:
        self._prompt_key = str(prompt_key)
        self._variables = {str(k): str(v) for k, v in (variables or {}).items()}

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        try:
            rendered = render_prompt(resolve_prompt(self._prompt_key), self._variables)
        except PromptRenderError as exc:
            AgentLog(
                message=f"DynamicPrompt 渲染失败（fail-soft 透传构造期 system_prompt）：{exc}",
                graph="travel",
                mode="travel",
            ).warning()
            return await handler(request)
        return await handler(request.override(system_message=SystemMessage(content=rendered)))


# ── 装配面（§3.3 六件——顺序即契约；B 路 spec 工厂 / C 路统筹消费）──


def _as_int(value: Any, default: int, *, minimum: int) -> int:
    try:
        resolved = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return resolved if resolved >= minimum else default


def assemble_expert_middleware(
    travel_spec: Mapping[str, Any],
    *,
    role: str,
    model: Any,
    recorder: ToolCallRecorder | None = None,
    prompt_variables: Mapping[str, str] | None = None,
) -> list[AgentMiddleware]:
    """四专家 middleware 六件装配（钉定书 §3.3 冻结签名 + `prompt_variables` 增补
    位——DynamicPrompt「轮内快照占位符」的传入缝，缺省 None=模板零占位符假设）。

    顺序（first defined = outermost）：Retry → Fallback（链非空才装，§十.5）→
    CallLimit(error) → DynamicPrompt → PiiShell（enabled∧strategy=mask 才装）→
    Observation（recorder 注入才装）。**PiiShell 在 Observation 之前=外层**——
    先 mask 后 record（§十.4 铁律，单测锁）。配置面全读 `travel_spec["expert"]`
    轮内快照（§十.1 禁读 config_center——缺键本地常量回落）。
    """
    if role not in TRAVEL_ROLES:
        raise ValueError(f"未知 travel 专家 role：{role}（合法面：{list(TRAVEL_ROLES)}）")
    expert = travel_spec.get("expert") if isinstance(travel_spec, Mapping) else None
    expert = expert if isinstance(expert, Mapping) else {}
    retry_max = _as_int(expert.get("model_retry_max"), DEFAULT_EXPERT_MODEL_RETRY_MAX, minimum=0)
    max_calls = _as_int(expert.get("max_model_calls"), DEFAULT_EXPERT_MAX_MODEL_CALLS, minimum=1)
    raw_chain = expert.get("model_fallback_chain")
    chain_aliases = (
        [str(alias) for alias in raw_chain if str(alias).strip()]
        if isinstance(raw_chain, list)
        else []
    )
    pii_enabled = expert.get("pii_guard_enabled")
    pii_enabled = pii_enabled if isinstance(pii_enabled, bool) else DEFAULT_EXPERT_PII_GUARD_ENABLED
    pii_strategy = str(expert.get("pii_guard_strategy") or DEFAULT_EXPERT_PII_GUARD_STRATEGY)

    pieces: list[AgentMiddleware[Any, Any, Any]] = [
        ModelRetryMiddleware(max_retries=retry_max, on_failure="continue"),
    ]
    if chain_aliases:
        chain_models = [build_chat_model(alias) for alias in chain_aliases]
        pieces.append(ModelFallbackMiddleware(model, *chain_models))
    pieces.append(ModelCallLimitMiddleware(run_limit=max_calls, exit_behavior="error"))
    pieces.append(
        DynamicPromptMiddleware(EXPERT_PROMPT_KEY_TEMPLATE.format(role=role), prompt_variables)
    )
    if pii_enabled and pii_strategy == "mask":
        pieces.append(PiiShellMiddleware(enabled=True, strategy="mask"))
    if recorder is not None:
        pieces.append(TravelObservationMiddleware(recorder))
    return pieces

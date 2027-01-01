"""travel 四专家装配（spec 工厂 + TravelExpertGate——钉定书 §三/§四，所有权表 B 路）。

接口面（§3.1/§四 逐字钉定）：
- ``travel_expert_spec(role, *, model, toolset, middleware, prompt_text) -> SubAgent``
  ——deep ``subagent_spec`` 先例（deep_research.py:962 同款键面：name/description/
  system_prompt/model/tools/middleware/response_format）；middleware 参数=``assemble_
  expert_middleware`` 产物（D 路模块 travel_middleware.py，§3.3 六件）；编译走
  ``create_sub_agent(spec)``（route C 消费，deep_research.py:1364 同款）。
- **白名单结构性隔离**（立项 §3.2=guards.ROLE_TOOL_TABLES 单一事实源）：factory 二次
  核验 ``toolset.issued == ROLE_TOOL_TABLES[role]`` + ``ensure_issued_tool_role``
  （toolkit.py:177 消费面防御性核验）——越权零发放，不桩化。
- **TravelExpertGate**（§四，deep ``_SubagentGate`` 先例裁剪）：
  - token 预算闸：每次 task 调用前查 ``configurable["usage_collector"].total()
    ["total_tokens"]`` ≥ ``spec.travel.orchestrate.token_budget``（缺省 500000 本地
    回落，§十.1；无注入面跳过——deep_guards 同口径）→ 固定收尾引导注、零 invoke inner；
  - 重派机械上限：同域第 ``1 + redispatch_max``（缺省 1）次之后的调用拒绝（固定
    拒绝注逐字 §四）——确定性兜底，不依赖模型自觉；
  - 失败隔离：ModelCallLimitExceededError（middleware #3 ``exit_behavior="error"``
    抛出）→ 占位卡 + errors 留痕 reason=model_call_limit；其余非取消异常 → 占位卡 +
    reason=expert_failed；``TurnCanceledSignal/CancelledError`` 穿透重抛；
  - **域卡落盘即持久化**（OQ-16 写侧）：structured_response 为域捆绑模型实例 →
    即时 ``persist_domain_card(turn_id, domain, card.model_dump())``（不攒批不待 END；
    persist IO 失败 → reason=persist_failed 留痕、卡照常回传）；
  - 占位降级面：structured_response 缺失/类型不符 → 占位卡
    ``{"domain","status":"unverified","failed":true}``（统一 ToolMessage 形态 dict）。

unit 锁：test_travel_experts.py（白名单精确相等/写工具零暴露/gate 五面）。
"""

import asyncio
from collections.abc import Mapping
from typing import Any

from deepagents.middleware.subagents import SubAgent
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig, RunnableLambda
from pydantic import BaseModel

from app.agent.guards import TurnCanceledSignal
from app.agent.tools.travel.guards import (
    ROLE_TOOL_TABLES,
    TRAVEL_ROLES,
    TravelToolRejectionError,
)
from app.agent.tools.travel.persist import persist_domain_card
from app.agent.tools.travel.toolkit import TravelToolset, ensure_issued_tool_role
from app.core.logger import AgentLog
from app.schemas.trip import (
    AttractionExpertOutput,
    DiningExpertOutput,
    HotelExpertOutput,
    TransportExpertOutput,
)

__all__ = [
    "DEFAULT_EXPERT_REDISPATCH_MAX",
    "DEFAULT_EXPERT_TOKEN_BUDGET",
    "EXPERT_DESCRIPTIONS",
    "EXPERT_OUTPUT_MODELS",
    "TravelExpertGate",
    "travel_expert_spec",
]

# ── 代码常量（纯逻辑值入代码——配置三分法；§十.1 本地回落纪律：禁直读 config_center）──

#: 重派上限缺省（spec.travel.orchestrate.redispatch_max 提案值——defaults.py 已在位同值）
DEFAULT_EXPERT_REDISPATCH_MAX: int = 1

#: token 预算缺省（spec.travel.orchestrate.token_budget 提案值 500000——镜像 deep 形态）
DEFAULT_EXPERT_TOKEN_BUDGET: int = 500000

#: response_format 域捆绑模型映射（钉定书 §二四卡——create_agent 单 schema 限制）
EXPERT_OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "transport": TransportExpertOutput,
    "hotel": HotelExpertOutput,
    "attraction": AttractionExpertOutput,
    "dining": DiningExpertOutput,
}

#: 专家 task 派发描述（统筹 task 工具子代理选择面——四句固定）
EXPERT_DESCRIPTIONS: dict[str, str] = {
    "transport": "交通专家：往返大交通（航班/车次）检索与报价（fliggy/web_search/url_reader/amap 路径规划）",
    "hotel": "酒店专家：住宿检索与报价（fliggy/web_search/url_reader）",
    "attraction": "景点专家：景点与周边检索、天气提示（fliggy/amap_poi/web_search/url_reader/travel_weather）",
    "dining": "美食专家：餐饮与特产检索（amap_poi/web_search/url_reader）",
}

#: 重派拒绝固定注（钉定书 §四逐字——确定性兜底，不依赖模型自觉）
_REDISPATCH_REJECT_NOTE: str = (
    "（系统注：该域重派上限已用尽——按已有结果收尾并如实标注未验证。）"
)

#: 预算收尾引导注（固定模板 + 数值具名插值——数值为代码侧读取值，零 payload 回显）
_BUDGET_NOTE_TEMPLATE: str = (
    "（系统注：travel 轮 token 预算已用尽（已用 {used} / 上限 {budget}）——"
    "不再派发新专家任务，请按已有域卡收尾并如实标注未验证域。）"
)

#: 熔断占位注（middleware #3 exit_behavior='error' 抛出 → 占位卡 note 面）
_MODEL_LIMIT_NOTE: str = (
    "（系统注：模型调用步数熔断（每专家步数上限）——该域按已有结果收尾并如实标注未验证。）"
)

#: 专家执行失败占位注（失败隔离——异常型名具名插值，零 payload 回显）
_EXPERT_FAILED_NOTE_TEMPLATE: str = (
    "（系统注：专家执行失败（{error}）——该域按已有结果收尾并如实标注未验证。）"
)

#: 卡校验失败占位注（structured_response 缺失/类型不符）
_CARD_INVALID_NOTE: str = (
    "（系统注：专家未回传合法域捆绑卡——该域占位降级（unverified）。）"
)


def _orchestrate_section(travel_spec: Mapping[str, Any] | None) -> dict[str, Any]:
    """spec.travel.orchestrate 节（结构非法视同缺失——guard 不抛口径）。"""
    section = travel_spec.get("orchestrate") if isinstance(travel_spec, Mapping) else None
    return section if isinstance(section, dict) else {}


def _positive_int(raw: Any, default: int) -> int:
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _non_negative_int(raw: Any, default: int) -> int:
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def travel_expert_spec(
    role: str,
    *,
    model: Any,
    toolset: TravelToolset,
    middleware: list[Any],
    prompt_text: str,
) -> SubAgent:
    """单专家 SubAgent spec（钉定书 §3.1 冻结签名；route C 经 create_sub_agent 编译）。

    - 白名单结构性隔离二次门：``toolset.issued == ROLE_TOOL_TABLES[role]`` 精确相等
      + 逐工具 ``ensure_issued_tool_role`` 发放归属核验——越权零发放（不桩化）；
    - response_format=域捆绑模型（§二四卡映射）。
    """
    if role not in TRAVEL_ROLES:
        raise ValueError(f"未知 travel 专家 role：{role!r}（合法面：{list(TRAVEL_ROLES)}）")
    expected = set(ROLE_TOOL_TABLES[role])
    issued = set(getattr(toolset, "issued", None) or ())
    if issued != expected:
        raise TravelToolRejectionError(
            "（系统注：" + role + " 专家发放集与立项 §3.2 白名单不符（发放="
            + repr(sorted(issued))
            + "）——越权零发放拒绝。）"
        )
    tools = list(getattr(toolset, "tools", None) or [])
    for tool_obj in tools:
        ensure_issued_tool_role(tool_obj, role)  # 发放归属二次门（toolkit.py:177）
    return {
        "name": f"travel-{role}",
        "description": EXPERT_DESCRIPTIONS[role],
        "system_prompt": prompt_text,
        "model": model,
        "tools": tools,
        "middleware": middleware,  # 原样进 spec（D 路装配产物——浅透传不重建）
        "response_format": EXPERT_OUTPUT_MODELS[role],
    }


class _GatedRunnable(RunnableLambda):
    """门控 RunnableLambda（声明 inner 字段——测试闭包解引 seam 的类型面；deep 同款）。"""

    inner: Any = None


class TravelExpertGate:
    """travel 版域任务门控（钉定书 §四；deep ``_SubagentGate`` 先例裁剪）。

    - `inner`：编译子代理（``create_sub_agent(travel_expert_spec(...))`` 产物——
      route C 装配面；测试内省 seam 经 runnable().inner 反查 gate 本体）；
    - token 预算闸先于重派上限（资源包络优先于域纪律——两注文案可区分判定）；
    - 失败隔离：占位卡统一 ToolMessage 形态 dict（``messages`` + ``structured_
      response``）——deep ``_failed_state`` 同构；``errors`` 列表为 route C 增量
      汇集 state ``errors[]`` 的读取缝（deep ``recorder.record_error`` 对位）。
    """

    def __init__(
        self,
        role: str,
        inner: Any,
        *,
        travel_spec: Mapping[str, Any] | None = None,
        turn_id: str | None = None,
        persist: Any | None = None,
        status_cb: Any | None = None,
    ) -> None:
        if role not in TRAVEL_ROLES:
            raise ValueError(f"未知 travel 专家 role：{role!r}（合法面：{list(TRAVEL_ROLES)}）")
        self.role = role
        self.inner = inner
        self.travel_spec = travel_spec if isinstance(travel_spec, Mapping) else {}
        self.turn_id = turn_id
        self._persist = persist if persist is not None else persist_domain_card
        # 统筹进度回调缝（orchestrate 闭包注入——域进度帧 emit_stage 供料；批次 4 C 路）
        self._status_cb = status_cb
        orchestrate = _orchestrate_section(self.travel_spec)
        self.redispatch_max = _non_negative_int(
            orchestrate.get("redispatch_max"), DEFAULT_EXPERT_REDISPATCH_MAX
        )
        self.token_budget = _positive_int(
            orchestrate.get("token_budget"), DEFAULT_EXPERT_TOKEN_BUDGET
        )
        self._calls = 0
        self.errors: list[dict[str, Any]] = []
        # 单域终态收卡缝（orchestrate 汇总 TripPlan 供料——成功=card dump、
        # 占位降级=placeholder dict；None=本次 run 未触达终态）
        self.outcome: dict[str, Any] | None = None

    # ---- 固定注与占位卡（统一 ToolMessage 形态 dict）----

    def _note_state(self, note: str) -> dict[str, Any]:
        return {
            "messages": [AIMessage(note)],
            "structured_response": {
                "domain": self.role,
                "status": "unverified",
                "failed": True,
            },
        }

    def _trace(self, reason: str, **extra: Any) -> None:
        entry: dict[str, Any] = {"stage": "orchestrate", "reason": reason, "domain": self.role}
        entry.update(extra)
        self.errors.append(entry)
        AgentLog(
            message="travel 专家门控留痕（" + reason + "）：domain=" + self.role,
            graph="travel",
            node="orchestrate",
        ).warning()

    def _usage_total(self, config: RunnableConfig | None) -> int | None:
        """usage_collector 注入面读取（无注入面返回 None=跳过预算检查——deep_guards 同口径）。"""
        configurable = (config or {}).get("configurable") if isinstance(config, Mapping) else None
        collector = configurable.get("usage_collector") if isinstance(configurable, Mapping) else None
        if collector is None:
            return None
        try:
            total = collector.total()
        except Exception:  # noqa: BLE001 —— collector 异常视同零用量（观测面不阻塞主链路）
            return 0
        return int(total.get("total_tokens") or 0)

    # ---- 主入口（deep _SubagentGate.run 裁剪形态）----

    def _emit_status(self, status: str) -> None:
        if self._status_cb is not None:
            try:
                self._status_cb(self.role, status)
            except Exception:  # noqa: BLE001 —— 进度回调零阻塞主链路（观测面尽力语义）
                pass

    async def run(self, state: dict[str, Any], config: RunnableConfig | None = None) -> dict[str, Any]:
        # 1) token 预算闸（每次 task 调用前查——§四双闸；无注入面零行为直通）。
        #    B4-04 评审修复（守卫式）：已收终态（ok 卡且已按 OQ-16 落盘）不被占位
        #    覆写——拒绝注「按已有结果收尾」的语义与 outcome 一致；outcome 已在时
        #    进度帧重放 done 不发 failed（前端四域进度不被已成功域翻黑）。
        used = self._usage_total(config)
        if used is not None and used >= self.token_budget:
            if self.outcome is None:
                self.outcome = self._placeholder()
                self._emit_status("failed")
            else:
                self._emit_status("done")
            return self._note_state(
                _BUDGET_NOTE_TEMPLATE.replace("{used}", str(used)).replace("{budget}", str(self.token_budget))
            )
        # 2) 重派机械上限（同域第 1+redispatch_max 次之后的调用拒绝——§四固定拒绝注；
        #    守卫式同上——首发已成功的域被机械上限拒绝时不丢卡）
        if self._calls >= 1 + self.redispatch_max:
            if self.outcome is None:
                self.outcome = self._placeholder()
                self._emit_status("failed")
            else:
                self._emit_status("done")
            return self._note_state(_REDISPATCH_REJECT_NOTE)
        self._calls += 1
        self._emit_status("running")
        try:
            result = await self.inner.ainvoke(state, config)
        except (TurnCanceledSignal, asyncio.CancelledError):
            raise  # 取消非故障：穿透（TurnRunner 取消收尾面直达）
        except ModelCallLimitExceededError:
            self._trace("model_call_limit")
            self.outcome = self._placeholder()
            self._emit_status("failed")
            return self._note_state(_MODEL_LIMIT_NOTE)
        except Exception as exc:  # noqa: BLE001 —— 失败隔离（占位卡不阻断统筹）
            self._trace("expert_failed", error=type(exc).__name__)
            self.outcome = self._placeholder()
            self._emit_status("failed")
            return self._note_state(_EXPERT_FAILED_NOTE_TEMPLATE.replace("{error}", type(exc).__name__))
        return await self._capture(result)

    def _placeholder(self) -> dict[str, Any]:
        return {"domain": self.role, "status": "unverified", "failed": True}

    # ---- 回传捕获 + 落盘即持久化（OQ-16 写侧）----

    async def _capture(self, result: Any) -> Any:
        card: BaseModel | None = None
        if isinstance(result, Mapping):
            candidate = result.get("structured_response")
            if isinstance(candidate, EXPERT_OUTPUT_MODELS[self.role]):
                card = candidate
        if card is None:
            self._trace("card_invalid")
            self.outcome = self._placeholder()
            self._emit_status("failed")
            return self._note_state(_CARD_INVALID_NOTE)
        self.outcome = {"domain": self.role, "status": "ok", "card": card.model_dump()}
        self._emit_status("done")
        if self.turn_id:
            try:
                await self._persist(str(self.turn_id), self.role, card.model_dump())
            except Exception as persist_exc:  # noqa: BLE001 —— 落盘失败不丢结果：留痕后卡照常回传
                self._trace("persist_failed", error=type(persist_exc).__name__)
                AgentLog(
                    message="travel 域卡落盘失败（卡照常回传）：domain=" + self.role,
                    graph="travel",
                    node="orchestrate",
                ).warning()
        return result

    def runnable(self) -> _GatedRunnable:
        r = _GatedRunnable(self.run)
        r.inner = self  # 内省 seam（测试闭包解引用——deep 同款）
        return r

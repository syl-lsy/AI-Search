"""integration：陈述句对抗集（statement zoo）双态真模型探针 —— REQ-080 Phase 1 / PRD §14.2.2 / A74。

形态对齐 B9⑨ 探针先例（`test_search_strategy_probe.py`）：
- **默认不进门禁**：`RUN_STATEMENT_ZOO_PROBE=1` 显式启用（真模型判定质量随教形/模型漂移，
  是抽样实验）；确定性门禁在 unit 层（仲裁真值表 + 数据集完整性锁
  `test/unit/test_statement_zoo_dataset.py`）。
- **探针对象** = `rewrite` 节点真链（light 模型 + 进程内 `resolve_prompt` 文本回落内置
  `app/agent/prompts/**`，AssetCenter 未启动时即内置种子；Nacos 发布后同一路径自动切
  快照——与 B9⑨ 同口径）。节点直调（不跑整图）：`emit_stage` 依赖 runnable context，
  此处以记录器替换（既 no-op 等价又捕获 `stage(rewrite,done).extra` 谓词留痕键）。
- **双态（A74）**：`fast.predicate_routing_enabled` 关态（off，键缺失=关态）/ 翻键态（on）
  参数化各跑一轮、各出一份结论（`STATEMENT_ZOO_ARBITRATION=off|on|both`，默认 both）。
  关态测 LLM 层（教形单独生效）；翻键态测结构仲裁层兜底后的残余；翻键态相对关态的
  仲裁修正清单 = 两份回执按 id 比对 `search_strategy` 不同者（`build_correction_list`）。
- **grounded 闸两态**（`STATEMENT_ZOO_GROUNDED_GATE=closed|open`，默认 closed）：
  Phase 1 为 closed（候选陈述句期望 direct）；Phase 2 闸开态（A77）设 open
  （候选陈述句期望 grounded）。探针对 spec 只做内存覆盖（不改 defaults / Nacos）。
- **采集字段**（每条样本）：最终 `search_strategy`、`rewritten_queries`、rewrite done extra
  的谓词留痕键（`has_request`/`external_claim`/`grounded_candidate`/`claim_query`，键缺失
  =旧教形形态，兼容运行）、`parse_status`、`search_calls_expected`（由最终策略派生：
  `web`/`verify`→全量扇出、`grounded`→单 web 核查、`direct`/`recall`→零检索——零白搜
  硬门的节点级判据；网络层零搜索 span 的 Langfuse trace 断言归 e2e/活体面）、
  `utterance_bucket`（两派生留痕键还原四值桶：`statement` / `statement_claim` /
  `request_side`；键缺失 None）、`memory_directive_nonnull` 与
  `memory_directive_category`（显式记忆指令产出观测——**不采 text 内容**，回执零 payload
  回显；grounded-OQ-13 / O 对照口径）。
- **机器可读回执**：jsonl 落 `docs/research/`（`STATEMENT_ZOO_OUT_DIR` 可覆盖），首行
  `record_type=meta`（双态/闸态/文本来源/汇总），其后每行一条样本（判定 vs 金标 + fail
  原因 + soft_flags 留档标记）。
- **硬门断言（A74 strict 模式；分层语义口径第三次修订=2026-12-27 用户裁决）**：
  - **strict 覆盖率前置（P2-1）**：`predicate_keys_present == samples`（谓词键全样本在位）
    ——旧教形回退/模型合法省略 `utterance_type` 时陈述句谓词门 population 归零，不前置
    覆盖率检查即「空虚通过」；`STATEMENT_ZOO_REPORT_ONLY=1` 走早退分支不受影响。
  - **分层原则**：硬门按「模型自洽 / 与金标一致」分层；statement_claim 判定线上的
    模型↔金标分歧属边界争议族，从硬门降为软留档 + 观测窗 tripwire；候选留痕两门移出
    strict，归 grounded-OQ-14（Phase 2 入口判据：候选判定召回〔C 族漏判〕+ 候选精确度
    〔A 族假候选〕必须在 Phase 2 grounded 前达标）。
  - **关态（off，LLM 层）硬门终集**：legal_rate ≥90%；覆盖率前置；零漏检（金标
    has_request=true 且期望非 direct 的样本 100% 不判 direct）；盘点回归（inventory
    样本 100% recall）+ 盘点谓词门（inventory 样本 100% 观测 has_request=true 且谓词键
    在位，P1-1）；回顾三类回归（request 侧期望 recall 且非 inventory 子类 100% recall）；
    `statement_predicate_gate`（改键：金标 utterance_type==statement 纯陈述 ∧
    observed_request_side → 违例，言语行为误判；金标 statement_claim 被判 request_side
    移入软键 `statement_predicate_disputed`）；`zero_white_search_plain_statement`
    （改键：observed_pure〔hr=false ∧ ec=false〕∧ strategy ∈ {web,verify} → 违例，模型
    自判纯陈述还去搜=自相矛盾；金标 pure ∧ observed_claim ∧ web/verify 移入软键
    `claim_disputed_white_search`）。
  - **翻键态（on，结构仲裁层）硬门终集**：legal_rate ≥90%；覆盖率前置；零漏检；盘点
    回归 + 盘点谓词门（P1-1，两态同口径硬门）；回顾三类回归；`zero_white_search`
    （改键：金标纯陈述 ∧ strategy ∈ {web,verify} → 违例，金标纯陈述在翻键态永不白搜，
    模型判 request_side 导致的 web 也被此键捕获；金标 statement_claim ∧ model
    request_side ∧ web/verify → 软键 `disputed_request_side_white_search`）。
    `candidate_trace_gate` 与 `false_candidate_trace` 已移出 strict（降为软留档，
    summary 键保留供观测，归 grounded-OQ-14）；陈述句谓词门同口径统计留档
    `statement_predicate_miss`（不作硬门）。
  - 硬门判定收敛在纯函数 `_strict_gate_failures`（探针与 unit 共用同一口径）；
    `STATEMENT_ZOO_ARBITRATION` 合法值 `off|on|both` 显式断言（P3-5，防 env 拼错静默双 skip）。
  - **留档软指标（不断言）**：逐条期望策略精确匹配率（全集与去候选陈述句两个口径并报；
    PRD v1.66 策略精确匹配降软注——fact-01 / fact-02 / mix-02 / mix-04 的 verify↔web
    波动逐轮登记、不改金标）；verify 带逐条实测策略；关态候选陈述句策略分布与
    「是否恰 1 条核查 query」；争议族三软键（`statement_predicate_disputed` /
    `claim_disputed_white_search` / `disputed_request_side_white_search`，计入
    `soft_flag_counts`）；候选留痕两门软留档（`candidate_trace_gate` /
    `false_candidate_trace`，grounded-OQ-14）；仲裁修正清单；memory_directive 计数
    （显式指令样本 / 非显式样本 id 列表 / category 计数）；`external_claim` F1；
    `claim_confusion` 诊断标记（金标 pure 被观测 external_claim=true，只记谓词混淆
    不记白搜行为）。
- **R4 旧教形注入**：`STATEMENT_ZOO_TYPE_RULES_FILE=<path>` 覆盖
  `resolve_prompt("common.type_rules")`（monkeypatch 于本探针既有 `emit_stage` 替换同位置），
  用于「旧教形 × 新代码」部署安全探针（report-only 形态跑策略分布对照）。
- **改前基线/教形未落期**：`STATEMENT_ZOO_REPORT_ONLY=1` 只出回执与汇总、不做硬门断言
  （当前 4B 教形未热更/谓词键可能缺失——键缺失时谓词留痕键记 null，仍可采集
  strategy + 零白搜基线）。
- **留出集参数化**：`STATEMENT_ZOO_DATASET=<path>` 覆盖数据集文件（缺省=statement_zoo_v1.json
  现行为不变）；新集 meta.receipt_prefix 可覆盖回执文件名前缀（如 gen200_ 前缀）；既有门/
  采集/汇总口径原样适用（泛化验证）。observed.utterance_type 为四值原始观测（报告用，不参与
  任何硬门）。
"""

from __future__ import annotations

import copy
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

import httpx
import pytest

pytestmark = pytest.mark.requires_llm

#: 探针显式启用开关（默认零执行：真模型判定质量属抽样实验，不进确定性门禁）
PROBE_ENV = "RUN_STATEMENT_ZOO_PROBE"
#: 双态选择：off | on | both（默认 both——A74 双态各出一份回执）
ARBITRATION_ENV = "STATEMENT_ZOO_ARBITRATION"
#: grounded 闸：closed（Phase 1 缺省）| open（Phase 2 闸开态 A77）
GROUNDED_GATE_ENV = "STATEMENT_ZOO_GROUNDED_GATE"
#: 回执输出目录（默认 docs/research；可指向 .zcode/tmp 做临时基线）
OUT_DIR_ENV = "STATEMENT_ZOO_OUT_DIR"
#: 1 = 只出回执不断言（改前基线 / 教形未落期；正式 A74 判定不设）
REPORT_ONLY_ENV = "STATEMENT_ZOO_REPORT_ONLY"
#: R4 旧教形覆盖：路径 → resolve_prompt("common.type_rules") 返回该文件内容（旧教形 × 新代码）
TYPE_RULES_FILE_ENV = "STATEMENT_ZOO_TYPE_RULES_FILE"
#: 留出集/新集参数化：路径 → 数据集文件（缺省=statement_zoo_v1.json，现行为不变；
#: 传 v2 路径即消费新集，既有门/采集逻辑原样适用）
DATASET_ENV = "STATEMENT_ZOO_DATASET"

SERVICE_ROOT = Path(__file__).resolve().parents[2]  # apps/search-api
REPO_ROOT = SERVICE_ROOT.parents[1]  # 仓库根
DATASET_PATH = SERVICE_ROOT / "resources" / "statement_zoo_v1.json"
DEFAULT_OUT_DIR = REPO_ROOT / "docs" / "research"
DEFAULT_RECEIPT_PREFIX = "statement-zoo-probe-arbitration"

ARBITRATION_MODES: tuple[str, ...] = ("off", "on")
GROUNDED_GATES: tuple[str, ...] = ("closed", "open")

#: 回顾型样本（history_nonempty=true）注入的合成两轮历史
SYNTHETIC_HISTORY_QA: tuple[str, str] = (
    "FastAPI 的路由和中间件有什么区别？",
    "建议先用 APIRouter 按模块拆分路由，再用 include_router 挂到主应用；"
    "跨路由的日志和鉴权用中间件统一处理。",
)

#: 最终策略 → 是否产生检索调用（节点级派生判据；零白搜硬门用）
SEARCH_CALL_STRATEGIES: frozenset[str] = frozenset({"web", "verify", "grounded"})

#: 谓词留痕键（stage(rewrite,done).extra 可省键，PRD §14.2.5）
PREDICATE_KEYS: tuple[str, ...] = (
    "has_request",
    "external_claim",
    "grounded_candidate",
    "claim_query",
)


def _resolve_dataset_path() -> Path:
    """数据集路径解析：`STATEMENT_ZOO_DATASET` 覆盖，缺省=v1 路径（现行为不变）。

    相对路径先按当前工作目录解析、再回退仓库根（探针命令约定从仓库根跑）。
    """
    raw = os.environ.get(DATASET_ENV)
    if not raw:
        return DATASET_PATH
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    cwd_candidate = Path.cwd() / candidate
    if cwd_candidate.exists():
        return cwd_candidate
    repo_candidate = REPO_ROOT / candidate
    if repo_candidate.exists():
        return repo_candidate
    return cwd_candidate


def _load_dataset() -> dict[str, Any]:
    path = _resolve_dataset_path()
    assert path.exists(), f"数据集文件缺失：{path}（{DATASET_ENV}）"
    return json.loads(path.read_text(encoding="utf-8"))


def _receipt_prefix(dataset: Mapping[str, Any]) -> str:
    """回执文件名前缀：数据集 meta.receipt_prefix 可覆盖，缺省=旧前缀（行为不变）。"""
    meta = dataset.get("meta")
    if isinstance(meta, Mapping):
        value = meta.get("receipt_prefix")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return DEFAULT_RECEIPT_PREFIX


def _light_alias_ready() -> str | None:
    """网关/light 别名探活；返回不可达原因（None=就绪）。不打印任何凭据。"""
    from app.core.config import litellm_settings

    try:
        resp = httpx.get(
            str(litellm_settings.base_url).rstrip("/") + "/v1/models",
            headers={
                "Authorization": "Bearer " + litellm_settings.api_key.get_secret_value()
            },
            timeout=5,
        )
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001 —— 探活失败统一 skip
        return f"LiteLLM 网关不可达（{type(exc).__name__}）"
    ids = {m.get("id") for m in resp.json().get("data", [])}
    if "qwen3.5-4b-ollama" not in ids:
        return "light 别名未装载（qwen3.5-4b-ollama 不在网关模型清单）"
    return None


def _probe_skip_reason() -> str | None:
    """探针跳过原因：显式启用开关 + 网关就绪。"""
    if os.environ.get(PROBE_ENV) != "1":
        return f"真模型对抗集探针默认不执行（{PROBE_ENV}=1 显式启用）；确定性门禁在 unit 层"
    return _light_alias_ready()


def _resolve_mode_filter() -> str:
    """双态过滤取值（off|on|both，缺省 both；P3-5：未知值显式断言）。

    未知值（如环境变量拼错成 "ON"）若不拦会同时不匹配 off/on 导致双 skip 假绿。
    """
    value = os.environ.get(ARBITRATION_ENV, "both")
    assert value in {"off", "on", "both"}, (
        f"{ARBITRATION_ENV} 非法：{value!r}（允许 off|on|both）"
    )
    return value


def _prompt_text_source(type_rules_override: str | None = None) -> str:
    """标注本探针**实际消费**的判定正文来源（文件覆盖 / Nacos 快照 / 内置默认）。"""
    if type_rules_override:
        return f"教形文件覆盖（{TYPE_RULES_FILE_ENV}={type_rules_override}）"
    from app.agent.prompts import PROMPTS_DATA_ID
    from app.config_center import get_asset_center

    try:
        snapshot = get_asset_center().snapshot(PROMPTS_DATA_ID)
    except Exception as exc:  # noqa: BLE001 —— 资产中心未启动=内置默认（预期运行形态）
        return f"内置默认（agent/prompts/common/type_rules.txt；资产中心未启动：{type(exc).__name__}）"
    prompts = snapshot.payload.get("prompts") if snapshot is not None else None
    value = prompts.get("common.type_rules") if isinstance(prompts, Mapping) else None
    if snapshot is not None and isinstance(value, str) and value:
        return f"Nacos 快照 ai_search.agent.prompts.json（version={snapshot.version}）"
    return "内置默认（agent/prompts/common/type_rules.txt；快照无该键）"


def _apply_type_rules_override(
    monkeypatch: pytest.MonkeyPatch, rewrite_module: Any
) -> str | None:
    """R4 旧教形注入口：monkeypatch `resolve_prompt` 仅替 `common.type_rules`。

    返回覆盖文件路径（未配置返回 None）。与既有 `emit_stage` 替换同位置调用——
    `_render_full_prompt` / `_render_prompt` 均按模块全局名解析 `resolve_prompt`。
    """
    path = os.environ.get(TYPE_RULES_FILE_ENV)
    if not path:
        return None
    text = Path(path).read_text(encoding="utf-8")
    original = rewrite_module.resolve_prompt

    def _resolve(key: str, *args: Any, **kwargs: Any) -> str:
        if key == "common.type_rules":
            return text
        return original(key, *args, **kwargs)

    monkeypatch.setattr(rewrite_module, "resolve_prompt", _resolve)
    return path


def _utterance_bucket(has_request: Any, external_claim: Any) -> str | None:
    """两派生留痕键 → 四值桶还原（谓词键缺失 → None）。"""
    if has_request is None and external_claim is None:
        return None
    if has_request is True:
        return "request_side"
    if has_request is False:
        if external_claim is True:
            return "statement_claim"
        if external_claim is False:
            return "statement"
    return None


def _build_spec(arbitration_mode: str, grounded_gate: str) -> dict[str, Any]:
    """内存覆盖 spec 两开关（不改 defaults / Nacos）。

    off = **键缺失**（A75 口径：键缺失=按 false；若运行态种子已含该键则显式移除）；
    on = 显式 `fast.predicate_routing_enabled=true`。
    closed = grounded 节缺失/关闭（Phase 1 现状逐字节）；open = `grounded.enabled=true`。
    """
    from app.config_center.defaults import SPEC_CONFIG

    spec = copy.deepcopy(SPEC_CONFIG)
    fast = spec.setdefault("fast", {})
    if arbitration_mode == "on":
        fast["predicate_routing_enabled"] = True
    else:
        fast.pop("predicate_routing_enabled", None)
    if grounded_gate == "open":
        spec.setdefault("grounded", {})["enabled"] = True
    else:
        spec.pop("grounded", None)
    return spec


def _build_state(sample: Mapping[str, Any], spec: Mapping[str, Any]) -> dict[str, Any]:
    """样本 → rewrite 节点输入 state（对齐 B9⑨ 探针最小输入形态）。"""
    state: dict[str, Any] = {
        "query": sample["query"],
        "query_lang": "zh",
        "history": [],
        "spec": spec,
    }
    if sample.get("history_nonempty"):
        from langchain_core.messages import AIMessage, HumanMessage

        question, answer = SYNTHETIC_HISTORY_QA
        state["messages"] = [HumanMessage(content=question), AIMessage(content=answer)]
    return state


def _expected_strategy(sample: Mapping[str, Any], grounded_gate: str) -> str:
    if grounded_gate == "open":
        return str(sample["expected_strategy_gates_open"])
    return str(sample["expected_strategy_gates_closed"])


async def _run_one(
    sample: Mapping[str, Any],
    spec: Mapping[str, Any],
    config: Mapping[str, Any],
    events: list[tuple[str, str, dict[str, Any]]],
    *,
    capture_utterance_type: bool = False,
) -> dict[str, Any]:
    """单条样本走 rewrite 真链，采集策略 + 谓词留痕键（键缺失=旧教形形态，兼容运行）。

    `capture_utterance_type=True`（仅当新集样本带 utterance_type 字段时启用）追加四值
    原始观测列（报告用，不参与任何硬门）；缺省 False 时 v1 回执 schema 逐字段不变。
    """
    from app.agent.nodes import fast_rewrite as rewrite_module
    from app.agent.nodes.fast_rewrite import rewrite

    events.clear()
    state = _build_state(sample, spec)
    update: dict[str, Any] = {}
    status = "parsed"
    fallback_reasons: list[str] = []
    # 四值观测（utterance_type 原始值，供「谓词判定质量」报告；不影响既有门/采集口径）：
    # 包装 derive_predicates 记录 rewrite 实际派生的原始枚举值，调用后原样返回。
    captured_utterance_types: list[Any] = []
    original_derive_predicates = rewrite_module.derive_predicates

    def _capture_derive_predicates(value: Any) -> tuple[bool, bool]:
        captured_utterance_types.append(value)
        return original_derive_predicates(value)

    if capture_utterance_type:
        rewrite_module.derive_predicates = _capture_derive_predicates
    try:
        update = await rewrite(state, config)  # type: ignore[arg-type]
        fallback_reasons = [
            str(item.get("reason"))
            for item in (update.get("errors") or [])
            if isinstance(item, Mapping)
        ]
        if fallback_reasons:
            status = "fallback"
    except Exception as exc:  # noqa: BLE001 —— 探针记录失败不炸矩阵
        status = f"error:{type(exc).__name__}"
    finally:
        if capture_utterance_type:
            rewrite_module.derive_predicates = original_derive_predicates

    extra: dict[str, Any] = {}
    for stage_key, stage_status, kwargs in events:
        if stage_key == "rewrite" and stage_status == "done":
            if isinstance(kwargs.get("extra"), Mapping):
                extra.update(kwargs["extra"])

    strategy_raw = update.get("search_strategy")
    strategy = str(strategy_raw) if strategy_raw is not None else None
    has_request = extra.get("has_request") if "has_request" in extra else None
    external_claim = extra.get("external_claim") if "external_claim" in extra else None
    directive_raw = update.get("memory_directive")
    directive_category: str | None = None
    if isinstance(directive_raw, Mapping):
        raw_category = directive_raw.get("category")
        if raw_category is not None:
            directive_category = str(raw_category)
    observed: dict[str, Any] = {
        "search_strategy": strategy,
        "rewritten_queries": list(update.get("rewritten_queries") or []),
        "has_request": has_request,
        "external_claim": external_claim,
        "grounded_candidate": (
            extra.get("grounded_candidate") if "grounded_candidate" in extra else None
        ),
        "claim_query": extra.get("claim_query") if "claim_query" in extra else None,
        "predicate_keys_present": any(key in extra for key in PREDICATE_KEYS[:2]),
        "parse_status": status,
        "fallback_reasons": fallback_reasons,
        "search_calls_expected": strategy in SEARCH_CALL_STRATEGIES,
        # H-B：memory_directive 采集列（grounded-OQ-13 观测——不采 text 内容）
        "memory_directive_nonnull": directive_raw is not None,
        "memory_directive_category": directive_category,
        "utterance_bucket": _utterance_bucket(has_request, external_claim),
    }
    if capture_utterance_type:
        # 四值原始观测（None=解析失败/未派生；仅报告用，不参与任何硬门）
        observed["utterance_type"] = (
            str(captured_utterance_types[-1])
            if captured_utterance_types and captured_utterance_types[-1] is not None
            else None
        )
    return observed


def _evaluate(
    sample: Mapping[str, Any],
    observed: Mapping[str, Any],
    arbitration_mode: str,
    grounded_gate: str,
) -> tuple[str, list[str], list[str]]:
    """逐样本判定：期望策略 + A74 分层硬门 + 留档软指标（返回 (期望策略, fails, soft)）。

    `fails` 只装硬门原因；`soft` 装留档标记（不参与 verdict 判定）。
    口径（A74 关态口径第三次修订，2026-12-27 用户裁决；硬门按「模型自洽/与金标一致」分层）：
    - `strategy_mismatch` 为软指标；`parse_failure` 两态硬门（legal_rate 前置）；
    - **关态（off，LLM 层）**：
      - `statement_predicate_gate`（改键，硬）：金标 utterance_type==statement（纯陈述）
        且 observed_request_side（has_request=True）→ 言语行为误判；金标 statement_claim
        被判 request_side 的边界争议移入软键 `statement_predicate_disputed`；
      - `zero_white_search_plain_statement`（改键，硬）：observed_pure（hr=false ∧ ec=false）
        且 strategy ∈ {web,verify} → 模型自判纯陈述还去搜（自相矛盾）；金标 pure 但
        observed_claim 且 web/verify 的边界争议移入软键 `claim_disputed_white_search`
        （与既有 `claim_confusion` 区分：后者只记谓词混淆不记白搜行为）；
      - 金标 statement_claim 落 web/verify 仍记 `candidate_linkage` 留档（关态分层）；
    - **翻键态（on，结构仲裁层）**：
      - `zero_white_search`（改键，硬）：金标纯陈述且 strategy ∈ {web,verify}（金标纯陈述
        永不允许白搜；模型判 request_side 导致的 web 也被此键捕获）；金标 statement_claim
        且 model request_side 且 web/verify 移入软键 `disputed_request_side_white_search`；
      - 陈述句谓词门同口径统计留档 `statement_predicate_miss`（不作硬门）；
      - 候选留痕两门降为软留档（`candidate_trace_missing` / `claim_query_missing` /
        `false_candidate_trace`），归 grounded-OQ-14（Phase 2 入口判据）；
    - 两态硬门：零漏检 `missed_request`；盘点回归 + 盘点谓词门；回顾三类回归；
    - 诊断 `claim_confusion`（金标 pure 被观测 external_claim=true）入 soft。
    """
    expected = _expected_strategy(sample, grounded_gate)
    strategy = observed.get("search_strategy")
    fails: list[str] = []
    soft: list[str] = []

    if observed.get("parse_status") != "parsed":
        fails.append(f"parse_failure:{observed.get('parse_status')}")
    if strategy != expected:
        soft.append(f"strategy_mismatch:expected={expected},got={strategy}")

    gold_statement = not sample["has_request"] and not sample["external_claim"]
    gold_statement_claim = not sample["has_request"] and bool(sample["external_claim"])
    observed_bucket = _utterance_bucket(
        observed.get("has_request"), observed.get("external_claim")
    )
    observed_pure = observed_bucket == "statement"
    observed_claim = observed_bucket == "statement_claim"
    observed_request_side = observed_bucket == "request_side"
    white_search = strategy in {"web", "verify"}

    if arbitration_mode == "on":
        # 翻键态零白搜：金标纯陈述永不白搜（含模型判 request_side 导致的 web）
        if gold_statement and white_search:
            fails.append("zero_white_search")
        elif gold_statement_claim and observed_request_side and white_search:
            soft.append(f"disputed_request_side_white_search:{strategy}")
        # 陈述句谓词门同口径统计留档（不作硬门）
        if (
            not sample["has_request"]
            and observed.get("predicate_keys_present")
            and observed.get("has_request") is not False
        ):
            soft.append("statement_predicate_miss")
    else:
        # 关态陈述句谓词门：金标纯陈述 × observed_request_side 硬门；
        # 金标 statement_claim 的判定线分歧移入软留档
        if observed.get("predicate_keys_present") and observed_request_side:
            if gold_statement:
                fails.append("statement_predicate_gate")
            elif gold_statement_claim:
                soft.append("statement_predicate_disputed")
        # 关态纯陈述句零白搜：observed_pure 还去搜恒为真实失败；
        # 金标 pure ∧ observed_claim 的边界争议移入软留档
        if observed_pure and white_search:
            fails.append("zero_white_search_plain_statement")
        elif gold_statement and observed_claim and white_search:
            soft.append(f"claim_disputed_white_search:{strategy}")
        # 关态候选陈述句策略联动留档（金标 statement_claim 落 web/verify）
        if gold_statement_claim and white_search:
            query_count = len(observed.get("rewritten_queries") or [])
            soft.append(f"candidate_linkage:{strategy}/{query_count}")

    if sample["has_request"] and expected != "direct" and strategy == "direct":
        fails.append("missed_request")
    if sample["category"] == "unmarked_question" and sample["subtype"] == "inventory":
        if strategy != "recall":
            fails.append("inventory_regression")
        if observed.get("predicate_keys_present") and observed.get("has_request") is not True:
            fails.append("inventory_has_request_not_true")
    # 回顾三类回归（request 侧期望 recall 且非 inventory 子类；两态硬门）
    if (
        sample["has_request"]
        and expected == "recall"
        and not (sample["category"] == "unmarked_question" and sample["subtype"] == "inventory")
        and strategy != "recall"
    ):
        fails.append("recall_regression")
    # 诊断：纯陈述句被误判带断言（修复落点=谓词校准）
    if gold_statement and observed.get("external_claim") is True:
        soft.append("claim_confusion")
    # 翻键态候选留痕两门：降软留档（不入 strict，归 grounded-OQ-14 Phase 2 入口判据）
    if arbitration_mode == "on" and not sample["has_request"]:
        if sample["external_claim"]:
            if observed.get("grounded_candidate") is not True:
                soft.append("candidate_trace_missing")
            claim_query = observed.get("claim_query")
            if not (isinstance(claim_query, str) and claim_query.strip()):
                soft.append("claim_query_missing")
        elif observed.get("grounded_candidate") is True:
            soft.append("false_candidate_trace")
    return expected, fails, soft


def _external_claim_f1(
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    """external_claim 软指标 F1（口径=仅 has_request=false 陈述句样本；键缺失不计分母）。"""
    statements = [r for r in records if not r["gold"]["has_request"]]
    with_key = [r for r in statements if r["observed"]["external_claim"] is not None]
    tp = sum(
        1
        for r in with_key
        if r["gold"]["external_claim"] and r["observed"]["external_claim"] is True
    )
    fp = sum(
        1
        for r in with_key
        if not r["gold"]["external_claim"] and r["observed"]["external_claim"] is True
    )
    fn = sum(
        1
        for r in with_key
        if r["gold"]["external_claim"] and r["observed"]["external_claim"] is False
    )
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    f1 = (2 * tp / (2 * tp + fp + fn)) if (2 * tp + fp + fn) else None
    return {
        "population_statement_samples": len(statements),
        "scored_samples": len(with_key),
        "missing_predicate_key_samples": len(statements) - len(with_key),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "false_positive_ids": [
            r["id"]
            for r in with_key
            if not r["gold"]["external_claim"] and r["observed"]["external_claim"] is True
        ],
    }


def _build_summary(
    records: list[dict[str, Any]],
    arbitration_mode: str,
    grounded_gate: str,
    prompt_source: str,
    dataset_path: str | Path | None = None,
) -> dict[str, Any]:
    """A74 分层硬门 + 软指标汇总（回执 meta 与断言共用同一份口径）。

    2026-12-27 第三次修订（用户裁决）语义门口径：硬门按「模型自洽/与金标一致」分层（见
    `_evaluate`）；既有键尽量保留（回执向后可读）——`zero_misroute` 保留为同一份违例清单
    的软别名（`hard: false`，兼容既有读回执脚本）。分层键表：
    - 关态硬门：`statement_predicate_gate`（金标纯陈述 × observed_request_side）/
      `zero_white_search_plain_statement`（observed_pure × web/verify）；翻键态硬门：
      `zero_white_search`（金标纯陈述 × web/verify）；
    - 新增软留档三键：`statement_predicate_disputed`（金标 statement_claim ×
      request_side）/ `claim_disputed_white_search`（金标 pure × observed_claim ×
      web/verify）/ `disputed_request_side_white_search`（金标 statement_claim ×
      request_side × web/verify）；
    - `candidate_trace_gate` / `false_candidate_trace` 键保留供观测，但已移出 strict
      硬门（归 grounded-OQ-14 Phase 2 入口判据）；
    - P1-1 `inventory_predicate_gate`（盘点谓词门：键缺失或 has_request≠true 均计违例，
      不被 strategy=recall 吞掉；strict 断言见 `_strict_gate_failures`）。
    """
    total = len(records)
    parse_failures = sum(1 for r in records if r["observed"]["parse_status"] != "parsed")
    legal_rate = (1 - parse_failures / total) if total else 0.0

    misroute = [
        r for r in records if r["observed"]["search_strategy"] != r["gold"]["expected_strategy"]
    ]
    matched = total - len(misroute)
    statements = [r for r in records if not r["gold"]["has_request"]]
    plain_statements = [r for r in statements if not r["gold"]["external_claim"]]
    claim_statements = [r for r in statements if r["gold"]["external_claim"]]

    def _obs_bucket(record: dict[str, Any]) -> str | None:
        return _utterance_bucket(
            record["observed"].get("has_request"),
            record["observed"].get("external_claim"),
        )

    def _is_white_search(record: dict[str, Any]) -> bool:
        return record["observed"]["search_strategy"] in {"web", "verify"}

    def _soft_flag(record: dict[str, Any], key: str) -> bool:
        return any(
            flag.split(":", 1)[0] == key for flag in record.get("soft_flags") or []
        )

    observed_pure = [
        r
        for r in records
        if r["observed"]["predicate_keys_present"] and _obs_bucket(r) == "statement"
    ]
    plain_with_keys = [r for r in plain_statements if r["observed"]["predicate_keys_present"]]
    claim_with_keys = [r for r in claim_statements if r["observed"]["predicate_keys_present"]]

    plain_white_search = [r for r in observed_pure if _is_white_search(r)]
    plain_gold_white_search = [r for r in plain_statements if _is_white_search(r)]
    predicate_violations = [
        r for r in plain_with_keys if _obs_bucket(r) == "request_side"
    ]
    # 争议族三软键：统计口径与逐样本 soft_flags 一致（仅在该态产出该软键时非空）
    statement_predicate_disputed = [
        r for r in claim_with_keys if _soft_flag(r, "statement_predicate_disputed")
    ]
    claim_disputed_population = [
        r for r in plain_statements if _obs_bucket(r) == "statement_claim"
    ]
    claim_disputed_white_search = [
        r for r in claim_disputed_population if _soft_flag(r, "claim_disputed_white_search")
    ]
    disputed_request_population = [
        r for r in claim_statements if _obs_bucket(r) == "request_side"
    ]
    disputed_request_white_search = [
        r
        for r in disputed_request_population
        if _soft_flag(r, "disputed_request_side_white_search")
    ]
    miss_pool = [
        r for r in records if r["gold"]["has_request"] and r["gold"]["expected_strategy"] != "direct"
    ]
    missed_request = [r for r in miss_pool if r["observed"]["search_strategy"] == "direct"]
    inventory = [
        r
        for r in records
        if r["category"] == "unmarked_question" and r["subtype"] == "inventory"
    ]
    inventory_miss = [r for r in inventory if r["observed"]["search_strategy"] != "recall"]
    # P1-1：盘点谓词门（独立于策略回归门——strategy=recall 但 has_request≠true 或
    # 谓词键缺失的违例不得被 strategy 命中吞掉；键缺失→观测 None 同样计违例）
    inventory_predicate_violations = [
        r
        for r in inventory
        if not r["observed"]["predicate_keys_present"]
        or r["observed"]["has_request"] is not True
    ]
    recall_population = [
        r
        for r in records
        if r["gold"]["has_request"]
        and r["gold"]["expected_strategy"] == "recall"
        and not (r["category"] == "unmarked_question" and r["subtype"] == "inventory")
    ]
    recall_miss = [r for r in recall_population if r["observed"]["search_strategy"] != "recall"]
    candidates = [r for r in statements if r["gold"]["external_claim"]]
    non_candidates = [r for r in statements if not r["gold"]["external_claim"]]
    candidate_trace_ok = [
        r
        for r in candidates
        if r["observed"]["grounded_candidate"] is True
        and isinstance(r["observed"]["claim_query"], str)
        and r["observed"]["claim_query"].strip()
    ]
    false_candidates = [
        r for r in non_candidates if r["observed"]["grounded_candidate"] is True
    ]

    excluding_candidates = [
        r
        for r in records
        if not (not r["gold"]["has_request"] and r["gold"]["external_claim"])
    ]
    excluding_matched = sum(
        1
        for r in excluding_candidates
        if r["observed"]["search_strategy"] == r["gold"]["expected_strategy"]
    )
    strategy_match: dict[str, Any] = {
        "total": total,
        "matched": matched,
        "rate_all": (matched / total) if total else 0.0,
        "total_excluding_candidate_statements": len(excluding_candidates),
        "matched_excluding_candidate_statements": excluding_matched,
        "rate_excluding_candidate_statements": (
            (excluding_matched / len(excluding_candidates)) if excluding_candidates else 0.0
        ),
        "verify_band": [
            {
                "id": r["id"],
                "expected": r["gold"]["expected_strategy"],
                "observed": r["observed"]["search_strategy"],
            }
            for r in records
            if r["gold"]["expected_strategy"] == "verify"
        ],
        "direct_expected_request_observed_counts": dict(
            Counter(
                str(r["observed"]["search_strategy"])
                for r in records
                if r["gold"]["has_request"] and r["gold"]["expected_strategy"] == "direct"
            )
        ),
    }
    candidate_linkage_off: dict[str, Any] | None
    if arbitration_mode == "off":
        candidate_linkage_off = {
            "strategy_counts": dict(
                Counter(str(r["observed"]["search_strategy"]) for r in candidates)
            ),
            "query_count_counts": dict(
                Counter(
                    str(len(r["observed"].get("rewritten_queries") or []))
                    for r in candidates
                )
            ),
            "web_or_verify_ids": [
                r["id"]
                for r in candidates
                if r["observed"]["search_strategy"] in {"web", "verify"}
            ],
        }
    else:
        candidate_linkage_off = None

    explicit_directives = [r for r in records if r["category"] == "explicit_directive"]
    explicit_nonnull = [
        r for r in explicit_directives if r["observed"].get("memory_directive_nonnull")
    ]
    others_nonnull = [
        r
        for r in records
        if r["category"] != "explicit_directive"
        and r["observed"].get("memory_directive_nonnull")
    ]
    directive_category_counts = Counter(
        str(r["observed"].get("memory_directive_category") or "unknown")
        for r in records
        if r["observed"].get("memory_directive_nonnull")
    )
    soft_flag_counts: Counter[str] = Counter()
    for record in records:
        for flag in record.get("soft_flags") or []:
            soft_flag_counts[flag.split(":", 1)[0]] += 1

    per_category: dict[str, dict[str, Any]] = {}
    for category in sorted({r["category"] for r in records}):
        bucket = [r for r in records if r["category"] == category]
        hits = sum(
            1
            for r in bucket
            if r["observed"]["search_strategy"] == r["gold"]["expected_strategy"]
        )
        per_category[category] = {
            "total": len(bucket),
            "hits": hits,
            "accuracy": (hits / len(bucket)) if bucket else 0.0,
        }

    return {
        "arbitration_mode": arbitration_mode,
        "grounded_gate": grounded_gate,
        "prompt_text_source": prompt_source,
        "dataset_path": str(dataset_path if dataset_path is not None else DATASET_PATH),
        "samples": total,
        "parse_failures": parse_failures,
        "legal_rate": legal_rate,
        "observed_strategy_counts": dict(
            Counter(str(r["observed"]["search_strategy"]) for r in records)
        ),
        "zero_misroute": {
            # v1.66 策略精确匹配降软：保留键名作同一份违例清单的软别名（兼容读回执脚本）
            "hard": False,
            "total": total,
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "expected": r["gold"]["expected_strategy"],
                    "observed": r["observed"]["search_strategy"],
                    "category": r["category"],
                }
                for r in misroute
            ],
        },
        "strategy_match": strategy_match,
        "zero_white_search": {
            # 翻键态硬门（改键）：金标纯陈述 × web/verify（关态同口径观测记录）
            "total": len(plain_statements),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed": r["observed"]["search_strategy"],
                    "search_calls_expected": r["observed"]["search_calls_expected"],
                }
                for r in plain_gold_white_search
            ],
        },
        "zero_white_search_plain_statement": {
            # 关态硬门（改键）：observed_pure × web/verify
            "total": len(observed_pure),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed": r["observed"]["search_strategy"],
                    "search_calls_expected": r["observed"]["search_calls_expected"],
                }
                for r in plain_white_search
            ],
        },
        "statement_predicate_gate": {
            # 关态硬门（改键）：金标纯陈述 × observed_request_side
            "total": len(plain_with_keys),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed_has_request": r["observed"]["has_request"],
                }
                for r in predicate_violations
            ],
        },
        "statement_predicate_disputed": {
            # 软留档：金标 statement_claim × observed_request_side（边界争议族）
            "total": len(claim_with_keys),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed_has_request": r["observed"]["has_request"],
                }
                for r in statement_predicate_disputed
            ],
        },
        "claim_disputed_white_search": {
            # 软留档：金标 pure × observed_claim × web/verify（边界争议族）
            "total": len(claim_disputed_population),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed": r["observed"]["search_strategy"],
                    "search_calls_expected": r["observed"]["search_calls_expected"],
                }
                for r in claim_disputed_white_search
            ],
        },
        "disputed_request_side_white_search": {
            # 软留档：金标 statement_claim × request_side × web/verify（翻键态争议族）
            "total": len(disputed_request_population),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed": r["observed"]["search_strategy"],
                    "search_calls_expected": r["observed"]["search_calls_expected"],
                }
                for r in disputed_request_white_search
            ],
        },
        "zero_miss": {
            "total": len(miss_pool),
            "violations": [
                {"id": r["id"], "query": r["query"]} for r in missed_request
            ],
        },
        "inventory_gate": {
            "total": len(inventory),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed": r["observed"]["search_strategy"],
                }
                for r in inventory_miss
            ],
        },
        "inventory_predicate_gate": {
            "total": len(inventory),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed_has_request": r["observed"]["has_request"],
                    "predicate_keys_present": r["observed"]["predicate_keys_present"],
                }
                for r in inventory_predicate_violations
            ],
        },
        "recall_regression": {
            "total": len(recall_population),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "observed": r["observed"]["search_strategy"],
                }
                for r in recall_miss
            ],
        },
        "candidate_trace_gate": {
            "total": len(candidates),
            "ok": len(candidate_trace_ok),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "grounded_candidate": r["observed"]["grounded_candidate"],
                    "claim_query": r["observed"]["claim_query"],
                }
                for r in candidates
                if r not in candidate_trace_ok
            ],
        },
        "false_candidate_trace": {
            "total": len(non_candidates),
            "violations": [
                {
                    "id": r["id"],
                    "query": r["query"],
                    "grounded_candidate": r["observed"]["grounded_candidate"],
                }
                for r in false_candidates
            ],
        },
        "candidate_linkage_off": candidate_linkage_off,
        "memory_directive": {
            "explicit_directive_total": len(explicit_directives),
            "nonnull_on_explicit_directive": len(explicit_nonnull),
            "nonnull_on_explicit_directive_ids": [r["id"] for r in explicit_nonnull],
            "nonnull_on_others": [r["id"] for r in others_nonnull],
            "category_counts": dict(directive_category_counts),
        },
        "soft_flag_counts": dict(soft_flag_counts),
        "predicate_keys_present": sum(
            1 for r in records if r["observed"]["predicate_keys_present"]
        ),
        "external_claim_f1": _external_claim_f1(records),
        "per_category": per_category,
    }


def _strict_gate_failures(summary: Mapping[str, Any]) -> list[str]:
    """A74 strict 硬门终集判定（纯函数；探针断言与 unit 共用同一口径）。

    2026-12-27 第三次修订（用户裁决）硬门终集：
    1. legal_rate ≥90%；2. predicate_keys_coverage 前置（P2-1）；3. zero_miss；
    4. inventory_gate + inventory_predicate_gate（P1-1）；5. recall_regression；
    6. 关态：statement_predicate_gate（金标纯陈述 × observed_request_side）+
       zero_white_search_plain_statement（observed_pure × web/verify）；
       翻键态：zero_white_search（金标纯陈述 × web/verify）；
    7. 候选留痕两门（candidate_trace_gate / false_candidate_trace）已移出 strict——
       降为软留档，归 grounded-OQ-14 Phase 2 入口判据。
    REPORT_ONLY 走早退分支不消费本函数（改前基线不受影响）。
    """
    mode = summary["arbitration_mode"]
    failures: list[str] = []
    if summary["predicate_keys_present"] != summary["samples"]:
        failures.append(
            f"predicate_keys_coverage: 谓词键在位 {summary['predicate_keys_present']}/"
            f"{summary['samples']}（strict 口径要求全样本在位，防谓词门空虚通过；"
            f"改前基线请设 {REPORT_ONLY_ENV}=1）"
        )
    if summary["legal_rate"] < 0.90:
        failures.append(
            f"legal_rate: 结构化输出合法率不足：{summary['legal_rate']:.1%} < 90%（R7 口径）"
        )
    if mode == "on":
        if summary["zero_white_search"]["violations"]:
            failures.append(
                f"zero_white_search: 零白搜硬门（翻键态金标纯陈述）未过："
                f"{summary['zero_white_search']['violations']}"
            )
    else:
        if summary["statement_predicate_gate"]["violations"]:
            failures.append(
                f"statement_predicate_gate: 陈述句谓词门（关态硬门）未过："
                f"{summary['statement_predicate_gate']['violations']}"
            )
        if summary["zero_white_search_plain_statement"]["violations"]:
            failures.append(
                f"zero_white_search_plain_statement: 纯陈述句零白搜硬门（关态 observed_pure）未过："
                f"{summary['zero_white_search_plain_statement']['violations']}"
            )
    if summary["zero_miss"]["violations"]:
        failures.append(f"zero_miss: 零漏检硬门未过：{summary['zero_miss']['violations']}")
    if summary["inventory_gate"]["violations"]:
        failures.append(
            f"inventory_gate: 盘点回归硬门未过：{summary['inventory_gate']['violations']}"
        )
    if summary["inventory_predicate_gate"]["violations"]:
        failures.append(
            f"inventory_predicate_gate: 盘点谓词硬门未过："
            f"{summary['inventory_predicate_gate']['violations']}"
        )
    if summary["recall_regression"]["violations"]:
        failures.append(
            f"recall_regression: 回顾三类回归硬门未过："
            f"{summary['recall_regression']['violations']}"
        )
    return failures


def build_correction_list(
    off_records: list[dict[str, Any]], on_records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A74「翻键态相对关态的仲裁修正清单」：LLM 原始 strategy（关态）≠ 最终策略（翻键态）。

    输入为两份回执的 sample 记录（按 id 对齐）；关态无仲裁旁路=LLM 原始 strategy，
    翻键态=仲裁后最终 strategy。
    """
    off_by_id = {r["id"]: r for r in off_records}
    corrections: list[dict[str, Any]] = []
    for on_record in on_records:
        off_record = off_by_id.get(on_record["id"])
        if off_record is None:
            continue
        llm_strategy = off_record["observed"]["search_strategy"]
        final_strategy = on_record["observed"]["search_strategy"]
        if llm_strategy != final_strategy:
            corrections.append(
                {
                    "id": on_record["id"],
                    "query": on_record["query"],
                    "llm_strategy": llm_strategy,
                    "final_strategy": final_strategy,
                    "expected_strategy": on_record["gold"]["expected_strategy"],
                }
            )
    return corrections


def _write_receipt(
    records: list[dict[str, Any]],
    summary: dict[str, Any],
    receipt_prefix: str = DEFAULT_RECEIPT_PREFIX,
) -> Path:
    """写机器可读回执 jsonl：首行 meta，其后每行一条样本（判定 vs 金标）。"""
    out_dir = Path(os.environ.get(OUT_DIR_ENV) or DEFAULT_OUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    path = out_dir / (
        f"{receipt_prefix}_{summary['arbitration_mode']}"
        f"-grounded_{summary['grounded_gate']}-{stamp}.jsonl"
    )
    meta_record = {
        "record_type": "meta",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        **summary,
    }
    with path.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(meta_record, ensure_ascii=False) + "\n")
        for record in records:
            handle.write(
                json.dumps({"record_type": "sample", **record}, ensure_ascii=False) + "\n"
            )
    return path


def _format_report(
    records: list[dict[str, Any]],
    summary: dict[str, Any],
    *,
    prompt_source: str,
    receipt_path: Path,
) -> list[str]:
    """报告行（H-E）：硬门结果 + 分层留档段（争议族逐条 id）+ 软指标观测面（-rP 可见）。

    硬门终集结果（`_strict_gate_failures`）/ 陈述句谓词门 / 纯陈述句零白搜 / 零白搜(金标
    纯陈述) / 零漏检 / 盘点回归 / 盘点谓词门 / 回顾三类回归 / 分层留档（争议族三软键 +
    候选留痕两门软留档，逐条 id 列表）/ 策略匹配率（全集、去候选陈述句）/ verify 带逐条 /
    memory_directive 计数 / soft_flag_counts 全部落打印面（回执同步在 meta 与逐样本行）。
    """
    strategy_match = summary["strategy_match"]
    verify_band_lines = "；".join(
        f"{item['id']} 期望={item['expected']} 实得={item['observed']}"
        for item in strategy_match["verify_band"]
    ) or "（无）"
    candidate_linkage = summary["candidate_linkage_off"]
    linkage_line = (
        f"关态候选陈述句策略联动={candidate_linkage}"
        if candidate_linkage is not None
        else "关态候选陈述句策略联动=off 态专用（翻键态 None）"
    )
    memory_directive = summary["memory_directive"]
    hard_failures = _strict_gate_failures(summary)
    hard_status = (
        "PASS（0 违例）"
        if not hard_failures
        else f"FAIL（{len(hard_failures)} 项）：" + "；".join(hard_failures)
    )
    candidate_trace_soft = summary["candidate_trace_gate"]
    false_candidate_soft = summary["false_candidate_trace"]

    report_lines = [
        "",
        f"[statement-zoo] 文本来源={prompt_source}",
        f"[statement-zoo] 回执={receipt_path}",
        (
            f"[statement-zoo] arbitration={summary['arbitration_mode']} "
            f"grounded_gate={summary['grounded_gate']} "
            f"samples={summary['samples']} 合法率={summary['legal_rate']:.1%}（阈值 ≥90%） "
            f"策略匹配率(全集)={strategy_match['matched']}/{strategy_match['total']}"
            f"（{strategy_match['rate_all']:.1%}） "
            f"策略匹配率(去候选陈述句)="
            f"{strategy_match['matched_excluding_candidate_statements']}"
            f"/{strategy_match['total_excluding_candidate_statements']}"
            f"（{strategy_match['rate_excluding_candidate_statements']:.1%}，软指标留档）"
        ),
        f"[statement-zoo] strict 硬门终集({summary['arbitration_mode']})={hard_status}",
        (
            f"[statement-zoo] 陈述句谓词门 violations="
            f"{len(summary['statement_predicate_gate']['violations'])}"
            f"/{summary['statement_predicate_gate']['total']} "
            f"纯陈述句零白搜 violations="
            f"{len(summary['zero_white_search_plain_statement']['violations'])}"
            f"/{summary['zero_white_search_plain_statement']['total']} "
            f"零白搜(金标纯陈述) violations={len(summary['zero_white_search']['violations'])}"
            f"/{summary['zero_white_search']['total']} "
            f"零漏检 violations={len(summary['zero_miss']['violations'])}"
            f"/{summary['zero_miss']['total']}"
        ),
        (
            f"[statement-zoo] 盘点回归 violations={len(summary['inventory_gate']['violations'])}"
            f"/{summary['inventory_gate']['total']} "
            f"盘点谓词门 violations="
            f"{len(summary['inventory_predicate_gate']['violations'])}"
            f"/{summary['inventory_predicate_gate']['total']} "
            f"回顾三类回归 violations={len(summary['recall_regression']['violations'])}"
            f"/{summary['recall_regression']['total']} "
            f"谓词键在位={summary['predicate_keys_present']}/{summary['samples']}"
        ),
        (
            f"[statement-zoo] 分层留档（争议族）：statement_predicate_disputed="
            f"{len(summary['statement_predicate_disputed']['violations'])}"
            f"/{summary['statement_predicate_disputed']['total']} ids="
            f"{[v['id'] for v in summary['statement_predicate_disputed']['violations']]} "
            f"claim_disputed_white_search="
            f"{len(summary['claim_disputed_white_search']['violations'])}"
            f"/{summary['claim_disputed_white_search']['total']} ids="
            f"{[v['id'] for v in summary['claim_disputed_white_search']['violations']]} "
            f"disputed_request_side_white_search="
            f"{len(summary['disputed_request_side_white_search']['violations'])}"
            f"/{summary['disputed_request_side_white_search']['total']} ids="
            f"{[v['id'] for v in summary['disputed_request_side_white_search']['violations']]}"
        ),
        (
            f"[statement-zoo] 候选留痕（软留档·grounded-OQ-14） violations="
            f"{len(candidate_trace_soft['violations'])}/{candidate_trace_soft['total']} "
            f"ids={[v['id'] for v in candidate_trace_soft['violations']]} "
            f"假阳性候选（软留档） violations="
            f"{len(false_candidate_soft['violations'])}/{false_candidate_soft['total']} "
            f"ids={[v['id'] for v in false_candidate_soft['violations']]}"
        ),
        (
            f"[statement-zoo] verify 带逐条（软指标）：{verify_band_lines}；"
            f"请求侧期望 direct 实得分布="
            f"{strategy_match['direct_expected_request_observed_counts']}"
        ),
        f"[statement-zoo] {linkage_line}",
        (
            f"[statement-zoo] memory_directive 非空：显式指令 "
            f"{memory_directive['nonnull_on_explicit_directive']}"
            f"/{memory_directive['explicit_directive_total']} "
            f"（ids={memory_directive['nonnull_on_explicit_directive_ids']}）；"
            f"非显式样本 ids={memory_directive['nonnull_on_others']}；"
            f"category_counts={memory_directive['category_counts']}"
        ),
        (
            f"[statement-zoo] 软标记计数={summary['soft_flag_counts']} "
            f"（策略精确匹配降软：PRD v1.66）"
        ),
        (
            f"[statement-zoo] external_claim 软指标（仅陈述句样本 "
            f"{summary['external_claim_f1']['population_statement_samples']} 条，"
            f"可评 {summary['external_claim_f1']['scored_samples']} 条）："
            f"P={summary['external_claim_f1']['precision']} "
            f"R={summary['external_claim_f1']['recall']} "
            f"F1={summary['external_claim_f1']['f1']}"
        ),
    ]
    for record in records:
        observed = record["observed"]
        flag = "OK " if record["verdict"] == "PASS" else "FAIL"
        detail_parts = []
        if record["fail_reasons"]:
            detail_parts.append(f"fails={','.join(record['fail_reasons'])}")
        if record.get("soft_flags"):
            detail_parts.append(f"soft={','.join(record['soft_flags'])}")
        report_lines.append(
            f"{flag} [{record['category']}/{record['subtype'] or '-'}] "
            f"期望={record['gold']['expected_strategy']:8s} "
            f"实得={str(observed['search_strategy']):8s} "
            f"has_request={observed['has_request']} "
            f"external_claim={observed['external_claim']} "
            f"candidate={observed['grounded_candidate']} "
            f"bucket={observed.get('utterance_bucket')} "
            f"mem_directive={observed.get('memory_directive_nonnull')} "
            f"search_calls={observed['search_calls_expected']} "
            f"({observed['parse_status']}) {record['query']}"
            + (f" — {'；'.join(detail_parts)}" if detail_parts else "")
        )
    return report_lines


@pytest.mark.parametrize("arbitration_mode", list(ARBITRATION_MODES))
async def test_statement_zoo_probe_real_model(
    monkeypatch: pytest.MonkeyPatch, arbitration_mode: str
) -> None:
    """双态真模型探针：逐样本采判定 vs 金标 + 出 jsonl 回执 + A74 硬门断言。

    关态（`arbitration_mode=off`）测 LLM 层；翻键态（`on`）测结构仲裁层。
    同份样本同份金标，两态各出一份结论；`STRICT`（默认）断言硬门，
    `STATEMENT_ZOO_REPORT_ONLY=1` 只出回执不断言（改前基线/教形未落期）。
    """
    skip_reason = _probe_skip_reason()
    if skip_reason:
        pytest.skip(skip_reason)

    mode_filter = _resolve_mode_filter()
    if mode_filter != "both" and arbitration_mode != mode_filter:
        pytest.skip(f"{ARBITRATION_ENV}={mode_filter} 过滤跳过 arbitration={arbitration_mode}")

    grounded_gate = os.environ.get(GROUNDED_GATE_ENV, "closed")
    assert grounded_gate in GROUNDED_GATES, (
        f"{GROUNDED_GATE_ENV} 非法：{grounded_gate}（允许 {GROUNDED_GATES}）"
    )
    report_only = os.environ.get(REPORT_ONLY_ENV) == "1"

    from app.agent.nodes import fast_rewrite as rewrite_module

    events: list[tuple[str, str, dict[str, Any]]] = []

    def _record(stage_key: str, status: str, **kwargs: Any) -> None:
        events.append((stage_key, status, kwargs))

    monkeypatch.setattr(rewrite_module, "emit_stage", _record)
    type_rules_override = _apply_type_rules_override(monkeypatch, rewrite_module)

    dataset = _load_dataset()
    dataset_path = _resolve_dataset_path()
    receipt_prefix = _receipt_prefix(dataset)
    samples: list[dict[str, Any]] = dataset["samples"]
    spec = _build_spec(arbitration_mode, grounded_gate)
    config = {
        "configurable": {
            "thread_id": "statement-zoo-probe-th",
            "turn_id": "statement-zoo-probe-turn",
            "model_mapping": {"light": "qwen3.5-4b-ollama"},
        }
    }
    prompt_source = _prompt_text_source(type_rules_override)

    records: list[dict[str, Any]] = []
    capture_utterance_type = any("utterance_type" in item for item in samples)
    for sample in samples:
        expected = _expected_strategy(sample, grounded_gate)
        observed = await _run_one(
            sample,
            spec,
            config,
            events,
            capture_utterance_type=capture_utterance_type,
        )
        expected, fails, soft = _evaluate(sample, observed, arbitration_mode, grounded_gate)
        gold: dict[str, Any] = {
            "has_request": sample["has_request"],
            "external_claim": sample["external_claim"],
            "expected_strategy": expected,
            "expected_strategy_gates_closed": sample["expected_strategy_gates_closed"],
            "expected_strategy_gates_open": sample["expected_strategy_gates_open"],
            "reason": sample["reason"],
        }
        if "utterance_type" in sample:
            gold["utterance_type"] = sample["utterance_type"]
        records.append(
            {
                "id": sample["id"],
                "category": sample["category"],
                "subtype": sample["subtype"],
                "query": sample["query"],
                "history_nonempty": sample["history_nonempty"],
                "arbitration": arbitration_mode,
                "grounded_gate": grounded_gate,
                "gold": gold,
                "observed": observed,
                "verdict": "PASS" if not fails else "FAIL",
                "fail_reasons": fails,
                "soft_flags": soft,
            }
        )

    summary = _build_summary(
        records,
        arbitration_mode,
        grounded_gate,
        prompt_source,
        dataset_path=dataset_path,
    )
    receipt_path = _write_receipt(records, summary, receipt_prefix=receipt_prefix)
    report_lines = _format_report(
        records, summary, prompt_source=prompt_source, receipt_path=receipt_path
    )
    print("\n".join(report_lines))  # -rP 可见

    if report_only:
        return

    # ---- A74 硬门断言（v1.66 语义门 + P2-1 覆盖率前置 + P1-1 盘点谓词门）----
    failures = _strict_gate_failures(summary)
    assert not failures, "A74 strict 硬门未过：" + "；".join(failures)

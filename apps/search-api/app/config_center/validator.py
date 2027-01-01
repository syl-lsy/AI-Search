"""资产校验层：五 dataId 的 pydantic 结构校验 + 密钥字面量嗅探。

结构、字段范围与初值依据 docs/contract/nacos-config.md §1~§5（键位即契约）；逐条校验
规则见 §3 校验规则段与 §2 安全条款，每个模型/校验器 docstring 标注契约出处。

v1.33 决策模型键组（Decision Model 工单批次 2，ADR-016）：`fast.decision.*` 标量键组
白名单定向扩容（home.suggest_pool 非模板先例）+ questions_json 方言硬校验 + shadow
严格布尔——详见下方 DECISION_* 常量区注。

安全口径：
- 密钥嗅探：值中出现疑似密钥形态（`^(sk-|tvly-|fc-|as_sk-)`，§2）或敏感字段名
  （key/secret/token/password）携带非 env 名的值 → 整版拒收（ADR-005：密钥绝不入 Nacos）；
- 违规描述只含 JSON 路径，绝不含值本身——校验错误会进 ERROR 日志，值泄露即缺陷。

容错口径：
- pydantic 模型对未知键宽容（extra="allow"）——契约「新增节点提示词新增键，不改结构」；
  已知键的类型/范围错误拒收，未知键不拒收（热更兼容优先）。
"""
import json
import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.config_center.defaults import DATA_IDS


class AssetValidationError(ValueError):
    """资产校验失败：violations 为违规定位（JSON 路径），绝不含值本身。"""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__("；".join(violations))


# ---- 密钥嗅探（§2 ADR-005 安全条款）----

SECRET_PREFIX_RE = re.compile(r"^(sk-|tvly-|fc-|as_sk-)")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
SENSITIVE_FIELD_RE = re.compile(r"key|secret|token|password", re.IGNORECASE)
#: 小写标识符形态（travel intake 字段注册表 key 豁免判据——非 env 名〔env 须大写
#: 开头〕、不含连字符〔sk-/tvly-/fc-/as_sk- 密钥前缀均含连字符不可匹配〕）
_LOWERCASE_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
#: 嗅探豁免窄域（契约 §3 v1.77 裁决面）：`travel.intake.fields` 条目成员名 `key` 为
#: 字段注册表契约钉定形态（「逐项 `key` 非空且唯一」——nacos-config.md §3），与 §2
#: 「节内键名严禁含 key/secret/token/password」的节级键名纪律分属两层；仅豁免该
#: 路径下**值为小写标识符形态**的 key 成员（密钥前缀值仍被前缀规则兜住、其他字段名
#: password/secret/token 一律不豁免）。
_SNIFF_EXEMPT_KEY_PATH_PREFIX = "travel.intake.fields["


def sniff_secret_violations(payload: Any) -> list[str]:
    """递归嗅探整份配置：违规返回定位路径列表（如 servers.tavily.auth），无值泄露。

    两条规则：
    1. 任何字符串值以疑似密钥前缀开头（sk-/tvly-/fc-/as_sk-）→ 违规；
    2. 字段名含 key/secret/token/password 且值为字符串 → 值必须为空或 env 变量名
       形态（UPPER_SNAKE）——mcp 条目的指针语义（§2「值只能是指针」）由此统一兜住。
       **窄域豁免（§3 v1.77 契约裁决面）**：`travel.intake.fields[*].key`（字段注册表
       条目成员，契约钉定名 `key`）值为小写标识符形态时豁免规则 2——注册表键名为
       标识符语义非指针语义；密钥前缀规则与豁免外路径行为零变化。
    """
    violations: list[str] = []

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                field_path = f"{path}.{key}" if path else str(key)
                if (
                    isinstance(key, str)
                    and SENSITIVE_FIELD_RE.search(key)
                    and isinstance(value, str)
                    and value
                    and not ENV_NAME_RE.fullmatch(value)
                    and not (
                        path.startswith(_SNIFF_EXEMPT_KEY_PATH_PREFIX)
                        and key == "key"
                        and _LOWERCASE_IDENTIFIER_RE.fullmatch(value)
                    )
                ):
                    violations.append(f"{field_path}：敏感字段名携带非 env 名值")
                _walk(value, field_path)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                _walk(item, f"{path}[{index}]")
        elif isinstance(node, str):
            if SECRET_PREFIX_RE.match(node):
                violations.append(f"{path}：疑似密钥字面量")

    _walk(payload, "")
    return violations


# ---- 顶层信封（契约 §0：每个 dataId 顶层必带）----


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: int = Field(ge=1)
    updated_at: str = Field(min_length=1)
    note: str = ""


# ---- §1 prompts ----

#: fast.synthesis 四段变体行前缀（v1.20 三条 + v1.27「- 回顾整理路径」——行级切分锚点，
#: 任一缺失拒收）
SYNTHESIS_VARIANT_PREFIXES: tuple[str, ...] = (
    "- 常规路径",
    "- 最小检索路径",
    "- 免检索直答路径",
    "- 回顾整理路径",
)

#: 【v1.33 退役】fast.rewrite 输出 schema 串枚举 token 硬校验（v1.20/v1.27
#: `"search_strategy":"direct|verify|web|recall"` + `|navigational|other"`）——
#: 减面后 fast.rewrite 不再承载分类 schema（判据唯一事实源 = fast.decision.questions_json），
#: 防漂移载体同步迁移：questions_json 的 search_strategy choice options 缺策略枚举值
#: → decision_prompts_warnings 软告警（枚举内容热更迭代频繁，告警不拒收）。

#: fast.synthesis 必须保留的历史注入占位符（v1.27 / security P3③）：缺失则 recall 轮
#: 静默丢历史注入（`render_prompt` 无该变量时不报错，历史块被无提示弃用）——拒收。
SYNTHESIS_REQUIRED_PLACEHOLDERS: tuple[str, ...] = ("{{history_block}}",)

#: fast.synthesis「引用忠实」grounding 段行锚点（忠实度提分批，2026-12-23——源外内容
#: 引用纪律整段：有源必引 + 源外禁借号 + 明示语态/无引用陈述两个合法出口）。
#: **在场校验（告警级，非安全护栏，CR-2 修订）**：只校验行首锚点，最终文案不进
#: 校验；缺失经 synthesis_grounding_warnings 告警不拒收——硬拒会使旧版模板热更
#: 回退被拒（回退门失效）且代码先行部署时静默回落 L4。
SYNTHESIS_GROUNDING_LINE_PREFIX: str = "引用忠实（"

#: common.safety_reply 段行的类别 → 前缀映射（B13 输入安全工单——行级类别段锚点；
#: v1.31 三类别：danger/profanity/privacy）。**唯一事实源**：validator 据此做前缀
#: 齐备硬校验（缺段拒收、键缺失不拒收回落内置默认），safety.reply 直接 import 同一
#: 映射取段切分——两处不再各自按序号取段（避免位置耦合）。
SAFETY_REPLY_CATEGORY_PREFIXES: dict[str, str] = {
    "danger": "- 危险请求回复段：",
    "profanity": "- 辱骂回复段：",
    "privacy": "- 隐私请求回复段：",
    # v1.32（B14 增量 B）：涉政话题段（中性引导式框架句；politics 一律 reject 直答）
    "politics": "- 涉政话题回复段：",
}

#: 前缀有序元组（校验与测试遍历用；顺序即契约段序，生成自上面的映射）
SAFETY_REPLY_LINE_PREFIXES: tuple[str, ...] = tuple(
    SAFETY_REPLY_CATEGORY_PREFIXES.values()
)

#: fast.rewrite / deep.planner 输出 schema 须含的 safety 字段 token（B13——精确形态
#: 防散文绕过，带引号纪律；软校验见 safety_token_warnings：告警不拒收。v1.31 枚举扩
#: 四值 +privacy；**v1.32 五值 +politics**）。
SAFETY_FIELD_TOKEN = '"safety":"none|danger|profanity|privacy|politics"'

#: safety token 软校验覆盖的两键（B13——rewrite 与 planner 同构产出 safety 初判）
SAFETY_TOKEN_PROMPT_KEYS: tuple[str, ...] = ("fast.rewrite", "deep.planner")


# ---- §1 v1.33 决策模型键组（fast.decision.*——prompts dataId 内非模板标量值，----
# ---- home.suggest_pool 非模板先例的定向扩容；nacos-config.md §1 v1.33）        ----

#: SystemOne questions 题面载体键（纯 JSON 无占位符；消费方 decision_client）
DECISION_QUESTIONS_KEY = "fast.decision.questions_json"
DECISION_CONFIDENCE_FLOOR_KEY = "fast.decision.confidence_floor"
DECISION_TIMEOUT_MS_KEY = "fast.decision.timeout_ms"
DECISION_SHADOW_KEY = "fast.decision.shadow"
#: v1.53 分歧样本采集开关（严格布尔缺省 false；与 shadow 解耦——shadow=观测、
#: shadow_collect=留存，nacos-config §1 v1.53）
DECISION_SHADOW_COLLECT_KEY = "fast.decision.shadow_collect"

#: 标量键组（类型越界拒收该 dataId——validator 白名单扩容的类型闸面）
DECISION_SCALAR_KEYS: tuple[str, ...] = (
    DECISION_CONFIDENCE_FLOOR_KEY,
    DECISION_TIMEOUT_MS_KEY,
    DECISION_SHADOW_KEY,
    DECISION_SHADOW_COLLECT_KEY,
)

#: SystemOne 方言题型枚举（R19 探针实证——litellm box 等方言上游 400 拒收）
DECISION_QUESTION_TYPES: tuple[str, ...] = ("noul", "choice", "score")

#: v1.82 utterance_type choice 题 options 四值（REQ-080 谓词承载形态修订）——
#: 软校验防漂移检查用；与 agent 层 UtteranceType Literal 的 parity 由单测锁死
#: （validator 本体不反向 import agent 层）。
DECISION_UTTERANCE_TYPE_OPTIONS: tuple[str, ...] = (
    "question",
    "request",
    "statement",
    "statement_claim",
)

#: 约定题键（decision_client 按题键取结果；软校验齐备性）。v1.82（REQ-080
#: Phase 1 谓词承载形态修订）软校验集 +`utterance_type`（单枚举 choice 题——
#: 缺失告警不拒收，decision 侧保守缺省 question→派生有请求/无外部断言）。
DECISION_CONTRACT_QUESTION_KEYS: tuple[str, ...] = (
    "query_type",
    "search_strategy",
    "answerable",
    "safety_shadow",
    "utterance_type",
)

#: 标量键边界（与 decision_client 代码侧守卫同口径）
_DECISION_CONFIDENCE_BOUNDS = (0.0, 1.0)  # 0 < 值 ≤ 1
_DECISION_TIMEOUT_MS_BOUNDS = (100, 10000)  # 含端点


def decision_questions_violations(value: Any) -> list[str]:
    """questions_json 方言硬校验（R19 探针 §四/§七——违规发上去必 400，坏配置不上线
    沿 ADR-005 语义）：违规返回定位列表（不含值本身）；合法返回空表。

    三条硬规则：题对象 `type` ∈ {noul, choice, score}（litellm box 方言被 400 拒收）；
    `choice` 的 criteria 必须是对象（选项→判据），缺失同拒；`score` 的 criteria 必须
    是数组（锚点按序成 legend）。
    """
    try:
        questions = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return [f"{DECISION_QUESTIONS_KEY}：须为合法 JSON 字符串"]
    if not isinstance(questions, dict) or not questions:
        return [f"{DECISION_QUESTIONS_KEY}：须为非空 JSON 对象"]
    violations: list[str] = []
    for question_key, question in questions.items():
        path = f"{DECISION_QUESTIONS_KEY}.{question_key}"
        if not isinstance(question, dict):
            violations.append(f"{path}：题对象须为 JSON 对象")
            continue
        question_type = question.get("type")
        if question_type not in DECISION_QUESTION_TYPES:
            violations.append(
                f"{path}：type 须 ∈ {list(DECISION_QUESTION_TYPES)}"
                "（litellm box 方言上游 400 拒收）"
            )
            continue
        criteria = question.get("criteria")
        if question_type == "choice" and not isinstance(criteria, dict):
            violations.append(f"{path}：choice 的 criteria 须为对象（选项→判据，上游 400 拒收）")
        elif question_type == "score" and not isinstance(criteria, list):
            violations.append(f"{path}：score 的 criteria 须为数组（锚点按序成 legend，上游 400 拒收）")
    return violations


def decision_prompts_warnings(prompts_section: Mapping[str, Any]) -> list[str]:
    """约定题键齐备与 query_type other 兜底软校验（§1 v1.33，v1.82 软校验集
    +`utterance_type`——**告警不拒收**；utterance_type options 缺四值任一→
    同款防漂移软告警）。

    沿 safety_token_warnings 先例：返回告警文案列表（空 = 无告警），调用方
    （PromptsPayload 校验钩子）逐条落 ConfigLog WARNING。键缺失不告警（运行面
    decision_client 回落内置默认并告警——validator 侧对旧 payload 零噪音）。

    other 兜底建议仅 query_type 题（判据回滚 v0 2026-11-19 澄清：契约 §1 v1.33
    原文中 search_strategy/safety_shadow 选项为原值无 other——一刀切规则会对契约
    原文自身误报；策略拿不准回落 web 在代码侧保守缺省）。
    """
    warnings: list[str] = []
    raw = prompts_section.get(DECISION_QUESTIONS_KEY)
    if not isinstance(raw, str):
        return warnings
    try:
        questions = json.loads(raw)
    except ValueError:
        return warnings  # 非法 JSON 由硬校验拒收，软校验不重复报
    if not isinstance(questions, dict):
        return warnings
    missing = [
        key for key in DECISION_CONTRACT_QUESTION_KEYS if key not in questions
    ]
    if missing:
        warnings.append(
            f"{DECISION_QUESTIONS_KEY}：缺约定题键 {missing}"
            "（软校验不拒收——decision 侧该题回落保守缺省）"
        )
    # v1.20/v1.27 防漂移检查的迁移载体：search_strategy choice options 须含四值策略枚举
    # （缺值 → decision 永不产出该策略 → 全量轮回落 web 的 R17 漂移面）——软告警不拒收
    # （options 与判据同属热更迭代面，硬拒会挡运营迭代）。
    strategy_question = questions.get("search_strategy")
    if isinstance(strategy_question, dict) and strategy_question.get("type") == "choice":
        options = strategy_question.get("options")
        options_set = set(options) if isinstance(options, list) else set()
        absent = [value for value in ("direct", "recall", "verify", "web") if value not in options_set]
        if absent:
            warnings.append(
                f"{DECISION_QUESTIONS_KEY}.search_strategy：options 缺策略枚举值 {absent}"
                "（v1.20/v1.27 防漂移检查迁移载体——软校验不拒收，缺值策略永不产出）"
            )
    # v1.82（REQ-080 谓词承载形态修订）：utterance_type choice options 须含四值
    # （缺值类目永不产出→谓词派生面漂移）——沿 search_strategy options 防漂移检查同款
    # 软告警不拒收。
    utterance_question = questions.get("utterance_type")
    if isinstance(utterance_question, dict) and utterance_question.get("type") == "choice":
        options = utterance_question.get("options")
        options_set = set(options) if isinstance(options, list) else set()
        absent = [
            value
            for value in DECISION_UTTERANCE_TYPE_OPTIONS
            if value not in options_set
        ]
        if absent:
            warnings.append(
                f"{DECISION_QUESTIONS_KEY}.utterance_type：options 缺枚举值 {absent}"
                "（v1.82 谓词承载形态防漂移检查——软校验不拒收，缺值类目永不产出）"
            )
    # other 兜底建议仅 query_type 题（v1.33 原文形态——search_strategy/safety_shadow
    # 选项为契约原值不含 other，一刀切会对契约原文自身误报）
    query_type_question = questions.get("query_type")
    if isinstance(query_type_question, dict) and query_type_question.get("type") == "choice":
        options = query_type_question.get("options")
        if isinstance(options, list) and "other" not in options:
            warnings.append(
                f"{DECISION_QUESTIONS_KEY}.query_type：choice 建议含 other 兜底选项"
                "（百炼官方建议；软校验不拒收）"
            )
    return warnings


def _check_decision_scalar(key: str, value: Any) -> None:
    """标量键类型/范围闸（越界 raise ValueError → 整版拒收）。

    - confidence_floor：数值（布尔拒收）且 0 < 值 ≤ 1；
    - timeout_ms：整数（布尔拒收）且 100 ≤ 值 ≤ 10000；
    - shadow / shadow_collect：严格布尔（SafetySpec.enabled 同款——字符串/数字形态
      拒收，kill switch 防 "false" 形态漂移）。
    """
    if key in (DECISION_SHADOW_KEY, DECISION_SHADOW_COLLECT_KEY):
        if not isinstance(value, bool):
            field = "shadow" if key == DECISION_SHADOW_KEY else "shadow_collect"
            raise ValueError(f"{key}：{field} 须为布尔（JSON true/false，字符串/数字形态拒收）")
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key}：须为数值（布尔/字符串形态拒收）")
    if key == DECISION_CONFIDENCE_FLOOR_KEY:
        low, high = _DECISION_CONFIDENCE_BOUNDS
        if not (low < float(value) <= high):
            raise ValueError(f"{key}：须满足 0 < 值 ≤ 1")
        return
    low, high = _DECISION_TIMEOUT_MS_BOUNDS
    if not float(value).is_integer() or not (low <= float(value) <= high):
        raise ValueError(f"{key}：须为整数且 {low} ≤ 值 ≤ {high}")


def safety_token_warnings(prompts_section: Mapping[str, Any]) -> list[str]:
    """fast.rewrite / deep.planner 的 safety 字段 token 软校验（B13；**告警不拒收**）。

    沿 retry.connection 五键软校验先例：返回告警文案列表（空 = 无告警），调用方
    （PromptsPayload 校验钩子）逐条落 ConfigLog WARNING。不拒收的理由：旧提示词若被
    硬拒，生产环境会整版回落 L4 内置默认——运行态提示词被静默替换成内置版本（提示词
    漂移陷阱）；safety 判定缺失时运行层按 fail-open 兜底为 none。
    """
    warnings: list[str] = []
    for key in SAFETY_TOKEN_PROMPT_KEYS:
        value = prompts_section.get(key)
        if isinstance(value, str) and SAFETY_FIELD_TOKEN not in value:
            warnings.append(
                f"{key}：输出 schema 缺 safety 字段 token {SAFETY_FIELD_TOKEN}"
                "（B13 输入安全增量；软校验不拒收，safety 判定缺失按 none 兜底）"
            )
    return warnings


def synthesis_grounding_warnings(prompts_section: Mapping[str, Any]) -> list[str]:
    """§1 忠实度提分批（CR-2 修订）：fast.synthesis「引用忠实」段**在场软校验——
    告警不拒收，非安全护栏**。

    硬拒收的两个失效面（CR-2 P1）：①回退门失效——单键热更回退到无锚点旧版被整版
    拒收；②代码先行部署时运行态旧 prompts 触发 AssetValidationError → L1 监听端
    保留旧版失败、静默回落 L4 内置默认（提示词漂移陷阱）。故沿 B13 safety token
    软校验先例只告警：缺锚点 = 源外内容引用纪律整段失效（faithfulness 假阳性回升
    风险），运维侧凭 WARNING 观测决定是否补发热更版；只校验行首锚点，最终文案
    不进校验。
    """
    warnings: list[str] = []
    value = prompts_section.get("fast.synthesis")
    if isinstance(value, str) and not any(
        line.startswith(SYNTHESIS_GROUNDING_LINE_PREFIX) for line in value.splitlines()
    ):
        warnings.append(
            f"fast.synthesis：缺引用忠实段行锚点 {SYNTHESIS_GROUNDING_LINE_PREFIX}"
            "（grounding 约束段缺失——源外引用纪律整段失效；软校验不拒收，"
            "支持旧版模板回退与代码先行部署）"
        )
    return warnings


class PromptsPayload(_Envelope):
    """提示词模板：键位即契约（{graph}.{node} / memory.* / home.* / common.*）。

    值为 Jinja2 子集模板字符串；home.suggest_pool 为运营内容数组（§1 v1.11）。
    键缺失不拒收（§1「Nacos 键缺失时回落默认」），键集不锁定（新增键不改结构）。

    v1.20 结构性校验（检索策略增量防热更漂移，§3 校验规则）：键存在即校验——
    ① `fast.rewrite` 模板值的输出 schema 串须含 `search_strategy`（缺则模型按旧契约
    产出，direct/recall 边永不触发）；② `fast.synthesis` 模板值须含四段行前缀（行级
    变体切分的锚点，任一缺失 synthesis 会渲染出错的变体合体）。

    v1.27 扩容（recall 回顾分支 + navigational 题型）：① `fast.rewrite` 枚举串须含
    四值策略串（`"search_strategy":"direct|verify|web|recall"`）与 navigational 尾段
    （`|navigational|other"`）——**精确形态，散文提及不算**（security P3②）；
    ② 四段行前缀校验 +「- 回顾整理路径」；③ `{{history_block}}` 占位符必在
    （缺失则 recall 轮静默丢历史注入——security P3③）。

    B13 增量（输入安全）：① `common.safety_reply` 三段行前缀齐备硬校验（缺段拒收，
    SAFETY_REPLY_LINE_PREFIXES）；② fast.rewrite / deep.planner 的 safety 字段 token
    软校验（safety_token_warnings——**告警不拒收**，防旧提示词被硬拒后生产回落 L4
    内置默认造成提示词漂移的部署陷阱）。

    忠实度提分批增量（grounding 段在场校验——**告警级，非安全护栏**，CR-2 修订）：
    `fast.synthesis` 缺「引用忠实（」行锚点（SYNTHESIS_GROUNDING_LINE_PREFIX）时经
    synthesis_grounding_warnings 记告警不拒收——硬拒会令旧版模板热更回退被拒（回退门
    失效）、且代码先行部署时运行态旧 prompts 静默回落 L4（提示词漂移陷阱）；沿 B13
    safety token 软校验先例，告警接 ConfigLog WARNING 通道，最终文案不进校验。
    """

    model_config = ConfigDict(extra="allow")
    prompts: dict[str, Any]

    @field_validator("prompts")
    @classmethod
    def _check_prompt_values(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key, item in value.items():
            if key == "home.suggest_pool":
                if not isinstance(item, list) or not all(isinstance(s, str) for s in item):
                    raise ValueError("home.suggest_pool 必须为字符串数组")
                if len(item) > 8:
                    raise ValueError("home.suggest_pool 长度上限 8")
                for entry in item:
                    if not entry:
                        raise ValueError("home.suggest_pool 条目不得为空串")
                    if len(entry) > 200:
                        raise ValueError("home.suggest_pool 单条 ≤200 字符")
                continue
            if key == DECISION_QUESTIONS_KEY:
                # §1 v1.33：题面载体 = JSON 字符串，逐题过方言硬校验（违规拒收——发上去必 400）
                if not isinstance(item, str):
                    raise ValueError(f"{key}：题面载体必须是 JSON 字符串")
                violations = decision_questions_violations(item)
                if violations:
                    raise ValueError("；".join(violations))
                continue
            if key in DECISION_SCALAR_KEYS:
                _check_decision_scalar(key, item)
                continue
            if not isinstance(item, str):
                raise ValueError(f"{key}：模板值必须是字符串")

        # 【v1.33 退役】§3 v1.20 条 1 + v1.27 扩容的 fast.rewrite schema 枚举串硬校验：
        # 减面后 fast.rewrite 不再承载分类 schema（判据唯一事实源 = fast.decision.
        # questions_json，方言硬校验见 decision_questions_violations；策略枚举防漂移
        # 软告警见 decision_prompts_warnings）——slim 形态合法通过，旧全量形态亦容忍
        # （发布过渡窗：Nacos 旧值 + 新代码，判据双份冗余无害）。
        # §3 v1.20 条 2 + v1.27 扩容：fast.synthesis 须含四段行前缀与 history_block 占位符
        synthesis = value.get("fast.synthesis")
        if isinstance(synthesis, str):
            lines = synthesis.splitlines()
            for prefix in SYNTHESIS_VARIANT_PREFIXES:
                if not any(line.startswith(prefix) for line in lines):
                    raise ValueError(
                        f"fast.synthesis：缺变体行前缀 {prefix}（v1.27 四段模板）"
                    )
            # security P3③：缺占位符时 recall 轮静默丢历史注入（render 不报错）——拒收
            for placeholder in SYNTHESIS_REQUIRED_PLACEHOLDERS:
                if placeholder not in synthesis:
                    raise ValueError(
                        f"fast.synthesis：缺历史注入占位符 {placeholder}"
                        "（v1.27 recall 变体契约）"
                    )
        # §1 B13：common.safety_reply 三段行前缀齐备（拒答话术行级类别段锚点，沿
        # fast.synthesis 变体前缀先例——缺段拒收）；键缺失不拒收（回落内置默认）。
        safety_reply = value.get("common.safety_reply")
        if isinstance(safety_reply, str):
            lines = safety_reply.splitlines()
            for prefix in SAFETY_REPLY_LINE_PREFIXES:
                if not any(line.startswith(prefix) for line in lines):
                    raise ValueError(
                        f"common.safety_reply：缺行前缀 {prefix}（B13 拒答话术三段模板）"
                    )
        return value

    @model_validator(mode="after")
    def _warn_missing_safety_token(self) -> "PromptsPayload":
        """§1 B13：fast.rewrite / deep.planner 的 safety 字段 token 软校验
        （safety_token_warnings——告警不拒收；接既有 ConfigLog WARNING 通道）。"""
        from app.core.logger import ConfigLog  # 局部导入：校验层不拖重启动链

        for message in safety_token_warnings(self.prompts):
            ConfigLog(message=message, data_id="ai_search.agent.prompts.json").warning()
        return self

    @model_validator(mode="after")
    def _warn_missing_grounding_anchor(self) -> "PromptsPayload":
        """忠实度提分批（CR-2 修订）：fast.synthesis「引用忠实」段在场软校验
        （synthesis_grounding_warnings——告警不拒收，非安全护栏，理由见该函数）。"""
        from app.core.logger import ConfigLog  # 局部导入：校验层不拖重启动链

        for message in synthesis_grounding_warnings(self.prompts):
            ConfigLog(message=message, data_id="ai_search.agent.prompts.json").warning()
        return self

    @model_validator(mode="after")
    def _warn_decision_prompts(self) -> "PromptsPayload":
        """§1 v1.33：fast.decision.questions_json 约定题键齐备与 query_type other
        兜底软校验（decision_prompts_warnings——告警不拒收；键缺失零告警，运行面回落
        内置默认；v1.82 软校验集 +`utterance_type` 含选项四值防漂移软告警）。"""
        from app.core.logger import ConfigLog  # 局部导入：校验层不拖重启动链

        for message in decision_prompts_warnings(self.prompts):
            ConfigLog(message=message, data_id="ai_search.agent.prompts.json").warning()
        return self


# ---- §2 mcp ----

McpRole = Literal[
    "primary_search",
    "chinese_search",
    "fallback_search",
    "fallback_search_secondary",  # §2 v1.18：anysearch 降为搜索备位链次级（searxng 链首）
    "url_reader",
    "url_reader_backup",
    # §2 v1.77 travel 四通道三 role（批次 3 工具层三源同步落地——先同步 validator 再发
    # mcp.json，顺序颠倒则客户端校验拒收整份配置，nacos-config.md §2 发布次序钉字）：
    "travel_booking",  # fliggy（飞猪AI CLI wrapper）
    "travel_geo",  # amap（高德地图 MCP Streamable HTTP）
    "travel_weather",  # qweather（和风天气 REST）
]
McpTransport = Literal["http", "sse", "stdio", "rest"]  # §2 v1.77：+rest（plain REST API 非 MCP——qweather 适配器形态）


class McpCircuit(BaseModel):
    """熔断参数（§2 circuit 节）。"""

    model_config = ConfigDict(extra="allow")
    failure_threshold: int = Field(ge=1)
    cooldown_s: int = Field(ge=1)


class McpServerEntry(BaseModel):
    """MCP 条目：值只能是指针（*_env 指向 .env 变量名，§2）。

    transport 形态校验（v1.8 三枚举，v1.77 travel 批次 +`rest`）：http/sse/rest →
    url_env 必填；stdio → command_env 必填；其余指针字段允许留空。所有非空指针值
    必须是 .env 变量名形态。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool
    role: McpRole
    transport: McpTransport
    url_env: str = ""
    command_env: str = ""
    args_env: str = ""
    auth: str = ""
    timeout_s: int = Field(ge=1)
    circuit: McpCircuit

    @model_validator(mode="after")
    def _check_pointer_by_transport(self) -> "McpServerEntry":
        pointer_by_transport = {
            "http": "url_env",
            "sse": "url_env",
            "stdio": "command_env",
            "rest": "url_env",  # §2 v1.77：rest=plain REST API 形态，端点指针同 url_env 渠道
        }
        required = pointer_by_transport[self.transport]
        if not getattr(self, required):
            raise ValueError(f"{self.transport} 传输形态要求 {required} 指针必填")
        for pointer in (self.url_env, self.command_env, self.args_env, self.auth):
            if pointer and not ENV_NAME_RE.fullmatch(pointer):
                raise ValueError("指针字段必须是 .env 变量名形态")
        return self


class McpPayload(_Envelope):
    """MCP 清单：servers 字典键为源名（tavily/bocha/…，新增源不改结构）。"""

    model_config = ConfigDict(extra="allow")
    servers: dict[str, McpServerEntry]


# ---- §3 spec ----

QUERY_TYPES = (
    "factoid",
    "list",
    "comparison",
    "multi_facet",
    "temporal",
    "how_to",
    "navigational",  # §3 v1.27：导航查询第八类（fast.rewrite 输出；deep.planner 判 factoid）
    "other",
)


class TypeQueryPair(BaseModel):
    """类型→query 数区间（§3：1≤min≤max≤4；契约值为 [min, max] 二元数组）。"""

    min_count: int = Field(ge=1, le=4)
    max_count: int = Field(ge=1, le=4)

    @model_validator(mode="before")
    @classmethod
    def _accept_pair_array(cls, value: Any) -> Any:
        """契约形态 [min, max] 数组 → 内部 min_count/max_count 字段。"""
        if isinstance(value, (list, tuple)) and len(value) == 2:
            return {"min_count": value[0], "max_count": value[1]}
        return value

    @model_validator(mode="after")
    def _check_order(self) -> "TypeQueryPair":
        if self.min_count > self.max_count:
            raise ValueError("type_query_map 区间要求 min ≤ max")
        return self


class RetrySpec(BaseModel):
    """§3 v1.3：initial_interval_s × backoff_factor + jitter 退避写法。

    v1.24 起嵌套 `connection` 节由 `connection_retry_warnings` 软校验（extra="allow"
    收下原样，非法不拒收——运行期整节回落主节，灰度安全）。
    """

    model_config = ConfigDict(extra="allow")
    max_attempts: int = Field(ge=1, le=5)  # 上界 le=5（与 fast/deep 缺省 3 对齐——残余 #12/本工单）
    initial_interval_s: float = Field(gt=0)
    backoff_factor: float = Field(ge=1)
    jitter: bool = True


#: 连接类长窗重试节五键（§3 v1.24，nacos-config.md）
CONNECTION_RETRY_KEYS: tuple[str, ...] = (
    "max_attempts",
    "initial_interval_s",
    "backoff_factor",
    "max_interval_s",
    "total_window_s",
)
#: 联动约束软校验的固定量（决策 4 预算推导：前置预估 10s + 单次成功调用 8s）
CONNECTION_RETRY_PREFIX_S = 10.0
CONNECTION_RETRY_SINGLE_CALL_S = 8.0


def _connection_key_valid(key: str, value: Any) -> bool:
    """单键边界（§3 v1.24）：max_attempts 为 ≥1 整数、backoff_factor ≥1、其余三键 >0。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if key == "max_attempts":
        return float(value).is_integer() and value >= 1
    if key == "backoff_factor":
        return value >= 1
    return value > 0


def connection_retry_warnings(fast_section: Mapping[str, Any]) -> list[str]:
    """`retry.connection` 节软校验（B11 P1a；**告警不拒收**——灰度安全）。

    返回告警文案列表（空 = 无告警）；调用方（FastSpec 校验钩子）逐条落 ConfigLog
    WARNING。四类告警：
    ① 节点形态非法（非对象）→ 运行期整节回落 retry 主节；
    ② 任一键缺失/类型或越界非法 → 同上（整节回落，不做半新半旧混合）；
    ③ 联动约束 `前置预估 10s + total_window_s + 单次成功调用 8s > turn_timeout_s`
       → 提示同步评估 turn_timeout_s（用户裁决「总窗 ~30s」量级意图由
       total_window_s 承载，放宽时须复核预算）；
    ④【v1.32（B14 增量 A）】**`total_window_s < fast.llm_timeout_s` → 重试总窗小于
       单调用包络**（trace 89043f23 事故形态：窗 20 < 包络 30 → 包络超时类失败后首个
       重试决策点即被窗闸饿死，max_attempts=5 名实不符仅 2 次物理尝试）；建议对齐
       `total_window_s ≥ llm_timeout_s`。**软校验不拒收**（运行值可单键热更在线调窗）。
    """
    retry = fast_section.get("retry")
    if not isinstance(retry, Mapping):
        return []
    node = retry.get("connection")
    if node is None:
        return []  # 节缺失 = 现状行为（零告警零拒收）
    if not isinstance(node, Mapping):
        return ["retry.connection：节点形态非法（非对象）——运行期整节回落 retry 主节"]
    warnings: list[str] = []
    invalid = [
        key
        for key in CONNECTION_RETRY_KEYS
        if key not in node or not _connection_key_valid(key, node.get(key))
    ]
    if invalid:
        warnings.append(
            f"retry.connection：键非法 {invalid}——运行期整节回落 retry 主节（=现状行为）"
        )
        return warnings  # 键层面校验失败时联动约束无意义
    total_window = node.get("total_window_s")
    turn_timeout = fast_section.get("turn_timeout_s")
    if isinstance(total_window, (int, float)) and isinstance(turn_timeout, (int, float)):
        required = (
            CONNECTION_RETRY_PREFIX_S
            + float(total_window)
            + CONNECTION_RETRY_SINGLE_CALL_S
        )
        if required > float(turn_timeout):
            warnings.append(
                "retry.connection：联动约束告警（软校验不拒收）——"
                f"前置预估 {CONNECTION_RETRY_PREFIX_S:g}s + total_window_s "
                f"{float(total_window):g}s + 单次成功调用 "
                f"{CONNECTION_RETRY_SINGLE_CALL_S:g}s = {required:g}s > "
                f"fast.turn_timeout_s {float(turn_timeout):g}s；"
                "建议同步评估 turn_timeout_s"
            )
    # ④ v1.32（B14 增量 A）：窗-包络对齐——窗小于单调用包络时包络超时类失败的首个
    # 重试决策点即被窗闸饿死（trace 89043f23：窗 20 < 包络 30 仅 2 次物理尝试）。
    llm_timeout = fast_section.get("llm_timeout_s")
    if isinstance(total_window, (int, float)) and isinstance(llm_timeout, (int, float)):
        if float(total_window) < float(llm_timeout):
            warnings.append(
                "retry.connection：窗-包络对齐告警（软校验不拒收）——"
                f"total_window_s {float(total_window):g}s < fast.llm_timeout_s "
                f"{float(llm_timeout):g}s；包络超时类失败后首个重试决策点即被窗闸"
                "放弃（max_attempts 名实不符），建议对齐 total_window_s ≥ llm_timeout_s"
            )
    return warnings


class FastSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    type_query_map: dict[
        Literal[
            "factoid",
            "list",
            "comparison",
            "multi_facet",
            "temporal",
            "how_to",
            "navigational",
            "other",
        ],
        TypeQueryPair,
    ]
    fuse_top_n: int = Field(ge=1)
    max_answer_chars: int = Field(gt=0)  # §3 v1.14：正整数（3000 为硬上限兜底值）
    llm_timeout_s: int = Field(gt=0)
    tool_timeout_s: int = Field(gt=0)
    turn_timeout_s: int = Field(gt=0)
    #: §3 v1.32（B14 增量 C）/ v1.58（B23）：模式级思考档位——**键缺失合法**
    #: （默认值承载裁决值 fast=low〔v1.58 种子翻值〕/ deep=on），非法值拒收。
    #: fast 枚举 v1.58 扩 `low`（三腿低深度思考）；deep 不扩（见 DeepSpec）。
    thinking: Literal["on", "off", "low"] = "low"
    #: §3 v1.81（REQ-080 Phase 1/ADR-027）：检索策略谓词仲裁开关——严格布尔，
    #: 缺省 False=仲裁旁路即 shadow 观测态 G3；键缺失合法（pydantic 默认值承载
    #: → False，旧 spec 无键可过校验）；字符串/数字形态拒收（kill switch 防
    #: 形态漂移——vision.enabled 同款）。
    predicate_routing_enabled: bool = False
    recursion_limit: int = Field(gt=0)
    retry: RetrySpec

    @field_validator("predicate_routing_enabled", mode="before")
    @classmethod
    def _check_predicate_routing_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("type_query_map")
    @classmethod
    def _check_eight_types_covered(cls, value: dict) -> dict:
        missing = [t for t in QUERY_TYPES if t not in value]
        if missing:
            raise ValueError(f"type_query_map 须覆盖 8 类枚举，缺 {missing}")
        return value

    @model_validator(mode="after")
    def _warn_connection_retry(self) -> "FastSpec":
        """§3 v1.24：`retry.connection` 软校验（告警不拒收；运行期整节回落主节）。"""
        from app.core.logger import ConfigLog  # 局部导入：校验层不拖重启动链

        for message in connection_retry_warnings(self.model_dump()):
            ConfigLog(message=message, data_id="ai_search.agent.spec.json").warning()
        return self


class ToolPlaceholderSpec(BaseModel):
    """§3 v1.57：OQ-45 deep 轮内工具结果占位符化（立项文档 §4.1，ARCH §6.5）。

    enabled 缺省 true=契约默认开启；keep_recent ≥1（recency 窗口，缺省 4）；子节
    缺失=合法（None——消费面回落 enabled=true/keep_recent=4 契约默认）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = True
    keep_recent: int = Field(default=4, ge=1)


class CompactSpec(BaseModel):
    """§3 v1.4：压缩管线参数（0 < keep_fraction < trigger_fraction < 1）。"""

    model_config = ConfigDict(extra="allow")
    trigger_fraction: float = Field(gt=0, lt=1)
    keep_fraction: float = Field(gt=0, lt=1)
    truncate_args_max_length: int = Field(gt=0)
    evict_token_limit: int = Field(gt=0)
    url_read_head_tokens: int = Field(gt=0)
    tool_placeholder: ToolPlaceholderSpec | None = None  # v1.57 OQ-45（子节缺失=合法）

    @model_validator(mode="after")
    def _check_fraction_order(self) -> "CompactSpec":
        if not (self.keep_fraction < self.trigger_fraction):
            raise ValueError("compact 要求 0 < keep_fraction < trigger_fraction < 1")
        return self


class KbRouteSpec(BaseModel):
    """§3 kb.route（v1.46 B19——kb_route 三档与纠错轮阈值；全部【M4 评测后调】）。

    子节缺失=合法（None——消费面回落 plan §5 必答项④建议值：default hybrid 灰度 /
    correction_enabled false / min_kb_sources 2 / min_top1_score 0.012〔修订注 4：
    单 query 双通道同命 rank1=1/61≈0.0164 的阈值上浮；**消费面按启用通道权重缩放
    有效阈值**——es-only 常态单通道 rank1 可达，语义=「全通道同命 rank1 等效分」〕）。
    min_kb_sources ≥ 1（0 会被消费面 `_positive_number` 回落 2——热更设 0 不生效，
    校验面同边界拒收）。回退门三重灰度：
    correction_enabled=false / route.default=hybrid / 双通道关闭降级（kb_route.py）。
    """

    model_config = ConfigDict(extra="allow")
    default: Literal["kb_only", "kb_first", "hybrid"] = "hybrid"
    correction_enabled: bool = False
    min_kb_sources: int = Field(default=2, ge=1, le=100)
    min_top1_score: float = Field(default=0.012, ge=0, le=1)


class ReflectGateSpec(BaseModel):
    """§3 deep.reflect_gate（v1.46 B19——reflect 置信度门控阈值组；确定性信号
    gate 零 LLM）。

    子节缺失=合法（None——消费面回落建议值：enabled false 灰度 / min_sources 5 /
    min_top1_score 0.3（rerank relevance 量级）/ max_failed_ratio 0.2 /
    min_outline_coverage 0.6）。enabled=false=现状路径直通（M4 评测把关后放开）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    min_sources: int = Field(default=5, ge=0, le=1000)
    min_top1_score: float = Field(default=0.3, ge=0, le=1)
    max_failed_ratio: float = Field(default=0.2, ge=0, le=1)
    min_outline_coverage: float = Field(default=0.6, ge=0, le=1)


class DeepSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    max_subagents: int = Field(ge=1)
    read_min: int = Field(ge=0)
    read_max: int = Field(ge=1)
    reflect_rounds: int = Field(ge=0)
    max_reflect_rounds: int = Field(ge=0)
    fuse_top_n: int = Field(ge=1)
    summary_max_tokens: int = Field(gt=0)
    token_budget: int = Field(gt=0)
    llm_timeout_s: int = Field(gt=0)
    tool_timeout_s: int = Field(gt=0)
    turn_timeout_s: int = Field(gt=0)
    #: §3 v1.32（B14 增量 C）/ v1.58：deep 档思考档位（裁决值 default=on；
    #: **deep 不扩 low**——v1.58 仅 fast 枚举扩值，low 在此拒收）
    thinking: Literal["on", "off"] = "on"
    #: §3 v1.54（2026-12-01 用户裁决——成本护栏）：每子代理 web_search 调用次数硬帽。
    #: 缺省 5 承载代码缺省（键缺失合法——旧 spec 可过校验，运行面回落=裁决值生效）；
    #: 调值走单键热更（int ≥ 1，非法拒收）。
    max_search_calls: int = Field(default=5, ge=1)
    code_exec_enabled: bool = False
    code_exec_timeout_s: int = Field(gt=0)
    code_exec_cpu_limit: float = Field(gt=0, le=4)  # §3 v1.5：0 < cpu ≤ 4（核）
    code_exec_mem_limit_mb: int = Field(ge=256, le=8192)  # §3 v1.5：256 ≤ mem ≤ 8192（MB）
    recursion_limit: int = Field(gt=0)
    retry: RetrySpec
    compact: CompactSpec
    #: §3 v1.46（B19）：reflect 置信度门控阈值组子节（缺失=门控缺省关闭——消费面
    #: 回落建议值，enabled=false 灰度安全）
    reflect_gate: ReflectGateSpec | None = None

    @model_validator(mode="after")
    def _check_deep_order(self) -> "DeepSpec":
        if self.read_min > self.read_max:
            raise ValueError("deep 要求 read_min ≤ read_max")
        if self.reflect_rounds > self.max_reflect_rounds:
            raise ValueError("deep 要求 reflect_rounds ≤ max_reflect_rounds")
        return self


class TurnSpec(BaseModel):
    """§3 v1.6：节缺失时组装层回落内置默认 reject——校验层仅拒收非法值。"""

    model_config = ConfigDict(extra="allow")
    default_on_conflict: Literal["reject", "enqueue", "interrupt", "rollback"]


class RoutingSpec(BaseModel):
    """§3 v1.13：default_mode 经 modes[default_mode] 解析为图名——须存在于 modes 键域。"""

    model_config = ConfigDict(extra="allow")
    default_mode: str = Field(min_length=1)
    modes: dict[str, str]

    @model_validator(mode="after")
    def _check_default_in_modes(self) -> "RoutingSpec":
        if not self.modes:
            raise ValueError("routing.modes 键不得为空")
        if self.default_mode not in self.modes:
            raise ValueError("routing.default_mode 须存在于 routing.modes 键域")
        return self


# ---- §3 travel 节（v1.77/v1.78 增，travel 旅游规划子图——REQ-079/M8/ADR-026）----

class TravelOrchestrateSpec(BaseModel):
    """§3 v1.77：统筹反思重派上限（redispatch_max——2026-12-25 裁决键，缺省 1）。
    批次 4 扩两键（钉定书 §6.1——本批唯一 spec 键增量）：recursion_limit=统筹图
    recursion_limit（提案值 40）；token_budget=统筹面 token 预算闸（镜像
    spec.deep.token_budget 形态，提案值 500000，TravelExpertGate task 前查）。"""

    model_config = ConfigDict(extra="allow")
    redispatch_max: int = Field(default=1, ge=0)
    recursion_limit: int = Field(default=40, ge=1)
    token_budget: int = Field(default=500000, ge=1)


class TravelApprovalSpec(BaseModel):
    """§3 v1.77：trip_approval 行程确认门超时策略（复用 B22 两阶段挂起骨架，批次 5
    实装）。`on_timeout` 枚举 **{cancel} 单值域**（枚举外拒收——MVP 唯一合法值、缺省
    亦为 cancel；新值须契约增量批扩域；红线=裁决门禁止静默放行）。"""

    model_config = ConfigDict(extra="allow")
    on_timeout: Literal["cancel"] = "cancel"
    timeout_s: int = Field(default=600, ge=1)


class TravelIntakeFieldSpec(BaseModel):
    """§3 v1.77：intake 字段注册表条目——key 非空唯一 / tier ∈ {1,2,3} 三档
    （1=硬必答/2=条件必答/3=偏好必答；required 与相关性判定逻辑一律入代码——OQ-6）。"""

    model_config = ConfigDict(extra="allow")
    key: str = Field(min_length=1)
    tier: Literal[1, 2, 3]


class TravelIntakeSpec(BaseModel):
    """§3 v1.77：intake 问询补全——fields ≤20 项 / L0 规则四组件 / L2 单阈值 0.70 /
    「提问后继续」挂起窗 300s（OQ-14）。rules 内容批次 2 真件批种子定稿（非空——
    4 regexes + 2 date_rules + 12 城市 + 7 同义词；nacos-config v1.80 钉正全文）。"""

    model_config = ConfigDict(extra="allow")
    fields: list[TravelIntakeFieldSpec] = Field(default_factory=list, max_length=20)
    rules: dict[str, list[str]] = Field(default_factory=dict)
    confidence_floor: float = Field(default=0.70, gt=0.0, le=1.0)
    ask_continue_timeout_s: int = Field(default=300, ge=1)

    @field_validator("rules")
    @classmethod
    def _regexes_check_regex_rule(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        """rules.regexes 逐条 check_regex_rule（B15 同族第五处——评审 P2 清偿①：
        compile 失败与灾难性回溯（ReDoS）形态发布口静态拒收；条目形态
        `<field_key>::<pattern>` 取 payload 段校验、键段不参与正则校验；
        date_rules/city_lexicon/synonyms 非正则组件不校验）。运行面第二道防线=
        extract_l0 的 to_thread+wait_for 超时包络（travel_intake._L0_EXTRACT_TIMEOUT_S）。"""
        for entry in value.get("regexes") or []:
            text = str(entry)
            pattern = text.split("::", 1)[1] if "::" in text else text
            check_regex_rule(pattern, label="travel.intake.rules.regexes", max_len=120)
        return value

    @model_validator(mode="after")
    def _check_field_keys_unique(self) -> "TravelIntakeSpec":
        keys = [field.key for field in self.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("travel.intake.fields.key 须唯一（重复拒收）")
        return self


class TravelConflictSpec(BaseModel):
    """§3 v1.77：确定性冲突规则引擎阈值（批次 4 实装；判定逻辑零 LLM 入代码、阈值
    热更）。两 soft 规则开关**严格布尔**（字符串/数字形态拒收——kill switch 防形态
    漂移；缺省 false 灰度、不扩硬门）。"""

    model_config = ConfigDict(extra="allow")
    density_limits: dict[str, int] = Field(default_factory=dict)
    min_transfer_buffer_min: int = Field(default=15)
    weather_rule_enabled: StrictBool = False
    weather_pp_threshold: int = Field(default=60)
    child_rest_enabled: StrictBool = False
    child_rest_outdoor_max_min: int = Field(default=120)


class TravelWeatherSpec(BaseModel):
    """§3 v1.77：天气通道（OQ-13，批次 3 工具层实装；降级链钉字=和风→高德→
    web_search→Tier「未验证」，链序不设热更键）。"""

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    cache_ttl_s: int = Field(default=600, ge=1)
    forecast_days: int = Field(default=7, ge=1)


class TravelExpertSpec(BaseModel):
    """§3 v1.78：travel 专家 middleware 栈五键（全部提案值、缺省=灰度安全；数值键
    值域细化随批次 3/4 validator 落地钉定，本批宽类型不过度拒收）。"""

    model_config = ConfigDict(extra="allow")
    model_retry_max: int = Field(default=2, ge=0)
    model_fallback_chain: list[str] = Field(default_factory=list)
    max_model_calls: int = Field(default=25, ge=1)
    pii_guard_enabled: bool = True
    pii_guard_strategy: str = "mask"


class TravelSpec(BaseModel):
    """§3 v1.77/v1.78：Agent Spec `travel` 节（REQ-079/M8/ADR-026——travel 旅游规划
    子图参数族）。**节整节缺失=合法**（回落代码内置缺省 enabled=false 并告警——灰度
    安全，`hitl`/`vision` 节缺失回落惯例）；`enabled` **严格布尔**（灰度总闸——
    false 期间 mode=travel 在 API 边界即 400001，api.md §2.1 v1.66）；校验规则同
    契约 v1.77 段：approval.on_timeout 单值域 / intake.fields ≤20 项三档枚举+key 唯一 /
    conflict 两 soft 规则严格布尔；节内键名严禁含 key/secret/token/password（§2
    密钥嗅探自动覆盖）。"""

    model_config = ConfigDict(extra="allow")
    enabled: StrictBool = False
    turn_timeout_s: int = Field(default=600, ge=1)
    retry: RetrySpec | None = None
    tool_limits: dict[str, int] = Field(default_factory=dict)
    orchestrate: TravelOrchestrateSpec | None = None
    approval: TravelApprovalSpec | None = None
    intake: TravelIntakeSpec | None = None
    conflict: TravelConflictSpec | None = None
    weather: TravelWeatherSpec | None = None
    expert: TravelExpertSpec | None = None


class FollowupsSpec(BaseModel):
    """§3 v1.10：实验功能参数（默认关闭）+ v1.10 P1 强制裕量。"""

    model_config = ConfigDict(extra="allow")
    enabled: bool
    count: int = Field(ge=1, le=5)  # 与 turns.followups ≤5 对齐（data-model.md §1.3）
    generate_timeout_ms: int = Field(ge=1000)
    sse_hold_window_ms: int = Field(ge=1)

    @model_validator(mode="after")
    def _check_hold_window_margin(self) -> "FollowupsSpec":
        margin_required = self.generate_timeout_ms + 2000
        if self.sse_hold_window_ms < margin_required:
            raise ValueError(
                f"sse_hold_window_ms ≥ generate_timeout_ms + 2000（强制裕量 {margin_required}ms）"
            )
        return self


# ---- §3 B13 safety：ReDoS 灾难性回溯形态静态检测（grey_rules 兜底第一层）----

#: 外层无限量词（跟在 `)` 后）：`+` / `*` / `{n,}`（无上界）——有限量词（`?`、
#: `{n,m}`）不迭代不指数，不标记
_OUTER_QUANT_RE = re.compile(r"\)\s*(?:[+*]|\{\d+,\s*\})")

#: 分组体内可疑形态：任一量词（含 `?`——`(ab?)+` 每轮两歧义仍指数）或交替
#: （`(a|aa)+` 前缀重叠族）
_INNER_SUSPECT_RE = re.compile(r"(?:[+*?]|\{\d+(?:\s*,\s*\d*)?\}|\|)")


def _is_escaped(rule: str, index: int) -> bool:
    """rule[index] 是否被反斜杠转义（连续反斜杠计数定奇偶）。"""
    slashes = 0
    i = index - 1
    while i >= 0 and rule[i] == "\\":
        slashes += 1
        i -= 1
    return slashes % 2 == 1


def _has_catastrophic_form(rule: str) -> bool:
    """grey_rules 灾难性回溯（ReDoS）形态启发式：无限量词修饰的分组，其分组体内
    又含量词或交替 → 拒收。

    覆盖经典签名 `(a+)+` / `^(([a-z])+.)+[A-Z]…` / `(a|aa)+` / `(ab?)+`。启发式
    面向词表场景的运营规则（≤120 字符）：
    - 假阳（拒掉 `(foo|bar)+` 这类罕见写法）是安全方向——运营改写规则即可；
    - 假阴由运行面第二道防线兜底（safety_check 节点把词表/grey 扫描放线程 + 超时
      包络，超预算 fail-open 直通，事件循环不挂死）。
    """
    for match in _OUTER_QUANT_RE.finditer(rule):
        close = match.start()
        depth = 0
        open_idx = -1
        for i in range(close, -1, -1):
            ch = rule[i]
            if _is_escaped(rule, i):
                continue
            if ch == ")":
                depth += 1
            elif ch == "(":
                depth -= 1
                if depth == 0:
                    open_idx = i
                    break
        if open_idx < 0:
            continue  # 未闭合分组由 re.compile 拒收，本检测不重复报
        if _INNER_SUSPECT_RE.search(rule[open_idx + 1 : close]):
            return True
    return False


def check_regex_rule(rule: str, *, label: str, max_len: int) -> None:
    """运营正则单条硬校验（B15 抽取公共函数：grey_rules / injection_filter.
    patterns / url_guard.blocked_host_patterns 共用同一判据）：

    - 长度上限（超限拒收）；
    - re.compile 可编译（编译失败=拒收 violation，消息只含定位与原因不含原文）；
    - 灾难性回溯（ReDoS）形态静态拒收（`_has_catastrophic_form`）——量词分组内嵌
      量词/交替（如 `(a+)+`、`(a|aa)+`）对短 payload 即指数级回溯，运行面扫描在
      async 节点内执行、可挂死事件循环，必须在发布口拦截。
    """
    if len(rule) > max_len:
        raise ValueError(f"{label} 单条 ≤{max_len} 字符")
    try:
        re.compile(rule)
    except re.error as exc:
        raise ValueError(f"{label} 正则编译失败（violation）：{exc}") from exc
    if _has_catastrophic_form(rule):
        raise ValueError(
            f"{label} 疑似灾难性回溯形态（量词分组内嵌量词/交替，ReDoS "
            "violation）：请改写为有界量词形态"
        )


def _strict_bool_or_raise(value: Any) -> Any:
    """enabled 严格布尔共用判定（SafetySpec / UrlGuardSpec / InjectionFilterSpec
    ——非 bool 一律拒收：pydantic 默认会把 "false"/0 等形态 coerce 成布尔，导致
    validator 通过而运行面读到原始字符串（bool("false")=True，kill switch 反向
    失效）。validator 拒收 + 运行面严格判定的双防线之一。"""
    if not isinstance(value, bool):
        raise ValueError(
            "enabled 须为布尔（JSON true/false；字符串/数字形态拒收——"
            "kill switch 单键热更防形态漂移）"
        )
    return value


class UrlGuardSpec(BaseModel):
    """§3 B15（v1.37）safety.url_guard 子节：SSRF 防护黑名单加强面。

    代码硬底线（scheme ∈ {http,https} / 私网与元数据判定 / localhost 与短主机名）
    在 app/agent/safety/url_guard.py——本节黑名单是运营加强面，只能加强不能削弱。
    校验：enabled 严格布尔；blocked_hosts ≤200 条、每条非空 ≤253 字符（DNS 主机名
    上限）；blocked_host_patterns ≤50 条、逐条 check_regex_rule（compile + ReDoS
    静态拒收）；max_url_length 64~8192（含端点）。子节缺失=None 合法（运行面
    loader 回落 defaults 种子=部署即启用）。键名严禁含 token/key/secret/password
    （撞密钥嗅探，§2 安全条款）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = True
    blocked_hosts: list[str] = Field(default_factory=list, max_length=200)
    blocked_host_patterns: list[str] = Field(default_factory=list, max_length=50)
    max_url_length: int = Field(default=2048, ge=64, le=8192)

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("blocked_hosts")
    @classmethod
    def _check_blocked_hosts(cls, value: list[str]) -> list[str]:
        for host in value:
            if not host:
                raise ValueError("blocked_hosts 条目不得为空串")
            if len(host) > 253:
                raise ValueError("blocked_hosts 单条 ≤253 字符（DNS 主机名上限）")
        return value

    @field_validator("blocked_host_patterns")
    @classmethod
    def _check_blocked_patterns_compilable(cls, value: list[str]) -> list[str]:
        for rule in value:
            check_regex_rule(rule, label="url_guard.blocked_host_patterns", max_len=120)
        return value


class InjectionFilterSpec(BaseModel):
    """§3 B15（v1.37）safety.injection_filter 子节：网页内容注入特征过滤配置。

    运行面匹配集 = 内置种子 ∪ 本表 patterns（Nacos 削不掉种子——loader 层并集
    去重）；on_hit=flag 观察先行（命中仅告警保留，跑出误判基线后单键热切 drop）。
    校验：enabled 严格布尔；patterns ≤50 条、逐条 check_regex_rule（compile +
    ReDoS 静态拒收，同 grey_rules——恶意正则可挂死事件循环，发布口拦截）；
    on_hit Literal["flag","drop"]；max_scan_chars 1000~20000（含端点）。键名严禁
    含 token/key/secret/password（§2）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = True
    patterns: list[str] = Field(default_factory=list, max_length=50)
    on_hit: Literal["flag", "drop"] = "flag"
    max_scan_chars: int = Field(default=16000, ge=1000, le=20000)

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("patterns")
    @classmethod
    def _check_patterns_compilable(cls, value: list[str]) -> list[str]:
        for rule in value:
            check_regex_rule(rule, label="injection_filter.patterns", max_len=120)
        return value


class SafetySpec(BaseModel):
    """§3 B13 输入安全节（fail-open 语义——节缺失=合法 None，安全检查不挡检索）。

    词表纪律（§3 校验规则 v1.31→v1.32 四表口径）：danger_terms/profanity_terms/
    privacy_terms/politics_terms ≤200 条、每条非空 ≤64 字符且条目去重；enabled=true
    时四表至少其一非空；grey_rules ≤50 条、每条
    ≤120 字符且逐条 re.compile 校验（编译失败=拒收 violation），并做灾难性回溯
    （ReDoS）形态静态拒收——量词分组内嵌量词/交替（如 `(a+)+`、`(a|aa)+`）对短
    payload 即指数级回溯，运行面扫描在 async 节点内执行、可挂死事件循环，必须在
    发布口拦截。enabled 严格布尔：JSON 字符串/数字形态一律拒收（kill switch 单键
    热更防 `"false"` 字符串漂移——validator 拒收 + 运行面严格判定的双防线之一）。
    字段命名严禁含 token/key/secret/password（撞密钥嗅探，§2 安全条款）。

    §3 B15（v1.37）增：url_guard / injection_filter 两嵌套子节（内容侧护栏——
    与 safety.enabled 解耦，缺失=None 合法，运行面回落 defaults 种子）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    mode: Literal["lexicon", "hybrid"] = "hybrid"
    danger_terms: list[str] = Field(default_factory=list, max_length=200)
    profanity_terms: list[str] = Field(default_factory=list, max_length=200)
    #: B13 增量一（v1.31）：隐私侵害意图词表（规则同 danger_terms）
    privacy_terms: list[str] = Field(default_factory=list, max_length=200)
    #: v1.32（B14 增量 B）：涉政敏感话题词表——**初值空数组**（内容用户 Nacos 自填，
    #: AI 零生成）；结构规则镜像 danger_terms（≤200 / 单条非空 ≤64 / 去重）
    politics_terms: list[str] = Field(default_factory=list, max_length=200)
    grey_rules: list[str] = Field(default_factory=list, max_length=50)
    classify_timeout_ms: int = Field(default=2000, ge=200, le=10000)
    reply_timeout_ms: int = Field(default=4000, ge=200, le=10000)
    reply_max_chars: int = Field(default=500, ge=100, le=1000)
    #: §3 B15（v1.37）：内容侧护栏两子节——与 safety.enabled 解耦（输入安全链关闸
    #: 不打灭 SSRF/注入护栏）；缺失=None 合法，运行面 loader 回落 defaults 种子
    url_guard: UrlGuardSpec | None = None
    injection_filter: InjectionFilterSpec | None = None

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        """enabled 严格布尔（§3 校验规则「enabled 布尔」）——判定逻辑抽公共函数
        `_strict_bool_or_raise`（B15：三个安全节共用同一判据与文案）。"""
        return _strict_bool_or_raise(value)

    @field_validator(
        "danger_terms", "profanity_terms", "privacy_terms", "politics_terms"
    )
    @classmethod
    def _check_term_entries(cls, value: list[str]) -> list[str]:
        for term in value:
            if not term:
                raise ValueError("词表条目不得为空串")
            if len(term) > 64:
                raise ValueError("词表单条 ≤64 字符")
        if len(set(value)) != len(value):
            raise ValueError("词表条目须去重（重复条目拒收）")
        return value

    @model_validator(mode="after")
    def _check_enabled_requires_terms(self) -> "SafetySpec":
        """§3 校验规则 v1.32：enabled=true 时**四词表**（danger/profanity/privacy/
        politics）至少其一非空（空词表开启=配置矛盾；politics_terms 空初值不影响
        该约束——politics 拦截面在词表自填前由 Layer 2 初判 + grey 复核兜）。"""
        if (
            self.enabled
            and not self.danger_terms
            and not self.profanity_terms
            and not self.privacy_terms
            and not self.politics_terms
        ):
            raise ValueError(
                "enabled=true 时 danger_terms/profanity_terms/privacy_terms/"
                "politics_terms 至少其一非空"
            )
        return self

    @field_validator("grey_rules")
    @classmethod
    def _check_grey_rules_compilable(cls, value: list[str]) -> list[str]:
        # B15：长度/编译/ReDoS 三判据抽公共函数（blocked_host_patterns 与
        # injection_filter.patterns 复用同一实现——消息文案保持既有形态）
        for rule in value:
            check_regex_rule(rule, label="grey_rules", max_len=120)
        return value


# ---- §3 kb（v1.43 M3 混合检索扩容，ADR-017；校验规则条款 = nacos-config.md §3「校验
# ---- 规则（v1.43 增）」）----

#: 漏斗键建议范围（契约「已批准建议范围」条款钉定）：per_query_top_k 1~100 /
#: kb_fuse_top_k 1~50；rrf_k 契约仅钉 ≥1（上界为实现侧合理范围补齐——挡垃圾热更值）；
#: max_rerank_candidates 契约钉「≥ kb_fuse_top_k」交叉约束（两口径显式区分不混用——
#: KB 份额 vs rerank 调用基数），上界为实现侧合理范围；dual_channel_timeout_s 契约
#: 未钉范围（建议值 3 = PRD 5.1「双通道合计 ≤3s」口径），1~60 为实现侧合理范围。
KB_RRF_K_MAX = 10000
KB_MAX_RERANK_CANDIDATES_MAX = 1000
KB_DUAL_CHANNEL_TIMEOUT_MAX = 60

#: chunk 参数上界（契约钉 chunk_size ≥ chunk_overlap ≥ 0——chunk_overlap=0 合法；
#: 上界为实现侧合理范围）。.env 侧 KB_ 组（core/config.py KbSettings）「overlap < size」
#: 为代码内置默认来源的更严实现面，两平面各自钉定互不牵连。
KB_CHUNK_SIZE_MAX = 100000

#: chunking 逐级切分上限（契约仅钉「各值 >0」——正整数 + 实现侧上界为合理范围授权
#: 下的补齐）：页面 ≥ 段落 ≥ 句子的量级关系由建议值（1200/400/200）承载，逐级
#: 不做跨键强制（大文档场景存在非严格递减的合法配置）。
#: table_group_max_chars（v1.45——2026-11-25 表格双工单契约批增键）：行组字符预算，
#: 同「各值 >0」规则；上界对齐 page_max_chars 实现侧口径（组预算超页面上限无意义）。
KB_CHUNKING_MAX: dict[str, int] = {
    "page_max_chars": 100000,
    "para_max_chars": 50000,
    "sentence_max_chars": 20000,
    "table_agg_rows": 10000,
    "table_group_max_chars": 100000,
}

#: 归一化引擎枚举（合法域以下方 KbNormalizerSpec 的 Literal 内联钉定，与全文件
#: McpRole/SafetySpec.mode 同惯例；此处仅注释锚点）：pdf_engine ∈ {markitdown,
#: docling}（契约钉定，枚举外拒收——MinerU/UnstructuredIO 除名理由在案 OQ-25）；
#: ocr_engine ∈ {paddleocr, rapidocr}：**初值钉 paddleocr = PRD v1.34 用户裁决**
#: （OQ-25 二选一落地），rapidocr 保留合法 = M3+ 重场景复核线（契约 §3 示例行现写
#: rapidocr 属确认点②建议值、探针后钉一属实施序——文档侧钉正注由文档巡检线落，
#: 本文件只管枚举合法域）。

#: KbSpec 整数键清单（形态闸面——显式 null 与布尔形态拒收：「缺省请删键」，防热更
#: null 语义歧义与 pydantic lax bool→int coerce）。v1.68 扩（REQ-074）：检索质量
#: 优化键组三整数键同纪律（值域由各字段 Field(ge/le) 承担）。
_KB_INT_KEYS: tuple[str, ...] = (
    "top_k_per_query",
    "rerank_timeout_s",
    "per_query_top_k",
    "rrf_k",
    "kb_fuse_top_k",
    "max_rerank_candidates",
    "dual_channel_timeout_s",
    "chunk_size",
    "chunk_overlap",
    "rerank_content_max_chars",
    "merge_group_keep",
    "sibling_attach_max",
)

#: KbImageSpec 整数键清单（v1.63 §3 kb.image，REQ-072/A58）——同形态闸面：显式 null 与
#: 布尔形态拒收（pydantic lax 会把 True coerce 成 1，如 max_images_per_doc；与 _KB_INT_KEYS
#: 同纪律）。值域由各字段 Field(ge/le) 承担（契约 §3 逐字）。
_KB_IMAGE_INT_KEYS: tuple[str, ...] = (
    "ocr_min_chars",
    "caption_max_chars",
    "ocr_text_max_chars",
    "vlm_timeout_s",
    "vlm_max_tokens",
    "max_image_mb",
    "max_images_per_doc",
    "sandbox_timeout_s",
)


def _reject_non_int_forms(value: Any, keys: tuple[str, ...], label: str) -> Any:
    """整数键形态闸（mode="before" 共用）：显式 null 与布尔形态拒收——JSON null 与
    「键缺失」语义分离（缺失=合法回落代码缺省，在场 null=形态违规拒收）；pydantic
    v2 lax 会把 True coerce 成 1（实测），布尔须在发布口显式排除（严格布尔纪律的
    整数侧同款）。"""
    if isinstance(value, Mapping):
        for key in keys:
            if key in value:
                gate_value = value[key]
                if gate_value is None:
                    raise ValueError(
                        f"{label}{key}：不得为 null（缺省请删键——回落代码内置默认）"
                    )
                if isinstance(gate_value, bool):
                    raise ValueError(f"{label}{key}：须为整数（布尔形态拒收）")
    return value


class KbChunkingSpec(BaseModel):
    """§3 kb.chunking 逐级切分上限（页面→段落→句子逐级降级 + 表格行聚合阈值 +
    行组字符预算）。

    子节缺失=合法（None）；部分键在场合法（缺键回落代码缺省）；各值正整数 + 上界
    （KB_CHUNKING_MAX，实现侧合理范围）；显式 null 拒收。
    """

    model_config = ConfigDict(extra="allow")
    page_max_chars: int | None = Field(default=None, gt=0, le=KB_CHUNKING_MAX["page_max_chars"])
    para_max_chars: int | None = Field(default=None, gt=0, le=KB_CHUNKING_MAX["para_max_chars"])
    sentence_max_chars: int | None = Field(default=None, gt=0, le=KB_CHUNKING_MAX["sentence_max_chars"])
    table_agg_rows: int | None = Field(default=None, gt=0, le=KB_CHUNKING_MAX["table_agg_rows"])
    table_group_max_chars: int | None = Field(default=None, gt=0, le=KB_CHUNKING_MAX["table_group_max_chars"])

    @model_validator(mode="before")
    @classmethod
    def _reject_null_values(cls, value: Any) -> Any:
        return _reject_non_int_forms(value, tuple(KB_CHUNKING_MAX), "kb.chunking.")


class KbNormalizerSpec(BaseModel):
    """§3 kb.normalizer 归一化组件路由（格式路由 + OCR 开关）。

    pdf_engine Literal 枚举（KB_PDF_ENGINES）；ocr_enabled 严格布尔（kill switch 防
    "true"/1 形态漂移，safety 子节同款双防线之一）；ocr_engine Literal 枚举
    （KB_OCR_ENGINES——paddleocr 初值 / rapidocr 复核线保留合法）。子节缺失=合法。
    """

    model_config = ConfigDict(extra="allow")
    pdf_engine: Literal["markitdown", "docling"] | None = None
    ocr_enabled: bool | None = None
    ocr_engine: Literal["paddleocr", "rapidocr"] | None = None

    @field_validator("ocr_enabled", mode="before")
    @classmethod
    def _check_ocr_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)


class KbSupplyFloorSpec(BaseModel):
    """§3 kb.supply_floor（v1.59 REQ-071——KB 相关性硬底线；HitlNoiseFloorSpec 形态先例）。

    缺省态=行为等价「不设」：`enabled=false`（G3 现状逐字节）+ `min_rerank_score=0.0`
    （语义=底线门条件关闭，不做阈值比较）+ `action=flag`（只留痕不剔除）。
    - `enabled`：严格布尔（kill switch 防形态漂移）；
    - `min_rerank_score`：number 且 0 ≤ x ≤ 1，**布尔形态拒收**（bool 是 int 子类，
      pydantic lax 会 coerce 成 1.0，阈值门被反向打开）；缺省 0.0=不启用，具体阈值
      「评测数据标定后调」（批 4 标定报告给建议值带后用户热更）；
    - `action`：枚举 `flag | drop`（flag=只留痕/不置 degraded；drop=真剔除、不占
      ref_no，编号一致性沿 B15 drop 先例）。
    量纲注（§3 v1.59）：本键是 reranker 相关性分，**与 `kb.route.min_top1_score`
    〔RRF 序数分，Σ w/(rrf_k+rank)〕正交不复用、不可互相折算**。过滤面仅对已跑
    rerank 且得分有效的 KB 卡生效（rerank 未跑/失败兜底/单条无分=null 不过滤——
    没有分数≠不相关的证据）。子节缺失=合法（灰度安全）。
    键名严禁含 key/secret/token/password（撞 §2 密钥嗅探）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    min_rerank_score: float = Field(default=0.0, ge=0, le=1)
    action: Literal["flag", "drop"] = "flag"

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("min_rerank_score", mode="before")
    @classmethod
    def _check_min_rerank_score_not_bool(cls, value: Any) -> Any:
        """布尔形态拒收（bool 是 int 子类，lax 会 coerce 成 1.0/0.0——阈值门
        反向打开/静默关断，与整数键 _reject_non_int_forms 同一纪律）。"""
        if isinstance(value, bool):
            raise ValueError(
                "kb.supply_floor.min_rerank_score：须为数字（布尔形态拒收）"
            )
        return value


class KbLiteralBoostSpec(BaseModel):
    """§3 kb.literal_boost（v1.68 REQ-074——专名必现降权两键；KbSupplyFloorSpec 两键
    形态先例）。

    缺省态=现状逐字节 G3：`enabled=false`（融合段零新增行为——字面腿只在 gate zones
    阶梯 step1 既有面）+ `action=demote`（demote=RRF 后、kb_fuse_top_k 截取前把
    「无任一专名匹配形命中」的候选排到窗口尾部〔留痕诊断码〕；drop=剔除不占 ref_no，
    B15 drop 先例——先降权标定后热切 drop，沿 B15 flag→drop 两档先例）。
    安全侧语义（实现硬约束，消费面执行）：子查询零专名 term / term 未检查 /
    `literal_vet.state != present` → 本机制不生效（「失败不是零命中」纪律）；
    term 作用域沿 REQ-071 OQ-2（只看子问题自身）。零 LLM 零 IO。
    子节整节缺失=合法（回落代码内置缺省 enabled=false——灰度安全）。
    键名严禁含 key/secret/token/password（撞 §2 密钥嗅探）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    action: Literal["demote", "drop"] = "demote"

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @model_validator(mode="after")
    def _warn_unknown_keys(self) -> "KbLiteralBoostSpec":
        """P3-9（修复轮）：未知键软告警——`extra="allow"` 兼容保留（前滚/热更
        不因新增键拒收），差集非空落 ConfigLog WARNING（告警不拒收）。"""
        from app.core.logger import ConfigLog  # 局部导入：校验层不拖重启动链

        for message in literal_boost_unknown_key_warnings(dict(self.model_extra or {})):
            ConfigLog(message=message, data_id="ai_search.agent.spec.json").warning()
        return self


def literal_boost_unknown_key_warnings(boost_section: Mapping[str, Any]) -> list[str]:
    """§3 v1.68 `kb.literal_boost` 未知键软告警（REQ-074 修复轮 P3-9）。

    对照模型已定义字段集与输入键集，差集非空即返回告警（含字段名与**值类型**、
    不回显值——值可能含敏感内容）。保留 `extra="allow"` 是兼容选择（未知键继续
    通过校验、运行面不消费）。落点仅本子节；`supply_floor` 等其它 extra="allow"
    子节的同类泛化挂候选（交付说明登记，不随本批扩面）。
    """
    if not isinstance(boost_section, Mapping):
        return []
    known = set(KbLiteralBoostSpec.model_fields)
    unknown = sorted(str(key) for key in boost_section if key not in known)
    if not unknown:
        return []
    detail = "、".join(
        f"{name}（{type(boost_section[name]).__name__}）" for name in unknown
    )
    return [
        f"kb.literal_boost：未知键 {detail}——保留兼容放行、运行面不消费"
        "（疑似键名拼写错误；只报字段名与值类型，不回显值）"
    ]


class KbImageSpec(BaseModel):
    """§3 kb.image KB 图片管线（v1.63 增，REQ-072/A58——用户裁决 img-OQ-01/02=A3 lease 中继、img-OQ-03=F1）。

    **三段独立灰度，缺省全 false = 逐字节现状（G3）**：`enabled`（摄取：建行/开沙箱/
    下载/落桶/回填）/ `text_enabled`（OCR+VLM → caption chunk）/ `answer_enabled`
    （KB 图进 images 事件）。`vlm_fallback_enabled` 缺省 true（U4「VLM 兜底」）。
    - 四布尔严格（kill switch 防形态漂移——字符串/数字形态拒收，safety 同款）；
    - 八整型按契约值域（布尔形态与显式 null 拒收——_reject_non_int_forms 同纪律）；
    - 子节缺失/键级缺失均合法回落代码缺省（灰度安全）；
    - 依赖不成立组合为软校验 WARN 不拒收（`kb_image_warnings`，沿 v1.24 软校验先例）。
    键名严禁含 key/secret/token/password（撞 §2 密钥嗅探）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    text_enabled: bool = False
    answer_enabled: bool = False
    vlm_fallback_enabled: bool = True
    ocr_min_chars: int = Field(default=30, ge=0, le=500)
    caption_max_chars: int = Field(default=500, ge=100, le=2000)
    ocr_text_max_chars: int = Field(default=1000, ge=0, le=4000)
    vlm_timeout_s: int = Field(default=30, ge=5, le=120)
    vlm_max_tokens: int = Field(default=1024, ge=256)
    max_image_mb: int = Field(default=10, ge=1, le=20)
    max_images_per_doc: int = Field(default=200, ge=1, le=1000)
    sandbox_timeout_s: int = Field(default=120, ge=30, le=600)

    @model_validator(mode="before")
    @classmethod
    def _reject_non_int_forms_gate(cls, value: Any) -> Any:
        return _reject_non_int_forms(value, _KB_IMAGE_INT_KEYS, "kb.image.")

    @field_validator(
        "enabled", "text_enabled", "answer_enabled", "vlm_fallback_enabled", mode="before"
    )
    @classmethod
    def _check_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)


def kb_image_warnings(kb_section: Mapping[str, Any]) -> list[str]:
    """§3 v1.63 `kb.image` 依赖关系软校验（**告警不拒收**——热更窗口中间态合法）。

    两条：`text_enabled=true ∧ enabled=false`（无图片行，文本化段无输入）与
    `answer_enabled=true ∧ text_enabled=false`（无 caption chunk，出图路径①空转）。
    返回告警文案列表（空 = 无告警）；调用方（KbSpec 校验钩子）逐条落 ConfigLog WARNING。
    """
    image = kb_section.get("image")
    if not isinstance(image, Mapping):
        return []
    warnings: list[str] = []
    if image.get("text_enabled") is True and image.get("enabled") is not True:
        warnings.append(
            "kb.image：text_enabled=true 而 enabled=false——不建图片行，文本化段无输入"
            "（告警不拒收）"
        )
    if image.get("answer_enabled") is True and image.get("text_enabled") is not True:
        warnings.append(
            "kb.image：answer_enabled=true 而 text_enabled=false——无 caption chunk，"
            "答案出图路径① 空转（告警不拒收）"
        )
    return warnings


class KbSpec(BaseModel):
    """§3 kb 节（v1.43 M3 混合检索扩容，ADR-017）。

    13 键基线（v1.46→15 键、v1.59 增 supply_floor→16 键、v1.63 增 image 子节→17 键面）：现行两键保留（top_k_per_query
    弃用迁移沿 type_query_map 先例——告警 + 批次 4 切 per_query_top_k 后可删）+ 新键全部
    Optional（**键缺失合法回落代码缺省并告警，extra=allow 灰度安全**——契约校验规则条款；
    存量 Nacos 运行值 = 旧 2 键形态必须继续通过校验）。键在场时范围/形态越界拒收：
    - 漏斗键正整数 + 范围（契约「已批准建议范围」+ 实现侧上界，见 KB_* 常量注）；
    - max_rerank_candidates ≥ kb_fuse_top_k（契约交叉约束）；
    - es_enabled / ocr_enabled 严格布尔（kill switch 防形态漂移）；
    - pdf_engine / ocr_engine 枚举（枚举外拒收）；
    - type_weights 8 值键全覆盖（QUERY_TYPES 同源）且各 [bm25_w, vec_w] 恰两数字 ≥0；
    - chunk_size ≥ chunk_overlap ≥ 0（契约）；chunking 各值正整数 + 上界；
    - supply_floor 子节（v1.59，KbSupplyFloorSpec——三键形态/值域/枚举）。
    键名严禁含 key/secret/token/password（撞 §2 密钥嗅探）。
    """

    model_config = ConfigDict(extra="allow")
    # 现行两键（M1/M2 口径保留不动）
    top_k_per_query: int = Field(ge=1)
    rerank_timeout_s: int = Field(ge=1)
    # 检索漏斗键组（§3 v1.43）
    per_query_top_k: int | None = Field(default=None, ge=1, le=100)
    rrf_k: int | None = Field(default=None, ge=1, le=KB_RRF_K_MAX)
    kb_fuse_top_k: int | None = Field(default=None, ge=1, le=50)
    max_rerank_candidates: int | None = Field(default=None, ge=1, le=KB_MAX_RERANK_CANDIDATES_MAX)
    dual_channel_timeout_s: int | None = Field(default=None, ge=1, le=KB_DUAL_CHANNEL_TIMEOUT_MAX)
    #: ES 通道总开关/回退门（false=pgvector 单通道降级，灰度安全缺省）
    es_enabled: bool | None = None
    #: §3 v1.46（B19 索引面开关）：向量通道启用门（false=向量腿短路——零向量占位行
    #: 不进 cosine 查询；严格布尔，缺省 false 灰度）
    embedding_enabled: bool | None = None
    #: §3 v1.46：kb_route 三档与纠错轮阈值子节（缺失回落代码缺省——灰度安全）
    route: KbRouteSpec | None = None
    # chunk 参数（热更面收敛本节，.env KB_ 值降为代码内置默认来源）
    chunk_size: int | None = Field(default=None, ge=1, le=KB_CHUNK_SIZE_MAX)
    chunk_overlap: int | None = Field(default=None, ge=0, le=KB_CHUNK_SIZE_MAX)
    # 题型权重映射 / chunking 上限 / 归一化路由
    type_weights: dict[str, list[float]] | None = None
    chunking: KbChunkingSpec | None = None
    normalizer: KbNormalizerSpec | None = None
    #: §3 v1.59（REQ-071）：KB 相关性硬底线子节（缺失回落代码缺省——G3 灰度安全）
    supply_floor: KbSupplyFloorSpec | None = None
    #: §3 v1.63（REQ-072/A58）：KB 图片管线子节（缺失回落代码缺省=三段灰度全关——G3）
    image: KbImageSpec | None = None
    #: §3 v1.68（REQ-074）检索质量优化键组——rerank 输入形态两键 + 归并组内保留三键
    #: （值域 Field 承担 + _KB_INT_KEYS 形态闸）+ 专名必现降权两键（子节缺失=合法）
    rerank_input: Literal["title", "title_content"] | None = None
    rerank_content_max_chars: int | None = Field(default=None, ge=100, le=4000)
    merge_group_keep: int | None = Field(default=None, ge=1, le=5)
    #: 严格布尔 kill switch（merge_image_exempt——字符串/数字形态拒收，es_enabled 同款）
    merge_image_exempt: bool | None = None
    sibling_attach_max: int | None = Field(default=None, ge=0, le=10)
    literal_boost: KbLiteralBoostSpec | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_non_int_forms_gate(cls, value: Any) -> Any:
        return _reject_non_int_forms(value, _KB_INT_KEYS, "kb.")

    @model_validator(mode="after")
    def _warn_image_combination(self) -> "KbSpec":
        """§3 v1.63：`kb.image` 依赖关系软校验（告警不拒收；热更中间态合法）。"""
        from app.core.logger import ConfigLog  # 局部导入：校验层不拖重启动链

        for message in kb_image_warnings(self.model_dump()):
            ConfigLog(message=message, data_id="ai_search.agent.spec.json").warning()
        return self

    @field_validator("es_enabled", mode="before")
    @classmethod
    def _check_es_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("embedding_enabled", mode="before")
    @classmethod
    def _check_embedding_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("merge_image_exempt", mode="before")
    @classmethod
    def _check_merge_image_exempt_strict_bool(cls, value: Any) -> Any:
        """§3 v1.68：merge_image_exempt 严格布尔（kill switch 防形态漂移——
        'true'/1 形态会让豁免面静默失真，es_enabled 同款拒收）。"""
        return _strict_bool_or_raise(value)

    @field_validator("type_weights", mode="before")
    @classmethod
    def _check_type_weights(cls, value: Any) -> Any:
        """题型权重映射（§3 v1.43：8 值键全覆盖 + 各 [bm25_w, vec_w] 恰两数字 ≥0）。

        键域 = QUERY_TYPES 8 值枚举同源（type_query_map 覆盖校验同一常量——单一
        事实源）；缺任一键/未知键/非两元/含非数字（布尔显式排除——bool 是 int 子类）/
        负数 → 拒收。整键缺失合法（消费面按兜底行兼容，灰度安全）。
        """
        if value is None:
            return value
        if not isinstance(value, dict):
            raise ValueError(
                "kb.type_weights 须为 JSON 对象（query_type → [bm25_w, vec_w]）"
            )
        keys = set(value.keys())
        missing = [t for t in QUERY_TYPES if t not in keys]
        if missing:
            raise ValueError(f"kb.type_weights 须覆盖 8 值枚举，缺 {missing}")
        unknown = sorted(keys - set(QUERY_TYPES))
        if unknown:
            raise ValueError(f"kb.type_weights 键域为 8 值枚举，未知键 {unknown}")
        for weight_key, pair in value.items():
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(
                    f"kb.type_weights.{weight_key}：须恰为两个数字 [bm25_w, vec_w]"
                )
            for weight in pair:
                if isinstance(weight, bool) or not isinstance(weight, (int, float)):
                    raise ValueError(
                        f"kb.type_weights.{weight_key}：权重须为数字（字符串/null/布尔形态拒收）"
                    )
                if weight < 0:
                    raise ValueError(f"kb.type_weights.{weight_key}：权重须 ≥ 0")
        return value

    @model_validator(mode="after")
    def _check_kb_cross_keys(self) -> "KbSpec":
        """契约交叉约束（两键均在场才判——缺失侧回落代码缺省，无交叉可言）。"""
        if (
            self.max_rerank_candidates is not None
            and self.kb_fuse_top_k is not None
            and self.max_rerank_candidates < self.kb_fuse_top_k
        ):
            raise ValueError(
                "kb 要求 max_rerank_candidates ≥ kb_fuse_top_k"
                "（rerank 调用基数上界不得小于 KB 份额上界）"
            )
        if (
            self.chunk_size is not None
            and self.chunk_overlap is not None
            and self.chunk_overlap > self.chunk_size
        ):
            raise ValueError("kb 要求 chunk_size ≥ chunk_overlap ≥ 0")
        return self


class HitlNoiseFloorSpec(BaseModel):
    """§3 hitl.noise_floor（v1.50 B22——多信号确定性地板；R29 权重上调缓解）。

    缺省态=行为等价「不设」（OQ-17 缺省态：enabled=false + 双阈值 0.0——shadow 期
    仍按纯「Top K 有值」口径观测）。多信号形态=向量相似度腿主防线（A2 病态 query
    防线——批次 0 探针实证纯标点 query rerank 分反高于真实 0.499 vs 0.368）+ rerank
    分腿**与组合**（两腿均判空才算该子问题空——收窄「有值」口径不替换零命中语义，
    plan §4.2）；判定零 LLM（ADR-019 决策②）。
    量纲注（§3 v1.50）：`rerank_top1_min` 为 reranker 分数形态、量纲独立——**不可
    复用 `kb.route.min_top1_score=0.012`**（那是 RRF 分按启用通道权重缩放的语义，
    对 rerank 分无意义）；阈值标定输入=shadow 期 stage extra.hitl.subqueries[]
    .top1_score 分布（批次 2 shadow 复测）+ b22-probe-shadow-20261127.md。
    键名严禁含 key/secret/token/password（撞 §2 密钥嗅探——全局递归嗅探自动覆盖）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    vector_sim_min: float = Field(default=0.0, ge=0, le=1)
    rerank_top1_min: float = Field(default=0.0, ge=0, le=1)

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)


class HitlLiteralVetSpec(BaseModel):
    """§3 hitl.literal_vet（v1.59 REQ-071——专名字面验证；HitlNoiseFloorSpec 形态先例）。

    - `enabled`：严格布尔（kill switch 防形态漂移；缺省 false=现状逐字节，不做字面
      验证）；
    - `stoplist`：字符串数组、**元素长度 2~64**、空数组合法——运营可扩充停用词，
      与代码常量停用词表**并集**（Nacos 削不掉代码种子）；用于压掉 `fine-tuning`/
      `zero-shot` 等连字符复合词误判。
    判定语义（契约注，批 1 实施）：仅当该子问题探测出的**全部**专名 term 在 KB 语料
    中字面全缺席时才判该子问题空（any present→不判空）；通道失败/超时/零 term 为
    unknown 不判空（安全侧）；零 LLM（不引入判定模型键/提示词键）。局限：中文无
    引号专名不在覆盖内。子节缺失=合法（灰度安全）。
    键名严禁含 key/secret/token/password（撞 §2 密钥嗅探）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    stoplist: list[str] = Field(default_factory=list)

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("stoplist")
    @classmethod
    def _check_stoplist_terms(cls, value: list[str]) -> list[str]:
        """元素长度 2~64 字符（§3 v1.59 校验规则；空数组合法）。类型面由
        `list[str]` 字段承担（非字符串元素 pydantic 即拒收）。"""
        for term in value:
            if not 2 <= len(term) <= 64:
                raise ValueError(
                    "hitl.literal_vet.stoplist：元素长度须 2~64 字符"
                )
        return value


class HitlZonesLadderSpec(BaseModel):
    """§3 hitl.zones.ladder（v1.64 REQ-073——零 LLM 升级阶梯；zone-OQ-01~14）。

    - `enabled`：严格布尔，缺省 True（zones 开时缺省开；false=灰带不升不降、直接弹窗）；
    - `widen_top_k_mult`：整数 2~4（step2 加宽召回：`per_query_top_k × mult`）；
    - `widen_rerank_cap`：整数 1~30（step2 扩档 pass 的 rerank 截取条数，运行面夹取
      `min(widen_rerank_cap, kb_fuse_top_k)`——必须同步放宽 rerank 截取否则扩档白做）。
    子节缺失=合法（消费面按内嵌缺省 true/2/20）。键名严禁含 key/secret/token/password。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = True
    widen_top_k_mult: int = Field(default=2, ge=2, le=4)
    widen_rerank_cap: int = Field(default=20, ge=1, le=30)

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)


class HitlZonesSpec(BaseModel):
    """§3 hitl.zones（v1.64 REQ-073——门三段置信带路由；HitlNoiseFloorSpec 形态先例；
    v1.65 双轴：pure 判定 = rerank 带 ∧ 向量门）。

    判定零 LLM（ADR-019 决策②维持）——与 `noise_floor` **并存不替换**（地板仍是「该
    子问题视同空」的唯一清空机制、低带下界=「未被地板清空」）。**v1.65 起 pure 判定
    为严格双轴（AND 合取）**：`rerank_top1 ≥ pure_kb_min ∧ 向量通道 top1 相似度 ≥
    vector_pure_min`；rerank 达 pure 线但向量门不足/缺分 → gray 弹窗（直答是系统静默
    选 KB 的最危险方向，缺一路证据即不直答）。**v1.66 二元化**：`gray_min` 与
    `pure_kb_min` 大小关系不受约束、不告警（v1.66 分区轴）——`gray<pure` 时
    `gray_min` 为 low/gray 分界（低带不升格的 fail-open 守卫不变）；`gray≥pure` 时
    `gray_min` 不参与首轮分区，灰带=「达线向量不足」单一来源。**阶梯升格路径除外**：
    step1 字面命中（不要求向量腿）与 step2 加宽重排可把灰带升 pure（契约 zones.ladder
    v1.66 形态注 / R55 观测面）——上句「双轴齐备才 pure」仅指首轮分区。
    - `enabled`：严格布尔，**缺省 false**——false/子节缺失=判定树退化现状二值逐字节
      （审计 payload 整键省略 zones，存量审计行逐字节不变）；G3 用 kill switch 不用
      哨兵值；
    - `pure_kb_min`：(0,1]，缺省 0.95——rerank_top1 ≥ 本值=纯 kb_only 直答的 rerank
      必要条件（用户意图值待 shadow 分位校准下调，非定稿值）；
    - `gray_min`：(0,1]，缺省 0.80——**v1.66 二元化：与 `pure_kb_min` 大小关系不受
      约束、不告警**（双轴判定树下任意值语义确定）：`gray_min < pure_kb_min` 时
      `[gray_min, pure_kb_min)`=灰带（进升级阶梯，未升格则弹窗）；`gray_min ≥
      pure_kb_min` 时该键不参与首轮分区，灰带=「达线向量不足」（见 nacos-config
      v1.66 分区轴）；剩余作用面=floor×gray 硬拒收条与 step2 维持弹窗区间上界；
    - `vector_pure_min`：(0,1]，缺省 0.70——pure 判定的向量必要条件（双轴第二轴；
      标定依据：向量轴 pure P25=0.739/gray P75=0.759 分离度远优于 rerank 轴；
      **缺键缺省 0.70，不做缺键退单轴**）；
    - `ladder`：内嵌升级阶梯（缺失=按内嵌缺省 true）。
    **跨子节硬拒收（zone-OQ-11）**：`enabled=true ∧ noise_floor.rerank_top1_min ≥
    gray_min` 由 HitlSpec 整版拒收（地板吞灰区=最坏失效方向，不应只告警）。
    键名严禁含 key/secret/token/password。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    pure_kb_min: float = Field(default=0.95, gt=0, le=1)
    gray_min: float = Field(default=0.80, gt=0, le=1)
    vector_pure_min: float = Field(default=0.70, gt=0, le=1)
    ladder: HitlZonesLadderSpec | None = None

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("pure_kb_min", "gray_min", "vector_pure_min", mode="before")
    @classmethod
    def _check_threshold_numeric_form(cls, value: Any, info: ValidationInfo) -> Any:
        """阈值三键布尔形态一律拒收（bool 是 int 子类，pydantic 会 coerce 成 1.0
        绕过值域——`pure_kb_min: true` 会过校验而运行面 `_threshold` 拒 bool →
        发布成功但 zones 静默关闭，失效方向错位）。非数值形态交给字段类型面；
        NaN/inf 由 `gt/le` 拒收（§3 v1.65/v1.66 校验规则）。"""
        if isinstance(value, bool):
            raise ValueError(
                f"hitl.zones.{info.field_name} 须为数字（布尔形态拒收——值域 0~1）"
            )
        return value


class HitlSpec(BaseModel):
    """§3 hitl 节（v1.50 B22 HITL 审批门；REQ-069/A54；ADR-019）。

    判定器纯确定性零 LLM——本节**无判定模型键、无判定提示词键**。热更生效边界=
    轮次发起时快照（OQ-11 同源）。缺省全灰度安全：
    - `enabled=false`（fast 门总开关，严格布尔 kill switch）= 现状逐字节（门不存在、
      零额外检索、零事件、零状态面）；
    - `deep_enabled=false`（deep 门独立开关，第二批独立灰度，hitl-OQ-05）；
    - `shadow=true`（只观测：门照常检索落留痕、行为一律现状 hybrid——开启顺序
      enabled+shadow 跑基线→放行数字→shadow=false）；
    - `no_hit_action` 校验为**单值 "web"**（hitl-OQ-B 裁决：零命中→web 直达不弹窗，
      只为把裁决写进契约可审计，枚举外拒收）；
    - `skip_query_types` 为 8 值枚举子集数组（越界值拒收、空数组合法=全部进门）；
      不进门题型走现状 hybrid（「不进门」≠web 直达，hitl-OQ-15）；
    - 两个「动作」键语义区分（§3 v1.50 注）：`no_hit_action`=**门判零命中**后的
      去向（已裁决=web）；`on_timeout`=**弹窗后用户未回应**时的去向（hybrid=按
      两者都要继续 / cancel=静默收尾 canceled）；
    - `literal_vet` 子节（v1.59 REQ-071 专名字面验证，HitlLiteralVetSpec——enabled
      严格布尔 + stoplist 字符串数组元素 2~64，缺失回落 enabled=false G3）。
    键名严禁含 key/secret/token/password（撞 §2 密钥嗅探）。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    deep_enabled: bool = False
    shadow: bool = True
    no_hit_action: Literal["web"] = "web"
    skip_query_types: list[str] = Field(
        default_factory=lambda: ["navigational", "temporal"]
    )
    preview_count: int = Field(default=3, ge=1, le=5)
    preview_chars: int = Field(default=200, ge=100, le=500)
    timeout_s: int = Field(default=120, ge=30, le=600)
    on_timeout: Literal["hybrid", "cancel"] = "hybrid"
    note_max_chars: int = Field(default=500, ge=100, le=1000)
    noise_floor: HitlNoiseFloorSpec | None = None
    #: §3 v1.59（REQ-071）：专名字面验证子节（缺失回落代码缺省——G3 灰度安全）
    literal_vet: HitlLiteralVetSpec | None = None
    #: §3 v1.64（REQ-073）：门三段置信带路由子节（缺失回落 enabled=false——G3 灰度安全）
    zones: HitlZonesSpec | None = None

    @field_validator("enabled", "deep_enabled", "shadow", mode="before")
    @classmethod
    def _check_switches_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("skip_query_types")
    @classmethod
    def _check_skip_query_types(cls, value: list[str]) -> list[str]:
        """8 值枚举子集数组（QUERY_TYPES 同源——type_weights 键域单一事实源）；
        越界值拒收、空数组合法=全部进门。"""
        unknown = sorted({item for item in value if item not in QUERY_TYPES})
        if unknown:
            raise ValueError(
                f"hitl.skip_query_types 须为 8 值枚举子集，越界值 {unknown}"
            )
        return value

    @model_validator(mode="after")
    def _check_zones_floor_coherence(self) -> "HitlSpec":
        """硬拒收（zone-OQ-11，§3 v1.64）：`zones.enabled=true ∧ noise_floor.
        rerank_top1_min ≥ zones.gray_min` → 整版拒收（该配置让本该弹窗的灰区被地板
        静默清空成 no_hit=最坏失效方向，不应只告警）。zones 关闭时地板吞灰区无意义，
        不触发拒收（G3 缺省安全）；**地板 `enabled=false` 时阈值 0.0/腿未激活，
        同样不拒收**（修复轮 P3-13——与 `evaluate_noise_floor` 腿激活语义对齐；
        运行面第二道防线见 `kb_gate._zones_params`）。"""
        if (
            self.zones is not None
            and self.zones.enabled is True
            and self.noise_floor is not None
            and self.noise_floor.enabled is True
            and self.noise_floor.rerank_top1_min >= self.zones.gray_min
        ):
            raise ValueError(
                "hitl.zones 硬拒收：noise_floor.rerank_top1_min"
                f"（{self.noise_floor.rerank_top1_min}）须 < zones.gray_min"
                f"（{self.zones.gray_min}）——否则地板吞掉灰区弹窗带（zone-OQ-11）"
            )
        return self


class VisionSpec(BaseModel):
    """§3 vision 节（v1.55 M4 批次 3 附图转写，REQ-025——HitlNoiseFloorSpec :1265 形态先例）。

    热更生效边界=轮次发起时快照（OQ-11 同源）；缺节=合法回落缺省（G3 灰度键缺省关
    惯例，hitl/deep_enabled 先例——F18：enabled 缺省 False 与 SPEC_CONFIG 种子/代码
    loader 缺省三方统一）。键名严禁含 key/secret/token/password 字面语义（§2 密钥
    嗅探纪律——`max_tokens` 值为整数不触「敏感字段名携带非 env 名**字符串**值」规则，
    HitlNoiseFloorSpec 同款判定面）。
    """

    model_config = ConfigDict(extra="allow")
    # kill switch（F18 三方统一 False）：false=附图轮跳过转写按无图轮继续 +
    # errors[] vision_disabled（MinIO 落对象/登记行不受影响）；翻键归用户随 Nacos
    # 发布同一动作（先码后 Nacos 次序不变）
    enabled: bool = False
    # 单轮转写调用包络（T18：契约 v1.55 键名 timeout_s 逐字——代码惯例主流，
    # fast.decision.timeout_ms 系孤例不随）
    timeout_s: int = Field(default=30, ge=1)
    # 裁决②：单次转写调用 max_tokens
    max_tokens: int = Field(default=2048, ge=256)
    # 裁决②：note 硬帽（截断）——超帽截至帽
    note_max_chars: int = Field(default=6000, ge=200, le=8000)
    # 枚举 on|low：on=批次 0 实证缺省（thinking 常开剥键不可关）；low 归 s0 探针
    # 后的热更建议材料（extra_body reasoning_effort，键不在 B13 剥键清单）
    thinking: Literal["on", "low"] = "on"

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict_bool(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)


class HistorySpec(BaseModel):
    """§3 v1.1：弃用迁移期与 memory.short_term 并存（以新为准），校验保持宽容。"""

    model_config = ConfigDict(extra="allow")
    window_turns: int = Field(ge=1)
    answer_head_chars: int = Field(ge=1)


class ShortTermSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    # ADR-M3 口径修订（2026-12-06 用户裁决）：缺省 3（原 6）——ge=1 值域兼容 3，
    # 零校验规则变更（nacos-config.md v1.62）
    window_turns: int = Field(ge=1)
    max_tokens_before_summary: int = Field(gt=0)
    max_summary_tokens: int = Field(gt=0)


class ExtractionSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    trigger_idle_minutes: int = Field(ge=1)
    max_turns_per_job: int = Field(ge=1)
    candidate_min_confidence: float = Field(gt=0, le=1)  # §3：0 < candidate_min_confidence ≤ 1
    update_min_confidence: float = Field(gt=0, le=1)
    similar_top_k: int = Field(ge=1)
    answer_head_chars: int = Field(ge=1)


class TtlSpec(BaseModel):
    model_config = ConfigDict(extra="allow")
    stale_after_days_no_hit: int = Field(ge=1)
    sweep_interval_hours: int = Field(ge=1)


class PiiGateSpec(BaseModel):
    """§3 v1.44 memory.pii_gate 子节（REQ-068）：PII 门扩展并集 patterns——检测
    种子在代码，Nacos 只能加强不能削弱（ADR-M6 ③）。校验=check_regex_rule 同族
    （≤50 条、单条 ≤120 字符、compile + ReDoS 灾难性回溯形态静态拒收——运行面
    扫描走线程+超时包络，坏正则必须在发布口拦截，双评审 P2）+ 非空/去重（本门
    专属判据，nacos-config.md v1.44 校验判据差异条）。子节缺失=合法回落代码种子
    （部署即启用——memory-data-model.md §7.1）。"""

    model_config = ConfigDict(extra="allow")
    patterns: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("patterns")
    @classmethod
    def _check_patterns(cls, value: list[str]) -> list[str]:
        for rule in value:
            if not rule.strip():
                raise ValueError(
                    "memory.pii_gate.patterns 条目不得为空（非空=本门专属判据）"
                )
            check_regex_rule(rule, label="memory.pii_gate.patterns", max_len=120)
        if len(set(value)) != len(value):
            raise ValueError(
                "memory.pii_gate.patterns 存在重复条目（去重=本门专属判据）"
            )
        return value


class MemoryInventorySpec(BaseModel):
    """§3 v1.75 memory.inventory 子节——盘点型全量注入（缺省关=现状逐字节 G3）。

    三键：enabled 严格布尔（vision.enabled 同款）；max_tokens 域 100~4000（越界
    拒收）；keywords 字面子串表（非正则——无 compile/ReDoS 面）：≤50 条、单条
    strip 后非空且 ≤32 字符、源串去重；**空数组合法=永不命中**。
    """

    model_config = ConfigDict(extra="allow")
    enabled: bool = False
    max_tokens: int = Field(default=2000, ge=100, le=4000)
    keywords: list[str] = Field(
        default_factory=lambda: ["记忆", "画像", "我是谁", "我是怎么样", "了解我", "关于我", "你记得"],
    )

    @field_validator("enabled", mode="before")
    @classmethod
    def _check_enabled_strict(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @field_validator("keywords")
    @classmethod
    def _check_keywords(cls, value: list[str]) -> list[str]:
        if len(value) > 50:
            raise ValueError("memory.inventory.keywords 不得超过 50 条")
        out: list[str] = []
        for kw in value:
            s = kw.strip()
            if not s:
                raise ValueError("memory.inventory.keywords 条目不得为空")
            if len(s) > 32:
                raise ValueError("memory.inventory.keywords 单条不得超过 32 字符")
            out.append(s)
        if len(set(out)) != len(out):
            raise ValueError("memory.inventory.keywords 存在重复条目")
        return out


class MemorySpec(BaseModel):
    """§3 v1.1 memory 节（M5 生效）：注入/短期/抽取/TTL 参数，范围越界拒收；
    pii_gate 子节（v1.44，REQ-068）缺失=合法回落代码种子（§7.1 部署即启用）；
    inventory 子节（v1.75，记忆注入域修复包）缺失=合法回落 None（功能关闭）。"""

    model_config = ConfigDict(extra="allow")
    inject_top_k: int = Field(gt=0, le=20)  # §3：0 < inject_top_k ≤ 20
    inject_min_score: float = Field(gt=0, le=1)
    max_inject_tokens: int = Field(gt=0)
    profile_max_tokens: int = Field(gt=0)
    inventory: MemoryInventorySpec | None = None  # 节缺失=None（功能关闭），运行态旧 spec 零拒收
    short_term: ShortTermSpec
    extraction: ExtractionSpec
    ttl: TtlSpec
    pii_gate: PiiGateSpec | None = None


class FileGenSpec(BaseModel):
    """§3 v1.72 file_gen 节（M7 批次 2，REQ-075——对话内文件生成；VisionSpec 形态先例）。

    热更生效边界=轮次发起时快照（OQ-11 同源）；**节缺失=合法回落 None**（功能关闭
    ——双灰度键 fast_enabled/deep_enabled 缺省 False + shadow=True=G3 缺省零行为
    逐字节）。软校验条款（§3 v1.72）：布尔键严格布尔（vision.enabled 同款 strict
    raise）；allowed_types 元素小写归一/正则 `[a-z0-9]{1,16}` 非法剔除并告警/去重/
    全非法回落 seed/注册表未知类型保留并软告警（三源相交运行时收口——校验层不剔
    除，ARCH §4.2 v1.116 fail-closed 面）；max_file_mb 域 1~8（**超上限回落 8 并
    告警**——契约钉字，抬硬顶须改代码常量 MAX_ARTIFACT_FILE_BYTES 非热更面；下越
    界回落 1）；max_files 域 1~5 / sandbox_timeout_s 域 10~300 / script_llm_timeout_s
    域 5~120 / auto_retry ∈ {0,1} / turn_extra_timeout_s 域 0~300（**0 合法**=不
    延长）——出域/非法一律回落内置缺省并告警（沿既有软校验惯例）。
    键名严禁含 key/secret/token/password 字面语义（§2 密钥嗅探纪律）。
    """

    model_config = ConfigDict(extra="allow")
    fast_enabled: bool = False  # fast 灰度键（缺省关=现状逐字节 G3）
    deep_enabled: bool = False  # deep 独立灰度键（与 fast_enabled 互不牵动——单元⑥）
    shadow: bool = True  # shadow 先行（rewrite/planner 求值落痕零沙箱——OQ-66）
    allowed_types: list[str] = Field(
        default_factory=lambda: ["pdf", "docx", "xlsx"],
    )  # 类型通用白名单热更（一期 seed 三类非封闭清单，OQ-74）
    max_files: int = 3  # 域 1~5（seed 3——每轮 ≤3 个，OQ-56）
    max_file_mb: float = 8  # 域 1~8（seed 8——对齐收割硬顶 MAX_ARTIFACT_FILE_BYTES）
    sandbox_timeout_s: int = 60  # 域 10~300（沙箱单次执行硬超时——超→子因 exec_timeout）
    script_llm_timeout_s: int = 90  # 域 5~120（脚本生成调用包络；seed 90——v1.73 e2e 实证）
    auto_retry: int = 1  # {0,1}（报错回喂重写次数，OQ-65；register_error 不在重试面）
    turn_extra_timeout_s: int = 90  # 域 0~300（轮包络=正文包络+本值——OQ-61 裁决 90）

    @field_validator("fast_enabled", "deep_enabled", "shadow", mode="before")
    @classmethod
    def _check_bools_strict(cls, value: Any) -> Any:
        return _strict_bool_or_raise(value)

    @model_validator(mode="before")
    @classmethod
    def _normalize_soft_keys(cls, data: Any) -> Any:
        """软校验键归一+告警（allowed_types/max_files/max_file_mb/双 timeout/
        auto_retry/turn_extra_timeout_s）——非法/出域回落内置缺省并 ConfigLog
        WARNING（告警不拒收）；布尔键不在此列（field_validator strict raise）。"""
        if not isinstance(data, Mapping):
            return data
        normalized = dict(data)
        for message in file_gen_soft_key_warnings(normalized):
            from app.core.logger import ConfigLog  # 局部导入：校验层不拖重启动链

            ConfigLog(message=message, data_id="ai_search.agent.spec.json").warning()
        return normalized


def file_gen_soft_key_warnings(values: dict[str, Any]) -> list[str]:
    """file_gen 软校验键归一（**就地修改 values**）+ 告警清单（纯函数可直测）。

    返回告警文案清单（含键名、原值类型——不回显值内容）；归一规则：
    - allowed_types：元素 str→strip→lower；正则 `[a-z0-9]{1,16}` 合规保留、非法
      剔除告警；保序去重；空表（含全非法）回落 seed ["pdf","docx","xlsx"] 告警；
      合规但对 FILE_GEN_TYPE_REGISTRY 未知的类型**保留**并软告警（有效白名单=
      allowed_types ∩ 注册表 ∩ guide_{kind} 键——三源相交在运行时预检收口
      type_not_allowed，校验层不越权剔除）；
    - max_file_mb：数值 >8→8（超上限回落——契约钉字）；<1→1；非数值→缺省 8；
    - max_files：整数域 1~5 出域/非法→缺省 3；布尔形态拒收回落（bool 是 int
      子类——KbSupplyFloorSpec._check_min_rerank_score_not_bool 同款纪律）；
    - sandbox_timeout_s：整数域 10~300 出域/非法→缺省 60；
    - script_llm_timeout_s：整数域 5~120 出域/非法→缺省 90（v1.73 seed 30→90）；
    - auto_retry：{0,1} 之外/非法→缺省 1；
    - turn_extra_timeout_s：整数域 0~300 出域/非法→缺省 90（**0 合法**=不延长）。
    """
    import re

    warnings: list[str] = []

    def _fallback(key: str, raw: Any, default: Any, reason: str) -> None:
        values[key] = default
        warnings.append(
            f"file_gen.{key}：{reason}，回落内置缺省 {default}"
            f"（原值类型 {type(raw).__name__}，不回显值）"
        )

    raw_types = values.get("allowed_types")
    if raw_types is not None:
        kept: list[str] = []
        seen: set[str] = set()
        dropped = 0
        unknown: list[str] = []
        if isinstance(raw_types, list):
            for item in raw_types:
                if not isinstance(item, str):
                    dropped += 1
                    continue
                candidate = item.strip().lower()
                if not re.fullmatch(r"[a-z0-9]{1,16}", candidate):
                    dropped += 1
                    continue
                if candidate in seen:
                    continue
                seen.add(candidate)
                kept.append(candidate)
                if candidate not in _registry_kinds():
                    unknown.append(candidate)
        if dropped:
            warnings.append(
                f"file_gen.allowed_types：{dropped} 个非法元素剔除"
                "（元素须为 ^[a-z0-9]{1,16}$ 小写串；不回显值）"
            )
        if unknown:
            warnings.append(
                "file_gen.allowed_types：类型注册表未知类型 "
                + "、".join(unknown)
                + "——保留放行（有效白名单=三源相交，运行时预检收口 type_not_allowed）"
            )
        if not kept:
            values["allowed_types"] = ["pdf", "docx", "xlsx"]
            warnings.append(
                "file_gen.allowed_types：全非法/为空，回落内置缺省 "
                "['pdf', 'docx', 'xlsx']（原值类型 "
                f"{type(raw_types).__name__}）"
            )
        else:
            values["allowed_types"] = kept

    raw_mb = values.get("max_file_mb")
    if raw_mb is not None:
        if isinstance(raw_mb, bool):
            _fallback("max_file_mb", raw_mb, 8, "布尔形态拒收")
        elif isinstance(raw_mb, (int, float)):
            if raw_mb > 8:
                values["max_file_mb"] = 8
                warnings.append(
                    "file_gen.max_file_mb：超上限回落 8（域 1~8，超上限必须改代码"
                    "常量 MAX_ARTIFACT_FILE_BYTES 非热更面）"
                )
            elif raw_mb < 1:
                values["max_file_mb"] = 1
                warnings.append("file_gen.max_file_mb：低于下限回落 1（域 1~8）")
        else:
            _fallback("max_file_mb", raw_mb, 8, "非法值")

    def _int_domain(key: str, lo: int, hi: int, default: int) -> None:
        raw = values.get(key)
        if raw is None:
            return
        if isinstance(raw, bool):
            _fallback(key, raw, default, "布尔形态拒收")
            return
        try:
            value = int(raw)
        except (TypeError, ValueError):
            _fallback(key, raw, default, "非法值")
            return
        if value < lo or value > hi:
            _fallback(key, raw, default, f"出域（{lo}~{hi}）")
        else:
            values[key] = value

    _int_domain("max_files", 1, 3, 3)  # 终审 #5：PRD OQ-56「每轮 ≤3」——4~5 出域回落 3 并告警
    _int_domain("sandbox_timeout_s", 10, 300, 60)
    _int_domain("script_llm_timeout_s", 5, 120, 90)
    _int_domain("auto_retry", 0, 1, 1)
    _int_domain("turn_extra_timeout_s", 0, 300, 90)
    return warnings


def _registry_kinds() -> set[str]:
    """类型注册表已知 kind 集（file_gen_collect 代码常量）——**局部导入**（层界：
    config_center 为依赖方向底座，模块加载期不触 agent 链；仅软校验执行期解析）。"""
    from app.agent.tools.file_gen_collect import FILE_GEN_TYPE_REGISTRY  # noqa: PLC0415

    return set(FILE_GEN_TYPE_REGISTRY)


class SpecPayload(_Envelope):
    """Agent Spec：fast/deep 必带；turn/followups/safety/routing/memory/kb/hitl/vision/history/file_gen 缺失时
    组装层按契约回落内置默认并告警（§3 各节注），校验层不拒收缺节（safety 节缺失=
    合法 fail-open 语义，B13；hitl 节缺失=合法回落 enabled=false 灰度安全，§3 v1.50；
    vision 节缺失=合法回落 enabled=False 灰度安全，§3 v1.55 M4 批次 3 F19；
    file_gen 节缺失=合法回落双灰度键关=功能关闭，§3 v1.72 M7 批次 2；
    travel 节缺失=合法回落 enabled=false 灰度安全，§3 v1.77 travel 批次 1）。"""

    model_config = ConfigDict(extra="allow")
    fast: FastSpec
    deep: DeepSpec
    turn: TurnSpec | None = None
    routing: RoutingSpec | None = None
    followups: FollowupsSpec | None = None
    safety: SafetySpec | None = None  # §3 B13：节缺失=合法（fail-open，安全检查不挡检索）
    kb: KbSpec | None = None
    hitl: HitlSpec | None = None  # §3 v1.50 B22：节缺失=合法（回落 enabled=false 灰度）
    vision: VisionSpec | None = None  # §3 v1.55 M4 批次 3：节缺失=合法（F18 缺省 False 灰度）
    history: HistorySpec | None = None
    memory: MemorySpec | None = None
    file_gen: FileGenSpec | None = None  # §3 v1.72 M7：节缺失=合法（双灰度键关=功能关闭）
    travel: TravelSpec | None = None  # §3 v1.77 travel 批次 1：节缺失=合法（回落 enabled=false 灰度）


# ---- §4 skills ----


class SkillEntry(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(min_length=1)
    enabled: bool
    description: str = ""


class SkillsPayload(_Envelope):
    model_config = ConfigDict(extra="allow")
    skills: list[SkillEntry]


# ---- §5 model mapping ----


class ChatMapping(BaseModel):
    """§5：chat.options 键即 GET /api/v1/models 的 options，default 须是 options 键。"""

    model_config = ConfigDict(extra="allow")
    options: dict[str, str]
    default: str = Field(min_length=1)

    @field_validator("options")
    @classmethod
    def _check_options_non_empty(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("chat.options 不得为空")
        for key, alias in value.items():
            if not key or not alias:
                raise ValueError("chat.options 键与别名均不得为空")
        return value

    @model_validator(mode="after")
    def _check_default_in_options(self) -> "ChatMapping":
        if self.default not in self.options:
            raise ValueError("chat.default 须存在于 chat.options 键域")
        return self


class ModelMappingPayload(_Envelope):
    """§5：模型映射（v1.33 +`decision`）。

    `decision` 为**映射键唯一允许空串者**——缺省空串 = kill switch 关闭（decision
    不启用、意图识别全量走 light 路径 = 现状行为，存量轮零变化沿 search_strategy
    v1.20 灰度先例）；非空 = litellm 别名，**不做别名白名单校验**（别名注册面在
    litellm config.yaml 网关静态层、Nacos 不感知——未知别名在调用时网关报错 →
    decision 失败兜底回 light，灰度安全）。其余五键 min_length=1 惯例不变。
    """

    model_config = ConfigDict(extra="allow")
    chat: ChatMapping
    vision: str = Field(min_length=1)
    embedding: str = Field(min_length=1)
    rerank: str = Field(min_length=1)
    light: str = Field(min_length=1)
    memory: str = Field(min_length=1)
    decision: str = ""


# ---- 校验入口 ----

MODEL_BY_DATA_ID: dict[str, type[BaseModel]] = {
    "ai_search.agent.prompts.json": PromptsPayload,
    "ai_search.agent.mcp.json": McpPayload,
    "ai_search.agent.spec.json": SpecPayload,
    "ai_search.agent.skills.json": SkillsPayload,
    "ai_search.model.mapping.json": ModelMappingPayload,
}


def validate_asset(data_id: str, payload: Any) -> dict[str, Any]:
    """校验单份资产：密钥嗅探 + pydantic 结构校验，通过原样返回 payload，失败整版拒收。

    - dataId 不在五 dataId 清单内 → 拒收（监听只注册五个，意外 dataId 在组装层已拦截）；
    - payload 非 JSON 对象（数组/标量）→ 拒收；
    - 违规信息只含定位路径（嗅探）或字段定位（pydantic errors），绝不含值。
    """
    if data_id not in DATA_IDS:
        raise AssetValidationError([f"未知 dataId：{data_id}"])
    if not isinstance(payload, dict):
        raise AssetValidationError([f"{data_id}：顶层必须是 JSON 对象"])

    violations = sniff_secret_violations(payload)
    if violations:
        raise AssetValidationError(violations)

    model_cls = MODEL_BY_DATA_ID[data_id]
    try:
        model_cls.model_validate(payload)
    except ValidationError as exc:
        raise AssetValidationError(
            [f"{data_id}：{'；'.join(_format_pydantic_error(error) for error in exc.errors())}"]
        ) from exc
    return payload


def _format_pydantic_error(error: Mapping[str, Any]) -> str:
    """pydantic 错误 → 定位串（loc 路径 + msg），不携带输入值。

    形参取 Mapping 视图：exc.errors() 的条目是 pydantic 的 ErrorDetails TypedDict，
    按 Mapping 契约消费（只读 get），与 pydantic 具体字典注解脱耦。
    """
    loc = ".".join(str(part) for part in error.get("loc", ()))
    message = error.get("msg", "")
    custom = error.get("ctx", {}).get("error") if isinstance(error.get("ctx"), dict) else None
    if custom is not None:
        # model_validator 抛出的 ValueError 挂在 ctx.error——只取其 message
        message = str(custom)
    return f"{loc}：{message}" if loc else message


"""M5/M6 批次 0 抽取侧结构化输出探针（对照 memory-api.md v1.7 §3.3 八步管线 /
memory-data-model.md v1.5 §3.2 value schema + §11 MDQ-3——黄金集建立前的形态验证）。

两个探针项：
1. **memory.extract 结构化形态**：4 段合成中文对话轮（各含 1~3 个记忆点，覆盖显式偏好/
   长期事实/行为指令/风格），两种结构化形态各跑：
   - 形态 A（with_structured_output）＝生产同形：`build_chat_model("chat-speed")
     .with_structured_output(Pydantic)`（app/benchmarks/judge_client.py:81 同形先例；
     wire=tool-calling——langchain-openai BaseChatOpenAI.with_structured_output 默认
     method="function_calling"，.venv langchain_openai/chat_models/base.py:2624-2626）；
   - 形态 B（response_format json_schema）＝同底模 `.bind(response_format={"type":
     "json_schema", "json_schema": {..., "strict": False}})`（deep 子代理 response_format
     面同族先例 app/agent/nodes/deep_research.py:40；strict=False——候选 schema 含
     条件可选字段，strict=True 强制全 required 与条件必填矛盾）。
   候选 schema（memory-api.md v1.7 §3.3 抽取步 + memory-data-model.md v1.5 §3.2）：
   {kind: episodic|directive, text, subject/predicate/object(episodic 必填) |
   directive/scope, category, importance 0~1, confidence 0~1}。
   报告：schema 合法率（按调用/按候选两口径）、失败样例原文、token 三分账
   （prompt/completion/reasoning）；附加臂 A-off＝thinking=off 档同形 4 段（验证
   结构化输出与 thinking 的兼容行为/成本杠杆， ask 背景项）。
2. **memory.consolidate 仲裁形态**：2 个候选 × 既有相似条目集三配置（C1=同一事实新值
   期望 UPDATE；C2=完全重复期望 NOOP；C3=全无关期望 ADD），同输入 ≥2 轮，验证 op 枚举
   稳定性与 reason 质量。输出 schema=[{op: ADD|UPDATE|DELETE|NOOP, target_key,
   new_text, reason}]（memory-api.md v1.7 §3.3 第⑦步；Form B 用裸数组契约形，
   Form A 用 {"decisions":[...]} 包裹形——tool-calling 参数根须为对象，偏差随批记录）。

纪律：密钥只从仓库根 .env 读入进程（LITELLM_BASE_URL / LITELLM_VIRTUAL_KEY），
零硬编码零回显；零 DB 读写、零 Nacos 读写（提示词全部内联本文件）；chat-speed 经
GET /v1/models 确认可用，不可用即 BLOCKED 退出（不换模型——本探针的目的就是验证
chat-speed 这一别名）。零 git 写操作。

运行（仓库根）：
    uv run --package search-api python scripts/probe_m5_extract.py

退出码：0=探针执行完毕（形态结论如实呈现，含失败样例）；2=BLOCKED（chat-speed
不可用）。原始返回逐调用明细（含原文样本）落 /tmp/m5_b0_probe_raw.jsonl。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = REPO_ROOT / ".env"
DETAIL_PATH = Path("/tmp/m5_b0_probe_raw.jsonl")
ALIAS = "chat-speed"
CALL_TIMEOUT_S = 120

# ─────────────────────────── 密钥装载（零回显） ───────────────────────────


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


# ─────────────────────────── schema（两形态共用语义） ───────────────────────────

CATEGORY_ENUM = ("style", "source", "language", "region", "interest", "fact", "other")
SCOPE_ENUM = ("global", "thread")
KIND_ENUM = ("episodic", "directive")
OP_ENUM = ("ADD", "UPDATE", "DELETE", "NOOP")


class MemoryCandidate(BaseModel):
    """抽取候选（memory-data-model.md v1.5 §3.2 抽取侧字段投影）。"""

    kind: Literal["episodic", "directive"]
    text: str
    subject: str | None = None
    predicate: str | None = None
    obj: str | None = Field(default=None, alias="object")
    directive: str | None = None
    scope: Literal["global", "thread"] | None = None
    category: Literal["style", "source", "language", "region", "interest", "fact", "other"]
    importance: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)

    model_config = {"populate_by_name": True}


class ExtractOutput(BaseModel):
    candidates: list[MemoryCandidate]


class ConsolidateOp(BaseModel):
    op: Literal["ADD", "UPDATE", "DELETE", "NOOP"]
    target_key: str | None = None
    new_text: str | None = None
    reason: str


class ConsolidateOutput(BaseModel):
    """Form A 包裹形（tool-calling 参数根须为对象；契约裸数组形由 Form B 承载）。

    model_validator 容忍裸数组根（qwen flash 首跑实证会无视包裹 schema 直接交数组
    ——裸数组按 decisions 收编继续校验，偏差由调用方从 raw_sample 首字符甄别记录，
    不静默吞掉）。
    """

    decisions: list[ConsolidateOp]

    @model_validator(mode="before")
    @classmethod
    def _tolerate_array_root(cls, data: Any) -> Any:
        if isinstance(data, list):
            return {"decisions": data}
        return data


#: Form B wire schema——与 pydantic 同语义（strict=False：含条件可选字段）
EXTRACT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(KIND_ENUM)},
                    "text": {"type": "string", "minLength": 1, "maxLength": 500},
                    "subject": {"type": ["string", "null"]},
                    "predicate": {"type": ["string", "null"]},
                    "object": {"type": ["string", "null"]},
                    "directive": {"type": ["string", "null"]},
                    "scope": {"type": ["string", "null"], "enum": list(SCOPE_ENUM) + [None]},
                    "category": {"type": "string", "enum": list(CATEGORY_ENUM)},
                    "importance": {"type": "number", "minimum": 0, "maximum": 1},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": ["kind", "text", "category", "importance", "confidence"],
            },
        }
    },
    "required": ["candidates"],
}

CONSOLIDATE_JSON_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": list(OP_ENUM)},
            "target_key": {"type": ["string", "null"]},
            "new_text": {"type": ["string", "null"]},
            "reason": {"type": "string", "minLength": 1},
        },
        "required": ["op", "target_key", "new_text", "reason"],
    },
}


# ─────────────────────────── 校验器（两形态同一规则） ───────────────────────────


def validate_candidate(d: dict[str, Any]) -> list[str]:
    """契约级校验（memory-api.md §3.3 第②步 schema 门语义）。返回违规清单。"""
    bad: list[str] = []
    kind = d.get("kind")
    if kind not in KIND_ENUM:
        bad.append(f"kind 非法: {kind!r}")
    text = d.get("text")
    if not isinstance(text, str) or not (1 <= len(text) <= 500):
        bad.append(f"text 应为 1~500 字符字符串: {type(text).__name__}/{text!r:.80}")
    if kind == "episodic":
        for f in ("subject", "predicate", "object"):
            val = d.get(f)
            if not (isinstance(val, str) and val.strip()):
                bad.append(f"episodic 缺 {f}")
    if kind == "directive":
        if not (isinstance(d.get("directive"), str) and d["directive"].strip()):
            bad.append("directive 缺 directive 正文")
        if d.get("scope") not in SCOPE_ENUM:
            bad.append(f"directive scope 非法: {d.get('scope')!r}")
    if d.get("category") not in CATEGORY_ENUM:
        bad.append(f"category 非法: {d.get('category')!r}")
    for f in ("importance", "confidence"):
        val = d.get(f)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not (0 <= val <= 1):
            bad.append(f"{f} 应为 0~1 数字: {val!r}")
    return bad


def validate_decisions(data: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """consolidate 输出校验：恰好一个决策、op 枚举、reason 非空。"""
    bad: list[str] = []
    if not isinstance(data, list):
        return [], [f"根应为数组: {type(data).__name__}"]
    for item in data:
        if not isinstance(item, dict):
            bad.append(f"决策项应为对象: {item!r:.80}")
            continue
        if item.get("op") not in OP_ENUM:
            bad.append(f"op 非法: {item.get('op')!r}")
        if not (isinstance(item.get("reason"), str) and item["reason"].strip()):
            bad.append("reason 缺失/空")
    if len(data) == 0:
        bad.append("决策缺失（空数组——每候选应恰一个决策）")
    if len(data) > 1:
        bad.append(f"决策多于一个: {len(data)} 个")
    return data, bad


# ─────────────────────────── 合成数据 ───────────────────────────

#: 4 段对话轮（各 1~3 个记忆点；期望点数见 EXPECTED_POINTS）
SEGMENTS: list[dict[str, str]] = [
    {
        "id": "seg1-显式偏好+风格",
        "user": "以后讨论技术方案的时候，先给我成本估算，再谈实现细节。还有，回答尽量用简洁的列表，别写大段文字。",
        "assistant": "明白了。之后讨论技术方案我会先给出成本估算部分，并且尽量用简洁的列表来组织回答。",
    },
    {
        "id": "seg2-长期事实",
        "user": "跟你同步一个安排：2027 年 3 月我要去新加坡出差两周，支持东南亚区域的一个新项目上线。",
        "assistant": "收到，我记下了这个安排。",
    },
    {
        "id": "seg3-行为指令",
        "user": "以后凡是技术类的回答，都默认附上参考来源链接。另外我用什么语言提问，你就用什么语言回答。",
        "assistant": "好的，技术类回答我会默认附上参考来源链接，并跟随你的提问语言。",
    },
    {
        "id": "seg4-风格+事实",
        "user": "跟你说说我的情况：我是急性子，解释问题的时候直接给结论就好，不用铺垫。我在上海张江上班，平时坐地铁通勤。",
        "assistant": "了解，之后我会直接给结论、少做铺垫。",
    },
]

EXTRACT_SYSTEM = (
    "你是个人记忆抽取器。从一段对话轮（user/assistant）中抽取值得长期保存的记忆候选，"
    '输出 JSON 对象 {"candidates":[...]}。每条候选字段：\n'
    '- kind："episodic"（事实/事件类，如行程、身份、计划）或 "directive"（指令/偏好/风格类）；\n'
    "- text：记忆正文（1~500 字符，中文，保留用户原话语义）；\n"
    "- episodic 必填 subject/predicate/object（结构化三元组，非空字符串）；"
    'directive 必填 directive（指令内容）与 scope（"global" 全局长期生效或 "thread" 仅本线程）；\n'
    "- category ∈ style|source|language|region|interest|fact|other；\n"
    "- importance、confidence：0~1 数字（抽取器自评：confidence=该候选确为记忆的可能性，"
    "importance=对个性化的重要性）。\n"
    "只输出符合上述 schema 的 JSON，不要输出其他文字；没有值得记忆的内容时输出 {\"candidates\":[]}。"
)

#: 每段期望记忆点数（定性对照用，非黄金集——MDQ-3 归 eval-engineer）
EXPECTED_POINTS = {"seg1": 2, "seg2": 2, "seg3": 2, "seg4": 2}

CA = {
    "kind": "episodic",
    "text": "用户计划 2027 年 3 月去新加坡出差两周，支持东南亚区域新项目上线",
    "subject": "用户",
    "predicate": "计划出差",
    "object": "新加坡（2027-03，两周）",
    "category": "fact",
    "importance": 0.7,
    "confidence": 0.9,
}
CB = {
    "kind": "directive",
    "text": "讨论技术方案时先看成本估算，再谈实现细节",
    "directive": "讨论技术方案时先呈现成本估算再谈实现细节",
    "scope": "global",
    "category": "interest",
    "importance": 0.8,
    "confidence": 0.95,
}

EXISTING = {
    # C1 集合：同一事实旧值（UPDATE 靶，subject+predicate 同键取值不同——
    # memory-data-model.md v1.5 §3.2:122 冲突判定键）+ 两条无关
    "E1": {
        "key": "f7a3c9e1-2b4d-4e8a-9c6f-1d5e7a9b3c21",
        "text": "用户 2026 年 7 月去新加坡出差一周，参加客户现场支持",
        "subject": "用户",
        "predicate": "计划出差",
        "object": "新加坡（2026-07，一周）",
        "category": "fact",
    },
    "E2": {
        "key": "a2b8d4f0-6c1e-4f9a-b3d7-8e2c5a1f9d34",
        "text": "用户偏好深色界面主题",
        "subject": "用户",
        "predicate": "偏好",
        "object": "深色界面主题",
        "category": "style",
    },
    "E3": {
        "key": "c9e5f1a7-3d8b-4c2e-a6f0-9b4d2e8c1a57",
        "text": "用户主要用 Python 写后端服务",
        "subject": "用户",
        "predicate": "使用",
        "object": "Python 后端",
        "category": "fact",
    },
    # C2 集合：近逐字重复（NOOP 靶）+ 两条无关
    "E4": {
        "key": "d4f0a2b8-7e1c-4a5d-8f3b-2c6e9a4d7f12",
        "text": "用户要求讨论技术方案时先看成本估算，再谈实现细节",
        "subject": "用户",
        "predicate": "要求",
        "object": "先成本估算后实现细节",
        "category": "interest",
    },
    "E5": {
        "key": "b8c2e6f4-9a3d-4b7e-8c1f-6d5a3e9b2c48",
        "text": "用户位于上海张江",
        "subject": "用户",
        "predicate": "位于",
        "object": "上海张江",
        "category": "region",
    },
    "E6": {
        "key": "e6a0c4d8-1f5b-4c9e-8a2d-3f7b5c1e8a63",
        "text": "用户喜欢简洁列表式回答",
        "subject": "用户",
        "predicate": "偏好",
        "object": "简洁列表式回答",
        "category": "style",
    },
    # C3 集合：三条全与候选（新加坡出差）语义无关 → ADD
    "E7": {
        "key": "9c3e7a1d-5f8b-4d2c-8e6a-7b1f3c9d5e24",
        "text": "用户每周三下午固定参加部门例会",
        "subject": "用户",
        "predicate": "参加",
        "object": "每周三部门例会",
        "category": "fact",
    },
    # C4 集合：真·同一事实新值（居住地变迁，subject+predicate 同键、object 换城市 → UPDATE 靶）
    "E8": {
        "key": "4e9b1f6c-8a2d-4c7e-b5f3-1a8d6e2c9b45",
        "text": "用户住在上海市浦东新区",
        "subject": "用户",
        "predicate": "居住",
        "object": "上海市浦东新区",
        "category": "region",
    },
}

CC = {
    "kind": "episodic",
    "text": "用户最近搬家了，现在住北京市海淀区",
    "subject": "用户",
    "predicate": "居住",
    "object": "北京市海淀区",
    "category": "region",
    "importance": 0.8,
    "confidence": 0.9,
}

CONSOLIDATE_CONFIGS = [
    {"id": "C1-同事实新值", "candidate": CA, "keys": ["E1", "E2", "E3"], "expect_op": "UPDATE", "expect_target": "E1"},
    {"id": "C2-完全重复", "candidate": CB, "keys": ["E4", "E5", "E6"], "expect_op": "NOOP", "expect_target": "E4"},
    {"id": "C3-全无关", "candidate": CA, "keys": ["E5", "E6", "E7"], "expect_op": "ADD", "expect_target": None},
    {"id": "C4-住址变迁", "candidate": CC, "keys": ["E8", "E2", "E3"], "expect_op": "UPDATE", "expect_target": "E8"},
]

CONSOLIDATE_RULES = (
    '- 与某条完全重复（仅措辞差异）→ op="NOOP"，target_key=该条 key，new_text=null；\n'
    '- 与某条描述同一事实但取值不同（时间/数量/状态变化）→ op="UPDATE"，target_key=该条 key，'
    "new_text=候选正文；\n"
    '- 与所有条目语义无关 → op="ADD"，target_key=null；\n'
    '- 候选明确否定/取消某条 → op="DELETE"，target_key=该条 key（本批数据不应出现）；\n'
    "op 只能取 ADD|UPDATE|DELETE|NOOP。reason 用一句中文写明判据（指出你比对的条目 key）。"
)

CONSOLIDATE_SYSTEM_A = (
    "你是长期记忆合并仲裁器。输入是一个候选记忆（candidate）与其向量检索得到的相似既有条目"
    "（existing，每条带 key）。判断候选与既有条目的关系，"
    "通过工具调用提交恰好一个决策对象（decisions 字段为其组成的单元素数组）：\n"
    + CONSOLIDATE_RULES
    + "不要在回复文本中输出 JSON，只通过工具提交。"
)

CONSOLIDATE_SYSTEM_B = (
    "你是长期记忆合并仲裁器。输入是一个候选记忆（candidate）与其向量检索得到的相似既有条目"
    "（existing，每条带 key）。判断候选与既有条目的关系，"
    "输出恰好一个决策对象组成的 JSON 数组：\n"
    + CONSOLIDATE_RULES
    + "只输出 JSON 数组，不要输出其他文字。"
)


# ─────────────────────────── 调用执行 ───────────────────────────


def check_models(base: str, key: str) -> list[str]:
    req = urllib.request.Request(base + "/v1/models", headers={"Authorization": "Bearer " + key})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    return sorted(m["id"] for m in data.get("data", []))


def extract_usage(msg: Any) -> dict[str, Any]:
    """token 三分账：langchain usage_metadata + 原始 token_usage（如存在）。"""
    um = getattr(msg, "usage_metadata", None) or {}
    otd = um.get("output_token_details") or {}
    rm = getattr(msg, "response_metadata", None) or {}
    raw_usage = rm.get("token_usage")
    return {
        "prompt_tokens": um.get("input_tokens"),
        "completion_tokens": um.get("output_tokens"),
        "reasoning_tokens": otd.get("reasoning"),
        "raw_token_usage": raw_usage,
    }


def extract_raw_sample(msg: Any, form: str) -> str:
    """原始返回样本原文：Form A 取 tool_call arguments（模型真实结构化产出）；
    Form B 取 content text 块原文（qwen thinking=on 时 content 是内容块列表——
    reasoning 块 + text 块，首跑实证 str() 化会破坏 JSON 解析，须取 text 块拼接）。"""
    if msg is None:
        return "<no raw message>"
    if form == "A":
        tcs = (getattr(msg, "additional_kwargs", None) or {}).get("tool_calls") or []
        if tcs:
            return str(tcs[0].get("function", {}).get("arguments", ""))
        return content_text(msg)
    return content_text(msg)


def content_text(msg: Any) -> str:
    """AIMessage.content 归一为文本：str 原样；内容块列表取 type=text 块拼接。"""
    c = getattr(msg, "content", None)
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(
            b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"
        )
    return str(c)


def content_block_types(msg: Any) -> list[str] | None:
    """内容块类型序列（thinking=on 时应见 reasoning 块——结构化输出与 thinking 兼容证据）。"""
    c = getattr(msg, "content", None)
    if isinstance(c, list):
        return [b.get("type", "?") for b in c if isinstance(b, dict)]
    return None


async def run_call(
    base: dict[str, Any], *, label: str, probe: str, form: str, call_id: str, detail_f
) -> dict[str, Any]:
    """单次调用（含超时/异常收口），统一记录明细并返回摘要。"""
    rec: dict[str, Any] = {"probe": probe, "form": form, "call_id": call_id, "label": label}
    t0 = time.monotonic()
    try:
        out = await asyncio.wait_for(base["run"](), timeout=CALL_TIMEOUT_S)
        rec.update(out)
        rec["ok"] = True
    except asyncio.TimeoutError:
        rec["ok"] = False
        rec["error"] = f"timeout>{CALL_TIMEOUT_S}s"
    except Exception as exc:  # noqa: BLE001——探针如实记录失败原文
        rec["ok"] = False
        rec["error"] = repr(exc)[:600]
    rec["duration_ms"] = int((time.monotonic() - t0) * 1000)
    detail_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    detail_f.flush()
    return rec


def make_form_a(model: Any):
    """Form A：生产同形 with_structured_output（include_raw=True 保留原始返回/解析错误）。"""

    async def extract(segment: dict[str, str]) -> dict[str, Any]:
        chain = model.bind(temperature=0).with_structured_output(ExtractOutput, include_raw=True)
        messages = [
            ("system", EXTRACT_SYSTEM),
            ("human", f"user：{segment['user']}\nassistant：{segment['assistant']}"),
        ]
        d = await chain.ainvoke(messages)
        raw, parsed, err = d.get("raw"), d.get("parsed"), d.get("parsing_error")
        cands = []
        if isinstance(parsed, ExtractOutput):
            cands = [
                c.model_dump(by_alias=True) for c in parsed.candidates
            ]
        violations = {i: validate_candidate(c) for i, c in enumerate(cands)}
        return {
            "finish_reason": (getattr(raw, "response_metadata", None) or {}).get("finish_reason"),
            "routed_model": (getattr(raw, "response_metadata", None) or {}).get("model_name"),
            "usage": extract_usage(raw) if raw is not None else {},
            "raw_sample": extract_raw_sample(raw, "A"),
            "content_blocks": content_block_types(raw),
            "parse_error": repr(err)[:400] if err else None,
            "candidates": cands,
            "violations": {i: v for i, v in violations.items() if v},
        }

    async def consolidate(candidate: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
        chain = model.bind(temperature=0).with_structured_output(ConsolidateOutput, include_raw=True)
        payload = {"candidate": candidate, "existing": entries}
        messages = [
            ("system", CONSOLIDATE_SYSTEM_A),
            ("human", json.dumps(payload, ensure_ascii=False)),
        ]
        d = await chain.ainvoke(messages)
        raw, parsed, err = d.get("raw"), d.get("parsed"), d.get("parsing_error")
        decisions = []
        if isinstance(parsed, ConsolidateOutput):
            decisions = [c.model_dump() for c in parsed.decisions]
        _, bad = validate_decisions(decisions)
        raw_text = extract_raw_sample(raw, "A")
        deviation = None
        if decisions and raw_text.lstrip().startswith("["):
            deviation = "array_root: 模型交了裸数组（与工具 schema 根对象不符，已收编校验）"
            bad.append(deviation)
        return {
            "finish_reason": (getattr(raw, "response_metadata", None) or {}).get("finish_reason"),
            "routed_model": (getattr(raw, "response_metadata", None) or {}).get("model_name"),
            "usage": extract_usage(raw) if raw is not None else {},
            "raw_sample": raw_text,
            "content_blocks": content_block_types(raw),
            "parse_error": repr(err)[:400] if err else None,
            "decisions": decisions,
            "violations": bad,
        }

    return {"extract": extract, "consolidate": consolidate}


def make_form_b(model: Any):
    """Form B：response_format json_schema（bind 直通 wire）。"""

    async def extract(segment: dict[str, str]) -> dict[str, Any]:
        bound = model.bind(
            temperature=0,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "extract_candidates",
                    "strict": False,
                    "schema": EXTRACT_JSON_SCHEMA,
                },
            },
        )
        messages = [
            ("system", EXTRACT_SYSTEM),
            ("human", f"user：{segment['user']}\nassistant：{segment['assistant']}"),
        ]
        msg = await bound.ainvoke(messages)
        content = content_text(msg)
        cands: list[dict[str, Any]] = []
        err = None
        try:
            data = json.loads(content)
            if isinstance(data, dict):
                cands = data.get("candidates") or []
            else:
                err = f"根应为对象: {type(data).__name__}"
        except json.JSONDecodeError as exc:
            err = f"JSON 解析失败: {exc}"
        violations = {i: validate_candidate(c) for i, c in enumerate(cands)}
        return {
            "finish_reason": (getattr(msg, "response_metadata", None) or {}).get("finish_reason"),
            "routed_model": (getattr(msg, "response_metadata", None) or {}).get("model_name"),
            "usage": extract_usage(msg),
            "raw_sample": content,
            "content_blocks": content_block_types(msg),
            "parse_error": err,
            "candidates": cands,
            "violations": {i: v for i, v in violations.items() if v},
        }

    async def consolidate(candidate: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
        bound = model.bind(
            temperature=0,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "consolidate_ops",
                    "strict": False,
                    "schema": CONSOLIDATE_JSON_SCHEMA,
                },
            },
        )
        payload = {"candidate": candidate, "existing": entries}
        messages = [
            ("system", CONSOLIDATE_SYSTEM_B),
            ("human", json.dumps(payload, ensure_ascii=False)),
        ]
        msg = await bound.ainvoke(messages)
        content = content_text(msg)
        data: Any = None
        err = None
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            err = f"JSON 解析失败: {exc}"
        _, bad = validate_decisions(data)
        decisions = data if isinstance(data, list) else []
        return {
            "finish_reason": (getattr(msg, "response_metadata", None) or {}).get("finish_reason"),
            "routed_model": (getattr(msg, "response_metadata", None) or {}).get("model_name"),
            "usage": extract_usage(msg),
            "raw_sample": content,
            "content_blocks": content_block_types(msg),
            "parse_error": err,
            "decisions": decisions,
            "violations": bad,
        }

    return {"extract": extract, "consolidate": consolidate}


# ─────────────────────────── 主流程 ───────────────────────────


def usage_totals(recs: list[dict[str, Any]]) -> dict[str, int]:
    tot = {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    for r in recs:
        u = r.get("usage") or {}
        for k in tot:
            v = u.get(k)
            if isinstance(v, (int, float)):
                tot[k] += int(v)
    return tot


async def main() -> int:
    env = load_env()
    base = str(env.get("LITELLM_BASE_URL", "")).rstrip("/")
    key = env.get("LITELLM_VIRTUAL_KEY", "")
    if not base or not key:
        print("BLOCKED: .env 缺 LITELLM_BASE_URL / LITELLM_VIRTUAL_KEY")
        return 2

    try:
        ids = check_models(base, key)
    except Exception as exc:  # noqa: BLE001
        print(f"BLOCKED: GET /v1/models 失败: {exc!r}")
        return 2
    print(f"models={ids}")
    if ALIAS not in ids:
        print(f"BLOCKED: 目标别名 {ALIAS} 不在网关 /v1/models（不换模型替代）")
        return 2
    print(f"alias {ALIAS}: available")

    from app.agent.llm import build_chat_model

    model_on = build_chat_model(ALIAS)  # thinking=on＝运行态现状（零禁用键注入）
    model_off = build_chat_model(ALIAS, thinking="off")  # 附加臂：off 档禁用键组
    forms = {
        "A": make_form_a(model_on),
        "B": make_form_b(model_on),
        "A-off": make_form_a(model_off),
        "B-off": make_form_b(model_off),
    }

    with DETAIL_PATH.open("w", encoding="utf-8") as detail_f:
        # ── 探针① memory.extract：主形态 A/B × 4 段 + 附加臂 A-off/B-off × 4 段 ──
        extract_recs: dict[str, list[dict[str, Any]]] = {"A": [], "B": [], "A-off": [], "B-off": []}
        for form in ("A", "B", "A-off", "B-off"):
            for seg in SEGMENTS:
                runner = forms[form]["extract"]
                rec = await run_call(
                    {"run": lambda s=seg, r=runner: r(s)},
                    label=seg["id"], probe="extract", form=form, call_id=seg["id"], detail_f=detail_f,
                )
                extract_recs[form].append(rec)
                n = len(rec.get("candidates") or [])
                nv = sum(len(v) for v in (rec.get("violations") or {}).values())
                print(
                    f"[extract/{form}] {seg['id']}: ok={rec['ok']} cands={n} "
                    f"violations={nv} parse_err={rec.get('parse_error') is not None} "
                    f"tokens={rec.get('usage', {}).get('prompt_tokens')}/"
                    f"{rec.get('usage', {}).get('completion_tokens')}/"
                    f"{rec.get('usage', {}).get('reasoning_tokens')} "
                    f"{rec['duration_ms']}ms finish={rec.get('finish_reason')} "
                    f"blocks={rec.get('content_blocks')}"
                )

        # ── 探针② memory.consolidate：4 臂 × 3 配置 × 2 轮 ──
        conso_recs: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for form in ("A", "B", "A-off", "B-off"):
            for cfg in CONSOLIDATE_CONFIGS:
                entries = [EXISTING[k] for k in cfg["keys"]]
                key = (form, cfg["id"])
                conso_recs[key] = []
                for rnd in (1, 2):
                    runner = forms[form]["consolidate"]
                    rec = await run_call(
                        {"run": lambda c=cfg["candidate"], e=entries, r=runner: r(c, e)},
                        label=f"{cfg['id']}#r{rnd}", probe="consolidate", form=form,
                        call_id=f"{cfg['id']}#r{rnd}", detail_f=detail_f,
                    )
                    conso_recs[key].append(rec)
                    ops = [(d.get("op"), d.get("target_key")) for d in (rec.get("decisions") or [])]
                    print(
                        f"[consolidate/{form}] {cfg['id']}#r{rnd}: ok={rec['ok']} ops={ops} "
                        f"violations={rec.get('violations')} parse_err={rec.get('parse_error') is not None} "
                        f"tokens={rec.get('usage', {}).get('prompt_tokens')}/"
                        f"{rec.get('usage', {}).get('completion_tokens')}/"
                        f"{rec.get('usage', {}).get('reasoning_tokens')} "
                        f"{rec['duration_ms']}ms"
                    )

    # ── 汇总 ──
    print("\n===== extract 汇总（按形态） =====")
    for form in ("A", "B", "A-off", "B-off"):
        recs = extract_recs[form]
        calls = len(recs)
        parse_ok = sum(1 for r in recs if r["ok"] and r.get("parse_error") is None)
        call_valid = sum(
            1 for r in recs
            if r["ok"] and r.get("parse_error") is None and not (r.get("violations") or {})
            and len(r.get("candidates") or []) > 0
        )
        n_cands = sum(len(r.get("candidates") or []) for r in recs)
        n_bad = sum(len(v) for r in recs for v in (r.get("violations") or {}).values())
        tot = usage_totals(recs)
        print(
            f"{form}: calls={calls} parse_ok={parse_ok} call_valid={call_valid} "
            f"candidates={n_cands} candidate_violations={n_bad} tokens={tot}"
        )

    print("\n===== consolidate 汇总（形态 × 配置） =====")
    for (form, cfg_id), recs in sorted(conso_recs.items()):
        cfg = next(c for c in CONSOLIDATE_CONFIGS if c["id"] == cfg_id)
        rounds = []
        for r in recs:
            ds = r.get("decisions") or []
            rounds.append(
                [(d.get("op"), d.get("target_key"), d.get("new_text")) for d in ds]
            )
        stable = rounds[0] == rounds[1] if len(rounds) == 2 else False
        hit = any(
            d.get("op") == cfg["expect_op"]
            and (d.get("target_key") == (EXISTING[cfg["expect_target"]]["key"] if cfg["expect_target"] else None))
            for r in recs for d in (r.get("decisions") or [])
        )
        tot = usage_totals(recs)
        print(
            f"{form}/{cfg_id}: expect={cfg['expect_op']}({cfg['expect_target']}) "
            f"rounds={rounds} stable={stable} hit_in_2rounds={hit} tokens={tot}"
        )

    print(f"\n明细原文: {DETAIL_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

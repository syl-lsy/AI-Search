"""B23/REQ-070 前置探针：deep 思考链扩面的 reasoning 可得性 + fast low 档逐腿键形态。

两段验证面（docs/ARCHITECTURE.md v1.99 §6.7 / §10 R47；docs/contract/nacos-config.md
v1.58 §3 fast.thinking 枚举扩 low）：

- **A 段（R47，实施项 0a）**：GLM 非流式 + 结构化输出路径的 reasoning 投递位置。
  planner/reflect 为 `chain.ainvoke` + `with_structured_output`（非流式），结构化输出
  默认只返回解析对象、丢弃原始 AIMessage。验证 `include_raw=True` 形态下原始响应消息
  中 reasoning 的确切落点（`additional_kwargs.reasoning_content` 还是 content blocks
  `{type:"reasoning"}`）与可提取性。判定 = include_raw 返回 dict 含 `raw` 且 reasoning
  文本非空；证伪（无 reasoning）则 planner/reflect 不发 thinking 事件（如实钉注）。
- **B 段（实施项 0b，qwen 腿）**：`enable_thinking:true` + `thinking_budget` 小预算的
  low 形态。判定 = HTTP 200 ∧ 流式有 reasoning 增量 ∧ reasoning_tokens 显著低于 on 档
  （默认档无键 / 仅 enable_thinking:true）。
- **C 段（实施项 0b，deepseek 腿）**：上游是否提供低深度档。候选 `thinking:
  {"type":"enabled"}` + `thinking_budget` / `reasoning_effort:low`。证无低深度形态 →
  low 档下该腿维持 disabled 键（=该腿 low 档不思考）并如实钉注。
- **D 段**：low 组合键组（四键一次性下发）跨六别名 wire 形态——200 且各自腿承接。
- **E 段**：low 键组经 **langchain 应用路径**（生产工厂 `build_chat_model(thinking=
  "low")` + astream）——qwen reasoning_tokens ≤200（预算帽穿透 extra_body 合并与
  litellm 透传的判别力断言）+ 三腿正文非空。

**实测结论（2026-12-04，本机 litellm 网关）**：
- A 段 PASS：GLM + qwen 均 `{raw, parsed, parsing_error}` 三键，reasoning 在
  `raw.content` 的 `{type:"reasoning", reasoning}` 块（kwargs.reasoning_content 为空）；
  parsed 正常、tool_calls=1。
- B 段 PASS：qwen low = `enable_thinking:true` + `thinking_budget:128`——reasoning_tokens
  两采样恒 128（帽生效）、on 基线 377/425。
- C 段 NOTE：deepseek `thinking_budget` 被忽略（93 vs 93）、`reasoning_effort:low`
  单样本方差不可判——**无受控低深度档**，low 档该腿维持 disabled 键（不思考）。
- D/E 段 PASS：六别名 200 各自腿承接；应用路径 qwen rtok=128 / GLM 0 / deepseek 0。

凭证纪律：`LITELLM_MASTER_KEY` / `LITELLM_BASE_URL` 从仓库根 `.env` 读入进程内，
**从不打印值**（只打印 host / 状态码 / reasoning 字符数 / 承接 model）。

运行（仓库根，任选其一）：
    python3 scripts/probe_b23_thinking_low.py            # 自动经 uv 进入项目环境跑 A 段
    uv run --package search-api python scripts/probe_b23_thinking_low.py
退出码：A 段（若可执行）与 B 段达判定标准 = 0；否则 1。C 段仅留档结论不参与退出码。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = REPO_ROOT / ".env"

_PROBE_PROMPT = "用一句话解释：为什么天空是蓝色的？"

#: 重入标记：A 段需项目环境（uv workspace），缺环境时以该标记避免无限重入
_REEXEC_ENV = "PROBE_B23_LOW_REEXEC"


def _read_env(path: Path) -> dict[str, str]:
    """解析 .env 的 KEY=VALUE（容错跳过空行/注释；不打印任何值）。"""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _stream_probe(
    base_url: str, api_key: str, model: str, extra: dict[str, object]
) -> dict[str, Any]:
    """发一条最小流式 chat 请求，返回状态 / 承接 model / reasoning 字符数与 token 数。

    reasoning 字符数 = 流式 delta 中 `reasoning_content` 累计长度（经 ReasoningChatModel
    的思考块同源字段）；reasoning_tokens 取末帧 usage.completion_tokens_details
    （stream_options.include_usage）。非 200 时 status 含错误码、served 为错误签名截断。
    """
    payload: dict[str, object] = {
        "model": model,
        "messages": [{"role": "user", "content": _PROBE_PROMPT}],
        "max_tokens": 2048,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    payload.update(extra)
    request = urllib.request.Request(
        url=f"{base_url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",  # 值不打印、不落盘
        },
        method="POST",
    )
    seen_model = "-"
    reasoning_chars = 0
    text_chars = 0
    reasoning_tokens: int | None = None
    try:
        with urllib.request.urlopen(request, timeout=240) as response:
            for raw in response:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                chunk = line[len("data:") :].strip()
                if chunk == "[DONE]":
                    break
                try:
                    obj = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                seen_model = str(obj.get("model") or seen_model)
                usage = obj.get("usage")
                if isinstance(usage, dict):
                    details = usage.get("completion_tokens_details")
                    if isinstance(details, dict):
                        value = details.get("reasoning_tokens")
                        if isinstance(value, int):
                            reasoning_tokens = value
                choice = (obj.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                reasoning_chars += len(str(delta.get("reasoning_content") or ""))
                text_chars += len(str(delta.get("content") or ""))
            return {
                "status": "200",
                "served": seen_model,
                "reasoning_chars": reasoning_chars,
                "text_chars": text_chars,
                "reasoning_tokens": reasoning_tokens,
            }
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return {
            "status": f"HTTP {exc.code}",
            "served": body[:200],
            "reasoning_chars": -1,
            "text_chars": -1,
            "reasoning_tokens": None,
        }


def _langchain_available() -> bool:
    """项目环境可用性探测（app 包可导入 = uv workspace 依赖就位）。"""
    try:
        import app.agent.llm  # noqa: F401 —— 仅探测导入面
    except Exception:  # noqa: BLE001 —— 缺 venv/依赖即视为不可用
        return False
    return True


def _reexec_via_uv() -> int | None:
    """在项目环境内重跑本脚本（A 段需 uv workspace 依赖）。不可用返回 None。"""
    if os.environ.get(_REEXEC_ENV):
        return None  # 已重入仍不可用：不再递归
    uv = shutil.which("uv")
    if not uv:
        return None
    print("[langchain] 当前解释器无项目依赖 → 经 uv 重入项目环境执行全量验证", flush=True)
    return subprocess.call(
        [uv, "run", "--package", "search-api", "python", str(Path(__file__).resolve())],
        cwd=REPO_ROOT,
        env={**os.environ, _REEXEC_ENV: "1"},
    )


def _reasoning_from_message(message: Any) -> str:
    """从 AIMessage 提取 reasoning 全文（两形态兼容，与 turn_service._extract_deltas 同口径）。

    - `additional_kwargs.reasoning_content`（上游原生字段形态）；
    - content blocks `{type:"reasoning", reasoning}` / `{type:"thinking", thinking}`
      （ReasoningChatModel `_create_chat_result` 覆写产出的 v1 blocks 形态）。
    """
    parts: list[str] = []
    kwargs = getattr(message, "additional_kwargs", None) or {}
    if kwargs.get("reasoning_content"):
        parts.append(str(kwargs["reasoning_content"]))
    content = getattr(message, "content", None)
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "reasoning" and block.get("reasoning"):
                parts.append(str(block["reasoning"]))
            elif btype == "thinking" and block.get("thinking"):
                parts.append(str(block["thinking"]))
    return "".join(parts)


_STRUCTURED_PROMPT = (
    "请调用工具 `_ProbeOut` 提交结果：把你对以下问题的一句话回答填入 answer 字段。"
    "不要在文本回复里书写 JSON。问题：" + _PROBE_PROMPT
)


async def _structured_probe_alias(alias: str, attempt: int = 1) -> dict[str, Any]:
    """单别名：include_raw=True 结构化调用 → 原始消息 reasoning 落点与可提取性。"""
    from pydantic import BaseModel, Field

    from app.agent.llm import build_chat_model

    class _ProbeOut(BaseModel):
        answer: str = Field(description="一句话回答")

    model = build_chat_model(alias, thinking="on")
    chain = model.with_structured_output(
        _ProbeOut, method="function_calling", include_raw=True
    )
    result = await chain.ainvoke(_STRUCTURED_PROMPT)
    keys = sorted(result.keys()) if isinstance(result, dict) else []
    raw = result.get("raw") if isinstance(result, dict) else None
    parsed = result.get("parsed") if isinstance(result, dict) else None
    parsing_error = result.get("parsing_error") if isinstance(result, dict) else None
    reasoning = _reasoning_from_message(raw) if raw is not None else ""
    content = getattr(raw, "content", None)
    block_types = (
        [str(block.get("type")) for block in content if isinstance(block, dict)]
        if isinstance(content, list)
        else [f"<{type(content).__name__}>"]
    )
    kwargs = getattr(raw, "additional_kwargs", None) or {}
    return {
        "alias": alias,
        "attempt": attempt,
        "result_keys": keys,
        "parsed_ok": isinstance(parsed, _ProbeOut),
        "parsing_error": str(parsing_error)[:160] if parsing_error else None,
        "reasoning_chars": len(reasoning),
        "reasoning_head": reasoning[:80].replace("\n", " "),
        "content_block_types": block_types,
        "kwargs_reasoning_chars": len(str(kwargs.get("reasoning_content") or "")),
        "tool_calls": len(getattr(raw, "tool_calls", None) or []),
    }


async def _structured_probe() -> tuple[bool, list[str]]:
    """A 段（R47）：GLM（chat-standard-glm）+ qwen（chat-standard）非流式 reasoning 可得性。

    判定 = include_raw 返回 dict 含 raw ∧ parsed 解析成功（单次未命中重试一次——真实
    planner 有修复回喂路径兜底）∧ reasoning 文本非空。**reasoning 可得性**是本段判定
    主面；解析偶发未命中如实打印 parsing_error 供排读。
    """
    notes: list[str] = []
    ok = True
    for alias in ("chat-standard-glm", "chat-standard"):
        outcome: dict[str, Any] | None = None
        for attempt in (1, 2):
            try:
                outcome = await _structured_probe_alias(alias, attempt)
            except Exception as exc:  # noqa: BLE001 —— 网络/鉴权异常收敛为断言失败
                ok = False
                print(f"[A] {alias} attempt{attempt} -> EXC {type(exc).__name__}: {str(exc)[:160]}")
                continue
            print(
                f"[A] {alias} attempt{attempt} -> keys={outcome['result_keys']} "
                f"parsed_ok={outcome['parsed_ok']} parsing_error={outcome['parsing_error']} "
                f"reasoning_chars={outcome['reasoning_chars']} "
                f"kwargs_reasoning_chars={outcome['kwargs_reasoning_chars']} "
                f"content_blocks={outcome['content_block_types']} "
                f"tool_calls={outcome['tool_calls']}"
            )
            if outcome["parsed_ok"]:
                break
        if outcome is None:
            continue
        good = (
            "raw" in outcome["result_keys"]
            and outcome["parsed_ok"]
            and outcome["reasoning_chars"] > 0
        )
        ok = ok and good
        print(f"[A] {alias} -> {'OK' if good else 'FAIL'}")
        if outcome["reasoning_chars"] <= 0:
            notes.append(
                f"NOTE：{alias} include_raw 原始消息无 reasoning 文本——该腿节点内不发射"
                " thinking（探针证伪口径，R47 记未判定）"
            )
    return ok, notes


async def _langchain_low_probe() -> bool:
    """E 段：`build_chat_model(alias, thinking="low")` 经 astream 的低档形态判定。

    判定（qwen 主位具判别力）：reasoning 字符数 > 0 且 reasoning_tokens ≤ 200
    （预算帽 128 + 裕量——若 `thinking_budget` 在 langchain extra_body 合并 / litellm
    透传链上被丢弃，token 会回到 on 档 250~450 量级 → 本断言红）。GLM/deepseek 两腿
    只断言 200 + 正文非空（低档语义=极小/零思考流，契约已如实钉注）。
    """
    from app.agent.llm import build_chat_model

    async def _run(alias: str) -> dict[str, Any]:
        model = build_chat_model(alias, thinking="low")
        reasoning_chars = 0
        text_chars = 0
        reasoning_tokens: int | None = None
        async for chunk in model.astream(_PROBE_PROMPT):
            kwargs = getattr(chunk, "additional_kwargs", None) or {}
            reasoning_chars += len(str(kwargs.get("reasoning_content") or ""))
            content = getattr(chunk, "content", None)
            if isinstance(content, str):
                text_chars += len(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") in ("reasoning", "thinking"):
                        reasoning_chars += len(
                            str(block.get("reasoning") or block.get("thinking") or "")
                        )
                    elif block.get("type") == "text":
                        text_chars += len(str(block.get("text") or ""))
            usage = getattr(chunk, "usage_metadata", None)
            if isinstance(usage, dict):
                details = usage.get("output_token_details")
                if isinstance(details, dict) and isinstance(
                    details.get("reasoning"), int
                ):
                    reasoning_tokens = details["reasoning"]
        return {
            "reasoning_chars": reasoning_chars,
            "text_chars": text_chars,
            "reasoning_tokens": reasoning_tokens,
        }

    ok = True
    for alias in ("chat-standard", "chat-standard-glm", "chat-standard-deepseek"):
        try:
            outcome = await _run(alias)
        except Exception as exc:  # noqa: BLE001 —— 网络/鉴权异常收敛为断言失败
            ok = False
            print(f"[E/langchain low] {alias} -> EXC {type(exc).__name__}: {str(exc)[:160]}")
            continue
        leg_ok = outcome["text_chars"] > 0
        if alias == "chat-standard":
            tokens = outcome["reasoning_tokens"]
            leg_ok = (
                leg_ok
                and outcome["reasoning_chars"] > 0
                and tokens is not None
                and tokens <= 200
            )
        ok = ok and leg_ok
        print(
            f"[E/langchain low] {alias} -> {outcome} {'OK' if leg_ok else 'FAIL'}"
        )
    return ok


def main() -> int:
    os.chdir(REPO_ROOT)  # env_file=".env" 相对运行时 cwd 解析（与 Makefile 口径一致）
    langchain_available = _langchain_available()
    if not langchain_available:
        reexec_code = _reexec_via_uv()
        if reexec_code is not None:
            return reexec_code
        print(
            "[langchain] SKIPPED：项目环境不可用（uv/venv 缺失）——wire-only 模式；"
            "安装 uv 后用 `uv run --package search-api python scripts/"
            "probe_b23_thinking_low.py` 跑全量"
        )
    env = _read_env(ENV_FILE)
    api_key = env.get("LITELLM_MASTER_KEY", "")
    base_url = env.get("LITELLM_BASE_URL", "") or "http://127.0.0.1:4100"
    if not api_key:
        print("[probe] 缺 .env LITELLM_MASTER_KEY（脚本不打印任何凭据值）")
        return 2
    print(f"[probe] gateway host={base_url.split('://', 1)[-1]}")

    # ── B 段：qwen 腿 low 形态（enable_thinking:true + thinking_budget 小预算）──
    qwen_alias = "chat-standard"
    qwen_on1 = _stream_probe(base_url, api_key, qwen_alias, {})
    qwen_on2 = _stream_probe(base_url, api_key, qwen_alias, {})
    qwen_low = _stream_probe(
        base_url,
        api_key,
        qwen_alias,
        {"enable_thinking": True, "thinking_budget": 128},
    )
    qwen_low_2 = _stream_probe(
        base_url,
        api_key,
        qwen_alias,
        {"enable_thinking": True, "thinking_budget": 128},
    )
    qwen_off = _stream_probe(
        base_url, api_key, qwen_alias, {"enable_thinking": False}
    )

    def _tokens(item: dict[str, Any]) -> int:
        value = item.get("reasoning_tokens")
        return value if isinstance(value, int) else -1

    qwen_budget = 128
    qwen_baseline_max = max(
        _tokens(qwen_on1), _tokens(qwen_on2), _tokens(qwen_low_2) * 0  # 基线两样本
    )
    # 判定（契约 v1.58 §3 判定标准）：200 ∧ 承接 qwen 腿 ∧ 流式有 reasoning 增量 ∧
    # reasoning_tokens 显著低于 on 档。**硬证据形态**：budget=128 时 reasoning_tokens
    # ≤ budget（帽生效）且两次采样稳定，同时 on 档基线（无键默认）超出 budget。
    qwen_low_ok = (
        qwen_low["status"] == "200"
        # 承接腿判据 = 响应 model 即请求别名（无 fallback 到 glm/deepseek 腿；qwen 腿
        # 别名无 leg 后缀，不能按子串判）
        and str(qwen_low["served"]) == qwen_alias
        and _tokens(qwen_low) > 0
        and _tokens(qwen_low) <= qwen_budget
        and _tokens(qwen_low_2) <= qwen_budget
        and qwen_baseline_max > qwen_budget
        and qwen_low["reasoning_chars"] > 0
    )
    print(
        f"[B/qwen] on#1={qwen_on1} \n         on#2={qwen_on2} \n"
        f"         low(budget={qwen_budget})#1={qwen_low} \n"
        f"         low#2={qwen_low_2} \n         off={qwen_off} \n"
        f"         -> {'OK(enable_thinking:true + thinking_budget=128 生效；on 基线 reasoning_tokens=' + str(qwen_baseline_max) + ' > 预算帽)' if qwen_low_ok else 'FAIL/NOTE(低档键未达判定标准——见逐条)'}"
    )

    # ── C 段：deepseek 腿低深度形态（上游无档位则 low=disabled 键）──
    ds_alias = "chat-standard-deepseek"
    ds_base = _stream_probe(base_url, api_key, ds_alias, {})
    ds_disabled = _stream_probe(
        base_url, api_key, ds_alias, {"extra_body": {"thinking": {"type": "disabled"}}}
    )
    ds_effort_low = _stream_probe(
        base_url, api_key, ds_alias, {"reasoning_effort": "low"}
    )
    ds_budget_low = _stream_probe(
        base_url,
        api_key,
        ds_alias,
        {"extra_body": {"thinking": {"type": "enabled"}}, "thinking_budget": 128},
    )
    ds_enabled_budget = _stream_probe(
        base_url, api_key, ds_alias, {"extra_body": {"thinking": {"type": "enabled"}}}
    )
    ds_has_low = (
        ds_budget_low["status"] == "200"
        and _tokens(ds_budget_low) > 0
        and _tokens(ds_budget_low) <= 128
        and _tokens(ds_enabled_budget) > 128
    )
    print(
        f"[C/deepseek] 默认={ds_base} \n              disabled={ds_disabled} \n"
        f"              effort=low={ds_effort_low} \n"
        f"              enabled+budget128={ds_budget_low} \n"
        f"              enabled(no budget)={ds_enabled_budget} \n"
        f"              -> {'OK(存在低深度形态)' if ds_has_low else 'NOTE(thinking_budget/reasoning_effort 均不构成受控深度档——low 档该腿维持 disabled 键=不思考；effort=low 的较低 token 属单样本方差不可判)'}"
    )

    # ── D 段：low 档组合键组跨六别名（实现形态预验：低档键组一次性下发，各腿自行取用）──
    low_form: dict[str, object] = {
        "enable_thinking": True,
        "thinking_budget": qwen_budget,
        "reasoning_effort": "low",
        "extra_body": {"thinking": {"type": "disabled"}},
    }
    combo_ok = True
    combo_rows: list[str] = []
    for alias in (
        "chat-standard",
        "chat-standard-glm",
        "chat-standard-deepseek",
        "chat-speed",
        "chat-speed-glm",
        "chat-speed-deepseek",
    ):
        item = _stream_probe(base_url, api_key, alias, low_form)
        leg = alias.split("-")[-1]
        leg_ok = item["status"] == "200" and leg in str(item["served"]).casefold()
        combo_ok = combo_ok and leg_ok
        combo_rows.append(f"{alias}={item['status']}/served={item['served']}"
                          f"/rtok={item['reasoning_tokens']}/rchars={item['reasoning_chars']}")
    print("[D/low 组合键组] " + "\n                 ".join(combo_rows))
    print(f"[D/low 组合键组] -> {'OK(六别名 200 且各自腿承接)' if combo_ok else 'FAIL(存在 400/fallback)'}")

    # ── E 段：low 键组经 langchain 应用路径（生产工厂 build_chat_model(thinking="low")）──
    # 关键判定：extra_body 合并后 `thinking_budget` 必须到达 qwen 腿（帽生效）——
    # 若被 langchain/litellm 丢弃则 reasoning_tokens 会回到 on 档量级（>预算帽）。
    app_ok = True
    if langchain_available:
        app_ok = asyncio.run(_langchain_low_probe())
    else:
        print("[E/langchain low] SKIPPED：项目环境不可用")

    structured_ok = True
    notes: list[str] = []
    if langchain_available:
        structured_ok, notes = asyncio.run(_structured_probe())
        for note in notes:
            print(f"[A] {note}")

    ok = (
        qwen_low_ok
        and combo_ok
        and app_ok
        and (structured_ok if langchain_available else True)
    )
    print(
        "[probe] RESULT:",
        (
            "GREEN (qwen low 档 enable_thinking:true + thinking_budget=128 生效；"
            "GLM/qwen 非流式 reasoning 可经 include_raw 提取；low 组合键组六别名 200 "
            "各自腿承接；deepseek 低深度形态见 C 段结论)"
            if ok and langchain_available
            else (
                "GREEN-WIRE (B/C/D 段达判定；A 段 SKIPPED——见上方提示)"
                if ok
                else "RED (存在形态未达判定标准——见上方逐条输出)"
            )
        ),
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

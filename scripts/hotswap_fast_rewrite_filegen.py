#!/usr/bin/env python3
"""prompts dataId 单键合并热更——file_gen 意图教形调优载荷（fast.rewrite）。

背景（2026-12-31 工单）：
    A62② 零误触发硬门 46 题中「帮我总结这个文件的核心内容。」（neg-fileop-05，总结族）
    被误判 needs_file_gen=true/kind=docx（1/36）。溯源：REQ-080 谓词化 pivot
    （2026-12-27，commit 7909b99——type_rules 头部「意图谓词判定」节 +12 行与 full 模板
    schema 首位 utterance_type 重排）后 light 判定行为漂移；该判例历史上已两次结构敏感
    （REQ-078 L1 time_block 前置位置曾致同款 1/36 确定性误判，nacos-config §1 v1.74 注）。
    修复=判据侧「总结/提炼/校对/排查」族整族枚举（沿 M7「误判题教形调优 4/4 翻绿」先例），
    注入验证 46 题全绿后交付本热更。

为什么是 fast.rewrite 单键：
    file_gen 判据段在两条判定路径各有一份同文载体——light 全职责路径=内置
    `prompts/fast/rewrite_full.txt`（无键内置资产，随代码发布，归种子同步第二步）；
    decision 生效瘦身路径=Nacos `fast.rewrite` 键（本脚本热更面）。
    **`common.type_rules` 零触碰**（预算红线：现值 5609 字符=预 pivot 3741 的 149.9%，
    150% 硬上限余量 2 字符，无增量空间；且判据段本就不在该键）。

为什么不用 `NACOS_INIT_FORCE=1` 全量重发：
    全量重发会用代码种子覆盖运行态手动热更键（REQ-073 双轴运行点、vision.enabled、
    hitl.enabled 等），造成线上调优值静默回滚。故只合并本键，其余键逐字节保留。

载荷来源（与 hotswap_memory_prompts.py 的唯一差异）：
    本脚本**不改 defaults.py 种子**——候选值逐字读自
    `docs/research/filegen-intent-tuning-20261231/candidate-fast.rewrite.txt`
    （种子同步=热更验证通过后的第二步，届时改三源后可改用既有通用脚本
    `hotswap_memory_prompts.py --keys fast.rewrite`）。

四步（形态沿 scripts/hotswap_memory_prompts.py 先例）：
    1. 备份运行态 prompts dataId 全文 → `.zcode/tmp/backup-prompts-filegen-<时间戳>.json`；
    2. 载荷完整性自检（占位符集合与运行态现值一致——渲染 fail-fast 防线；
       判据锚点「帮我总结这个文件的核心内容」在场）→ 合并目标键（仅此一键覆写）；
    3. 差异摘要（键名级 + 字符数，不贴提示词全文）→ 管理员发布；
    4. 只读回读：该键逐字节等于候选值 + 其余键逐字节保留，才算 DONE-OK；
       回读未一致时按 1.5s/2s/4s/8s 退避重读（Nacos 读延迟窗口）。

幂等：重复运行差异键=0 → 打「已一致，跳过发布」并以 0 退出。
DRY_RUN=1：只做备份、自检与差异摘要，不发布。

凭据纪律（硬约束）：只从环境变量 NACOS_INIT_USER/NACOS_INIT_PASS 读，零硬编码、
零回显、零写入任何文件，不走 .env 回落（写操作禁用仓库只读账号）。

用法（仓库根；管理员密码经交互读入，不进 shell 历史）：
    read -rs NACOS_INIT_PASS && export NACOS_INIT_PASS   # 密码：不回显读入
    export NACOS_INIT_USER=<管理员用户名>                 # 用户名非敏感，可直接 export
    DRY_RUN=1 uv run --no-sync python scripts/hotswap_fast_rewrite_filegen.py   # 先预览
    uv run --no-sync python scripts/hotswap_fast_rewrite_filegen.py             # 正式发布
    回退方式：单键回旧值——把 .zcode/tmp/backup-prompts-filegen-<ts>.json 里的
    prompts.fast.rewrite 旧值经同款单键合并发回（或告诉主会话协助处理）。
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import nacos_init as ni  # noqa: E402 —— 复用登录/读取/发布/序列化唯一口径（安全边界同其 docstring）

DEFAULT_PAYLOAD = (
    REPO / "docs/research/filegen-intent-tuning-20261231/candidate-fast.rewrite.txt"
)
TARGET_KEY = "fast.rewrite"
BACKUP_DIR = REPO / ".zcode/tmp"
BACKUP_PATH = BACKUP_DIR / f"backup-prompts-filegen-{time.strftime('%Y%m%d-%H%M%S')}.json"

# 回读退避窗（Nacos 配置推送/读取有秒级延迟）：首次 1.5s，未一致再 2s/4s/8s 三次重读。
READBACK_BACKOFFS_S: tuple[float, ...] = (1.5, 2.0, 4.0, 8.0)

#: 判据锚点（本载荷的修复判据必须在场——防把错文件发给运行态）
ANCHOR = "帮我总结这个文件的核心内容"
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")


def _admin_credentials() -> tuple[str, str] | None:
    """管理员凭据：仅环境变量（成对），不做 .env 回落——写操作不接受仓库只读账号。"""
    user = os.environ.get("NACOS_INIT_USER", "").strip()
    password = os.environ.get("NACOS_INIT_PASS", "").strip()
    if user and password:
        return user, password
    return None


def _load_candidate(path: Path) -> str:
    """候选载荷逐字读入（UTF-8 全文=键值，不做任何加工）。"""
    if not path.is_file():
        raise SystemExit(f"[abort] 载荷文件不存在：{path}")
    return path.read_text(encoding="utf-8")


def _payload_checks(candidate: str, runtime_value: object) -> list[str]:
    """发布前置自检（防呆）：占位符面与运行态现值一致 + 修复锚点在场。"""
    problems: list[str] = []
    if ANCHOR not in candidate:
        problems.append(f"载荷缺修复判据锚点（{ANCHOR}）——疑似错文件")
    if isinstance(runtime_value, str):
        before = sorted(_PLACEHOLDER_RE.findall(runtime_value))
        after = sorted(_PLACEHOLDER_RE.findall(candidate))
        if before != after:
            problems.append(f"占位符面漂移：运行态 {before} → 载荷 {after}（渲染 fail-fast 风险）")
    else:
        problems.append("运行态现值非字符串——无法比对占位符面，人工核对后强行走通用脚本")
    return problems


def _diff_paths(a: object, b: object, prefix: str = "") -> list[str]:
    """全文档叶子级差异路径（dict 下钻，其余 JSON 规整化比对——键名级报告用）。

    键存在性单独判定：删除值为 null 的键也须报差异（.get 两侧同 None 会漏检增删）。
    """
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[str] = []
        for key in sorted(set(a) | set(b)):
            if (key in a) != (key in b):
                out.append(f"{prefix}{key}")
                continue
            out += _diff_paths(a[key], b[key], f"{prefix}{key}.")
        return out
    same = json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(
        b, ensure_ascii=False, sort_keys=True
    )
    return [] if same else [prefix.rstrip(".")]


def _readback_mismatch(
    readback_text: str,
    current: dict,
    current_prompts: dict,
    candidate: str,
) -> list[str]:
    """回读校验（单次）：返回问题清单，空=目标键命中且其余键/顶层键全保留。

    逐字节口径 = 键值字符串严格相等（fast.rewrite 与候选值）；保留面逐键与发布前
    运行态比对（合并语义：只覆写本键）。任何问题都只是「本次回读未通过」——由调用侧
    退避重读，避免 Nacos 读延迟导致误报并误导回滚。
    """
    try:
        readback = json.loads(readback_text)
    except ValueError:
        return ["回读内容不是合法 JSON"]
    readback_prompts = readback.get("prompts")
    if not isinstance(readback_prompts, dict):
        return ["回读内容缺 prompts 对象"]
    problems = (
        [f"prompts.{TARGET_KEY} 与候选值不一致"]
        if readback_prompts.get(TARGET_KEY) != candidate
        else []
    )
    problems += [
        f"prompts.{key} 被改动"
        for key in current_prompts
        if key != TARGET_KEY and readback_prompts.get(key) != current_prompts[key]
    ]
    problems += [
        f"{key} 被改动" for key in current if key != "prompts" and readback.get(key) != current[key]
    ]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "prompts dataId 单键合并热更（file_gen 教形调优载荷 fast.rewrite；"
            "备份→自检→合并→发布→回读；DRY_RUN=1 只预览）"
        )
    )
    parser.add_argument(
        "--payload",
        default=str(DEFAULT_PAYLOAD),
        help=f"候选载荷文件路径（缺省 {DEFAULT_PAYLOAD}）",
    )
    args = parser.parse_args(argv)
    candidate = _load_candidate(Path(args.payload))

    # ── 0. 管理员凭据（环境变量，成对）──
    credentials = _admin_credentials()
    if credentials is None:
        sys.stderr.write(
            "[abort] 缺管理员凭据：请以 NACOS_INIT_USER/NACOS_INIT_PASS 环境变量注入"
            "（不与 .env 只读账号混用）\n"
        )
        return 1
    token = ni.login(*credentials)

    # ── 1. 备份运行态 ──
    data_id = next(d for d, _ in ni.DATA_IDS if "prompts" in d)
    current_text, status = ni.fetch_current(token, data_id)
    if current_text is None:
        sys.stderr.write(f"[abort] 运行态 {data_id} 读取失败（HTTP {status}）——中止，不发布\n")
        return 1
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_PATH.write_text(current_text, encoding="utf-8")
    print(f"[1/4] 备份运行态 → {BACKUP_PATH}（{len(current_text)} 字符）")

    try:
        current = json.loads(current_text)
    except ValueError:
        sys.stderr.write("[abort] 运行态不是合法 JSON——中止，不发布\n")
        return 1
    current_prompts = current.get("prompts")
    if not isinstance(current_prompts, dict):
        sys.stderr.write("[abort] 运行态缺 prompts 对象——中止，不发布（先人工核对）\n")
        return 1

    # ── 2. 载荷自检 + 合并目标键（仅此一键覆写，其余键原样保留）──
    problems = _payload_checks(candidate, current_prompts.get(TARGET_KEY))
    if problems:
        for item in problems:
            sys.stderr.write(f"[abort] 载荷自检未过：{item}\n")
        return 1
    old_len = current_prompts.get(TARGET_KEY)
    print(
        f"[2/4] 载荷自检通过：锚点在场；占位符面与运行态一致"
        f"（运行态 len={len(old_len) if isinstance(old_len, str) else '缺失'}"
        f" → 候选 len={len(candidate)}）"
    )
    target = copy.deepcopy(current)
    target["prompts"][TARGET_KEY] = candidate

    # ── 3. 差异摘要（键名级；不贴提示词全文）与自检 ──
    # 自检位：target 由 current 深拷贝得来，此处的「差异 ⊆ 本键」是同进程自比，防不住
    # 合并逻辑本身的 bug——不高估保护层级，合并正确性由发布后回读校验兜底。
    changed = _diff_paths(current, target)
    allowed = {f"prompts.{TARGET_KEY}"}
    if not set(changed) <= allowed:
        sys.stderr.write(
            f"[abort] 自检异常（非目标键也被改动：{sorted(set(changed) - allowed)}）"
            "——合并逻辑有 bug，中止不发布\n"
        )
        return 1
    if not changed:
        print("[3/4] fast.rewrite 与运行态已一致（diff=0）——已一致，跳过发布")
        return 0
    old = current_prompts.get(TARGET_KEY)
    print(
        f"[3/4] diff {TARGET_KEY}: 运行态 len={len(old) if isinstance(old, str) else '缺失'}"
        f" → 候选 len={len(candidate)}（内容不贴，见载荷文件 {args.payload}）"
    )
    others = len(set(current_prompts) | set(target["prompts"])) - 1
    print(f"[3/4] 其余 {others} 个 prompts 键与顶层键零变更（合并保留）")

    if os.environ.get("DRY_RUN", "").strip():
        print("[3/4] DRY_RUN=1：备份、自检与差异摘要完成，未发布。去掉 DRY_RUN 重跑即正式发布。")
        return 0

    ok, status = ni.publish(token, data_id, target)
    if not ok:
        # 超时场景下请求可能已在服务端生效——不承诺「未变更」，幂等重跑由回读判定实际状态
        sys.stderr.write(
            f"[abort] 发布失败（HTTP {status}）——请重跑本脚本（幂等，回读校验会判定实际状态）\n"
        )
        return 1
    print(f"[3/4] 发布完成（HTTP {status}）")

    # ── 4. 只读回读逐字节验证（本键命中 + 其余键保留；读延迟退避重读）──
    problems = []
    readback_text = ""
    for attempt, wait_s in enumerate(READBACK_BACKOFFS_S, start=1):
        time.sleep(wait_s)
        fetched, status = ni.fetch_current(token, data_id)
        if fetched is None:
            problems = [f"回读失败（HTTP {status}）"]
        else:
            readback_text = fetched
            problems = _readback_mismatch(fetched, current, current_prompts, candidate)
        if not problems:
            break
        if attempt < len(READBACK_BACKOFFS_S):
            print(
                f"[4/4] 第 {attempt} 次回读未一致（{problems[:2]}）——"
                f"{READBACK_BACKOFFS_S[attempt]}s 后退避重读"
            )
    if problems:
        sys.stderr.write(
            f"[abort] 退避重读 {len(READBACK_BACKOFFS_S) - 1} 次后回读仍不一致（{problems}）"
            f"——如需回滚，把 {BACKUP_PATH} 里 prompts.fast.rewrite 旧值经同款单键合并发回"
            "（或把备份路径告诉主会话协助处理）\n"
        )
        return 1
    if readback_text != ni.serialize_payload(target):
        # 服务端序列化差异（缩进/键序）不影响功能：目标键与保留面已逐字节校验通过
        print("[4/4] 注：全文序列化形态与待发文本存在服务端规整化差异（键值面已逐字节一致）")
    final_prompts = json.loads(readback_text).get("prompts") or {}  # 上一段已校验合法 JSON
    print(
        f"[4/4] DONE-OK：fast.rewrite len={len(final_prompts.get(TARGET_KEY, ''))} "
        f"与候选值逐字节一致，其余键全保留"
    )
    print("生效：dev 后端 Nacos 客户端秒级收到推送（热更免重启）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

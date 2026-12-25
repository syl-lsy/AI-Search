#!/usr/bin/env python3
"""prompts dataId 单键合并热更（通用 CLI：--keys 指定键列表；缺省 memory 两键）。

首例（M6 退出门清偿，docs/m6-exit-batch7-20261210.md A22/A24）：

背景（M6 退出门批次 7 复核定性）：
    运行态 `ai_search.agent.prompts.json` 的 `memory.extract` 仍是旧版五字段教形，未随
    `memory-api.md` v1.10（v1.34 schema）升级重发布——模型 100% 遵循运行态教形、extract
    schema 门 100% 拒收，consolidate 零输入，抽取端到端零写入（written_total=0）。这是
    **部署次序欠账（先码后 Nacos 的次序未补）**，非开发面缺口。本脚本打通该断点。

为什么不用 `NACOS_INIT_FORCE=1` 全量重发：
    全量重发会用代码种子覆盖运行态手动热更键（REQ-073 双轴运行点、vision.enabled、
    hitl.enabled 等），造成线上调优值静默回滚。故只合并本批两个键，其余键逐字节保留。

四步（形态沿 .zcode/tmp/hotswap_fast_synthesis.py / hotswap_hitl.py 兄弟先例）：
    1. 备份运行态 prompts dataId 全文 → `.zcode/tmp/backup-prompts-<时间戳>.json`；
    2. 合并目标键（新值逐字取自 apps/search-api/app/config_center/defaults.py 的
       PROMPTS_CONFIG——与 scripts/nacos_init.py 由 TestNacosInitScriptParity 锁死同源）；
    3. 差异摘要（键名级 + 字符数，不贴提示词全文）→ 管理员发布；
    4. 只读回读：两键逐字节等于目标值 + 其余键逐字节保留，才算 DONE-OK；
       回读未一致时按 2s/4s/8s 退避重读（Nacos 读延迟窗口），三次退避后仍不一致才判失败。

幂等：重复运行差异键=0 → 打「已一致，跳过发布」并以 0 退出。
DRY_RUN=1：只做备份与差异摘要，不发布。

凭据纪律（硬约束）：只从环境变量 NACOS_INIT_USER/NACOS_INIT_PASS 读，零硬编码、
零回显、零写入任何文件，不走 .env 回落（写操作禁用仓库只读账号）。

用法（仓库根；管理员密码经交互读入，不进 shell 历史）：
    read -rs NACOS_INIT_PASS && export NACOS_INIT_PASS   # 密码：不回显读入
    export NACOS_INIT_USER=<管理员用户名>                 # 用户名非敏感，可直接 export
    # 缺省键（M6 memory 两键）：
    uv run --no-sync python scripts/hotswap_memory_prompts.py
    # 指定键（2026-12-24 实时时间锚工单 REQ-078 六键示例）：
    uv run --no-sync python scripts/hotswap_memory_prompts.py --keys \
        fast.rewrite fast.synthesis deep.planner deep.report_writer \
        common.type_rules fast.decision.questions_json
    执行后可清该条历史（zsh 用 `history -d <行号>` 删除）或改用密码管理器注入；
    加 DRY_RUN=1 前缀只预览差异不发。键不存在于 defaults.py 时报错中止（防拼写错）。
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import nacos_init as ni  # noqa: E402 —— 复用登录/读取/发布/序列化唯一口径（安全边界同其 docstring）

DEFAULT_TARGET_KEYS: tuple[str, str] = ("memory.extract", "memory.consolidate")
DEFAULTS_PATH = REPO / "apps/search-api/app/config_center/defaults.py"
BACKUP_DIR = REPO / ".zcode/tmp"
BACKUP_PATH = BACKUP_DIR / f"backup-prompts-memory-{time.strftime('%Y%m%d-%H%M%S')}.json"

# 回读退避窗（Nacos 配置推送/读取有秒级延迟）：首次 1.5s，未一致再 2s/4s/8s 三次重读。
READBACK_BACKOFFS_S: tuple[float, ...] = (1.5, 2.0, 4.0, 8.0)


def _admin_credentials() -> tuple[str, str] | None:
    """管理员凭据：仅环境变量（成对），不做 .env 回落——写操作不接受仓库只读账号。"""
    user = os.environ.get("NACOS_INIT_USER", "").strip()
    password = os.environ.get("NACOS_INIT_PASS", "").strip()
    if user and password:
        return user, password
    return None


def _load_target_prompts(keys: tuple[str, ...]) -> dict[str, str]:
    """逐字取 defaults.py 的 prompts 初值（只读常量模块，按路径加载不 import app 包）。"""
    spec = importlib.util.spec_from_file_location("_m6_defaults", DEFAULTS_PATH)
    if spec is None or spec.loader is None:  # 防御：路径失效
        raise SystemExit(f"[abort] 无法加载 defaults.py：{DEFAULTS_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    prompts = module.PROMPTS_CONFIG["prompts"]
    missing = [key for key in keys if key not in prompts]
    if missing:
        raise SystemExit(f"[abort] 键不存在于 defaults.py：{missing}（检查拼写）")
    return {key: prompts[key] for key in keys}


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
    target_values: dict[str, str],
    keys: tuple[str, ...],
) -> list[str]:
    """回读校验（单次）：返回问题清单，空=两键命中且其余键/顶层键全保留。

    逐字节口径 = 键值字符串严格相等（两键与 defaults 目标值）；保留面逐键与发布前运行态
    比对（合并语义：只覆写两键）。任何问题都只是「本次回读未通过」——由调用侧退避重读，
    避免 Nacos 读延迟导致误报并误导回滚。
    """
    try:
        readback = json.loads(readback_text)
    except ValueError:
        return ["回读内容不是合法 JSON"]
    readback_prompts = readback.get("prompts")
    if not isinstance(readback_prompts, dict):
        return ["回读内容缺 prompts 对象"]
    problems = [
        f"prompts.{key} 与目标值不一致"
        for key in keys
        if readback_prompts.get(key) != target_values[key]
    ]
    problems += [
        f"prompts.{key} 被改动"
        for key in current_prompts
        if key not in keys and readback_prompts.get(key) != current_prompts[key]
    ]
    problems += [
        f"{key} 被改动" for key in current if key != "prompts" and readback.get(key) != current[key]
    ]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="prompts dataId 单键合并热更（备份→合并→发布→回读；缺省 memory 两键）"
    )
    parser.add_argument(
        "--keys",
        nargs="+",
        default=list(DEFAULT_TARGET_KEYS),
        help="要合并发布的 prompts 键（空格分隔；缺省 memory.extract memory.consolidate）",
    )
    args = parser.parse_args(argv)
    keys: tuple[str, ...] = tuple(args.keys)
    target_values = _load_target_prompts(keys)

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

    # ── 2. 合并目标键（仅此两键覆写，其余键原样保留）──
    target = copy.deepcopy(current)
    for key in keys:
        target["prompts"][key] = target_values[key]

    # ── 3. 差异摘要（键名级；不贴提示词全文）与自检 ──
    # 自检位：target 由 current 深拷贝得来，此处的「差异 ⊆ 两键」是同进程自比，防不住
    # 合并逻辑本身的 bug——不高估保护层级，合并正确性由发布后回读校验兜底。
    changed = _diff_paths(current, target)
    allowed = {f"prompts.{key}" for key in keys}
    if not set(changed) <= allowed:
        sys.stderr.write(
            f"[abort] 自检异常（非目标键也被改动：{sorted(set(changed) - allowed)}）"
            "——合并逻辑有 bug，中止不发布\n"
        )
        return 1
    if not changed:
        print("[3/4] 两键与运行态已一致（diff=0）——已一致，跳过发布")
        return 0
    changed_keys = {path.removeprefix("prompts.") for path in changed}
    for key in keys:
        old = current_prompts.get(key)
        if key in changed_keys:
            print(
                f"[3/4] diff {key}: 运行态 len={len(old) if isinstance(old, str) else '缺失'}"
                f" → 目标 len={len(target_values[key])}（内容不贴，见 defaults.py）"
            )
    others = len(set(current_prompts) | set(target["prompts"])) - len(keys)
    print(f"[3/4] 其余 {others} 个 prompts 键与顶层键零变更（合并保留）")

    if os.environ.get("DRY_RUN", "").strip():
        print("[3/4] DRY_RUN=1：备份与差异摘要完成，未发布。去掉 DRY_RUN 重跑即正式发布。")
        return 0

    ok, status = ni.publish(token, data_id, target)
    if not ok:
        # 超时场景下请求可能已在服务端生效——不承诺「未变更」，幂等重跑由回读判定实际状态
        sys.stderr.write(
            f"[abort] 发布失败（HTTP {status}）——请重跑本脚本（幂等，回读校验会判定实际状态）\n"
        )
        return 1
    print(f"[3/4] 发布完成（HTTP {status}）")

    # ── 4. 只读回读逐字节验证（两键命中 + 其余键保留；读延迟退避重读）──
    problems: list[str] = []
    readback_text = ""
    for attempt, wait_s in enumerate(READBACK_BACKOFFS_S, start=1):
        time.sleep(wait_s)
        fetched, status = ni.fetch_current(token, data_id)
        if fetched is None:
            problems = [f"回读失败（HTTP {status}）"]
        else:
            readback_text = fetched
            problems = _readback_mismatch(fetched, current, current_prompts, target_values, keys)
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
            f"——如需回滚，把 {BACKUP_PATH} 内容发回 {data_id}"
            "（或把备份路径告诉主会话协助处理）\n"
        )
        return 1
    if readback_text != ni.serialize_payload(target):
        # 服务端序列化差异（缩进/键序）不影响功能：两键与保留面已逐字节校验通过
        print("[4/4] 注：全文序列化形态与待发文本存在服务端规整化差异（键值面已逐字节一致）")
    final_prompts = json.loads(readback_text).get("prompts") or {}  # 上一段已校验合法 JSON
    lens = " / ".join(f"{key} len={len(final_prompts.get(key, ''))}" for key in keys)
    print(f"[4/4] DONE-OK：{lens} 与目标值逐字节一致，其余键全保留")
    print("生效：dev 后端 Nacos 客户端秒级收到推送（热更免重启）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

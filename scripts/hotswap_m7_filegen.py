#!/usr/bin/env python3
"""M7 收尾运维：file_gen 配置的单键合并热更（Nacos prompts / spec 两 dataId）。

背景（docs/m7-exit-20261224.md §6.0 U2/U3）：
    M7 批次交付了对话内文件生成（REQ-075/076/077）：prompts 六键（fast.rewrite 调优教形、
    deep.planner、file_gen.script_writer / file_gen.guide_pdf / file_gen.guide_docx /
    file_gen.guide_xlsx）与 spec 的 file_gen 节（十键）都在代码种子 defaults.py 里，
    但运行态 Nacos 仍是旧教形/缺节（部署次序欠账——先码后 Nacos，M6 A22 同形态先例）。
    本脚本打通该断点，并承载灰度翻键（shadow → fast_enabled → deep_enabled）。

为什么不用 `NACOS_INIT_FORCE=1` 全量重发：
    全量重发会用代码种子覆盖运行态手动热更键（REQ-073 双轴运行点 0.42/0.70、
    vision.enabled、hitl.enabled 等），造成线上调优值静默回滚。本脚本只把目标键逐键
    合并进运行态文档，其余键逐字节保留。

键值单一事实源：
    目标键值全部从 apps/search-api/app/config_center/defaults.py 动态读取（按文件路径
    加载常量模块），脚本内零键值副本——避免与种子/nacos_init.py 双源漂移。

四步（形态沿 scripts/hotswap_memory_prompts.py 先例）：
    1. 备份运行态 dataId 全文 → `.zcode/tmp/nacos-backup/<dataId>-<时间戳>.json`；
    2. 合并目标键（prompts：六个提示词键；spec：file_gen 节十键；翻键：file_gen 节内
       对应布尔键）——存在则替换、不存在则新增，其余键/节原样保留；
    3. 差异摘要（键名级 + 长度/标量摘要，不贴提示词全文）→ 管理员发布；
    4. 只读回读：回读全文与待发目标逐叶子路径一致才算 DONE-OK；读延迟窗口按
       1.5s/2s/4s/8s 退避重读，仍不一致即非零退出并打印差异路径。

动作面：
    默认（无动作旗标）   prompts dataId 六键合并（fast.rewrite / deep.planner /
                         file_gen.script_writer / file_gen.guide_pdf /
                         file_gen.guide_docx / file_gen.guide_xlsx）；
    --spec               spec dataId 的 file_gen 节合并（其余节保留）：节已存在时只合并
                         七个非开关键（allowed_types/max_files/max_file_mb/sandbox_timeout_s/
                         script_llm_timeout_s/auto_retry/turn_extra_timeout_s），三个灰度
                         开关键（shadow/fast_enabled/deep_enabled）跳过并保留运行态现值，
                         diff 计划打印「保留运行态现值」；节缺失时按 defaults 十键整节种子化；
    --set-fast           仅把 spec file_gen.fast_enabled 置 true（走同一合并发布路径）；
    --set-deep           仅把 spec file_gen.deep_enabled 置 true（同上）；
    --set-shadow <bool>  仅把 spec file_gen.shadow 置 true|false（同上）。
    三开关键只能经 --set-* 修改；灰度翻键次序提示（脚本不强制）：shadow → fast_enabled → deep_enabled。

运行模式：
    DRY_RUN 默认开——不带 --apply 只打印 diff 计划（目标 dataId、将变更键、旧→新摘要），
    不发布；`--apply` 才实发。无管理员凭据时 DRY_RUN 降级为本地计划（读 defaults、
    打印待合并键清单，不读运行态、不发布，退出码 0）；`--apply` 无凭据直接中止。
    环境变量 DRY_RUN=1 亦强制 dry-run（沿先例脚本口径）。

幂等：重复运行 diff=0 → 打「已一致，跳过发布」并以 0 退出。

凭据纪律（硬约束）：只从环境变量 NACOS_INIT_USER/NACOS_INIT_PASS 读，成对提供，
零硬编码、零回显、零落盘，不走 .env 回落（写操作禁用仓库只读账号）。

用法（仓库根；管理员密码经交互读入，不进 shell 历史）：
    read -rs NACOS_INIT_PASS && export NACOS_INIT_PASS   # 密码：不回显读入
    export NACOS_INIT_USER=<管理员用户名>                 # 用户名非敏感，可直接 export

    # 0) 预览（不发布）：
    uv run --no-sync python scripts/hotswap_m7_filegen.py --dry-run
    uv run --no-sync python scripts/hotswap_m7_filegen.py --spec --dry-run

    # 1) U2：合并 prompts 六键 + spec file_gen 节：
    uv run --no-sync python scripts/hotswap_m7_filegen.py --apply
    uv run --no-sync python scripts/hotswap_m7_filegen.py --spec --apply

    # 2) U3：灰度翻键（次序 shadow → fast_enabled → deep_enabled）：
    uv run --no-sync python scripts/hotswap_m7_filegen.py --set-shadow true --apply
    uv run --no-sync python scripts/hotswap_m7_filegen.py --set-fast --apply
    uv run --no-sync python scripts/hotswap_m7_filegen.py --set-deep --apply

    执行后可清该条历史（zsh 用 `history -d <行号>` 删除）或改用密码管理器注入。
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import sys
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import nacos_init as ni  # noqa: E402 —— 复用登录/读取/发布/序列化唯一口径（安全边界同其 docstring）

DEFAULTS_PATH = REPO / "apps/search-api/app/config_center/defaults.py"
BACKUP_DIR = REPO / ".zcode/tmp/nacos-backup"

#: prompts dataId 需合并的六键（键名清单；键值从 defaults.py 动态读，脚本零值副本）。
PROMPTS_TARGET_KEYS: tuple[str, ...] = (
    "fast.rewrite",
    "deep.planner",
    "file_gen.script_writer",
    "file_gen.guide_pdf",
    "file_gen.guide_docx",
    "file_gen.guide_xlsx",
)

#: 翻键目标键（file_gen 节内布尔键）。
FLIP_KEY_FAST = "fast_enabled"
FLIP_KEY_DEEP = "deep_enabled"
FLIP_KEY_SHADOW = "shadow"

#: file_gen 节三个灰度开关键——只能经 --set-* 子命令修改。--spec 在节已存在时跳过
#: 这三键并保留运行态现值（防翻键后重跑 --spec 把灰度进度静默回滚，评审 P1）；
#: 仅节缺失时随整节种子化一起写入。
FILE_GEN_TOGGLE_KEYS: tuple[str, ...] = (FLIP_KEY_SHADOW, FLIP_KEY_FAST, FLIP_KEY_DEEP)

#: 回读退避窗（Nacos 配置推送/读取有秒级延迟）：首次 1.5s，未一致再 2s/4s/8s 三次重读。
READBACK_BACKOFFS_S: tuple[float, ...] = (1.5, 2.0, 4.0, 8.0)

_ORDER_HINT = (
    "灰度翻键次序提示（脚本不强制，由用户分步执行）："
    "shadow → fast_enabled → deep_enabled；"
    "禁 NACOS_INIT_FORCE=1 全量重发（会冲掉运行态手动热更键）。"
)

_MISSING = object()


def _data_id_for(suffix: str) -> str:
    """按后缀从 nacos_init.DATA_IDS 取 dataId 名（dataId 清单单一事实源）。"""
    matches = [data_id for data_id, _ in ni.DATA_IDS if data_id.endswith(suffix)]
    if len(matches) != 1:
        raise SystemExit(f"[abort] nacos_init.DATA_IDS 中无法唯一匹配 dataId 后缀 {suffix!r}")
    return matches[0]


def _admin_credentials() -> tuple[str, str] | None:
    """管理员凭据：仅环境变量（成对），不做 .env 回落——写操作不接受仓库只读账号。"""
    user = os.environ.get("NACOS_INIT_USER", "").strip()
    password = os.environ.get("NACOS_INIT_PASS", "").strip()
    if user and password:
        return user, password
    return None


def _load_defaults() -> tuple[dict[str, str], dict[str, Any]]:
    """逐字取 defaults.py 的 prompts 六键与 spec file_gen 节（按路径加载，不 import app 包）。"""
    spec = importlib.util.spec_from_file_location("_m7_defaults", DEFAULTS_PATH)
    if spec is None or spec.loader is None:  # 防御：路径失效
        raise SystemExit(f"[abort] 无法加载 defaults.py：{DEFAULTS_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    prompts_all = module.PROMPTS_CONFIG["prompts"]
    missing = [key for key in PROMPTS_TARGET_KEYS if key not in prompts_all]
    if missing:
        raise SystemExit(f"[abort] defaults.PROMPTS_CONFIG['prompts'] 缺目标键：{missing}")
    prompts_targets = {key: prompts_all[key] for key in PROMPTS_TARGET_KEYS}
    file_gen = module.SPEC_CONFIG.get("file_gen")
    if not isinstance(file_gen, dict) or not file_gen:
        raise SystemExit("[abort] defaults.SPEC_CONFIG 缺 file_gen 节（或非对象）")
    return prompts_targets, copy.deepcopy(file_gen)


def _diff_paths(
    a: Any, b: Any, prefix: tuple[str, ...] = ()
) -> list[tuple[str, ...]]:
    """全文档叶子级差异路径（dict 下钻，其余 JSON 规整化比对）。

    键存在性单独判定：删除值为 null 的键也须报差异（.get 两侧同 None 会漏检增删）。
    路径以元组表达（避免 prompts 键名自带 '.' 造成拆分歧义）。
    """
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[tuple[str, ...]] = []
        for key in sorted(set(a) | set(b)):
            if (key in a) != (key in b):
                present = a[key] if key in a else b[key]
                if isinstance(present, dict) and present:
                    # 整节新增/缺失时下钻到叶子键（与逐键 allowed 路径集合同度量纲）
                    out += _diff_paths(a.get(key, {}), b.get(key, {}), (*prefix, key))
                else:
                    out.append((*prefix, key))
                continue
            out += _diff_paths(a[key], b[key], (*prefix, key))
        return out
    same = json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(
        b, ensure_ascii=False, sort_keys=True
    )
    return [] if same else [prefix]


def _get_path(root: Any, path: tuple[str, ...]) -> Any:
    """按路径取值；路径不存在返回 _MISSING 哨兵。"""
    node = root
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _apply_assignments(
    target: dict[str, Any], assignments: Sequence[tuple[tuple[str, ...], Any]]
) -> None:
    """把 assignments 逐键写入 target（中间容器缺失则建空 dict；非 dict 容器拒绝）。"""
    for path, value in assignments:
        node: Any = target
        for part in path[:-1]:
            child = node.get(part)
            if child is None:
                child = {}
                node[part] = child
            if not isinstance(child, dict):
                raise ValueError(f"{'.'.join(path[:-1])} 在运行态不是 JSON 对象，拒绝覆盖")
            node = child
        node[path[-1]] = copy.deepcopy(value)


def _format_path(path: tuple[str, ...]) -> str:
    return ".".join(path)


def _value_summary(value: Any) -> str:
    """差异摘要：字符串只报长度（不贴提示词全文），标量直出，容器紧凑摘要。"""
    if isinstance(value, str):
        return f"len={len(value)}"
    if value is None or isinstance(value, (bool, int, float)):
        return json.dumps(value, ensure_ascii=False)
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    shown = text if len(text) <= 60 else text[:60] + "…"
    return f"{shown} (len={len(text)})"


def _readback_mismatch(readback_text: str, target: dict[str, Any]) -> list[str]:
    """回读校验（单次）：返回问题清单，空=回读全文与待发目标逐叶子路径一致。

    目标 = 运行态深拷贝 + 目标键合并，故「与 target 一致」等价于「目标键命中且其余键/
    节逐字节保留」。任何问题都只是「本次回读未通过」——由调用侧退避重读，避免 Nacos
    读延迟导致误报并误导回滚。
    """
    try:
        readback = json.loads(readback_text)
    except ValueError:
        return ["回读内容不是合法 JSON"]
    if not isinstance(readback, dict):
        return ["回读内容顶层不是 JSON 对象"]
    return [f"回读与目标不一致：{_format_path(path)}" for path in _diff_paths(readback, target)]


def _build_assignments(
    mode: str,
    current: dict[str, Any],
    prompts_targets: dict[str, str],
    file_gen_defaults: dict[str, Any],
    flip_key: str | None,
    flip_value: bool | None,
) -> list[tuple[tuple[str, ...], Any]]:
    """按动作 + 运行态现值构造待合并键清单（存在则替换、不存在则新增）。"""
    if mode == "prompts":
        if not isinstance(current.get("prompts"), dict):
            raise ValueError("运行态缺 prompts 对象——先人工核对，脚本不重建")
        return [(("prompts", key), prompts_targets[key]) for key in PROMPTS_TARGET_KEYS]
    existing_file_gen = current.get("file_gen")
    if existing_file_gen is not None and not isinstance(existing_file_gen, dict):
        raise ValueError("运行态 file_gen 节不是 JSON 对象——先人工核对，脚本不覆盖")
    if mode == "spec":
        if existing_file_gen is None:
            # 节缺失：整节种子化（含三个开关键）——初始化写入开关的唯一非 --set-* 路径。
            return [(("file_gen", key), value) for key, value in file_gen_defaults.items()]
        # 节已存在：只合并七个非开关键；三个开关键跳过并保留运行态现值——翻键后重跑
        # --spec 不得把灰度进度静默回滚（开关只能经 --set-* 修改，评审 P1）。
        return [
            (("file_gen", key), value)
            for key, value in file_gen_defaults.items()
            if key not in FILE_GEN_TOGGLE_KEYS
        ]
    if mode == "flip":
        if flip_key is None or flip_value is None:
            raise ValueError("翻键动作缺目标键/目标值")
        if existing_file_gen is None:
            # 节缺失：先用 defaults 种子补齐整节（保证节内十键齐备），再落翻键值。
            return [
                *((("file_gen", key), value) for key, value in file_gen_defaults.items()),
                (("file_gen", flip_key), flip_value),
            ]
        # 节已存在：只改目标布尔键，节内其余键与其它节原样保留。
        return [(("file_gen", flip_key), flip_value)]
    raise ValueError(f"未知动作：{mode}")


def _print_preserved_toggles(current: dict[str, Any]) -> None:
    """--spec 节已存在时被跳过的三个开关键：打印「保留运行态现值」（附现值摘要）。"""
    for key in FILE_GEN_TOGGLE_KEYS:
        value = _get_path(current, ("file_gen", key))
        if value is _MISSING:
            print(f"[3/4]   - file_gen.{key}: 保留运行态现值（节内缺键，保持缺失）")
        else:
            print(f"[3/4]   - file_gen.{key}: 保留运行态现值（{_value_summary(value)}）")


def _print_diff_plan(
    data_id: str,
    action_label: str,
    current: dict[str, Any],
    target: dict[str, Any],
    changed: Sequence[tuple[str, ...]],
) -> None:
    print(f"[3/4] 目标 dataId：{data_id}（动作：{action_label}）")
    print(f"[3/4] 将变更 {len(changed)} 个键（其余键/节原样保留）：")
    for path in changed:
        old = _get_path(current, path)
        new = _get_path(target, path)
        old_text = "（缺失）" if old is _MISSING else _value_summary(old)
        print(f"[3/4]   - {_format_path(path)}: {old_text} → {_value_summary(new)}")


def _print_local_plan(
    data_id: str,
    action_label: str,
    assignments: Sequence[tuple[tuple[str, ...], Any]],
) -> None:
    """无运行态读取时的本地计划：只列待合并/设置键与目标值摘要（值取自 defaults.py）。"""
    print(f"[2/4] 目标 dataId：{data_id}（动作：{action_label}）")
    print(f"[2/4] 待合并/设置键 {len(assignments)} 个（值取自 defaults.py 动态读取与命令行参数）：")
    for path, value in assignments:
        print(f"[2/4]   - {_format_path(path)} = {_value_summary(value)}")


def _parse_bool(value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"true", "1", "yes", "on"}:
        return True
    if lowered in {"false", "0", "no", "off"}:
        return False
    raise argparse.ArgumentTypeError("只接受 true|false")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hotswap_m7_filegen.py",
        description=(
            "M7 file_gen 配置热更：Nacos 单键合并（prompts 六键 / spec file_gen 节 / "
            "灰度翻键）。默认 DRY_RUN，--apply 才发布；禁 FORCE 全量重发。"
        ),
        epilog=(
            f"{_ORDER_HINT}\n\n"
            "用法示例（仓库根，凭据经环境变量注入）：\n"
            "  uv run --no-sync python scripts/hotswap_m7_filegen.py --dry-run\n"
            "  uv run --no-sync python scripts/hotswap_m7_filegen.py --apply\n"
            "  uv run --no-sync python scripts/hotswap_m7_filegen.py --spec --apply\n"
            "  uv run --no-sync python scripts/hotswap_m7_filegen.py --set-shadow true --apply\n"
            "  uv run --no-sync python scripts/hotswap_m7_filegen.py --set-fast --apply\n"
            "  uv run --no-sync python scripts/hotswap_m7_filegen.py --set-deep --apply\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    run_group = parser.add_mutually_exclusive_group()
    run_group.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印 diff 计划不发布（默认行为；无凭据时降级为本地计划）",
    )
    run_group.add_argument(
        "--apply",
        action="store_true",
        help="实际发布（四步流程：备份→合并→差异摘要→发布→回读校验）",
    )
    action_group = parser.add_mutually_exclusive_group()
    action_group.add_argument(
        "--spec",
        action="store_true",
        help=(
            "合并 spec dataId 的 file_gen 非开关键（节已存在时 shadow/fast_enabled/deep_enabled "
            "保留运行态现值，只能经 --set-* 修改；节缺失时整节种子化）；不给则默认合并 prompts 六键"
        ),
    )
    action_group.add_argument(
        "--set-fast",
        action="store_true",
        help="仅把 spec file_gen.fast_enabled 置 true（灰度翻键，次序列见下）",
    )
    action_group.add_argument(
        "--set-deep",
        action="store_true",
        help="仅把 spec file_gen.deep_enabled 置 true（灰度翻键，次序列见下）",
    )
    action_group.add_argument(
        "--set-shadow",
        metavar="{true|false}",
        type=_parse_bool,
        default=None,
        help="仅把 spec file_gen.shadow 置 true|false（灰度翻键，次序列见下）",
    )
    return parser.parse_args(argv)


def _resolve_action(
    args: argparse.Namespace,
) -> tuple[str, str, str | None, bool | None]:
    """→ (mode, action_label, flip_key, flip_value)。"""
    if args.spec:
        return "spec", "spec file_gen 节合并（非开关键；开关键仅经 --set-* 修改）", None, None
    if args.set_fast:
        return "flip", f"翻键 file_gen.{FLIP_KEY_FAST}=true", FLIP_KEY_FAST, True
    if args.set_deep:
        return "flip", f"翻键 file_gen.{FLIP_KEY_DEEP}=true", FLIP_KEY_DEEP, True
    if args.set_shadow is not None:
        return (
            "flip",
            f"翻键 file_gen.{FLIP_KEY_SHADOW}={str(args.set_shadow).lower()}",
            FLIP_KEY_SHADOW,
            args.set_shadow,
        )
    return "prompts", "prompts 六键合并", None, None


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    env_dry_run = bool(os.environ.get("DRY_RUN", "").strip())
    dry_run = (not args.apply) or env_dry_run
    if args.apply and env_dry_run:
        print("[note] 环境变量 DRY_RUN 已设置——强制 dry-run，忽略 --apply（未发布）")

    prompts_targets, file_gen_defaults = _load_defaults()
    mode, action_label, flip_key, flip_value = _resolve_action(args)
    data_id = _data_id_for(".prompts.json" if mode == "prompts" else ".spec.json")

    # ── 0. 管理员凭据（环境变量，成对）──
    credentials = _admin_credentials()
    if credentials is None:
        if not dry_run:
            sys.stderr.write(
                "[abort] 缺管理员凭据：请以 NACOS_INIT_USER/NACOS_INIT_PASS 环境变量注入"
                "（不与 .env 只读账号混用）\n"
            )
            return 1
        print("[1/4] 无管理员凭据（NACOS_INIT_USER/NACOS_INIT_PASS 未注入）——降级为本地计划："
              "不读运行态、不备份、不发布")
        if mode == "prompts":
            local_assignments: list[tuple[tuple[str, ...], Any]] = [
                (("prompts", key), prompts_targets[key]) for key in PROMPTS_TARGET_KEYS
            ]
        elif mode == "spec":
            local_assignments = [
                (("file_gen", key), value)
                for key, value in file_gen_defaults.items()
                if key not in FILE_GEN_TOGGLE_KEYS
            ]
        else:
            assert flip_key is not None and flip_value is not None  # _resolve_action 保证
            local_assignments = [(("file_gen", flip_key), flip_value)]
        _print_local_plan(data_id, action_label, local_assignments)
        if mode == "spec":
            print("[2/4]   - file_gen.shadow / file_gen.fast_enabled / file_gen.deep_enabled："
                  "节存在时保留运行态现值（只能经 --set-* 修改）；节缺失时按 defaults 种子写入")
        print("[3/4] DRY_RUN：已读取 defaults 并打印待合并/设置键清单（本地计划，未读运行态）："
              "实际旧值→新值 diff 计划需注入凭据后重跑，发布需 --apply")
        print(f"[note] {_ORDER_HINT}")
        return 0

    token = ni.login(*credentials)

    # ── 1. 备份运行态 ──
    current_text, status = ni.fetch_current(token, data_id)
    if current_text is None:
        sys.stderr.write(f"[abort] 运行态 {data_id} 读取失败（HTTP {status}）——中止，不发布\n")
        return 1
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    # 文件名带微秒：同秒多次运行不互相覆盖备份（precedent 秒级口径在连跑场景会覆写；
    # 用 datetime 而非 time.strftime('%f')——macOS 的 strftime 不展开 %f）。
    backup_path = BACKUP_DIR / f"{data_id}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
    backup_path.write_text(current_text, encoding="utf-8")
    print(f"[1/4] 备份运行态 → {backup_path}（{len(current_text)} 字符）")

    try:
        current = json.loads(current_text)
    except ValueError:
        sys.stderr.write("[abort] 运行态不是合法 JSON——中止，不发布\n")
        return 1
    if not isinstance(current, dict):
        sys.stderr.write("[abort] 运行态顶层不是 JSON 对象——中止，不发布（先人工核对）\n")
        return 1

    # ── 2. 合并目标键（仅目标键覆写，其余键/节原样保留）──
    try:
        assignments = _build_assignments(
            mode, current, prompts_targets, file_gen_defaults, flip_key, flip_value
        )
        target = copy.deepcopy(current)
        _apply_assignments(target, assignments)
    except ValueError as exc:
        sys.stderr.write(f"[abort] {exc}——中止，不发布\n")
        return 1
    print(f"[2/4] 合并目标键 {len(assignments)} 个（动作：{action_label}）")

    # ── 3. 差异摘要（键名级；不贴提示词全文）与自检 ──
    # 自检位：target 由 current 深拷贝得来，此处的「差异 ⊆ 目标键」是同进程自比，防不住
    # 合并逻辑本身的 bug——不高估保护层级，合并正确性由发布后回读校验兜底。
    changed = _diff_paths(current, target)
    allowed = {path for path, _ in assignments}
    unexpected = [path for path in changed if path not in allowed]
    if unexpected:
        sys.stderr.write(
            f"[abort] 自检异常（非目标键也被改动：{[_format_path(p) for p in unexpected]}）"
            "——合并逻辑有 bug，中止不发布\n"
        )
        return 1
    preserve_spec_toggles = mode == "spec" and isinstance(current.get("file_gen"), dict)
    if not changed:
        print(f"[3/4] 目标 dataId：{data_id}（动作：{action_label}）")
        if preserve_spec_toggles:
            _print_preserved_toggles(current)
        print("[3/4] 目标键与运行态已一致（diff=0）——已一致，跳过发布")
        return 0
    _print_diff_plan(data_id, action_label, current, target, changed)
    if preserve_spec_toggles:
        _print_preserved_toggles(current)

    if dry_run:
        print("[3/4] DRY_RUN：备份与差异摘要完成，未发布。去掉 DRY_RUN 加 --apply 重跑即正式发布。")
        return 0

    ok, status = ni.publish(token, data_id, target)
    if not ok:
        # 超时场景下请求可能已在服务端生效——不承诺「未变更」，幂等重跑由回读判定实际状态
        sys.stderr.write(
            f"[abort] 发布失败（HTTP {status}）——请重跑本脚本（幂等，回读校验会判定实际状态）\n"
        )
        return 1
    print(f"[3/4] 发布完成（HTTP {status}）")

    # ── 4. 只读回读逐键验证（目标键命中 + 其余键/节保留；读延迟退避重读）──
    problems: list[str] = []
    readback_text = ""
    for attempt, wait_s in enumerate(READBACK_BACKOFFS_S, start=1):
        time.sleep(wait_s)
        fetched, read_status = ni.fetch_current(token, data_id)
        if fetched is None:
            problems = [f"回读失败（HTTP {read_status}）"]
        else:
            readback_text = fetched
            problems = _readback_mismatch(fetched, target)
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
            f"——如需回滚，把 {backup_path} 内容发回 {data_id}"
            "（或把备份路径告诉主会话协助处理）\n"
        )
        return 1
    if readback_text != ni.serialize_payload(target):
        # 服务端序列化差异（缩进/键序）不影响功能：键值面已逐叶子路径校验通过
        print("[4/4] 注：全文序列化形态与待发文本存在服务端规整化差异（键值面已逐字节一致）")
    final = json.loads(readback_text)  # 上一段已校验合法 JSON
    print(
        f"[4/4] DONE-OK：{data_id} 已更新 {len(changed)} 个键，回读逐键与目标值一致，"
        "其余键/节全保留"
    )
    for path in changed:
        print(f"       {_format_path(path)} = {_value_summary(_get_path(final, path))}")
    print("生效：dev 后端 Nacos 客户端秒级收到推送（热更免重启）；"
          "prompts 热更后重跑 c3 命名检查/复判（M7 U2），翻键后按 U3 复验。")
    if mode == "flip":
        print(f"[note] {_ORDER_HINT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

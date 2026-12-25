#!/usr/bin/env python3
"""spec dataId 记忆键单键合并热更（memory.profile_max_tokens + memory.inventory）。

首例（记忆注入域修复包，memory-inject-contract-spec-20261224 §10 U1/U2/U3）：
    运行态 `ai_search.agent.spec.json` 的 `memory.profile_max_tokens` 仍为 300、
    无 `memory.inventory` 子节——本脚本把两处对齐代码种子（defaults.py），其余键
    （REQ-073 双轴运行点、hitl.*、vision.* 等运行态手动键）逐字节保留。

为什么不用 `NACOS_INIT_FORCE=1` 全量重发：
    全量重发会用代码种子覆盖运行态手动热更键（REQ-073 双轴运行点、vision.enabled、
    hitl.enabled 等），造成线上调优值静默回滚。故只合并本批目标键。

四步（形态沿 .zcode/tmp/hotswap_deep_turn_timeout.py / scripts/hotswap_memory_prompts.py）：
    1. 备份运行态 spec dataId 全文 → `.zcode/tmp/backup-spec-memory-<时间戳>.json`；
    2. 目标值动态读自 `apps/search-api/app/config_center/defaults.py` 的
       SPEC_CONFIG["memory"]（键值单一事实源、零键值副本）：
       `memory.profile_max_tokens` **仅当运行态值=旧种子 300 才抬到种子值 800**；
       运行态已是其他手动值（非 300）则保留原值并在差异摘要明示（不静默冲掉）；
       `memory.inventory` 子节合并——运行态已有键保留（幂等，不回冲用户热更过的
       enabled/keywords），缺键补种子初值；`--set-inventory-enabled <true|false>`
       在同一合并发布路径上改 `memory.inventory.enabled`（U3 翻闸 / 回退门）；
    3. 差异键白名单预检（恰为 `memory.profile_max_tokens` / `memory.inventory*`，
       白名单外差异中止）→ 本地校验预检（`validate_asset`，与发布口同规则）→
       管理员发布；
    4. 只读回读逐字节校验（退避重读）→ DONE-OK。

幂等：重复运行差异键=0 → 打「已一致，跳过发布」并以 0 退出。
默认 DRY_RUN：只做备份 + 差异预览 + 校验预检，不发布；加 `--apply` 才实发。

凭据纪律（硬约束）：只从环境变量 NACOS_INIT_USER/NACOS_INIT_PASS 读，零硬编码、
零回显、零写入任何文件。禁 FORCE 全量重发（本脚本从不触发）。

用法（仓库根）：
    read -rs NACOS_INIT_PASS && export NACOS_INIT_PASS   # 密码：不回显读入
    export NACOS_INIT_USER=<管理员用户名>
    # 预览（默认 DRY_RUN）：
    uv run --no-sync python scripts/hotswap_spec_memory.py
    # U1+U2 正式发布（profile_max_tokens 300→800 + memory.inventory 子节落键，
    # enabled 先按种子=false 落键不翻闸）：
    uv run --no-sync python scripts/hotswap_spec_memory.py --apply
    # U3 翻闸（灰度启用盘点全量注入）：
    uv run --no-sync python scripts/hotswap_spec_memory.py --set-inventory-enabled true --apply
    # 回退门（单键翻回关闭）：
    uv run --no-sync python scripts/hotswap_spec_memory.py --set-inventory-enabled false --apply
回滚：把本次备份 `backup-spec-memory-<时间戳>.json` 内容原样发回 spec dataId
（Nacos 控制台编辑粘贴，或用同类单键脚本）。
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
import nacos_init as ni  # noqa: E402 —— 复用登录/读取/发布/序列化唯一口径

DEFAULTS_PATH = REPO / "apps/search-api/app/config_center/defaults.py"
BACKUP_DIR = REPO / ".zcode/tmp"
BACKUP_PATH = BACKUP_DIR / f"backup-spec-memory-{time.strftime('%Y%m%d-%H%M%S')}.json"

PROFILE_PATH = "memory.profile_max_tokens"
INVENTORY_PATH = "memory.inventory"
#: 旧种子基线（v1.75 之前 profile_max_tokens=300）：仅运行态恰为该旧种子才抬到新种子；
#: 其他运行态手动值一律保留（不静默覆盖手动热更键）。
LEGACY_PROFILE_MAX_TOKENS = 300

# 回读退避窗（Nacos 配置推送/读取有秒级延迟，沿 hotswap_memory_prompts 先例）
READBACK_BACKOFFS_S: tuple[float, ...] = (1.5, 2.0, 4.0, 8.0)


def _admin_credentials() -> tuple[str, str] | None:
    """管理员凭据：仅环境变量（成对），不做 .env 回落——写操作不接受仓库只读账号。"""
    user = os.environ.get("NACOS_INIT_USER", "").strip()
    password = os.environ.get("NACOS_INIT_PASS", "").strip()
    if user and password:
        return user, password
    return None


def _load_seed() -> tuple[int, dict]:
    """动态读取 defaults.py 的 memory 种子（键值单一事实源，零键值副本）。

    按路径加载不 import app 包（defaults.py 仅依赖 typing，无 app import）。
    """
    spec = importlib.util.spec_from_file_location("_memory_defaults", DEFAULTS_PATH)
    if spec is None or spec.loader is None:
        raise SystemExit(f"[abort] 无法加载 defaults.py：{DEFAULTS_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    memory_seed = module.SPEC_CONFIG.get("memory")
    if not isinstance(memory_seed, dict):
        raise SystemExit("[abort] defaults.py SPEC_CONFIG 缺 memory 节（形态异常）")
    profile_seed = memory_seed.get("profile_max_tokens")
    inventory_seed = memory_seed.get("inventory")
    if not isinstance(profile_seed, int) or isinstance(profile_seed, bool):
        raise SystemExit(
            f"[abort] defaults.py memory.profile_max_tokens 形态异常：{type(profile_seed).__name__}"
        )
    if not isinstance(inventory_seed, dict):
        raise SystemExit("[abort] defaults.py memory.inventory 缺失或非对象（形态异常）")
    return profile_seed, copy.deepcopy(inventory_seed)


def _diff_paths(a: object, b: object, prefix: str = "") -> list[str]:
    """全文档叶子级差异路径（dict 下钻，其余 JSON 规整化比对）。

    键存在性单独判定：删除值为 null 的键也须报差异。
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


def _diff_allowed(path: str) -> bool:
    """差异键白名单：恰为 memory.profile_max_tokens / memory.inventory（含其子键）。"""
    return (
        path == PROFILE_PATH
        or path == INVENTORY_PATH
        or path.startswith(INVENTORY_PATH + ".")
    )


def _build_target(
    current: dict,
    seed_profile: int,
    seed_inventory: dict,
    *,
    set_inventory_enabled: bool | None = None,
) -> tuple[dict | None, str | None]:
    """构造待发 payload（深拷贝运行态 + 仅合并目标键）；失败返回 (None, 原因)。"""
    current_memory = current.get("memory")
    if not isinstance(current_memory, dict):
        return None, "运行态 spec 缺 memory 对象（形态异常）——请先人工核对"
    if "profile_max_tokens" not in current_memory:
        return None, "运行态 spec 缺 memory.profile_max_tokens 键（形态异常）——请先人工核对"
    current_profile = current_memory.get("profile_max_tokens")
    if isinstance(current_profile, bool) or not isinstance(current_profile, int):
        return None, "运行态 memory.profile_max_tokens 非整数（形态异常）——请先人工核对"
    current_inventory = current_memory.get("inventory")
    if current_inventory is not None and not isinstance(current_inventory, dict):
        return None, "运行态 memory.inventory 非对象（形态异常）——请先人工核对"
    target = copy.deepcopy(current)
    target_memory = target["memory"]
    # 仅旧种子 300 → 新种子（800）；其他运行态手动值保留，不静默覆盖
    if current_profile == LEGACY_PROFILE_MAX_TOKENS:
        target_memory["profile_max_tokens"] = seed_profile
    # 子节合并：运行态已有键保留（幂等，不回冲运行态手动热更值），缺键补种子
    merged_inventory = copy.deepcopy(seed_inventory)
    if isinstance(current_inventory, dict):
        merged_inventory.update(copy.deepcopy(current_inventory))
    if set_inventory_enabled is not None:
        merged_inventory["enabled"] = set_inventory_enabled
    target_memory["inventory"] = merged_inventory
    return target, None


def _precheck(data_id: str, target: dict) -> int:
    """发布口同规则校验预检（validate_asset 整份校验：结构+范围+密钥嗅探）。"""
    sys.path.insert(0, str(REPO / "apps/search-api"))
    try:
        from app.config_center.validator import AssetValidationError, validate_asset
    except Exception as exc:  # noqa: BLE001 —— 导入失败（环境问题）直接报错
        sys.stderr.write(f"[abort] 无法导入 validator（校验预检不可用）：{exc}\n")
        return 1
    try:
        validate_asset(data_id, target)
    except AssetValidationError as exc:
        sys.stderr.write("[abort] 本地校验预检失败（validator 拒收——违规发布必整版拒收）：\n")
        for violation in exc.violations:
            sys.stderr.write(f"  - {violation}\n")
        return 1
    return 0


def _readback_mismatch(readback_text: str, target: dict) -> list[str]:
    """回读校验（单次）：差异路径非空即未通过（目标键命中 + 其余键全保留）。"""
    try:
        readback = json.loads(readback_text)
    except ValueError:
        return ["回读内容不是合法 JSON"]
    changed = _diff_paths(readback, target)
    if not changed:
        return []
    return [f"回读与待发内容不一致：{changed[:8]}"]


def _summarize_diff(current: dict, target: dict, seed_profile: int) -> None:
    """打印差异摘要（键名级，零敏感值）。"""
    current_memory = current.get("memory") or {}
    target_memory = target.get("memory") or {}
    old_profile = current_memory.get("profile_max_tokens")
    new_profile = target_memory.get("profile_max_tokens")
    if old_profile != new_profile:
        print(
            f"[3/4] diff {PROFILE_PATH}: {old_profile!r} → {new_profile!r}"
        )
    elif old_profile != seed_profile:
        print(
            f"[3/4] 保留 {PROFILE_PATH} 运行态手动值 {old_profile!r}"
            f"（非旧种子 {LEGACY_PROFILE_MAX_TOKENS}，不自动抬升到种子 {seed_profile}）"
        )
    old_inv = current_memory.get("inventory")
    new_inv = target_memory.get("inventory")
    if old_inv != new_inv and isinstance(new_inv, dict):
        if not isinstance(old_inv, dict):
            print(
                f"[3/4] diff {INVENTORY_PATH}: 运行态缺失/非对象 → 合并种子子节（keys={sorted(new_inv)}）"
            )
        else:
            changed_keys = sorted(
                key
                for key in set(old_inv) | set(new_inv)
                if old_inv.get(key) != new_inv.get(key)
            )
            print(
                f"[3/4] diff {INVENTORY_PATH}: 子键变更 {changed_keys}"
                f"（合并后 keys={sorted(new_inv)}，运行态已有键保留）"
            )


def _parse_bool(value: str) -> bool:
    """--set-inventory-enabled 布尔解析（true|false；非法值 argparse 报错中止）。"""
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise argparse.ArgumentTypeError("须为布尔值 true|false")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="spec dataId 记忆键单键合并热更（默认 DRY_RUN，--apply 才发布）"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="正式发布（缺省仅备份+差异预览+校验预检，不发布）",
    )
    parser.add_argument(
        "--set-inventory-enabled",
        metavar="{true|false}",
        type=_parse_bool,
        default=None,
        help="仅把 memory.inventory.enabled 置 true|false（U3 翻闸/回退门；走同一合并发布路径）",
    )
    args = parser.parse_args(argv)

    seed_profile, seed_inventory = _load_seed()

    # ── 0. 管理员凭据（仅环境变量，成对）──
    credentials = _admin_credentials()
    if credentials is None:
        sys.stderr.write(
            "[abort] 缺管理员凭据：请以 NACOS_INIT_USER/NACOS_INIT_PASS 环境变量注入"
            "（成对；不读 .env 只读账号、不入命令行参数）\n"
        )
        return 1
    token = ni.login(*credentials)
    data_id = next(d for d, _ in ni.DATA_IDS if "spec" in d)

    # ── 1. 备份运行态 ──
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
    if not isinstance(current, dict):
        sys.stderr.write("[abort] 运行态 spec 顶层非对象——中止，不发布\n")
        return 1

    # ── 2. 构造目标（仅合并目标键）──
    target, error = _build_target(
        current,
        seed_profile,
        seed_inventory,
        set_inventory_enabled=args.set_inventory_enabled,
    )
    if target is None:
        sys.stderr.write(f"[abort] {error}\n")
        return 1

    # ── 3. 差异键白名单 + 校验预检 ──
    changed = _diff_paths(current, target)
    disallowed = sorted(path for path in changed if not _diff_allowed(path))
    if disallowed:
        sys.stderr.write(
            f"[abort] 差异键白名单预检失败（白名单外差异：{disallowed[:8]}）"
            "——运行态漂移，先人工核对再发，中止不发布\n"
        )
        return 1
    if not changed:
        print("[3/4] 目标键与运行态已一致（diff=0）——跳过发布（幂等退出）")
        return 0
    _summarize_diff(current, target, seed_profile)
    if _precheck(data_id, target):
        return 1
    print("[3/4] 差异键白名单命中 + validator 预检通过")

    if not args.apply:
        print(
            "[3/4] DRY_RUN（默认）：备份、差异预览与校验预检完成，未发布。"
            "加 --apply 重跑即正式发布。"
        )
        return 0

    # ── 4. 管理员发布 + 只读回读 ──
    ok, status = ni.publish(token, data_id, target)
    if not ok:
        # 超时场景下请求可能已在服务端生效——幂等重跑由回读判定实际状态
        sys.stderr.write(
            f"[abort] 发布失败（HTTP {status}）——请重跑本脚本（幂等，回读校验会判定实际状态）\n"
        )
        return 1
    print(f"[4/4] 发布完成（HTTP {status}）")

    problems: list[str] = []
    readback_text = ""
    for attempt, wait_s in enumerate(READBACK_BACKOFFS_S, start=1):
        time.sleep(wait_s)
        fetched, status = ni.fetch_current(token, data_id)
        if fetched is None:
            problems = [f"回读失败（HTTP {status}）"]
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
            f"——如需回滚，把 {BACKUP_PATH} 内容发回 {data_id}"
            "（或把备份路径告诉主会话协助处理）\n"
        )
        return 1
    if readback_text != ni.serialize_payload(target):
        print("[4/4] 注：全文序列化形态与待发文本存在服务端规整化差异（键值面已逐字节一致）")
    target_memory = target["memory"]
    target_inventory = target_memory["inventory"]
    print(
        f"[4/4] DONE-OK：memory.profile_max_tokens={target_memory['profile_max_tokens']}，"
        f"memory.inventory enabled={str(target_inventory.get('enabled')).lower()} "
        f"keys={sorted(target_inventory)}；其余键全保留"
    )
    print("生效：dev 后端 Nacos 客户端秒级收到推送（热更仅对后续轮生效，免重启）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

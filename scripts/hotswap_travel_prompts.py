#!/usr/bin/env python3
"""travel prompts 六键单键合并热更（ai_search.agent.prompts.json——travel 批次 4 提示词定稿）。

背景（travel 批次 4 提示词面，2027-01-01 工单）：
    travel 批次 4 六键提示词定稿此前缺 prompts 侧单键合并热更工具：
    travel.expert.orchestrator / travel.expert.transport / travel.expert.hotel /
    travel.expert.attraction / travel.expert.dining（五键 v1.77 登键骨架→批次 4
    prompt-engineer 编译定稿）+ travel.writer.system（批次 4 新键，TripPlan→Markdown
    表格答案载体）。运行态含 REQ-073 双轴运行点/vision/hitl/memory.inventory 等
    大量手动热更键。运行态六键当前状态（缺失/旧骨架/已一致）由本脚本运行时甄别：
    缺失补种子、已一致幂等跳过、不一致冲突中止人工介入——绝不静默覆盖。

为什么不用 `NACOS_INIT_FORCE=1` 全量重发（本脚本禁 FORCE，环境变量带 FORCE 直接中止）：
    全量重发会用代码种子覆盖运行态手动热更键（REQ-073 双轴运行点、vision.enabled、
    hitl.enabled、memory.inventory 等），造成线上调优值静默回滚。故只合并本批六键，
    其余键逐字节保留。

发布面（恰六键，其余逐字节保留）：
    `ai_search.agent.prompts.json` → `prompts` 下合并上述六键。值逐字取自
    apps/search-api/app/config_center/defaults.py 的 PROMPTS_CONFIG（勿手抄字面量——
    脚本动态读取，保证单一事实源）；发布前与 scripts/nacos_init.py 镜像做 parity
    快检（TestNacosInitScriptParity 同源，漂移即中止）。travel.intake.parse（批次 2
    键）不在本脚本白名单——「其余键逐字节保留」原则同样覆盖它。

五步（形态沿 scripts/hotswap_travel_seed.py 先例）：
    1. 备份 prompts dataId 运行态全文 → `.zcode/tmp/backup-travel-prompts-<时间戳>-<dataId>.json`；
    2. 自检：defaults.py 六键形态闸（非空字符串）+ 与 nacos_init.py 镜像 parity 快检；
    3. 合并（仅白名单六键：缺失补种子；已有且相等=幂等无操作；已有且不等=冲突中止
       不静默覆盖）→ 差异白名单预检 → `validate_asset` 校验预检（复用 config_center
       validator，与发布口同规则——违规发布必整版拒收）；
    4. 发布（发布前 TOCTOU 复检：再读一次运行态与合并基线 diff，白名单外出现任何
       差异=窗口内被并发修改，中止不发布——复检读取失败/非法 JSON 同样中止）；
    5. 只读回读全文逐字节校验（1.5/2/4/8s 退避重读——Nacos 读延迟窗口）→ DONE-OK。

幂等与冲突防御：
    六键已全部一致 → diff=0 跳过发布以 0 退出；部分缺失 → 仅补缺失键；
    某键已存在且与种子**不一致** → abort 提示人工介入（以运行态现值为准不覆盖，
    绝不静默冲掉手动热更值）；补齐后再重跑即幂等。
DRY_RUN=1：备份、自检、合并 diff 摘要（键名+长度级，零内容）与校验预检完成即退出，不发布。
--self-test：离线自测合并逻辑（内存 fixture，不连 Nacos、不需要凭据），覆盖 parity 闸/
    合并/保留/幂等/冲突不覆盖/形态异常/白名单精确/种子形态闸/TOCTOU 复检甄别。

凭据纪律（硬约束）：只从环境变量 NACOS_INIT_USER/NACOS_INIT_PASS 读（成对），零硬编码、
零回显、零写入任何文件，不做 .env 回落——写操作不接受仓库只读账号。

用法（仓库根；管理员密码经交互读入，不进 shell 历史）：
    read -rs NACOS_INIT_PASS && export NACOS_INIT_PASS   # 密码：不回显读入
    export NACOS_INIT_USER=<管理员用户名>                 # 用户名非敏感，可直接 export
    DRY_RUN=1 uv run --no-sync python scripts/hotswap_travel_prompts.py   # 先预览
    uv run --no-sync python scripts/hotswap_travel_prompts.py             # 正式发布
    uv run --no-sync python scripts/hotswap_travel_prompts.py --self-test  # 离线自测（免凭据）
回滚：把 `.zcode/tmp/backup-travel-prompts-<时间戳>-<dataId>.json` 内容原样发回该 dataId
（Nacos 控制台编辑粘贴，或用同类单键合并脚本）。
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
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import nacos_init as ni  # noqa: E402 —— 复用登录/读取/发布/序列化唯一口径（安全边界同其 docstring）

DEFAULTS_PATH = REPO / "apps/search-api/app/config_center/defaults.py"
BACKUP_DIR = REPO / ".zcode/tmp"
_STAMP = time.strftime("%Y%m%d-%H%M%S")

#: 白名单六键（值源=defaults.py PROMPTS_CONFIG；travel.intake.parse=批次 2 键不在其列）。
TRAVEL_PROMPT_KEYS: tuple[str, ...] = (
    "travel.expert.orchestrator",
    "travel.expert.transport",
    "travel.expert.hotel",
    "travel.expert.attraction",
    "travel.expert.dining",
    "travel.writer.system",
)

# 回读退避窗（Nacos 配置推送/读取有秒级延迟，沿 hotswap_travel_seed 先例）
READBACK_BACKOFFS_S: tuple[float, ...] = (1.5, 2.0, 4.0, 8.0)

_MISSING = object()


# ─────────────────────────── 种子装载与自检 ───────────────────────────


def _load_defaults_module() -> Any:
    """按路径加载 defaults.py（不 import app 包——defaults.py 仅依赖 typing）。"""
    spec = importlib.util.spec_from_file_location("_travel_prompts_defaults", DEFAULTS_PATH)
    if spec is None or spec.loader is None:
        raise SystemExit(f"[abort] 无法加载 defaults.py：{DEFAULTS_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_values() -> dict[str, str]:
    """六键种子（deep 读取 defaults.py PROMPTS_CONFIG，单一事实源零手抄）+ 形态闸。

    形态闸：六键均须非空字符串（提示词定稿载体；空串/非字符串=defaults.py 被改坏，
    违者中止——防「落空值种子」静默清空运行态提示词）。
    """
    module = _load_defaults_module()
    config = getattr(module, "PROMPTS_CONFIG", None)
    prompts = config.get("prompts") if isinstance(config, dict) else None
    if not isinstance(prompts, dict):
        raise SystemExit("[abort] defaults.py PROMPTS_CONFIG 缺 prompts 对象（形态异常）")
    values: dict[str, str] = {}
    problems: list[str] = []
    for key in TRAVEL_PROMPT_KEYS:
        value = prompts.get(key)
        if not isinstance(value, str) or not value.strip():
            problems.append(
                f"defaults.py prompts.{key} 非非空字符串（形态异常，实际形态 "
                f"{type(value).__name__}）"
            )
            continue
        values[key] = value
    if problems:
        for item in problems:
            sys.stderr.write(f"[abort] 种子形态闸未过：{item}\n")
        raise SystemExit(1)
    return values


def _parity_drift(seed_values: dict[str, str]) -> list[str]:
    """defaults.py ≡ scripts/nacos_init.py 六键 parity（TestNacosInitScriptParity 同源快检）。

    返回漂移键清单（空=一致）；镜像缺失某键或值不一致都算漂移——两处种子须同批同步，
    先修齐再跑本脚本。
    """
    ni_config = ni.PROMPTS_CONFIG if isinstance(ni.PROMPTS_CONFIG, dict) else {}
    ni_prompts = ni_config.get("prompts")
    drift: list[str] = []
    for key in TRAVEL_PROMPT_KEYS:
        mirror = ni_prompts.get(key, _MISSING) if isinstance(ni_prompts, dict) else _MISSING
        if mirror is _MISSING or not _json_eq(mirror, seed_values[key]):
            drift.append(key)
    return drift


def _load_seeds() -> dict[str, str]:
    """六键种子 + 形态闸 + parity 快检（任一不过即中止）。"""
    values = _seed_values()
    drift = _parity_drift(values)
    if drift:
        sys.stderr.write(
            f"[abort] defaults.py 与 scripts/nacos_init.py 镜像 parity 快检失败（漂移键：{drift}）"
            "——两处种子须同批同步（TestNacosInitScriptParity），先修齐再跑本脚本\n"
        )
        raise SystemExit(1)
    return values


def _prompt_faces(seeds: dict[str, str]) -> dict[tuple[str, ...], object]:
    """六键 → 合并面（路径统一为 ("prompts", key) 两段形态）。"""
    return {("prompts", key): seeds[key] for key in TRAVEL_PROMPT_KEYS}


def _json_eq(a: object, b: object) -> bool:
    """JSON 规整化相等（dict/标量统一序列化比对——与 _diff_paths 同口径）。"""
    return json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(
        b, ensure_ascii=False, sort_keys=True
    )


# ─────────────────────────── 合并（纯函数，--self-test 覆盖） ───────────────────────────


def _lookup(doc: dict[str, Any], path: tuple[str, ...]) -> object:
    """按路径取值；任一父级缺失/非对象返回 _MISSING。"""
    node: object = doc
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


def _merge_faces(
    current: dict[str, Any],
    faces: dict[tuple[str, ...], object],
) -> tuple[dict[str, Any] | None, list[tuple[str, ...]], list[tuple[str, ...]], list[str], str | None]:
    """合并白名单面：缺失面补种子；已有且相等=幂等无操作；已有且不等=冲突不覆盖。

    返回 (target, added, unchanged, conflicts, shape_error)。
    target=None 表示存在冲突或形态异常（不可发布）——冲突以运行态现值为准，
    提示人工介入，绝不静默覆盖；输入 current 不被改写（深拷贝纪律）。
    """
    for path in faces:
        for depth in range(len(path) - 1):
            parent = _lookup(current, path[: depth + 1])
            if parent is _MISSING or not isinstance(parent, dict):
                return None, [], [], [], (
                    f"运行态缺 {'.'.join(path[: depth + 1])} 或非对象（形态异常）——请先人工核对"
                )
    added: list[tuple[str, ...]] = []
    unchanged: list[tuple[str, ...]] = []
    conflicts: list[str] = []
    for path, seed in faces.items():
        present = _lookup(current, path)
        if present is _MISSING:
            added.append(path)
        elif _json_eq(present, seed):
            unchanged.append(path)
        else:
            conflicts.append(".".join(path))
    if conflicts:
        return None, added, unchanged, sorted(conflicts), None
    target = copy.deepcopy(current)
    for path in added:
        node: dict[str, Any] = target
        for key in path[:-1]:
            child = node[key]
            if not isinstance(child, dict):  # 上一段已校验父级形态；防御性收窄
                return None, [], [], [], (
                    f"合并内部异常：{'.'.join(path[:-1])} 非对象——中止不发布"
                )
            node = child
        node[path[-1]] = copy.deepcopy(faces[path])
    return target, added, unchanged, conflicts, None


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
    return [] if _json_eq(a, b) else [prefix.rstrip(".")]


def _describe_value(value: object) -> str:
    """值形态一句话描述（键名/长度级，零值内容）。"""
    if isinstance(value, dict):
        keys = sorted(str(k) for k in value)
        head = ",".join(keys[:6]) + ("…" if len(keys) > 6 else "")
        return f"object {len(keys)} 键[{head}]"
    if isinstance(value, str):
        return f"string len={len(value)}"
    return type(value).__name__


def _summarize_diff(faces: dict[tuple[str, ...], object], added: list[tuple[str, ...]], unchanged: list[tuple[str, ...]]) -> None:
    """差异摘要（只列键路径 + 形态，零值内容）。"""
    for path in sorted(added):
        value = faces[path]
        note = ""
        if isinstance(value, dict) and "enabled" in value:
            note = f"，enabled={str(value['enabled']).lower()}"
        print(f"  + {'.'.join(path)}（新增：{_describe_value(value)}{note}）")
    for path in sorted(unchanged):
        print(f"  = {'.'.join(path)}（运行态已与种子一致，幂等保留）")


# ─────────────────────────── 校验预检与回读 ───────────────────────────


def _precheck(data_id: str, target: dict[str, Any]) -> int:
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


def _readback_mismatch(readback_text: str, target: dict[str, Any]) -> list[str]:
    """回读校验（单次）：差异路径非空即未通过（六键命中 + 其余键全保留）。"""
    try:
        readback = json.loads(readback_text)
    except ValueError:
        return ["回读内容不是合法 JSON"]
    changed = _diff_paths(readback, target)
    if not changed:
        return []
    return [f"回读与待发内容不一致：{changed[:8]}"]


def _non_whitelist_drift(
    baseline: dict[str, Any], latest: dict[str, Any], allowed: set[str]
) -> list[str]:
    """发布前 TOCTOU 复检（纯函数）：合并基线 → 最新运行态 diff 面落在白名单外的路径。

    返回非空=「读取→合并→发布」窗口内他人改了白名单外键，整份发布 target 会静默冲掉
    这些改动——调用方必须中止不发布（重跑本脚本即可基于最新运行态重新合并）。
    白名单六键自身的并发差异不在本闸内：六键归属本脚本管理，冲突/幂等语义由
    _merge_faces 在合并时把守（latest 非法 JSON/顶层非对象由调用方先行拦截）。
    """
    return [p for p in _diff_paths(baseline, latest) if p not in allowed]


# ─────────────────────────── 离线自测（--self-test，不连 Nacos） ───────────────────────────


def _self_test() -> int:
    """合并逻辑离线自测：内存 fixture 假运行态 JSON，断言 parity/合并/保留/幂等/冲突/diff 面。"""
    seeds = _seed_values()  # 形态闸（异常形态直接中止——与正式运行同闸）
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        if not ok:
            failures.append(f"{name}{('：' + detail) if detail else ''}")

    # t0 parity 闸：defaults ≡ nacos_init 六键（TestNacosInitScriptParity 同源快检）
    drift = _parity_drift(seeds)
    check("t0.parity", not drift, str(drift))

    # t1 六键全缺 → 全补 + 其余键逐字节保留（prompts 内外两层都验）
    current: dict[str, Any] = {
        "schema_version": 1,
        "updated_at": "fixture",
        "prompts": {
            "fast.rewrite": "fixture-rewrite",
            "memory.extract": "fixture-extract",
        },
    }
    faces = _prompt_faces(seeds)
    target, added, unchanged, conflicts, err = _merge_faces(current, faces)
    check("t1.err", err is None and target is not None, str(err))
    check("t1.added", sorted(".".join(p) for p in added) == sorted(".".join(p) for p in faces), str(added))
    check("t1.unchanged", not unchanged, str(unchanged))
    check("t1.conflicts", not conflicts, str(conflicts))
    if target is not None:
        for key in TRAVEL_PROMPT_KEYS:
            check(f"t1.seed.{key}", _json_eq(target["prompts"][key], seeds[key]))
        check("t1.preserve", _json_eq(
            {k: v for k, v in target["prompts"].items() if k not in TRAVEL_PROMPT_KEYS},
            current["prompts"],
        ))
        check("t1.topology", _json_eq(
            {k: v for k, v in target.items() if k != "prompts"},
            {k: v for k, v in current.items() if k != "prompts"},
        ))

    # t2 幂等：六键运行态已全部一致（种子原值）→ 无操作
    idem = copy.deepcopy(current)
    for key in TRAVEL_PROMPT_KEYS:
        idem["prompts"][key] = seeds[key]
    _, added2, unchanged2, conflicts2, err2 = _merge_faces(idem, faces)
    check("t2.err", err2 is None, str(err2))
    check("t2.added", not added2, str(added2))
    check("t2.unchanged", sorted(p[1] for p in unchanged2) == sorted(TRAVEL_PROMPT_KEYS), str(unchanged2))
    check("t2.conflicts", not conflicts2, str(conflicts2))

    # t3 部分缺失：两键已一致 + 四键缺失 → 仅补缺失四键，已一致键幂等保留
    partial = copy.deepcopy(idem)
    for key in ("travel.expert.transport", "travel.expert.hotel", "travel.expert.attraction", "travel.expert.dining"):
        del partial["prompts"][key]
    target3, added3, unchanged3, conflicts3, err3 = _merge_faces(partial, faces)
    check("t3.err", err3 is None and target3 is not None, str(err3))
    check("t3.added", sorted(p[1] for p in added3)
          == ["travel.expert.attraction", "travel.expert.dining", "travel.expert.hotel", "travel.expert.transport"],
          str(added3))
    check("t3.unchanged", sorted(p[1] for p in unchanged3)
          == ["travel.expert.orchestrator", "travel.writer.system"], str(unchanged3))
    check("t3.conflicts", not conflicts3, str(conflicts3))
    if target3 is not None:
        check("t3.preserve", _json_eq(target3["prompts"]["fast.rewrite"], partial["prompts"]["fast.rewrite"]))
        check("t3.seed", _json_eq(target3["prompts"]["travel.expert.transport"], seeds["travel.expert.transport"]))

    # t4 冲突：orchestrator 运行态已有且值不同 → 冲突不覆盖（target=None，输入不被改写）
    conflict_doc = copy.deepcopy(idem)
    conflict_doc["prompts"]["travel.expert.orchestrator"] = "旧版骨架"
    target4, _, _, conflicts4, err4 = _merge_faces(conflict_doc, faces)
    check("t4.target-none", target4 is None and err4 is None, f"target4={target4!r} err4={err4}")
    check("t4.conflicts", conflicts4 == ["prompts.travel.expert.orchestrator"], str(conflicts4))
    check("t4.immutable", conflict_doc["prompts"]["travel.expert.orchestrator"] == "旧版骨架")

    # t5 形态异常：运行态缺 prompts 对象 → shape_error 中止
    _, _, _, _, err5 = _merge_faces({"schema_version": 1}, faces)
    check("t5.shape", err5 is not None and "prompts" in err5, str(err5))

    # t6 白名单精确性：diff 路径恰为新增键（合并逻辑 bug 守卫）
    if target is not None:
        changed = _diff_paths(current, target)
        allowed = {".".join(p) for p in faces}
        check("t6.all", set(changed) == allowed, f"changed={changed} allowed={sorted(allowed)}")
    if target3 is not None:
        changed3 = _diff_paths(partial, target3)
        allowed3 = {".".join(p) for p in added3}
        check("t6.partial", set(changed3) == allowed3, f"changed={changed3} allowed={sorted(allowed3)}")

    # t7 种子形态闸：六键均非空字符串
    for key in TRAVEL_PROMPT_KEYS:
        check(f"t7.nonempty.{key}", isinstance(seeds[key], str) and bool(seeds[key].strip()))

    # t8 TOCTOU 复检甄别：基线→最新态的白名单外差异才报、白名单面并发差异不报
    allowed8 = {".".join(p) for p in faces}
    if target is not None:
        check("t8.clean", not _non_whitelist_drift(current, target, allowed8),
              str(_non_whitelist_drift(current, target, allowed8)))
        tampered = copy.deepcopy(target)
        tampered["prompts"]["fast.rewrite"] = "窗口内并发改动"
        tampered["schema_version"] = 2
        tampered["prompts"]["travel.expert.transport"] = "窗口内改了白名单键"
        drift8 = _non_whitelist_drift(current, tampered, allowed8)
        check("t8.drift", set(drift8) == {"prompts.fast.rewrite", "schema_version"}, str(drift8))

    if failures:
        for item in failures:
            sys.stderr.write(f"[self-test] FAIL {item}\n")
        sys.stderr.write(f"[self-test] 结果：{len(failures)} 项失败\n")
        return 1
    print(f"[self-test] 全部通过：t0~t8（parity 闸/合并/保留/幂等/冲突不覆盖/形态异常/白名单精确/种子形态闸/TOCTOU 复检甄别）"
          f"——种子值源={DEFAULTS_PATH.relative_to(REPO)}")
    return 0


# ─────────────────────────── 主流程 ───────────────────────────


def _admin_credentials() -> tuple[str, str] | None:
    """管理员凭据：仅环境变量（成对），不做 .env 回落——写操作不接受仓库只读账号。"""
    user = os.environ.get("NACOS_INIT_USER", "").strip()
    password = os.environ.get("NACOS_INIT_PASS", "").strip()
    if user and password:
        return user, password
    return None


def _pick_data_id(keyword: str) -> str:
    for data_id, _ in ni.DATA_IDS:
        if keyword in data_id:
            return data_id
    raise SystemExit(f"[abort] nacos_init.DATA_IDS 中找不到含 {keyword!r} 的 dataId")


def _fetch_and_backup(token: str, data_id: str) -> tuple[dict[str, Any] | None, int]:
    """读取运行态并备份全文；返回 (解析后 dict 或 None, HTTP 状态)。"""
    current_text, status = ni.fetch_current(token, data_id)
    if current_text is None:
        return None, status
    backup_path = BACKUP_DIR / f"backup-travel-prompts-{_STAMP}-{data_id}"
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(current_text, encoding="utf-8")
    print(f"[1/5] 备份运行态 {data_id} → {backup_path}（{len(current_text)} 字符）")
    try:
        current = json.loads(current_text)
    except ValueError:
        sys.stderr.write(f"[abort] 运行态 {data_id} 不是合法 JSON——中止，不发布\n")
        return None, status
    if not isinstance(current, dict):
        sys.stderr.write(f"[abort] 运行态 {data_id} 顶层非对象——中止，不发布\n")
        return None, status
    return current, status


def _publish_and_verify(token: str, data_id: str, target: dict[str, Any], backup_hint: str) -> int:
    """发布 + 只读回读退避验证；成功返回 0。"""
    ok, status = ni.publish(token, data_id, target)
    if not ok:
        # 超时场景下请求可能已在服务端生效——不承诺「未变更」，幂等重跑由回读判定实际状态
        sys.stderr.write(
            f"[abort] 发布失败（HTTP {status}）——请重跑本脚本（幂等，回读校验会判定实际状态）\n"
        )
        return 1
    print(f"[4/5] 发布完成 {data_id}（HTTP {status}）")

    problems: list[str] = []
    readback_text = ""
    for attempt, wait_s in enumerate(READBACK_BACKOFFS_S, start=1):
        time.sleep(wait_s)
        fetched, rb_status = ni.fetch_current(token, data_id)
        if fetched is None:
            problems = [f"回读失败（HTTP {rb_status}）"]
        else:
            readback_text = fetched
            problems = _readback_mismatch(fetched, target)
        if not problems:
            break
        if attempt < len(READBACK_BACKOFFS_S):
            print(
                f"[5/5] 第 {attempt} 次回读未一致（{problems[:2]}）——"
                f"{READBACK_BACKOFFS_S[attempt]}s 后退避重读"
            )
    if problems:
        sys.stderr.write(
            f"[abort] 退避重读 {len(READBACK_BACKOFFS_S) - 1} 次后回读仍不一致（{problems}）"
            f"——如需回滚，把 {backup_hint} 内容发回 {data_id}"
            "（或把备份路径告诉主会话协助处理）\n"
        )
        return 1
    if readback_text != ni.serialize_payload(target):
        print("[5/5] 注：全文序列化形态与待发文本存在服务端规整化差异（键值面已逐字节一致）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "travel prompts 六键单键合并热更（备份→自检→合并→校验→发布→回读；"
            "DRY_RUN=1 只预览；--self-test 离线自测免凭据；禁 FORCE）"
        )
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="离线自测合并逻辑（内存 fixture，不连 Nacos、不需要凭据）",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()

    # ── 0. FORCE 禁用闸（防冲运行态手动热更键）+ 管理员凭据（仅环境变量，成对）──
    if os.environ.get("NACOS_INIT_FORCE", "").strip():
        sys.stderr.write(
            "[abort] 本脚本禁用 NACOS_INIT_FORCE：只合并白名单六键、其余键逐字节保留"
            "（全量重发会冲运行态手动热更键——REQ-073 双轴运行点/vision/hitl/memory.inventory 等）。"
            "请去掉 FORCE 重跑。\n"
        )
        return 1
    seeds = _load_seeds()
    print(f"[2/5] 种子自检通过（六键形态闸 + parity 快检 defaults ≡ nacos_init）"
          f"——值源={DEFAULTS_PATH.relative_to(REPO)}")
    credentials = _admin_credentials()
    if credentials is None:
        sys.stderr.write(
            "[abort] 缺管理员凭据：请以 NACOS_INIT_USER/NACOS_INIT_PASS 环境变量注入"
            "（成对；不读 .env 只读账号、不入命令行参数）\n"
        )
        return 1
    token = ni.login(*credentials)
    data_id = _pick_data_id("prompts.json")

    # ── 1. 备份运行态 ──
    current, status = _fetch_and_backup(token, data_id)
    if current is None:
        sys.stderr.write(f"[abort] 运行态 {data_id} 读取失败（HTTP {status}）——中止，不发布\n")
        return 1

    # ── 2/3. 合并（仅白名单六键）+ 差异白名单预检 + validator 校验预检 ──
    faces = _prompt_faces(seeds)
    target, added, unchanged, conflicts, err = _merge_faces(current, faces)
    if err is not None:
        sys.stderr.write(f"[abort] {data_id}：{err}\n")
        return 1
    if conflicts:
        sys.stderr.write(
            f"[abort] {data_id} 运行态已存在以下键且与种子不一致：{conflicts}"
            "——以运行态现值为准不覆盖（疑为手动热更/旧版骨架值），请人工核对后处理；本次中止不发布\n"
        )
        return 1
    assert target is not None  # 无冲突且无形态错误时必为 dict
    changed = _diff_paths(current, target)
    allowed = {".".join(p) for p in faces}
    added_paths = {".".join(p) for p in added}
    if not set(changed) <= allowed or set(changed) != added_paths:
        sys.stderr.write(
            f"[abort] 自检异常（diff 面 {sorted(set(changed))} 与新增面 {sorted(added_paths)} 不符）"
            "——合并逻辑有 bug，中止不发布\n"
        )
        return 1

    if not added:
        print("[3/5] 六键与运行态已全部一致（diff=0）——已一致，跳过发布（幂等退出）")
        return 0

    print(f"[3/5] {data_id} 差异摘要（键名级，零内容）：")
    _summarize_diff(faces, added, unchanged)

    if _precheck(data_id, target):
        return 1
    print("[3/5] 差异键白名单命中 + validator 预检通过")

    if os.environ.get("DRY_RUN", "").strip():
        print("[3/5] DRY_RUN=1：备份、自检、合并 diff 摘要与校验预检完成，未发布。去掉 DRY_RUN 重跑即正式发布。")
        return 0

    # ── 4. 发布前 TOCTOU 复检：再读一次运行态，与合并基线 diff——白名单外出现任何
    #    差异=窗口内被并发修改，整份发布会冲掉他人改动，中止不发布 ──
    latest_text, latest_status = ni.fetch_current(token, data_id)
    if latest_text is None:
        sys.stderr.write(
            f"[abort] 发布前复检读取运行态失败（HTTP {latest_status}）"
            f"——无法确认窗口内无并发改动，中止不发布\n"
        )
        return 1
    try:
        latest = json.loads(latest_text)
    except ValueError:
        sys.stderr.write("[abort] 发布前复检：运行态不是合法 JSON——中止，不发布\n")
        return 1
    if not isinstance(latest, dict):
        sys.stderr.write("[abort] 发布前复检：运行态顶层非对象——中止，不发布\n")
        return 1
    drift = _non_whitelist_drift(current, latest, allowed)
    if drift:
        sys.stderr.write(
            f"[abort] 发布前复检发现白名单外差异（读取→合并窗口内运行态被并发修改）：{drift[:8]}"
            "——整份发布将覆盖这些改动，本次中止不发布；请重跑本脚本（幂等，会基于最新运行态重新合并）\n"
        )
        return 1
    print("[4/5] 发布前复检通过（运行态与合并基线白名单外零差异）")

    # ── 4/5. 发布 + 只读回读逐字节验证 ──
    code = _publish_and_verify(token, data_id, target, f".zcode/tmp/backup-travel-prompts-{_STAMP}-{data_id}")
    if code != 0:
        return code

    print(
        f"[5/5] DONE-OK：发布并回读验证通过（六键：{','.join(TRAVEL_PROMPT_KEYS)}；"
        "缺失面已补种子，已一致面幂等保留，其余键逐字节保留）"
    )
    print("生效：dev 后端 Nacos 客户端秒级收到推送（热更免重启）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

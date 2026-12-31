#!/usr/bin/env python3
"""travel 种子单键合并热更（mcp.json 三条目 + spec.json travel 节/routing 行）。

背景（2026-12-31 工单 C 已核查）：
    运行态 Nacos `ai_search.agent.mcp.json` 仅旧六源（anysearch/bocha/crawl4ai/
    firecrawl/searxng/tavily），travel 三条目（fliggy/amap/qweather）缺失；
    `ai_search.agent.spec.json` travel 节缺失、routing.modes 无 travel 行。
    运行态含 REQ-073 双轴/REQ-080/vision/hitl/memory.inventory 等大量手动键。

为什么不用 `NACOS_INIT_FORCE=1` 全量重发：
    全量重发会用代码种子覆盖运行态手动热更键（REQ-073 双轴运行点、vision.enabled、
    hitl.enabled、memory.inventory 等），造成线上调优值静默回滚。故只合并本批白名单面，
    其余键逐字节保留。

发布面（恰五面，其余逐字节保留）：
    1. `ai_search.agent.mcp.json` → `servers` 合并 fliggy/amap/qweather 三条目；
    2. `ai_search.agent.spec.json` → 合并 `travel` 全节 + `routing.modes` 增
       `"travel": "travel"` 一行。
    值逐字取自 `apps/search-api/app/config_center/defaults.py` 的 MCP_CONFIG /
    SPEC_CONFIG（勿手抄字面量——脚本动态读取，保证单一事实源）；发布前与
    scripts/nacos_init.py 镜像做 parity 快检（TestNacosInitScriptParity 同源，漂移即中止）。
    全部条目 enabled=false（defaults 即为 false）——发布本身行为零变化，与翻键两步分离：
    本脚本只落种子；翻闸（enabled=true）必须走单键热更，不归本脚本。

五步（形态沿 scripts/hotswap_spec_memory.py / scripts/hotswap_fast_rewrite_filegen.py）：
    1. 备份两个 dataId 运行态全文 → `.zcode/tmp/backup-travel-seed-<时间戳>-<dataId>.json`；
    2. 自检：defaults.py 种子形态与种子闸（enabled 必须 false）+ 与 nacos_init.py 镜像
       parity 快检；
    3. 合并（仅白名单五面补种子；差异键白名单预检，白名单外差异中止）→
       `validate_asset` 预检（复用 config_center validator，与发布口同规则）；
    4. 发布（两 dataId 顺序发）；
    5. 只读回读逐字节校验（1.5/2/4/8s 退避重读——Nacos 读延迟窗口）→ DONE-OK。

幂等与冲突防御：
    重复运行已一致（五面运行态现值 == 种子）→ diff=0，跳过发布以 0 退出；
    运行态已存在某面且与种子**不一致** → abort 提示人工介入（以运行态现值为准不覆盖，
    绝不静默冲掉手动热更值）；部分面已一致、部分缺失 → 仅补缺失面。
DRY_RUN=1：只做备份、自检、合并 diff 摘要（只列新增/变更键路径）与校验预检，不发布。
--self-test：离线自测合并逻辑（内存 fixture，不连 Nacos、不需要凭据）。

凭据纪律（硬约束）：只从环境变量 NACOS_INIT_USER/NACOS_INIT_PASS 读（成对），零硬编码、
零回显、零写入任何文件，不做 .env 回落——写操作不接受仓库只读账号。

用法（仓库根；管理员密码经交互读入，不进 shell 历史）：
    read -rs NACOS_INIT_PASS && export NACOS_INIT_PASS   # 密码：不回显读入
    export NACOS_INIT_USER=<管理员用户名>                 # 用户名非敏感，可直接 export
    DRY_RUN=1 uv run --no-sync python scripts/hotswap_travel_seed.py   # 先预览
    uv run --no-sync python scripts/hotswap_travel_seed.py             # 正式发布
    uv run --no-sync python scripts/hotswap_travel_seed.py --self-test  # 离线自测（免凭据）
回滚：把 `.zcode/tmp/backup-travel-seed-<时间戳>-<dataId>.json` 内容原样发回对应 dataId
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

#: 白名单面（值源=defaults.py）：mcp.json 三条目 + spec.json travel 节与 routing 行。
TRAVEL_SERVERS: tuple[str, ...] = ("fliggy", "amap", "qweather")
FACE_MCP_SERVERS: dict[str, tuple[str, ...]] = {name: ("servers", name) for name in TRAVEL_SERVERS}
FACE_SPEC_TRAVEL: tuple[str, ...] = ("travel",)
FACE_SPEC_ROUTING: tuple[str, ...] = ("routing", "modes", "travel")

# 回读退避窗（Nacos 配置推送/读取有秒级延迟，沿 hotswap_memory_prompts 先例）
READBACK_BACKOFFS_S: tuple[float, ...] = (1.5, 2.0, 4.0, 8.0)

_MISSING = object()


# ─────────────────────────── 种子装载与自检 ───────────────────────────


class _Seeds:
    """白名单五面的种子值（深拷贝自 defaults.py，单一事实源零键值副本）。"""

    def __init__(self, server_entries: dict[str, dict[str, Any]], travel: dict[str, Any], routing_travel: str) -> None:
        self.server_entries = server_entries
        self.travel = travel
        self.routing_travel = routing_travel

    def mcp_faces(self) -> dict[tuple[str, ...], object]:
        return {FACE_MCP_SERVERS[name]: entry for name, entry in self.server_entries.items()}

    def spec_faces(self) -> dict[tuple[str, ...], object]:
        return {FACE_SPEC_TRAVEL: self.travel, FACE_SPEC_ROUTING: self.routing_travel}


def _load_defaults_module() -> Any:
    """按路径加载 defaults.py（不 import app 包——defaults.py 仅依赖 typing）。"""
    spec = importlib.util.spec_from_file_location("_travel_defaults", DEFAULTS_PATH)
    if spec is None or spec.loader is None:
        raise SystemExit(f"[abort] 无法加载 defaults.py：{DEFAULTS_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_gate(server_entries: dict[str, dict[str, Any]], travel: dict[str, Any]) -> list[str]:
    """种子闸：本脚本只落种子不翻闸——五面 enabled 必须 false，违者中止。

    防呆场景：defaults.py 未来把灰度初值翻 true 后误跑本脚本 → 会借「落种子」之名
    静默改变线上行为。翻键必须走单键热更（单独显式动作），不归本脚本。
    """
    problems: list[str] = []
    for name, entry in server_entries.items():
        if entry.get("enabled") is not False:
            problems.append(
                f"defaults.py mcp servers.{name}.enabled={entry.get('enabled')!r}（非 false）"
                "——本脚本只落种子（行为零变化），翻键请走单键热更"
            )
    if travel.get("enabled") is not False:
        problems.append(
            f"defaults.py spec travel.enabled={travel.get('enabled')!r}（非 false）"
            "——本脚本只落种子（行为零变化），翻键请走单键热更"
        )
    return problems


def _json_eq(a: object, b: object) -> bool:
    """JSON 规整化相等（dict/标量统一序列化比对——与 _diff_paths 同口径）。"""
    return json.dumps(a, ensure_ascii=False, sort_keys=True) == json.dumps(
        b, ensure_ascii=False, sort_keys=True
    )


def _load_seeds() -> _Seeds:
    """读取 defaults.py 五面种子并做形态/闸门/parity 三重自检（任一不过即中止）。"""
    module = _load_defaults_module()
    mcp_config = getattr(module, "MCP_CONFIG", None)
    spec_config = getattr(module, "SPEC_CONFIG", None)
    if not isinstance(mcp_config, dict) or not isinstance(mcp_config.get("servers"), dict):
        raise SystemExit("[abort] defaults.py MCP_CONFIG 缺 servers 对象（形态异常）")
    if not isinstance(spec_config, dict):
        raise SystemExit("[abort] defaults.py SPEC_CONFIG 缺失（形态异常）")
    servers = mcp_config["servers"]
    entries: dict[str, dict[str, Any]] = {}
    for name in TRAVEL_SERVERS:
        entry = servers.get(name)
        if not isinstance(entry, dict):
            raise SystemExit(f"[abort] defaults.py MCP_CONFIG servers 缺 {name} 条目（形态异常）")
        entries[name] = copy.deepcopy(entry)
    travel = spec_config.get("travel")
    if not isinstance(travel, dict):
        raise SystemExit("[abort] defaults.py SPEC_CONFIG 缺 travel 节（形态异常）")
    routing = spec_config.get("routing")
    modes = routing.get("modes") if isinstance(routing, dict) else None
    routing_travel = modes.get("travel") if isinstance(modes, dict) else None
    if not isinstance(routing_travel, str):
        raise SystemExit("[abort] defaults.py SPEC_CONFIG routing.modes.travel 非字符串（形态异常）")

    gate = _seed_gate(entries, travel)
    if gate:
        for item in gate:
            sys.stderr.write(f"[abort] 种子闸未过：{item}\n")
        raise SystemExit(1)

    # parity 快检：defaults.py 与 scripts/nacos_init.py 镜像（TestNacosInitScriptParity 同源）
    drift: list[str] = []
    for name in TRAVEL_SERVERS:
        mirror = ni.MCP_CONFIG.get("servers", {}).get(name, _MISSING) if isinstance(ni.MCP_CONFIG, dict) else _MISSING
        if mirror is _MISSING or not _json_eq(mirror, entries[name]):
            drift.append(f"mcp servers.{name}")
    ni_spec = ni.SPEC_CONFIG if isinstance(ni.SPEC_CONFIG, dict) else {}
    if not _json_eq(ni_spec.get("travel", _MISSING), travel):
        drift.append("spec travel")
    ni_modes = ni_spec.get("routing", {}).get("modes", {}) if isinstance(ni_spec.get("routing"), dict) else {}
    if not _json_eq(ni_modes.get("travel", _MISSING), routing_travel):
        drift.append("spec routing.modes.travel")
    if drift:
        sys.stderr.write(
            f"[abort] defaults.py 与 scripts/nacos_init.py 镜像 parity 快检失败（漂移面：{drift}）"
            "——两处种子须同批同步（TestNacosInitScriptParity），先修齐再跑本脚本\n"
        )
        raise SystemExit(1)
    return _Seeds(entries, copy.deepcopy(travel), routing_travel)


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
    提示人工介入，绝不静默覆盖。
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
    """差异摘要（只列键路径 + 形态，零值内容；灰度面注 enabled 确认）。"""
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
    """回读校验（单次）：差异路径非空即未通过（新增面命中 + 其余键全保留）。"""
    try:
        readback = json.loads(readback_text)
    except ValueError:
        return ["回读内容不是合法 JSON"]
    changed = _diff_paths(readback, target)
    if not changed:
        return []
    return [f"回读与待发内容不一致：{changed[:8]}"]


# ─────────────────────────── 离线自测（--self-test，不连 Nacos） ───────────────────────────


def _self_test() -> int:
    """合并逻辑离线自测：内存 fixture 假运行态 JSON，断言合并/保留/幂等/冲突/diff 面。"""
    seeds = _load_seeds()
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        if not ok:
            failures.append(f"{name}{('：' + detail) if detail else ''}")

    # t1 mcp：三面合入 + 其余键逐字节保留
    mcp_current: dict[str, Any] = {
        "schema_version": 1,
        "updated_at": "fixture",
        "servers": {
            "tavily": {"enabled": True, "role": "primary_search"},
            "searxng": {"enabled": True, "timeout_s": 5},
        },
    }
    mcp_faces = seeds.mcp_faces()
    target, added, unchanged, conflicts, err = _merge_faces(mcp_current, mcp_faces)
    check("t1.err", err is None and target is not None, str(err))
    check("t1.added", sorted(".".join(p) for p in added) == sorted(".".join(p) for p in mcp_faces), str(added))
    check("t1.unchanged", not unchanged, str(unchanged))
    check("t1.conflicts", not conflicts, str(conflicts))
    if target is not None:
        for name in TRAVEL_SERVERS:
            check(f"t1.seed.{name}", _json_eq(target["servers"][name], seeds.server_entries[name]))
        check("t1.preserve", _json_eq(target["servers"]["tavily"], mcp_current["servers"]["tavily"]))
        check("t1.topology", _json_eq(
            {k: v for k, v in target.items() if k != "servers"},
            {k: v for k, v in mcp_current.items() if k != "servers"},
        ))

    # t2 mcp 幂等：运行态已含全部三条目（种子原值）→ 无操作
    mcp_idem = copy.deepcopy(mcp_current)
    for name, entry in seeds.server_entries.items():
        mcp_idem["servers"][name] = copy.deepcopy(entry)
    _, added2, unchanged2, conflicts2, err2 = _merge_faces(mcp_idem, mcp_faces)
    check("t2.err", err2 is None, str(err2))
    check("t2.added", not added2, str(added2))
    check("t2.unchanged", sorted(p[-1] for p in unchanged2) == sorted(TRAVEL_SERVERS), str(unchanged2))
    check("t2.conflicts", not conflicts2, str(conflicts2))

    # t3 mcp 冲突：fliggy 运行态已有且值不同 → 冲突不覆盖（target=None）
    mcp_conflict = copy.deepcopy(mcp_idem)
    mcp_conflict["servers"]["fliggy"] = {**copy.deepcopy(seeds.server_entries["fliggy"]), "timeout_s": 99}
    _, _, _, conflicts3, err3 = _merge_faces(mcp_conflict, mcp_faces)
    check("t3.target-none", err3 is None, str(err3))
    check("t3.conflicts", conflicts3 == ["servers.fliggy"], str(conflicts3))

    # t4 spec：travel 节 + routing.modes.travel 合入 + 其余键逐字节保留
    spec_current: dict[str, Any] = {
        "schema_version": 1,
        "updated_at": "fixture",
        "fast": {"max_answer_chars": 3000},
        "routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "deep"}},
        "memory": {"profile_max_tokens": 800},
    }
    spec_faces = seeds.spec_faces()
    target4, added4, unchanged4, conflicts4, err4 = _merge_faces(spec_current, spec_faces)
    check("t4.err", err4 is None and target4 is not None, str(err4))
    check("t4.added", sorted(".".join(p) for p in added4) == sorted(".".join(p) for p in spec_faces), str(added4))
    check("t4.conflicts", not conflicts4, str(conflicts4))
    check("t4.unchanged", not unchanged4, str(unchanged4))
    if target4 is not None:
        check("t4.travel", _json_eq(target4["travel"], seeds.travel))
        check("t4.routing", target4["routing"]["modes"]["travel"] == seeds.routing_travel)
        check("t4.routing-preserve", _json_eq(target4["routing"]["modes"], {"fast": "fast", "deep": "deep", "travel": seeds.routing_travel}))
        check("t4.preserve", _json_eq(target4["memory"], spec_current["memory"]))

    # t5 spec 幂等 + t6 spec 冲突（routing 行被手动改值 → 冲突不覆盖）
    spec_idem = copy.deepcopy(spec_current)
    spec_idem["travel"] = copy.deepcopy(seeds.travel)
    spec_idem["routing"]["modes"]["travel"] = seeds.routing_travel
    _, added5, _, conflicts5, err5 = _merge_faces(spec_idem, spec_faces)
    check("t5.err", err5 is None, str(err5))
    check("t5.added", not added5, str(added5))
    check("t5.conflicts", not conflicts5, str(conflicts5))
    spec_conflict = copy.deepcopy(spec_idem)
    spec_conflict["routing"]["modes"]["travel"] = "deep"
    _, _, _, conflicts6, err6 = _merge_faces(spec_conflict, spec_faces)
    check("t6.target-none", err6 is None, str(err6))
    check("t6.conflicts", conflicts6 == ["routing.modes.travel"], str(conflicts6))

    # t7 形态异常：运行态缺 routing 对象 → shape_error 中止
    _, _, _, _, err7 = _merge_faces({"schema_version": 1}, spec_faces)
    check("t7.shape", err7 is not None and "routing" in err7, str(err7))

    # t8 白名单精确性：diff 路径恰为新增面（合并逻辑 bug 守卫）
    if target is not None:
        changed = _diff_paths(mcp_current, target)
        allowed = {".".join(p) for p in mcp_faces}
        check("t8.mcp", set(changed) == allowed, f"changed={changed} allowed={sorted(allowed)}")
    if target4 is not None:
        changed4 = _diff_paths(spec_current, target4)
        allowed4 = {".".join(p) for p in spec_faces}
        check("t8.spec", set(changed4) == allowed4, f"changed={changed4} allowed={sorted(allowed4)}")

    # t9 种子闸：五面 enabled 均 false（灰度承诺——发布本身行为零变化）
    for name, entry in seeds.server_entries.items():
        check(f"t9.enabled.{name}", entry.get("enabled") is False, repr(entry.get("enabled")))
    check("t9.enabled.travel", seeds.travel.get("enabled") is False, repr(seeds.travel.get("enabled")))

    if failures:
        for item in failures:
            sys.stderr.write(f"[self-test] FAIL {item}\n")
        sys.stderr.write(f"[self-test] 结果：{len(failures)} 项失败\n")
        return 1
    print(f"[self-test] 全部通过：t1~t9（合并/保留/幂等/冲突不覆盖/形态异常/白名单精确/种子闸）"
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
    backup_path = BACKUP_DIR / f"backup-travel-seed-{_STAMP}-{data_id}"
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
    """发布单 dataId + 只读回读退避验证；成功返回 0。"""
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
            "travel 种子单键合并热更（mcp.json 三条目 + spec.json travel 节/routing 行；"
            "备份→自检→合并→发布→回读；DRY_RUN=1 只预览；--self-test 离线自测免凭据）"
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

    seeds = _load_seeds()

    # ── 0. 管理员凭据（仅环境变量，成对）──
    credentials = _admin_credentials()
    if credentials is None:
        sys.stderr.write(
            "[abort] 缺管理员凭据：请以 NACOS_INIT_USER/NACOS_INIT_PASS 环境变量注入"
            "（成对；不读 .env 只读账号、不入命令行参数）\n"
        )
        return 1
    token = ni.login(*credentials)
    mcp_id = _pick_data_id("mcp.json")
    spec_id = _pick_data_id("spec.json")

    # ── 1. 备份两个 dataId 运行态 ──
    mcp_current, mcp_status = _fetch_and_backup(token, mcp_id)
    if mcp_current is None:
        sys.stderr.write(f"[abort] 运行态 {mcp_id} 读取失败（HTTP {mcp_status}）——中止，不发布\n")
        return 1
    spec_current, spec_status = _fetch_and_backup(token, spec_id)
    if spec_current is None:
        sys.stderr.write(f"[abort] 运行态 {spec_id} 读取失败（HTTP {spec_status}）——中止，不发布\n")
        return 1

    # ── 2/3. 合并（仅白名单五面）+ 差异白名单预检 + validator 校验预检 ──
    mcp_faces = seeds.mcp_faces()
    spec_faces = seeds.spec_faces()
    plan: list[tuple[str, dict[str, Any], dict[tuple[str, ...], object], dict[str, Any], list[tuple[str, ...]], list[tuple[str, ...]]]] = []
    for data_id, current, faces in ((mcp_id, mcp_current, mcp_faces), (spec_id, spec_current, spec_faces)):
        target, added, unchanged, conflicts, err = _merge_faces(current, faces)
        if err is not None:
            sys.stderr.write(f"[abort] {data_id}：{err}\n")
            return 1
        if conflicts:
            sys.stderr.write(
                f"[abort] {data_id} 运行态已存在以下面且与种子不一致：{conflicts}"
                "——以运行态现值为准不覆盖（疑为手动热更值），请人工核对后处理；本次中止不发布\n"
            )
            return 1
        assert target is not None  # 无冲突且无形态错误时必为 dict
        changed = _diff_paths(current, target)
        allowed = {".".join(p) for p in faces}
        added_paths = {".".join(p) for p in added}
        if not set(changed) <= allowed or set(changed) != added_paths:
            sys.stderr.write(
                f"[abort] {data_id} 自检异常（diff 面 {sorted(set(changed))} 与新增面 {sorted(added_paths)} 不符）"
                "——合并逻辑有 bug，中止不发布\n"
            )
            return 1
        plan.append((data_id, current, faces, target, added, unchanged))

    if all(not added and not unchanged for _, _, _, _, added, _ in plan):
        print("[3/5] 五面与运行态已全部一致（diff=0）——已一致，跳过发布（幂等退出）")
        return 0
    for data_id, _, faces, _, added, unchanged in plan:
        if not added and not unchanged:
            print(f"[3/5] {data_id}：五面均已一致（无差异）")
            continue
        print(f"[3/5] {data_id} 差异摘要（键路径级）：")
        _summarize_diff(faces, added, unchanged)

    for data_id, _, _, target, _, _ in plan:
        if _precheck(data_id, target):
            return 1
    print("[3/5] 差异键白名单命中 + validator 预检通过（两 dataId）")

    if os.environ.get("DRY_RUN", "").strip():
        print("[3/5] DRY_RUN=1：备份、自检、合并 diff 摘要与校验预检完成，未发布。去掉 DRY_RUN 重跑即正式发布。")
        return 0

    # ── 4/5. 顺序发布 + 只读回读逐字节验证 ──
    published: list[str] = []
    for data_id, _, _, target, _, _ in plan:
        code = _publish_and_verify(token, data_id, target, f".zcode/tmp/backup-travel-seed-{_STAMP}-{data_id}")
        if code != 0:
            if published:
                sys.stderr.write(
                    f"[abort] {data_id} 未完成，但 {published} 已发布成功——重跑本脚本即可"
                    "（已发布面 diff=0 幂等跳过，只补剩余面）\n"
                )
            return code
        published.append(data_id)

    added_total = sum(len(added) for _, _, _, _, added, _ in plan)
    print(
        f"[5/5] DONE-OK：两 dataId 发布并回读验证通过（新增 {added_total} 面："
        f"mcp servers {','.join(TRAVEL_SERVERS)} + spec travel 节 + routing.modes.travel；"
        "全部 enabled=false，其余键逐字节保留）"
    )
    print("生效：dev 后端 Nacos 客户端秒级收到推送（落种子行为零变化；翻闸 enabled=true 归用户单键热更，免重启）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

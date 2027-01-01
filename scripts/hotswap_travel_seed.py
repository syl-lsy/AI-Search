#!/usr/bin/env python3
"""travel 种子合并 + 翻键热更（种子合并=mcp.json 三条目 + spec.json travel 节/routing 行；
翻键=--set-travel-enabled / --set-weather-enabled 两个标量键）。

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
    全部条目 enabled=false（defaults 即为 false）——种子合并发布本身行为零变化，与翻键
    两步分离：种子合并模式只落种子；翻闸（enabled=true）走翻键旗标模式（见下）。

翻键模式（--set-travel-enabled / --set-weather-enabled，可同给；沿 hotswap_spec_memory.py
    --set-inventory-enabled 先例）：
    拉运行态 spec → 仅改 travel.enabled / travel.weather.enabled 两个标量键 → 差异键
    白名单预检（diff 必须恰为所给旗标对应路径，白名单外差异中止）→ validate_asset
    预检 → 发布 → 只读回读逐字节校验。不合并五面种子、不读取不发布 mcp.json；
    travel 节 / travel.weather 子节缺失或目标键非布尔=形态异常中止（翻键不代落种子
    ——请先跑种子合并模式）。与种子合并模式互斥：与 --overwrite-conflict-faces
    同跑直接中止（两模式各自拉运行态、各自维护 diff 白名单，同跑会让「本次动了哪些
    键」失去单一事实）。幂等：目标值已与运行态一致 → diff=0 跳过发布以 0 退出；
    回退门=同旗标翻回 false。

五步（形态沿 scripts/hotswap_spec_memory.py / scripts/hotswap_fast_rewrite_filegen.py）：
    1. 备份两个 dataId 运行态全文 → `.zcode/tmp/backup-travel-seed-<时间戳>-<dataId>.json`；
    2. 自检：defaults.py 种子形态与种子闸（enabled 必须 false）+ 与 nacos_init.py 镜像
       parity 快检；
    3. 合并（仅白名单五面补种子；差异键白名单预检，白名单外差异中止）→
       `validate_asset` 预检（复用 config_center validator，与发布口同规则）；
    4. 发布（两 dataId 顺序发）；
    5. 只读回读逐字节校验（1.5/2/4/8s 退避重读——Nacos 读延迟窗口）→ DONE-OK。

幂等与冲突防御：
    重复运行：五面已全部与种子一致的 dataId **跳过发布不重发**（幂等；两 dataId 全
    一致 → diff=0，跳过发布以 0 退出）；部分面已一致、部分缺失 → 仅补缺失面；
    运行态已存在某面且与种子**不一致** → abort 提示人工介入（以运行态现值为准不覆盖，
    绝不静默冲掉手动热更值），并打印该面字段级 diff（每行：种子值 → 运行态现值，
    仅列差异叶子路径，dict/list 递归到叶子；单值超 80 字符截断、每面超 20 条折叠；
    敏感键名〔auth/key/token/secret/password 子串〕值位自动掩蔽为形态描述——运行态
    手动值可能含凭据，看真实值走 Nacos 控制台；DRY_RUN 与正式运行同形态可见）。
    人工核对 diff 后确认以种子为准 → 加 `--overwrite-conflict-faces` 重跑：仅对
    「已存在且不等」的面用种子值覆盖（缺失面补种/一致面幂等语义不变；仍走
    备份→校验预检→发布→回读）。风险：会冲掉该面运行态手动热更值——先不带旗标
    （或 DRY_RUN=1）看 diff 再决定，确认无误才带旗标发布；本脚本非交互不暂停，
    发布前的人工核对以 DRY_RUN 输出的 diff 为准。
NACOS_INIT_FORCE：本脚本禁用（沿 hotswap_travel_prompts 先例）——环境变量置位即
    直接中止不发布，与 --overwrite-conflict-faces 互不相干（本脚本永不全量重发）。
DRY_RUN=1：只做备份、自检、diff 摘要（种子合并=只列新增/变更键路径；翻键=只列两个
标量键的新旧值）与校验预检，不发布（两模式通用）。
--self-test：离线自测合并与翻键逻辑（内存 fixture，不连 Nacos、不需要凭据）。

凭据纪律（硬约束）：只从环境变量 NACOS_INIT_USER/NACOS_INIT_PASS 读（成对），零硬编码、
零回显、零写入任何文件，不做 .env 回落——写操作不接受仓库只读账号。

用法（仓库根；管理员密码经交互读入，不进 shell 历史）：
    read -rs NACOS_INIT_PASS && export NACOS_INIT_PASS   # 密码：不回显读入
    export NACOS_INIT_USER=<管理员用户名>                 # 用户名非敏感，可直接 export
    DRY_RUN=1 uv run --no-sync python scripts/hotswap_travel_seed.py   # 先预览（种子合并）
    uv run --no-sync python scripts/hotswap_travel_seed.py             # 正式发布（种子合并）
    uv run --no-sync python scripts/hotswap_travel_seed.py --overwrite-conflict-faces
    #   ↑ 仅在人工核对过冲突面字段级 diff、确认以种子为准后使用（先跑一次不带旗标看 diff）
    # 翻键模式（两步走：先 DRY_RUN 预览 diff 再正式；两旗标可同给）：
    DRY_RUN=1 uv run --no-sync python scripts/hotswap_travel_seed.py \
        --set-travel-enabled true --set-weather-enabled true    # 翻闸预览
    uv run --no-sync python scripts/hotswap_travel_seed.py \
        --set-travel-enabled true --set-weather-enabled true    # 翻闸正式
    # 回退门（同旗标翻回 false 即回滚该两键；其余键仍逐字节保留）：
    uv run --no-sync python scripts/hotswap_travel_seed.py \
        --set-travel-enabled false --set-weather-enabled false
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

#: 翻键模式标量键路径（spec dataId 内；沿 hotswap_spec_memory.py
#: --set-inventory-enabled 先例——单独显式动作，与种子合并模式互斥）
TRAVEL_ENABLED_PATH = "travel.enabled"
WEATHER_ENABLED_PATH = "travel.weather.enabled"

# 回读退避窗（Nacos 配置推送/读取有秒级延迟，沿 hotswap_memory_prompts 先例）
READBACK_BACKOFFS_S: tuple[float, ...] = (1.5, 2.0, 4.0, 8.0)

#: 冲突中止文案（缺省不带 --overwrite-conflict-faces 时的行为承诺=逐字节稳定；t12 快照锁死，
#: 改文案必须同步 t12.abort-msg-verbatim 断言）
CONFLICT_ABORT_TMPL = (
    "[abort] {data_id} 运行态已存在以下面且与种子不一致：{conflicts}"
    "——以运行态现值为准不覆盖（疑为手动热更值），请人工核对后处理；本次中止不发布"
)

#: 冲突 diff 展示双闸（防刷屏）：单值 ≤80 字符截断；每面叶子路径 ≤20 条后折叠汇总
DIFF_VALUE_MAX_CHARS = 80
DIFF_MAX_PATHS_PER_FACE = 20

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
    """种子闸：种子合并模式只落种子不翻闸——五面 enabled 必须 false，违者中止。

    防呆场景：defaults.py 未来把灰度初值翻 true 后误跑本脚本 → 会借「落种子」之名
    静默改变线上行为。翻键必须走本脚本翻键旗标模式（--set-travel-enabled /
    --set-weather-enabled 单独显式动作），不归种子合并模式。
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
    overwrite_conflict_faces: bool = False,
) -> tuple[dict[str, Any] | None, list[tuple[str, ...]], list[tuple[str, ...]], list[str], str | None]:
    """合并白名单面：缺失面补种子；已有且相等=幂等无操作；已有且不等=冲突不覆盖。

    返回 (target, added, unchanged, conflicts, shape_error)。
    缺省（overwrite_conflict_faces=False）：存在冲突 → target=None——冲突以运行态
    现值为准，提示人工介入，绝不静默覆盖。
    overwrite_conflict_faces=True：人工已核对冲突面字段级 diff、显式确认以种子为准——
    仅对「已存在且不等」的面用种子值覆盖运行态现值（缺失面补种/一致面幂等语义不变）；
    target 仍为 dict，conflicts 照常返回供主流程留痕与摘要。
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
    conflict_paths: set[tuple[str, ...]] = set()
    for path, seed in faces.items():
        present = _lookup(current, path)
        if present is _MISSING:
            added.append(path)
        elif _json_eq(present, seed):
            unchanged.append(path)
        else:
            conflict_paths.add(path)
    conflicts = sorted(".".join(p) for p in conflict_paths)
    if conflicts and not overwrite_conflict_faces:
        return None, added, unchanged, conflicts, None
    target = copy.deepcopy(current)
    for path, seed in faces.items():
        if path not in added and path not in conflict_paths:
            continue  # 幂等面（已有且相等）零操作
        node: dict[str, Any] = target
        for key in path[:-1]:
            child = node[key]
            if not isinstance(child, dict):  # 上一段已校验父级形态；防御性收窄
                return None, [], [], [], (
                    f"合并内部异常：{'.'.join(path[:-1])} 非对象——中止不发布"
                )
            node = child
        node[path[-1]] = copy.deepcopy(seed)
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


def _leaf_diffs(a: object, b: object, path: str = "") -> list[tuple[str, object, object]]:
    """叶子级差异清单：dict/list 递归下钻到叶子路径，仅列差异项（冲突 diff 展示用）。

    返回 (路径, a 值, b 值)——调用方按 (种子值, 运行态值) 传参。与 _diff_paths 的差异：
    本函数对 list 也按 [i] 下标递归到叶子（_diff_paths 仅 dict 下钻、list 整体比对），
    且携带两侧值供展示；dict 与标量/list 类型错位按整节点差异报告；键单侧缺失
    以 _MISSING 哨兵进值位（渲染为「键缺失」）。路径序=键排序、下标升序、深度优先。
    """
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[tuple[str, object, object]] = []
        for key in sorted(set(a) | set(b)):
            child = f"{path}.{key}" if path else str(key)
            if (key in a) != (key in b):
                out.append((child, a.get(key, _MISSING), b.get(key, _MISSING)))
            else:
                out += _leaf_diffs(a[key], b[key], child)
        return out
    if isinstance(a, list) and isinstance(b, list):
        out = []
        for idx in range(max(len(a), len(b))):
            child = f"{path}[{idx}]"
            if idx >= len(a) or idx >= len(b):
                out.append(
                    (
                        child,
                        a[idx] if idx < len(a) else _MISSING,
                        b[idx] if idx < len(b) else _MISSING,
                    )
                )
            else:
                out += _leaf_diffs(a[idx], b[idx], child)
        return out
    return [] if _json_eq(a, b) else [(path, a, b)]


def _render_diff_value(value: object) -> str:
    """diff 值单行渲染：JSON 形态（字符串带引号/布尔小写），超长截断防刷屏；
    键单侧缺失哨兵转可读文案。"""
    if value is _MISSING:
        return "（键缺失）"
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if len(text) > DIFF_VALUE_MAX_CHARS:
        text = text[: DIFF_VALUE_MAX_CHARS - 1] + "…"
    return text


#: 敏感键名标记（不区分大小写子串；P2-3）——命中且值可承载内容（str/dict/list）时
#: 值位掩蔽为形态描述：运行态人工改过的值可能含 key 或带 ?key= 的 URL，80 字符截断
#: 挡不住多数短 key，diff 文本入会话即触碰「凭据不读入上下文」铁律——保守侧宁掩勿泄
_SENSITIVE_KEY_MARKERS: tuple[str, ...] = ("auth", "key", "token", "secret", "password")
#: 掩蔽例外（评审钉定）：值是环境变量「名」而非凭据本体，diff 保留原样供人工核对指针
_SENSITIVE_KEY_EXEMPT: frozenset[str] = frozenset({"url_env", "command_env", "args_env"})


def _leaf_key(path: str) -> str:
    """叶子键名（路径末段；list 下标结尾回退容器键名——下标本身无名字）。"""
    head = path.rsplit("[", 1)[0] if path.endswith("]") else path
    return head.rsplit(".", 1)[-1]


def _is_sensitive_leaf(key_name: str) -> bool:
    """叶子键名是否命中敏感标记（不区分大小写子串）。"""
    lowered = key_name.lower()
    return any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS)


def _mask_diff_value(value: object) -> str:
    """敏感叶子值位形态描述（零内容——沿 _describe_value 风格；键缺失照常可读；
    bool/int/float/null 无内容承载能力〔数字不可能承载凭据〕原样，避免
    token_budget 类数值键被无谓掩蔽）。"""
    if value is _MISSING:
        return "（键缺失）"
    if isinstance(value, str):
        return f"<string:{len(value)} chars>"
    if isinstance(value, dict):
        return f"<object:{len(value)} keys>"
    if isinstance(value, list):
        return f"<array:{len(value)} items>"
    return _render_diff_value(value)


def _render_leaf_value(path: str, value: object) -> str:
    """叶子值渲染唯一出口（P2-3）：敏感键名（auth/key/token/secret/password 子串，
    不区分大小写）且值可承载内容 → 形态描述掩蔽；例外面与其余原样（截断规则同
    _render_diff_value）。嵌套敏感键由 _leaf_diffs 递归到叶子后同样命中（如
    headers.Authorization 的值不会被 headers 层整 dict 打印——dict 两侧均在时递归）。

    已知保守误掩（设计内，宁掩勿泄）：mcp 条目 auth 值为 env 变量名指针
    （如 AMAP_WEB_KEY）亦掩蔽；travel.intake.fields[].key 的字段名值亦掩蔽——
    看真实值走 Nacos 控制台（凭据安全检查路径）。
    """
    key_name = _leaf_key(path)
    if key_name not in _SENSITIVE_KEY_EXEMPT and _is_sensitive_leaf(key_name):
        return _mask_diff_value(value)
    return _render_diff_value(value)


def _conflict_diff_lines(face_key: str, seed_value: object, runtime_value: object) -> list[str]:
    """单冲突面字段级 diff 行（种子值 → 运行态现值；仅差异叶子路径，双闸防刷屏）。

    返回行列表（含面头行），由调用方写入 stderr——独立成纯函数供 --self-test 断言
    输出内容（t10）。冲突面必有 ≥1 处叶子差异（_json_eq 不等才判冲突），空清单不可能。
    """
    leaves = _leaf_diffs(seed_value, runtime_value)
    lines = [f"  [冲突面] {face_key}（叶子差异 {len(leaves)} 处；每行：种子值 → 运行态现值）："]
    for path, seed_v, run_v in leaves[:DIFF_MAX_PATHS_PER_FACE]:
        lines.append(
            f"    {path}: {_render_leaf_value(path, seed_v)} → {_render_leaf_value(path, run_v)}"
        )
    if len(leaves) > DIFF_MAX_PATHS_PER_FACE:
        lines.append(f"    …另有 {len(leaves) - DIFF_MAX_PATHS_PER_FACE} 处叶子差异已略（共 {len(leaves)} 处）")
    return lines


def _expected_changed_paths(
    current: dict[str, Any],
    faces: dict[tuple[str, ...], object],
    conflicts: list[str],
) -> set[str]:
    """主流程合并后白名单预检的预期变更路径集（合并逻辑 bug 守卫的对照口径）。

    新增面=面路径本身（单侧缺失按键级报告）；冲突面（仅 --overwrite-conflict-faces
    下非空）=面内叶子差异路径；幂等面不计。合并后 _diff_paths(current, target)
    必须恰等于此集——不等即合并写面越界，中止不发布。
    """
    expected: set[str] = set()
    conflict_keys = set(conflicts)
    for path, seed in faces.items():
        key = ".".join(path)
        present = _lookup(current, path)
        if present is _MISSING:
            expected.add(key)
        elif key in conflict_keys:
            expected |= set(_diff_paths(present, seed, prefix=key + "."))
    return expected


# ─────────────────────── 翻键模式（纯函数，--self-test t14 覆盖） ───────────────────────


def _parse_bool(value: str) -> bool:
    """--set-travel-enabled / --set-weather-enabled 布尔解析（true|false；非法值
    argparse 报错中止——沿 hotswap_spec_memory.py 同名先例）。"""
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise argparse.ArgumentTypeError("须为布尔值 true|false")


def _resolve_mode(
    set_travel: bool | None, set_weather: bool | None, overwrite_conflict_faces: bool
) -> tuple[str | None, str | None]:
    """模式解析（纯函数，t14 覆盖）：翻键旗标任一在场=翻键模式，否则=种子合并模式。

    互斥约束：--overwrite-conflict-faces 仅属种子合并模式——与翻键旗标同跑返回
    (None, 原因) 由主流程 abort（两模式各自拉运行态、各自维护 diff 白名单，同跑会让
    「本次到底动了哪些键」失去单一事实）。
    """
    flip = set_travel is not None or set_weather is not None
    if flip and overwrite_conflict_faces:
        return None, (
            "旗标模式与种子合并模式互斥：--set-travel-enabled/--set-weather-enabled 与 "
            "--overwrite-conflict-faces 不可同跑——翻键请去掉 --overwrite-conflict-faces，"
            "种子合并请去掉翻键旗标（两件事分两次运行）"
        )
    return ("flip" if flip else "merge"), None


def _build_flip_target(
    current: dict[str, Any],
    *,
    set_travel: bool | None = None,
    set_weather: bool | None = None,
) -> tuple[dict[str, Any] | None, list[str], str | None]:
    """构造翻键 target（深拷贝运行态 + 仅写两个标量键）。

    返回 (target, allowed_paths, error)：allowed_paths=所给旗标对应的键路径（主流程
    diff 白名单对照口径——diff 必须恰在其内，越界中止）；形态守卫失败返回
    (None, [], 原因)——travel 节 / travel.weather 子节缺失或目标键非布尔=种子未落或
    运行态漂移，翻键不代落种子、不建部分节，提示先跑种子合并模式（沿
    hotswap_spec_memory.py _build_target 的「形态异常请先人工核对」先例）。
    """
    travel = current.get("travel")
    if not isinstance(travel, dict):
        return None, [], (
            "运行态 spec 缺 travel 对象（种子未落或形态异常）"
            "——翻键不代落种子，请先跑种子合并模式落 travel 节"
        )
    if set_travel is not None and not isinstance(travel.get("enabled"), bool):
        return None, [], (
            f"运行态 {TRAVEL_ENABLED_PATH} 缺失或非布尔"
            f"（{type(travel.get('enabled')).__name__}）——形态异常，请先人工核对"
        )
    if set_weather is not None:
        weather = travel.get("weather")
        if not isinstance(weather, dict):
            return None, [], (
                "运行态 spec travel.weather 子节缺失或非对象（种子未落或形态异常）"
                "——翻键不代落种子，请先跑种子合并模式"
            )
        if not isinstance(weather.get("enabled"), bool):
            return None, [], (
                f"运行态 {WEATHER_ENABLED_PATH} 缺失或非布尔"
                f"（{type(weather.get('enabled')).__name__}）——形态异常，请先人工核对"
            )
    target = copy.deepcopy(current)
    target_travel = target["travel"]
    if set_travel is not None:
        target_travel["enabled"] = set_travel
    if set_weather is not None:
        target_travel["weather"]["enabled"] = set_weather
    allowed: list[str] = []
    if set_travel is not None:
        allowed.append(TRAVEL_ENABLED_PATH)
    if set_weather is not None:
        allowed.append(WEATHER_ENABLED_PATH)
    return target, allowed, None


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

    # t10 冲突字段级 diff：两处叶子键不同 → 恰列两条路径且两侧值正确
    # （值截断/键缺失哨兵/list 下标路径为同族断言；全部纯函数离线可测）
    seed_face: dict[str, Any] = {"enabled": False, "timeout_s": 30, "role": "fallback_search"}
    runtime_face: dict[str, Any] = {"enabled": True, "timeout_s": 99, "role": "fallback_search"}
    leaves = _leaf_diffs(seed_face, runtime_face)
    check(
        "t10.leaves",
        {(p, s, r) for p, s, r in leaves} == {("enabled", False, True), ("timeout_s", 30, 99)},
        str(leaves),
    )
    lines = _conflict_diff_lines("servers.demo", seed_face, runtime_face)
    check(
        "t10.header",
        len(lines) == 3 and lines[0].startswith("  [冲突面] servers.demo") and "2 处" in lines[0],
        str(lines),
    )
    check(
        "t10.values",
        any("enabled" in ln and "false" in ln and "true" in ln for ln in lines[1:])
        and any("timeout_s" in ln and "30" in ln and "99" in ln for ln in lines[1:]),
        str(lines),
    )
    check(
        "t10.truncate",
        len(_render_diff_value("x" * 200)) == 80 and _render_diff_value("x" * 200).endswith("…"),
        "",
    )
    check("t10.missing", _render_diff_value(_MISSING) == "（键缺失）", "")
    list_leaves = _leaf_diffs(
        {"items": [{"k": 1}, {"k": 2}]}, {"items": [{"k": 1}, {"k": 3}, {"k": 4}]}
    )
    check(
        "t10.list-values",
        list_leaves == [("items[1].k", 2, 3), ("items[2]", _MISSING, {"k": 4})],
        str(list_leaves),
    )

    # t11 --overwrite-conflict-faces 语义：冲突面以种子覆盖 + 其他面语义不变
    spec_conflict11 = copy.deepcopy(spec_idem)
    spec_conflict11["routing"]["modes"]["travel"] = "deep"
    target11, added11, unchanged11, conflicts11, err11 = _merge_faces(
        spec_conflict11, spec_faces, overwrite_conflict_faces=True
    )
    check("t11.err", err11 is None and target11 is not None, str(err11))
    check("t11.conflicts", conflicts11 == ["routing.modes.travel"], str(conflicts11))
    check("t11.added-empty", not added11, str(added11))
    check("t11.unchanged", sorted(p[-1] for p in unchanged11) == ["travel"], str(unchanged11))
    if target11 is not None:
        check("t11.overwritten", target11["routing"]["modes"]["travel"] == seeds.routing_travel)
        check("t11.travel-keep", _json_eq(target11["travel"], spec_conflict11["travel"]))
        check("t11.preserve", _json_eq(target11["memory"], spec_conflict11["memory"]))
    # 主流程白名单预检口径：合并后实际 diff 恰等于 _expected_changed_paths
    expected11 = _expected_changed_paths(spec_conflict11, spec_faces, conflicts11)
    check(
        "t11.expected-changed",
        target11 is not None and set(_diff_paths(spec_conflict11, target11)) == expected11,
        f"expected={sorted(expected11)}",
    )
    # 缺省（不带旗标）同 fixture → target=None 冲突不覆盖（现状回归）
    target11b, _, _, conflicts11b, err11b = _merge_faces(spec_conflict11, spec_faces)
    check(
        "t11.default-abort",
        err11b is None and target11b is None and conflicts11b == ["routing.modes.travel"],
        f"err={err11b} target-none={target11b is None} conflicts={conflicts11b}",
    )
    # 冲突面 + 缺失面混合：带旗标 → 冲突面覆盖 + 缺失面补种（两种语义并存）
    spec_mixed = copy.deepcopy(spec_current)
    spec_mixed["routing"]["modes"]["travel"] = "deep"
    target11c, added11c, _, conflicts11c, err11c = _merge_faces(
        spec_mixed, spec_faces, overwrite_conflict_faces=True
    )
    check("t11.mixed-err", err11c is None and target11c is not None, str(err11c))
    check("t11.mixed-added", added11c == [FACE_SPEC_TRAVEL], str(added11c))
    check("t11.mixed-conflicts", conflicts11c == ["routing.modes.travel"], str(conflicts11c))
    if target11c is not None:
        check("t11.mixed-travel", _json_eq(target11c["travel"], seeds.travel))
        check("t11.mixed-routing", target11c["routing"]["modes"]["travel"] == seeds.routing_travel)

    # t12 缺省不带旗标=现状逐字节回归：冲突中止文案快照锁死（改文案须同步本断言）
    check(
        "t12.abort-msg-verbatim",
        CONFLICT_ABORT_TMPL.format(data_id="D", conflicts=["routing.modes.travel"])
        == "[abort] D 运行态已存在以下面且与种子不一致：['routing.modes.travel']"
        "——以运行态现值为准不覆盖（疑为手动热更值），请人工核对后处理；本次中止不发布",
        CONFLICT_ABORT_TMPL,
    )
    check("t12.default-no-overwrite", target11b is None, str(target11b))

    # t13 敏感值掩蔽（P2-3）：敏感键名（auth/key/token/secret/password 子串）+ 可承载
    # 内容值（str/dict/list）→ 形态描述零内容；url_env/command_env/args_env 例外保留；
    # 无内容承载的标量（数字/布尔）原样；非敏感键截断规则不变
    mask_lines = _conflict_diff_lines(
        "servers.demo",
        {"api_key": "AK-verysecret123", "headers": {"Authorization": "Bearer x"}},
        {"api_key": "AK-leaked456", "headers": {"Authorization": "Bearer y"}},
    )
    check(
        "t13.no-leak",
        all(
            "AK-" not in ln and "Bearer" not in ln and "verysecret" not in ln and "leaked" not in ln
            for ln in mask_lines
        ),
        str(mask_lines),
    )
    check(
        "t13.masked-lines",
        any("api_key" in ln and "<string:" in ln for ln in mask_lines)
        and any(".Authorization" in ln and "<string:" in ln for ln in mask_lines),
        str(mask_lines),
    )
    dict_mask = _conflict_diff_lines("x", {"auth": "AMAP_WEB_KEY"}, {"auth": {"bearer": "tok"}})
    check(
        "t13.mask-object",
        any("<string:12 chars>" in ln and "<object:1 keys>" in ln for ln in dict_mask),
        str(dict_mask),
    )
    env_lines = _conflict_diff_lines(
        "servers.demo",
        {"url_env": "FLIGGY_A", "command_env": "CMD_A"},
        {"url_env": "FLIGGY_B", "command_env": "CMD_B"},
    )
    check(
        "t13.exempt-env",
        any("url_env" in ln and "FLIGGY_A" in ln and "FLIGGY_B" in ln for ln in env_lines)
        and any("command_env" in ln and "CMD_A" in ln for ln in env_lines),
        str(env_lines),
    )
    num_lines = _conflict_diff_lines(
        "spec.travel",
        {"orchestrate": {"token_budget": 500000}},
        {"orchestrate": {"token_budget": 400000}},
    )
    check(
        "t13.scalar-verbatim",
        any("token_budget" in ln and "500000" in ln and "400000" in ln for ln in num_lines),
        str(num_lines),
    )
    check(
        "t13.leaf-key",
        _leaf_key("travel.intake.fields[3].key") == "key"
        and _leaf_key("items[2]") == "items"
        and _leaf_key("travel.orchestrate.token_budget") == "token_budget",
        "",
    )
    check("t13.mask-str", _render_leaf_value("x.api_key", "s" * 100) == "<string:100 chars>", "")
    check("t13.mask-list", _render_leaf_value("x.tokens", ["a", "b"]) == "<array:2 items>", "")
    check("t13.mask-missing", _render_leaf_value("x.secret", _MISSING) == "（键缺失）", "")
    check(
        "t13.plain-still-truncates",
        _render_leaf_value("x.note", "y" * 200) == _render_diff_value("y" * 200)
        and len(_render_leaf_value("x.note", "y" * 200)) == 80,
        "",
    )

    # t14 翻键旗标模式（--set-travel-enabled / --set-weather-enabled；全部纯函数离线）：
    # diff 恰两路径 + 其余键逐字节保留 / 单旗标幂等 / 形态守卫（种子未落不代落）/
    # 严格布尔解析（非法 abort）/ 与种子合并模式互斥（--overwrite-conflict-faces 同跑 abort）
    flip_current: dict[str, Any] = {
        "schema_version": 1,
        "routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "deep"}},
        "memory": {"profile_max_tokens": 800},
        "travel": {
            "enabled": False,
            "turn_timeout_s": 600,
            "weather": {"enabled": False, "cache_ttl_s": 600, "forecast_days": 7},
        },
    }
    target14, allowed14, err14 = _build_flip_target(
        flip_current, set_travel=True, set_weather=True
    )
    check("t14.err", err14 is None and target14 is not None, str(err14))
    if target14 is not None:
        changed14 = set(_diff_paths(flip_current, target14))
        # diff 必须恰等于所给两旗标对应的键路径（越界=合并逻辑 bug 守卫口径同 t8）
        check(
            "t14.diff-exact",
            changed14 == {TRAVEL_ENABLED_PATH, WEATHER_ENABLED_PATH},
            f"changed={sorted(changed14)}",
        )
        check(
            "t14.allowed",
            sorted(allowed14) == [TRAVEL_ENABLED_PATH, WEATHER_ENABLED_PATH],
            str(allowed14),
        )
        check(
            "t14.values",
            target14["travel"]["enabled"] is True
            and target14["travel"]["weather"]["enabled"] is True,
            "",
        )
        # 其余键逐字节保留（travel 内非旗标键 + 文档其余顶层节）
        check(
            "t14.preserve",
            target14["travel"]["turn_timeout_s"] == 600
            and target14["travel"]["weather"]["cache_ttl_s"] == 600
            and target14["travel"]["weather"]["forecast_days"] == 7
            and _json_eq(
                {k: v for k, v in target14.items() if k != "travel"},
                {k: v for k, v in flip_current.items() if k != "travel"},
            ),
            "",
        )
    # 单旗标：allowed 恰一路径；目标值与运行态已一致 → diff=0（幂等，回退门同语义）
    target14b, allowed14b, err14b = _build_flip_target(flip_current, set_travel=False)
    check(
        "t14.single-idempotent",
        err14b is None
        and target14b is not None
        and allowed14b == [TRAVEL_ENABLED_PATH]
        and _diff_paths(flip_current, target14b) == [],
        f"err={err14b} allowed={allowed14b}",
    )
    # 形态守卫：travel 节缺失 / weather 子节缺失 / 目标键非布尔 → abort 不代落种子
    _, _, err14c = _build_flip_target({"routing": {"modes": {}}}, set_travel=True)
    check("t14.shape-travel-missing", err14c is not None and "travel" in err14c, str(err14c))
    _, _, err14d = _build_flip_target({"travel": {"enabled": False}}, set_weather=True)
    check("t14.shape-weather-missing", err14d is not None and "weather" in err14d, str(err14d))
    _, _, err14e = _build_flip_target(
        {"travel": {"enabled": "false", "weather": {"enabled": False}}}, set_travel=True
    )
    check("t14.shape-nonbool", err14e is not None and "布尔" in err14e, str(err14e))
    # 严格布尔解析：true/false（含大小写与首尾空白）合法；非法值 argparse 报错中止
    check(
        "t14.bool-parse",
        _parse_bool("true") is True
        and _parse_bool("TRUE") is True
        and _parse_bool("false") is False
        and _parse_bool(" False ") is False,
        "",
    )
    try:
        _parse_bool("yes")
        check("t14.bool-invalid", False, "yes 未被拒收")
    except argparse.ArgumentTypeError:
        check("t14.bool-invalid", True, "")
    # 模式互斥解析：翻键旗标 × --overwrite-conflict-faces 同跑=abort；其余组合各归其位
    mode14a, err14f = _resolve_mode(True, None, True)
    check(
        "t14.mutex",
        mode14a is None and err14f is not None and "互斥" in err14f,
        f"mode={mode14a} err={err14f}",
    )
    mode14b, err14g = _resolve_mode(True, True, False)
    check("t14.mode-flip", mode14b == "flip" and err14g is None, f"{mode14b} {err14g}")
    mode14c, err14h = _resolve_mode(None, None, False)
    check("t14.mode-merge", mode14c == "merge" and err14h is None, f"{mode14c} {err14h}")
    mode14d, err14i = _resolve_mode(None, None, True)
    check(
        "t14.mode-merge-overwrite-ok",
        mode14d == "merge" and err14i is None,
        f"{mode14d} {err14i}",
    )

    if failures:
        for item in failures:
            sys.stderr.write(f"[self-test] FAIL {item}\n")
        sys.stderr.write(f"[self-test] 结果：{len(failures)} 项失败\n")
        return 1
    print(f"[self-test] 全部通过：t1~t14（合并/保留/幂等/冲突不覆盖/形态异常/白名单精确/种子闸/"
          f"冲突 diff/敏感值掩蔽/覆盖旗标/缺省逐字节回归/翻键模式）——种子值源={DEFAULTS_PATH.relative_to(REPO)}")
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


def _fetch_and_backup(
    token: str, data_id: str, label: str = "[1/5]"
) -> tuple[dict[str, Any] | None, int]:
    """读取运行态并备份全文；返回 (解析后 dict 或 None, HTTP 状态)。"""
    current_text, status = ni.fetch_current(token, data_id)
    if current_text is None:
        return None, status
    backup_path = BACKUP_DIR / f"backup-travel-seed-{_STAMP}-{data_id}"
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(current_text, encoding="utf-8")
    print(f"{label} 备份运行态 {data_id} → {backup_path}（{len(current_text)} 字符）")
    try:
        current = json.loads(current_text)
    except ValueError:
        sys.stderr.write(f"[abort] 运行态 {data_id} 不是合法 JSON——中止，不发布\n")
        return None, status
    if not isinstance(current, dict):
        sys.stderr.write(f"[abort] 运行态 {data_id} 顶层非对象——中止，不发布\n")
        return None, status
    return current, status


def _publish_and_verify(
    token: str,
    data_id: str,
    target: dict[str, Any],
    backup_hint: str,
    labels: tuple[str, str] = ("[4/5]", "[5/5]"),
) -> int:
    """发布单 dataId + 只读回读退避验证；成功返回 0（labels=发布/回读步骤标签）。"""
    ok, status = ni.publish(token, data_id, target)
    if not ok:
        # 超时场景下请求可能已在服务端生效——不承诺「未变更」，幂等重跑由回读判定实际状态
        sys.stderr.write(
            f"[abort] 发布失败（HTTP {status}）——请重跑本脚本（幂等，回读校验会判定实际状态）\n"
        )
        return 1
    print(f"{labels[0]} 发布完成 {data_id}（HTTP {status}）")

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
                f"{labels[1]} 第 {attempt} 次回读未一致（{problems[:2]}）——"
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
        print(f"{labels[1]} 注：全文序列化形态与待发文本存在服务端规整化差异（键值面已逐字节一致）")
    return 0


def _run_flip_mode(set_travel: bool | None, set_weather: bool | None) -> int:
    """翻键模式主流程（四步形态沿 hotswap_spec_memory.py --set-inventory-enabled）：

    凭据 → 拉运行态 spec（备份）→ 仅改两个标量键 → 差异白名单 + validator 预检 →
    （DRY_RUN=1 到此为止）→ 发布 → 只读回读退避校验。只触碰 spec dataId，
    mcp.json 零读取零发布；FORCE 闸与互斥闸已在 main 前置。
    """
    # ── 0. 管理员凭据（仅环境变量，成对）──
    credentials = _admin_credentials()
    if credentials is None:
        sys.stderr.write(
            "[abort] 缺管理员凭据：请以 NACOS_INIT_USER/NACOS_INIT_PASS 环境变量注入"
            "（成对；不读 .env 只读账号、不入命令行参数）\n"
        )
        return 1
    token = ni.login(*credentials)
    spec_id = _pick_data_id("spec.json")

    # ── 1. 备份运行态 ──
    current, status = _fetch_and_backup(token, spec_id, label="[1/4]")
    if current is None:
        sys.stderr.write(f"[abort] 运行态 {spec_id} 读取失败（HTTP {status}）——中止，不发布\n")
        return 1

    # ── 2. 构造翻键 target（仅两个标量键）──
    target, allowed, err = _build_flip_target(
        current, set_travel=set_travel, set_weather=set_weather
    )
    if target is None:
        sys.stderr.write(f"[abort] {err}\n")
        return 1

    # ── 3. 差异键白名单（diff 恰为所给旗标路径，越界中止）+ 校验预检 ──
    allowed_set = set(allowed)
    changed = _diff_paths(current, target)
    disallowed = sorted(p for p in changed if p not in allowed_set)
    if disallowed:
        sys.stderr.write(
            f"[abort] 差异键白名单预检失败（白名单外差异：{disallowed[:8]}）"
            f"——翻键模式只允许 {sorted(allowed_set)}，中止不发布\n"
        )
        return 1
    if not changed:
        print("[3/4] 目标键已与运行态一致（diff=0）——跳过发布（幂等退出）")
        return 0
    for path in sorted(changed):
        key = tuple(path.split("."))
        print(f"[3/4] diff {path}: {_lookup(current, key)!r} → {_lookup(target, key)!r}")
    if _precheck(spec_id, target):
        return 1
    print("[3/4] 差异键白名单命中 + validator 预检通过")

    if os.environ.get("DRY_RUN", "").strip():
        print(
            "[3/4] DRY_RUN=1：备份、差异预览与校验预检完成，未发布。"
            "去掉 DRY_RUN 重跑即正式发布。"
        )
        return 0

    # ── 4. 发布 + 只读回读 ──
    code = _publish_and_verify(
        token,
        spec_id,
        target,
        f".zcode/tmp/backup-travel-seed-{_STAMP}-{spec_id}",
        labels=("[4/4]", "[4/4]"),
    )
    if code != 0:
        return code
    flips = "、".join(
        f"{path}={str(value).lower()}"
        for path, value in (
            (TRAVEL_ENABLED_PATH, set_travel),
            (WEATHER_ENABLED_PATH, set_weather),
        )
        if value is not None
    )
    print(
        f"[4/4] DONE-OK：{flips}（未给旗标的键保留运行态原值；"
        "其余键逐字节保留，mcp.json 未触碰）"
    )
    print("生效：dev 后端 Nacos 客户端秒级收到推送（热更仅对后续轮生效，免重启）。回退门=同旗标翻回 false。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "travel 种子合并 + 翻键热更（种子合并=mcp.json 三条目 + spec.json travel 节/"
            "routing 行；翻键=--set-travel-enabled/--set-weather-enabled 两标量键；"
            "备份→预检→发布→回读；DRY_RUN=1 只预览；--self-test 离线自测免凭据）"
        )
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="离线自测合并与翻键逻辑（内存 fixture，不连 Nacos、不需要凭据）",
    )
    parser.add_argument(
        "--overwrite-conflict-faces",
        action="store_true",
        help=(
            "种子合并模式专用。显式确认：人工已核对冲突面字段级 diff、确认冲突面以种子值"
            "覆盖运行态现值。仅影响「已存在且不等」的面（缺失面补种/一致面幂等语义不变；"
            "仍走备份→校验预检→发布→回读）。风险：会冲掉该面运行态手动热更值——缺省不带本"
            "旗标时冲突一律中止不发布（并打印 diff 供核对）；建议先不带旗标或 DRY_RUN=1 "
            "看 diff 再决定。与翻键旗标互斥（同跑中止）；与 NACOS_INIT_FORCE 互不相干"
            "（本脚本禁 FORCE，置位即中止）"
        ),
    )
    parser.add_argument(
        "--set-travel-enabled",
        metavar="{true|false}",
        type=_parse_bool,
        default=None,
        help=(
            "翻键模式：仅把 spec travel.enabled 置 true|false（翻闸/回退门；"
            "不合并种子、不读取不发布 mcp.json、不触碰其他任何键）"
        ),
    )
    parser.add_argument(
        "--set-weather-enabled",
        metavar="{true|false}",
        type=_parse_bool,
        default=None,
        help=(
            "翻键模式：仅把 spec travel.weather.enabled 置 true|false（翻闸/回退门；"
            "不合并种子、不读取不发布 mcp.json、不触碰其他任何键）"
        ),
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()

    # ── 0. FORCE 禁用闸（沿 hotswap_travel_prompts 先例——防冲运行态手动热更键；
    #       翻键/种子合并两模式一律禁 FORCE）──
    if os.environ.get("NACOS_INIT_FORCE", "").strip():
        sys.stderr.write(
            "[abort] 本脚本禁用 NACOS_INIT_FORCE：翻键模式只改两个标量键、种子合并模式"
            "只合并白名单五面，其余键逐字节保留（全量重发会冲运行态手动热更键——"
            "REQ-073 双轴运行点/vision/hitl/memory.inventory 等）。请去掉 FORCE 重跑；"
            "种子合并冲突面处置见 --overwrite-conflict-faces（先看 diff 再显式确认）。\n"
        )
        return 1

    # ── 0a. 模式解析（翻键旗标与种子合并模式互斥，t14 覆盖）──
    mode, mode_error = _resolve_mode(
        args.set_travel_enabled, args.set_weather_enabled, args.overwrite_conflict_faces
    )
    if mode is None:
        sys.stderr.write(f"[abort] {mode_error}\n")
        return 1
    if mode == "flip":
        return _run_flip_mode(args.set_travel_enabled, args.set_weather_enabled)

    seeds = _load_seeds()

    # ── 0b. 管理员凭据（仅环境变量，成对）──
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
    plan: list[
        tuple[
            str,
            dict[tuple[str, ...], object],
            dict[str, Any],
            list[tuple[str, ...]],
            list[tuple[str, ...]],
            list[str],
        ]
    ] = []
    for data_id, current, faces in ((mcp_id, mcp_current, mcp_faces), (spec_id, spec_current, spec_faces)):
        target, added, unchanged, conflicts, err = _merge_faces(
            current, faces, overwrite_conflict_faces=args.overwrite_conflict_faces
        )
        if err is not None:
            sys.stderr.write(f"[abort] {data_id}：{err}\n")
            return 1
        if conflicts:
            face_path_by_key = {".".join(p): p for p in faces}
            if not args.overwrite_conflict_faces:
                # 缺省路径：中止文案逐字节稳定（CONFLICT_ABORT_TMPL，t12 快照锁死）
                sys.stderr.write(CONFLICT_ABORT_TMPL.format(data_id=data_id, conflicts=conflicts) + "\n")
            else:
                sys.stderr.write(
                    f"[overwrite] {data_id} 运行态已存在以下面且与种子不一致：{conflicts}"
                    "——--overwrite-conflict-faces 已显式指定（人工核对 diff 后确认以种子为准），"
                    "冲突面将用种子值覆盖运行态现值：\n"
                )
            # 字段级 diff（DRY_RUN 与正式运行同形态可见；中止/覆盖两路径都打印留痕）
            sys.stderr.write(
                "冲突面字段级 diff（每行：种子值 → 运行态现值；仅列差异叶子路径，"
                f"单值超 {DIFF_VALUE_MAX_CHARS} 字符截断、每面超 {DIFF_MAX_PATHS_PER_FACE} 条折叠；"
                "敏感键名〔auth/key/token/secret/password 子串〕值位自动掩蔽为形态描述"
                "——运行态手动值可能含凭据，看真实值走 Nacos 控制台）：\n"
            )
            for key in conflicts:  # 已按面路径排序
                path = face_path_by_key[key]
                for line in _conflict_diff_lines(key, faces[path], _lookup(current, path)):
                    sys.stderr.write(line + "\n")
            if not args.overwrite_conflict_faces:
                return 1
            sys.stderr.write(
                f"[overwrite] {data_id}：将按 --overwrite-conflict-faces 覆盖上述冲突面"
                "（本运行不暂停、非交互确认——发布前请以 DRY_RUN=1 预览输出的 diff 为准"
                "完成人工核对；覆盖前面值已留痕于上方 diff 与运行态备份，可回滚）\n"
            )
        assert target is not None  # 无形态错误且（无冲突或带旗标覆盖）时必为 dict
        changed = _diff_paths(current, target)
        expected_changed = _expected_changed_paths(current, faces, conflicts)
        if set(changed) != expected_changed:
            sys.stderr.write(
                f"[abort] {data_id} 自检异常（diff 面 {sorted(set(changed))} 与预期变更面 {sorted(expected_changed)} 不符）"
                "——合并逻辑有 bug，中止不发布\n"
            )
            return 1
        plan.append((data_id, faces, target, added, unchanged, conflicts))

    # P2-2（既有缺陷顺手修）：幂等跳过按 dataId 判定——「无新增且无冲突（全幂等一致）」
    # 的 dataId 不重发相同内容。原「diff=0 退出」分支条件写成 not added and not unchanged
    # （unchanged 非空恰是全一致态 → 分支永不可达），重复运行总重发相同内容；
    # 本 docstring 与 scripts/AGENTS.md 的「已一致跳过发布」口径自此兑现。
    publish_ids = {data_id for data_id, _, _, added, _, conflicts in plan if added or conflicts}
    if not publish_ids:
        print("[3/5] 五面与运行态已全部一致（diff=0）——已一致，跳过发布（幂等退出）")
        return 0
    for data_id, faces, _, added, unchanged, conflicts in plan:
        if data_id not in publish_ids:
            print(f"[3/5] {data_id}：五面均已一致（diff=0）——跳过发布（幂等，不重发相同内容）")
            continue
        print(f"[3/5] {data_id} 差异摘要（键路径级）：")
        _summarize_diff(faces, added, unchanged)
        for key in conflicts:  # 仅 --overwrite-conflict-faces 下非空
            print(f"  ! {key}（冲突面：运行态现值 ≠ 种子——按 --overwrite-conflict-faces 以种子值覆盖）")

    for data_id, _, target, _, _, _ in plan:
        if data_id not in publish_ids:
            continue
        if _precheck(data_id, target):
            return 1
    print(f"[3/5] 差异键白名单命中 + validator 预检通过（{'、'.join(sorted(publish_ids))}）")

    if os.environ.get("DRY_RUN", "").strip():
        print("[3/5] DRY_RUN=1：备份、自检、合并 diff 摘要与校验预检完成，未发布。去掉 DRY_RUN 重跑即正式发布。")
        return 0

    # ── 4/5. 顺序发布 + 只读回读逐字节验证（仅待发 dataId；已一致的跳过）──
    published: list[str] = []
    for data_id, _, target, _, _, _ in plan:
        if data_id not in publish_ids:
            continue
        code = _publish_and_verify(token, data_id, target, f".zcode/tmp/backup-travel-seed-{_STAMP}-{data_id}")
        if code != 0:
            if published:
                sys.stderr.write(
                    f"[abort] {data_id} 未完成，但 {published} 已发布成功——重跑本脚本即可"
                    "（已发布面 diff=0 幂等跳过，只补剩余面）\n"
                )
            return code
        published.append(data_id)

    added_total = sum(len(added) for _, _, _, added, _, _ in plan)
    overwritten_total = sum(len(conflicts) for *_, conflicts in plan)
    print(
        f"[5/5] DONE-OK：{len(published)} 个 dataId（{'、'.join(published)}）发布并回读验证通过"
        f"（新增 {added_total} 面：mcp servers {','.join(TRAVEL_SERVERS)} + spec travel 节 + "
        "routing.modes.travel；全部 enabled=false，其余键逐字节保留）"
    )
    if overwritten_total:
        print(
            f"[5/5] 注：另有 {overwritten_total} 个冲突面已按 --overwrite-conflict-faces 以种子值覆盖"
            "运行态现值（覆盖前面值见上方 diff 与运行态备份，可回滚）"
        )
        print("生效：dev 后端 Nacos 客户端秒级收到推送（含冲突面覆盖——已非纯落种子，请核对上方 diff 与运行态备份）。")
    else:
        print(
            "生效：dev 后端 Nacos 客户端秒级收到推送（落种子行为零变化；"
            "翻闸走本脚本翻键旗标模式 --set-travel-enabled/--set-weather-enabled，免重启）。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

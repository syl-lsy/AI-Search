#!/usr/bin/env python3
"""check_agents_md_drift.py — AGENTS.md 联邦漂移检测器（L1，纯 stdlib，只读）。

五类检测：
  ① 卡目录地图漂移  map_unregistered / map_missing_file / map_missing_dir
  ② 缺卡目录        missing_card（新目录直接含代码/配置/文档且无卡、未被上级卡登记、不属豁免）
  ③ 体量红线        size_violation（错误）/ size_warn（提醒，不计漂移）
  ④ 相对断链        broken_link
  ⑤ 根卡导航一致性  nav_missing / nav_extra

接口（一律从仓库根跑）：
  python3 scripts/check_agents_md_drift.py --full           # 全量检测
  python3 scripts/check_agents_md_drift.py --dir <path>     # 快查单目录（有卡查①③④，无卡只查②）
  追加 --json 输出结构化结果（供 hook 解析）。
  退出码：0=干净（warn 不算漂移） 1=有漂移（存在 error 级） 2=用法错误。

判据同步义务：EXEMPT_DIRS / LEAF_HINTS 与根卡铁律 8 的「排除面 / 纯叶子目录」清单
手工同步，改两边要同步。本脚本不修改任何文件（hook 只写 os.tmpdir 下的 flag）。
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
from dataclasses import dataclass, field

# ── 判据常量（同步自根卡铁律 8，改两边要同步）─────────────────────────

LIMIT_ROOT_BYTES = 12288  # 根卡体量红线
LIMIT_SUB_BYTES = 6144  # 子卡体量红线
WARN_SUB_BYTES = 3072  # 子卡 warn 区间起点（>3072 且 ≤6144 仅提醒）

# 排除面：walk 直接剪枝不进入（运行时/工具目录）
EXEMPT_DIRS = frozenset({
    ".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache",
    ".mimosa", ".zcode", ".langgraph_api", ".idea", ".vscode",
    "logs", "tmp", "out", "data", "notebooks", "resources",
    "test-results", "coverage", "dist", "build",
})

# 纯叶子目录名：目录内容由上级卡目录地图/一句话覆盖，不建卡
LEAF_HINTS = frozenset({
    "versions",  # migrations/versions 迁移版本
    "fixtures",  # test/fixtures 测试夹具
    "datasets", "probes",  # scripts/eval/{datasets,probes}
    "judges",  # benchmarks/judges 判分函数
    "indexers", "normalizers",  # rag/{indexers,normalizers}
    "plugins",  # deploy/es/plugins 插件资源
    "handler",  # exception/handler 全局处理器
})

# ② 的「应建卡」文件判据：目录直接含 ≥1 个代码/配置/文档文件
CODE_FILE_EXTS = frozenset({
    ".py", ".ts", ".tsx", ".vue", ".cjs", ".mjs", ".sh",
    ".yml", ".yaml", ".toml", ".md", ".json",
})

_CARD_NAME = "AGENTS.md"
_TOKEN_RE = re.compile(r"`([^`\n]+)`")
_EXT_RE = re.compile(r"\.[A-Za-z0-9][A-Za-z0-9\-]{0,15}$")
_SUFFIX_RE = re.compile(r"^\.[A-Za-z0-9][A-Za-z0-9\-]{0,7}(?:\.[A-Za-z0-9][A-Za-z0-9\-]{0,7}){0,2}$")
_STEM_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff.\-]{2,}$")
_VERSION_RE = re.compile(r"^\d+(?:\.\d+)+$")  # 纯版本号（1.1 / 8.4.1）非文件
_LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
_TOKEN_NOISE_CHARS = (" ", "=", "(", ")", "（", "）", "，", "；", "、", "<", ">", ":")


# ── 数据结构 ──────────────────────────────────────────────────────────


@dataclass
class Registration:
    """一张卡「## 目录地图」节的登记集（token 解析产物）。"""

    files: set = field(default_factory=set)  # 字面文件/相对路径 token
    dirs: set = field(default_factory=set)  # 目录 token（首分量）与路径 token 的中间分量
    globs: list = field(default_factory=list)  # 通配 token（含占位符转换）
    stems: set = field(default_factory=set)  # 裸 stem token（如 01-home）
    suffixes: set = field(default_factory=set)  # 独立后缀 token（如 .html）


@dataclass
class Finding:
    kind: str
    severity: str  # "error" | "warn"
    card: str  # 归属卡目录（posix 相对路径；根卡="."）
    path: str  # 受影响路径（posix 相对路径）
    message: str


# ── 基础工具 ──────────────────────────────────────────────────────────


def _posix(rel: str) -> str:
    return rel.replace(os.sep, "/")


def _is_hidden(name: str) -> bool:
    return name.startswith(".") or name == "__pycache__"


def _is_boilerplate_file(name: str) -> bool:
    return name == "__init__.py" or name.endswith(".lock")


def _file_ext(name: str) -> str:
    i = name.rfind(".")
    return name[i:] if i > 0 else ""


def _file_stem(name: str) -> str:
    i = name.rfind(".")
    return name[:i] if i > 0 else name


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _split_entries(card_dir: str) -> tuple:
    """卡目录直系条目：(可见文件名集合, 可见子目录名集合)。隐藏与样板目录跳过。"""
    files: set = set()
    dirs: set = set()
    try:
        for entry in os.scandir(card_dir):
            if _is_hidden(entry.name) or entry.name == _CARD_NAME:
                continue
            if entry.is_dir():
                dirs.add(entry.name)
            elif entry.is_file():
                files.add(entry.name)
    except OSError:
        pass
    return files, dirs


def extract_section(text: str, title: str) -> "str | None":
    """取 `## <title>` 节文本（到下一个 `## ` 标题或文末）；无该节返回 None。"""
    pattern = re.compile(rf"^##\s*{re.escape(title)}\s*$", re.MULTILINE)
    m = pattern.search(text)
    if m is None:
        return None
    rest = text[m.end():]
    nxt = re.search(r"^##\s", rest, re.MULTILINE)
    return rest[: nxt.start()] if nxt else rest


# ── 目录地图 token 解析 ───────────────────────────────────────────────


def _classify_token(t: str, reg: Registration) -> None:
    """单 token 分类（顺序判定，命中即止）。判据：
      - 噪音（空/AGENTS.md 本身/旗标/绝对路径/含空格=比较符尖括号冒号/纯版本号）跳过；
      - 含 `{...}` 占位符 → 转 glob（`{主题}-research-{日期}.md` → `*-research-*.md`）；
      - 含 `*` → glob；
      - 以 `/` 结尾 → 目录（取首分量；后续纯数字分量按 `e2e-batch6/7/8/` 缩写展开）；
      - 含 `/` 且带扩展名 → 相对路径文件，中间分量补登为目录；
      - 纯 `.ext`/`.multi.ext` → 共享后缀（先于文件判定）；带扩展名 → 字面文件；
      - 其余干净短 token → 裸 stem。
    """
    if not t or t == _CARD_NAME or t.startswith(("-", "/", "~")):
        return
    if any(ch in t for ch in _TOKEN_NOISE_CHARS):
        return
    if _VERSION_RE.match(t):
        return
    if "{" in t and "}" in t:
        converted = re.sub(r"\{[^{}]*\}", "*", t)
        if "*" in converted:
            reg.globs.append(converted)
        return
    if "*" in t:
        reg.globs.append(t)
        return
    if t.endswith("/"):
        comps = [c for c in t.split("/") if c]
        if not comps:
            return
        reg.dirs.add(comps[0])
        m = re.match(r"^(.*?)(\d+)$", comps[0])
        if m is not None:
            for c in comps[1:]:
                if c.isdigit():
                    reg.dirs.add(m.group(1) + c)
        return
    if "/" in t:
        if _EXT_RE.search(t):
            reg.files.add(os.path.normpath(t))
            for c in t.split("/")[:-1]:
                if c:
                    reg.dirs.add(c)
        return
    if _SUFFIX_RE.match(t):  # 纯后缀 token（先于文件判定，否则被当字面文件吞掉）
        reg.suffixes.add(t)
        return
    if _EXT_RE.search(t):
        reg.files.add(t)
        return
    if _STEM_RE.match(t):
        reg.stems.add(t)


def _row_tokens(line: str) -> list:
    """表格行的登记 token：只取第 1 列；第 1 列无名字 token 时回退第 2 列（三列分类表）。

    职责列里的代码标识符（os.replace / self.db）、跨目录引用、版本号一律不算登记 ——
    这是幻影「已消失文件」误报的根治点。
    """
    cells = line.strip().strip("|").split("|")
    for i, cell in enumerate(cells[:2]):
        tokens = _TOKEN_RE.findall(cell)
        if tokens:
            return tokens
        if i == 1:
            break
    return []


def parse_registration(section: str) -> Registration:
    """从目录地图节提取登记集。行级来源三分：
      表格行 → 列感知取 token；bullet 行（`- ` 开头）→ 全量 token；
      其余散段 → 仅收无 `/` 的 token（段落体地图卡如 frontend/test 系：
      `` `*.test.ts`（32 个）… `` 的 glob/stem 是登记面；而「共享夹具在
      `src/mocks/`」式跨目录引用不是，防幻影）。
    """
    reg = Registration()
    for line in section.splitlines():
        stripped = line.strip()
        if stripped.startswith("|"):
            tokens = _row_tokens(line)
        elif stripped.startswith("-"):
            tokens = _TOKEN_RE.findall(stripped)
        else:
            tokens = [t for t in _TOKEN_RE.findall(stripped) if "/" not in t]
        for tok in tokens:
            _classify_token(tok.strip(), reg)
    return reg


def _is_registered_file(reg: Registration, name: str) -> bool:
    if name in reg.files:
        return True
    if any(name.endswith(s) for s in reg.suffixes):
        return True
    if _file_stem(name) in reg.stems:
        return True
    return any(fnmatch.fnmatchcase(name, g) for g in reg.globs)


def _registration_covers(reg: Registration, sub: str) -> bool:
    """②覆盖判定：无卡目录 sub（相对最近祖先卡）是否被该卡登记覆盖。"""
    comps = [c for c in sub.split("/") if c]
    if not comps:
        return True
    for k in range(1, len(comps) + 1):
        if "/".join(comps[:k]) in reg.dirs:
            return True
    name = comps[-1]
    if sub in reg.files:
        return True
    if any(name.endswith(s) for s in reg.suffixes) or _file_stem(name) in reg.stems:
        return True
    return any(fnmatch.fnmatchcase(name, g) or fnmatch.fnmatchcase(sub, g) for g in reg.globs)


# ── ① + ④ 卡目录地图漂移与断链 ────────────────────────────────────────


def check_card_map(root: str, rel: str, text: str) -> list:
    findings: list = []
    card_dir = os.path.join(root, rel)
    section = extract_section(text, "目录地图")
    if section is None:  # 无目录地图节（根卡导航树/个别薄卡）跳过 ①
        return findings
    reg = parse_registration(section)
    actual_files, _actual_dirs = _split_entries(card_dir)
    for name in sorted(actual_files):
        if _is_boilerplate_file(name):
            continue
        if not _is_registered_file(reg, name):
            findings.append(Finding(
                "map_unregistered", "error", rel, _posix(os.path.join(rel, name)),
                "目录地图未登记的新文件（加入「## 目录地图」或确认豁免）",
            ))
    for f in sorted(reg.files):
        if not os.path.exists(os.path.join(card_dir, f)):
            findings.append(Finding(
                "map_missing_file", "error", rel, _posix(os.path.join(rel, f)),
                "已登记文件已消失（更新目录地图）",
            ))
    for d in sorted(reg.dirs):
        if not os.path.isdir(os.path.join(card_dir, d)):
            if os.path.isdir(os.path.join(root, d)):
                continue  # 仓库根锚注登记（如 `scripts/` (仓库根)），非卡目录相对项
            findings.append(Finding(
                "map_missing_dir", "error", rel, _posix(os.path.join(rel, d)),
                "已登记子目录已消失（更新目录地图）",
            ))
    return findings


def check_links(root: str, rel: str, text: str) -> list:
    findings: list = []
    card_dir = os.path.join(root, rel)
    for link in _LINK_RE.findall(text):
        if "://" in link or link.startswith(("#", "mailto:")):
            continue
        target = link.split("#", 1)[0]
        if not target:
            continue
        if target.startswith("/"):
            resolved = os.path.normpath(os.path.join(root, target.lstrip("/")))
        else:
            resolved = os.path.normpath(os.path.join(card_dir, target))
        if not os.path.exists(resolved):
            findings.append(Finding(
                "broken_link", "error", rel, _card_display(rel),
                f"相对链接目标不存在：{link}",
            ))
    return findings


# ── ② 缺卡目录 ────────────────────────────────────────────────────────


def collect_cards(root: str) -> dict:
    """{卡目录相对路径: 卡文本}；排除面与隐藏目录剪枝。"""
    cards: dict = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXEMPT_DIRS and not _is_hidden(d))
        if _CARD_NAME in filenames:
            rel = os.path.relpath(dirpath, root)
            cards[rel] = _read_text(os.path.join(dirpath, _CARD_NAME))
    return cards


def _has_code_file(dirpath: str, filenames: list) -> bool:
    for f in filenames:
        if _is_hidden(f) or _is_boilerplate_file(f):
            continue
        if os.path.splitext(f)[1] in CODE_FILE_EXTS:
            return True
    return False


def find_missing_card_dirs(root: str, cards: dict) -> list:
    """walk 全仓：无卡目录若直接含代码/配置/文档文件且未被上级卡登记/豁免 → 报缺卡。

    已登记目录的前缀覆盖其嵌套子目录（如 `datasets/` 覆盖 datasets/<名>）。
    """
    findings: list = []
    regs: dict = {}
    for rel, text in cards.items():
        section = extract_section(text, "目录地图")
        regs[rel] = parse_registration(section) if section is not None else Registration()
    card_stack: list = []  # [(depth, card_rel)] 最近祖先卡链
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXEMPT_DIRS and not _is_hidden(d))
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        while card_stack and card_stack[-1][0] >= depth:
            card_stack.pop()
        if rel in cards:
            card_stack.append((depth, rel))
            continue
        if rel == "." or not _has_code_file(dirpath, filenames):
            continue
        nearest = card_stack[-1][1] if card_stack else "."
        name = os.path.basename(rel) if rel != "." else rel
        if name in LEAF_HINTS:
            continue
        sub = os.path.relpath(rel, nearest) if nearest != "." else rel
        if _registration_covers(regs.get(nearest, Registration()), _posix(sub)):
            continue
        findings.append(Finding(
            "missing_card", "error", nearest, _posix(rel),
            "新目录直接含代码/配置/文档文件且无卡：按根卡铁律 8 建卡，"
            "或由上级卡目录地图登记/属豁免",
        ))
    return findings


def _missing_card_for_one(root: str, rel: str) -> list:
    """--dir 快查无卡目录：只判缺卡一类。沿祖先链惰性读卡（不 walk 全仓）。"""
    dirpath = os.path.join(root, rel)
    try:
        filenames = os.listdir(dirpath)
    except OSError:
        return []
    if not _has_code_file(dirpath, filenames):
        return []
    if os.path.basename(rel) in LEAF_HINTS:
        return []
    nearest = "."
    reg = Registration()
    found = False
    cur = os.path.dirname(rel)
    while True:
        card = os.path.join(root, cur, _CARD_NAME)
        if os.path.isfile(card):
            text = _read_text(card)
            section = extract_section(text, "目录地图")
            reg = parse_registration(section) if section is not None else Registration()
            nearest = cur
            found = True
            break
        if cur == ".":
            break
        cur = os.path.dirname(cur)
    if found:
        sub = os.path.relpath(rel, nearest) if nearest != "." else rel
        if _registration_covers(reg, _posix(sub)):
            return []
    return [Finding(
        "missing_card", "error", nearest, _posix(rel),
        "新目录直接含代码/配置/文档文件且无卡：按根卡铁律 8 建卡，"
        "或由上级卡目录地图登记/属豁免",
    )]


# ── ③ 体量红线 ────────────────────────────────────────────────────────


def _card_display(rel: str) -> str:
    """卡的展示路径：根卡不带 ./ 前缀。"""
    return _CARD_NAME if rel == "." else _posix(os.path.join(rel, _CARD_NAME))


def check_sizes(root: str, cards: dict) -> list:
    findings: list = []
    for rel in sorted(cards):
        path = os.path.join(root, rel, _CARD_NAME)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        display = _card_display(rel)
        if rel == ".":
            if size > LIMIT_ROOT_BYTES:
                findings.append(Finding(
                    "size_violation", "error", rel, display,
                    f"根卡体量 {size}B 超红线 {LIMIT_ROOT_BYTES}B",
                ))
            continue
        if size > LIMIT_SUB_BYTES:
            findings.append(Finding(
                "size_violation", "error", rel, display,
                f"子卡体量 {size}B 超红线 {LIMIT_SUB_BYTES}B",
            ))
        elif size > WARN_SUB_BYTES:
            findings.append(Finding(
                "size_warn", "warn", rel, display,
                f"子卡体量 {size}B 进入 warn 区间（{WARN_SUB_BYTES}~{LIMIT_SUB_BYTES}B），建议瘦身",
            ))
    return findings


# ── ⑤ 根卡导航一致性 ──────────────────────────────────────────────────


def check_root_nav(root: str, cards: dict) -> list:
    findings: list = []
    root_text = cards.get(".", "")
    nav: set = set()
    for tok in _TOKEN_RE.findall(root_text):
        t = tok.strip()
        if t.endswith(_CARD_NAME) and "/" in t and not t.startswith(("/", "~")):
            nav.add(os.path.normpath(t))
    actual = {os.path.normpath(os.path.join(rel, _CARD_NAME)) for rel in cards if rel != "."}
    for p in sorted(actual - nav):
        findings.append(Finding(
            "nav_missing", "error", ".", _posix(p), "实际存在此卡但根卡导航未登记",
        ))
    for p in sorted(nav - actual):
        findings.append(Finding(
            "nav_extra", "error", ".", _posix(p), "根卡导航登记了此卡但实际不存在",
        ))
    return findings


# ── 汇总入口 ──────────────────────────────────────────────────────────


def full_report(root: str) -> tuple:
    """全量检测：返回 (findings, 卡总数)。findings 按 (kind, path) 排序保证确定性。"""
    cards = collect_cards(root)
    findings: list = []
    for rel in sorted(cards):
        text = cards[rel]
        findings += check_card_map(root, rel, text)
        findings += check_links(root, rel, text)
    findings += find_missing_card_dirs(root, cards)
    findings += check_sizes(root, cards)
    findings += check_root_nav(root, cards)
    findings.sort(key=lambda f: (f.kind, f.path))
    return findings, len(cards)


def run_full(root: str) -> list:
    """全量检测（只取 findings；卡总数走 full_report）。"""
    return full_report(root)[0]


def run_dir(root: str, target: str) -> list:
    """--dir 快查：有卡目录查 ①③④，无卡目录只查 ②。

    只读目标卡一张（有卡分支）或沿祖先链读卡（无卡分支），绝不全仓 walk——
    本函数是 PostToolUse hook 的热路径，单次调用必须毫秒级。
    """
    rel = os.path.relpath(target, root)
    if rel == ".." or rel.startswith(".." + os.sep):
        return []
    rel = "." if rel == "." else _posix(os.path.normpath(rel)).replace("/", os.sep)
    card_path = os.path.join(target, _CARD_NAME)
    if os.path.isfile(card_path):
        text = _read_text(card_path)
        findings = check_card_map(root, rel, text) + check_links(root, rel, text)
        findings += check_sizes(root, {rel: text})
    else:
        findings = _missing_card_for_one(root, rel)
    findings.sort(key=lambda f: (f.kind, f.path))
    return findings


def _payload(mode: str, root: str, cards: int, findings: list) -> dict:
    errors = [f for f in findings if f.severity == "error"]
    return {
        "ok": not errors,
        "mode": mode,
        "root": root,
        "cards": cards,
        "counts": {"error": len(errors), "warn": len(findings) - len(errors)},
        "findings": [
            {"kind": f.kind, "severity": f.severity, "card": f.card,
             "path": f.path, "message": f.message}
            for f in findings
        ],
    }


def _print_human(mode: str, cards: int, findings: list) -> None:
    print(f"AGENTS.md 联邦漂移检测（{mode}）")
    for f in findings:
        print(f"[{f.severity}] {f.kind}  {f.path}")
        print(f"    （卡：{f.card}）{f.message}")
    errors = [f for f in findings if f.severity == "error"]
    warns = len(findings) - len(errors)
    if not errors:
        tail = f"（{warns} 条提醒）" if warns else ""
        print(f"汇总：{cards} 卡 0 漂移{tail}")
    else:
        print(f"汇总：{cards} 卡 / {len(errors)} 错误 / {warns} 警告 → 有漂移（运行 make agents-drift 看明细）")


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_agents_md_drift.py",
        description="AGENTS.md 联邦漂移检测（只读；退出码 0=干净 1=有漂移 2=用法错误）",
    )
    parser.add_argument("--full", action="store_true", help="全量检测")
    parser.add_argument("--dir", metavar="PATH", help="快查单目录（有卡查地图，无卡查缺卡）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（供 hook 解析）")
    parser.add_argument("--root", default=".", help="联邦根目录（默认 cwd，测试/hook 注入用）")
    args = parser.parse_args(argv)
    if bool(args.full) == (args.dir is not None):
        parser.error("--full 与 --dir <path> 恰好给一个")
        return 2
    root = os.path.realpath(os.path.abspath(args.root))
    if not os.path.isfile(os.path.join(root, _CARD_NAME)):
        print(f"联邦根定位失败：{root} 下无 {_CARD_NAME}", file=sys.stderr)
        return 2
    if args.full:
        findings, cards = full_report(root)
        if args.json:
            print(json.dumps(_payload("--full", root, cards, findings), ensure_ascii=False, indent=2))
        else:
            _print_human("--full", cards, findings)
    else:
        target = os.path.realpath(os.path.abspath(args.dir or "."))
        findings = run_dir(root, target)
        cards = 1 if os.path.isfile(os.path.join(target, _CARD_NAME)) else 0
        if args.json:
            print(json.dumps(_payload("--dir", root, cards, findings), ensure_ascii=False, indent=2))
        else:
            _print_human("--dir", cards, findings)
    return 1 if any(f.severity == "error" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())

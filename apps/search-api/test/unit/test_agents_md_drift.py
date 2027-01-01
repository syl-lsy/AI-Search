"""unit：scripts/check_agents_md_drift.py 的 AGENTS.md 联邦漂移检测（纯函数面，零网络零真仓）。

- 目录地图 token 解析：表格/子弹/占位符转 glob/裸 stem+共享后缀/数字缩写目录/路径 token；
- 五类检测红绿：①未登记新文件与已登记消失 ②缺卡目录（豁免/父卡登记/非代码放行）
  ③体量红线（根 12288/子 6144 错误，子 3072~6144 仅 warn）④相对断链 ⑤根卡导航一致性；
- --dir 快查（有卡目录 / 无卡目录只报缺卡）与 --json 输出形态；
- fixture 目录树全部在 pytest tmp_path 构建，不触碰真实仓库卡片。
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT_PATH = _REPO / "scripts" / "check_agents_md_drift.py"


@pytest.fixture(scope="module")
def drift():
    if not _SCRIPT_PATH.exists():  # TDD 红：实现落地前显式失败并给出路径
        pytest.fail(f"被测脚本缺失：{_SCRIPT_PATH}")
    spec = importlib.util.spec_from_file_location("check_agents_md_drift_unit", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # 含 @dataclass 的模块必须先注册 sys.modules 再 exec
    spec.loader.exec_module(module)
    return module


# ── fixture 树构建辅助 ────────────────────────────────────────────────


def _write(root: Path, rel: str, content: str = "x\n") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def _root_card(nav_entries: "list[str] | None" = None) -> str:
    lines = ["# AGENTS.md — 测试联邦根（全局铁律与卡片导航）", ""]
    if nav_entries:
        lines.append("## AGENTS.md 卡片导航")
        lines.append("")
        lines += [f"- `{p}` — 示例卡" for p in nav_entries]
    return "\n".join(lines) + "\n"


def _card(map_md: "str | None" = None, body: str = "一句话职责。\n") -> str:
    out = ["# 测试卡", "", body]
    if map_md is not None:
        out += ["## 目录地图", "", map_md, ""]
    out += ["## 硬规则", "", "1. 规则。", ""]
    return "\n".join(out)


# 与 tree 夹具一致的完整地图：覆盖 pkg 卡登记（alpha.py + beta/）
_MAP_MD = "| `alpha.py` | 模块 |\n| `beta/` | 子目录 |"


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    """最小联邦树：根卡 + 一张有地图的卡 pkg/。"""
    _write(tmp_path, "AGENTS.md", _root_card(["pkg/AGENTS.md"]))
    _write(tmp_path, "pkg/AGENTS.md", _card("| `alpha.py` | 模块 |\n| `beta/` | 子目录 |"))
    _write(tmp_path, "pkg/alpha.py")
    _write(tmp_path, "pkg/beta/inner.py")
    return tmp_path


# ── token 解析 ────────────────────────────────────────────────────────


def test_parse_registration_table_tokens(drift):
    reg = drift.parse_registration(
        "| 文件/子目录 | 职责 |\n|---|---|\n| `v1/` | 路由 |\n| `webhooks.py` | 端点 |"
    )
    assert reg.dirs == {"v1"}
    assert "webhooks.py" in reg.files


def test_parse_registration_three_column_table(drift):
    """三列表格（分类在第一列）也要把文件列的 token 收进来。"""
    reg = drift.parse_registration(
        "| 分类 | 文件 | 职责 |\n|---|---|---|\n| Nacos 发布族 | `nacos_init.py` | 初值 |"
    )
    assert "nacos_init.py" in reg.files


def test_parse_registration_placeholder_becomes_glob(drift):
    reg = drift.parse_registration("- `{主题}-research-{日期}.md` — 调研报告")
    assert "*-research-*.md" in reg.globs


def test_parse_registration_globs(drift):
    reg = drift.parse_registration("| `probe_*.py`（12 个） | 探针 |")
    assert "probe_*.py" in reg.globs


def test_parse_registration_stems_and_suffix(drift):
    """裸 stem + 独立后缀 token（设计稿卡的 `01-home` `.html` 写法）。"""
    reg = drift.parse_registration("- `01-home` / `02-answer` `.html` — 设计稿")
    assert {"01-home", "02-answer"} <= reg.stems
    assert ".html" in reg.suffixes


def test_parse_registration_numeric_shorthand_dirs(drift):
    reg = drift.parse_registration("- `e2e-batch6/7/8/` — 截图归档")
    assert {"e2e-batch6", "e2e-batch7", "e2e-batch8"} <= reg.dirs


def test_parse_registration_path_token_registers_intermediate_dir(drift):
    reg = drift.parse_registration("| `helpers/mockEventSource.ts` | 替身 |")
    assert "helpers/mockEventSource.ts" in reg.files
    assert "helpers" in reg.dirs


def test_parse_registration_ignores_noise_tokens(drift):
    reg = drift.parse_registration(
        "- `make test-unit`、`NACOS_INIT_FORCE=1`、`--mode audit`、`AGENTS.md`、"
        "`/tmp/abs.lock` — 噪音 token"
    )
    assert not reg.files
    assert not reg.dirs
    assert not reg.globs
    assert not reg.stems


def test_parse_registration_hyphen_extension_file(drift):
    """`Dockerfile.python-node`（连字符扩展名）必须按字面文件登记。"""
    reg = drift.parse_registration("| `Dockerfile.python-node` | 基线镜像 |")
    assert "Dockerfile.python-node" in reg.files


def test_parse_registration_rejects_version_and_template_tokens(drift):
    reg = drift.parse_registration(
        "- `1.1`、`8.4.1`、`<rev>_<slug>.py`、`opensandbox-python-node:1.0` — 版本/模板噪音"
    )
    assert not reg.files
    assert not reg.dirs
    assert not reg.globs
    assert not reg.stems


def test_parse_registration_multidot_suffix(drift):
    """`.spec.ts` 这类多段共享后缀进 suffixes，不落成幻影文件。"""
    reg = drift.parse_registration("- 10 个 `.spec.ts` 与 32 个 `.test.ts`")
    assert ".spec.ts" in reg.suffixes and ".test.ts" in reg.suffixes
    assert not reg.files


def test_table_row_ignores_description_column(drift):
    """职责列里的代码标识符/跨目录引用不参与登记（幻影治理核心）。"""
    section = (
        "| 文件/子目录 | 职责 |\n"
        "|---|---|\n"
        "| `alpha.py` | 锁（flock `/tmp/x.lock`，读 `.env.test`，见 `os.replace`、`self.db`） |\n"
        "| `beta/` | 委托 `app.cli`、契约 `../docs/x.md`、示例 `helpers/mock.ts` |"
    )
    reg = drift.parse_registration(section)
    assert reg.files == {"alpha.py"}
    assert reg.dirs == {"beta"}


def test_three_column_row_falls_back_to_second_cell(drift):
    section = (
        "| 分类 | 文件 | 职责 |\n"
        "|---|---|---|\n"
        "| Nacos 发布族 | `nacos_init.py` | 初值发布（`os.replace` 合并） |\n"
        "| | `run.py` | 薄入口委托 `app.cli` |"
    )
    reg = drift.parse_registration(section)
    assert reg.files == {"nacos_init.py", "run.py"}


def test_plain_paragraph_in_map_section_ignored(drift):
    """目录地图节内的非表格非 bullet 散段（如「共享夹具在 `src/mocks/`」）不参与登记。"""
    section = "| `alpha.py` | 模块 |\n\n共享夹具在 `src/mocks/`（信封形态）。"
    reg = drift.parse_registration(section)
    assert reg.files == {"alpha.py"}
    assert not reg.dirs


def test_paragraph_map_registers_glob_and_stems(drift):
    """段落体地图（frontend/test 系卡形态）：`*.test.ts` glob 与裸 stem 是登记面。"""
    reg = drift.parse_registration(
        "`*.test.ts`（32 个）：`client`/`turn-store` 等，按被测模块命名。"
    )
    assert "*.test.ts" in reg.globs
    assert {"client", "turn-store"} <= reg.stems


def test_paragraph_map_rejects_path_tokens(drift):
    """段落体里的路径 token（`src/mocks/`）不是登记面，防止跨目录幻影。"""
    reg = drift.parse_registration("共享夹具在 `src/mocks/`（envelope/SSE 序列等信封形态）。")
    assert not reg.dirs
    assert not reg.files
    assert not reg.globs


def test_repo_root_anchored_dir_not_missing(drift, tree: Path):
    """卡内登记 `scripts/`（仓库根锚注）且仓库根存在该目录 → 不报已消失。"""
    _write(tree, "scripts/tool.py")
    _write(tree, "pkg/AGENTS.md", _card(_MAP_MD + "\n| `scripts/` (仓库根) | 运维脚本 |"))
    findings = [f for f in drift.run_full(tree) if f.kind == "map_missing_dir"]
    assert findings == []


# ── ① 目录地图漂移 ────────────────────────────────────────────────────


def test_map_unregistered_new_file_detected(drift, tree: Path):
    _write(tree, "pkg/newfile.py")
    findings = drift.run_full(tree)
    kinds = {(f.kind, f.path) for f in findings}
    assert ("map_unregistered", "pkg/newfile.py") in kinds


def test_map_missing_registered_file_detected(drift, tree: Path):
    (tree / "pkg" / "alpha.py").unlink()
    findings = drift.run_full(tree)
    kinds = {(f.kind, f.path) for f in findings}
    assert ("map_missing_file", "pkg/alpha.py") in kinds


def test_map_missing_registered_dir_detected(drift, tree: Path):
    import shutil

    shutil.rmtree(tree / "pkg" / "beta")
    findings = drift.run_full(tree)
    kinds = {(f.kind, f.path) for f in findings}
    assert ("map_missing_dir", "pkg/beta") in kinds


def test_boilerplate_files_not_reported(drift, tree: Path):
    """__init__.py / .lock / 隐藏文件是样板面，不参与未登记判定。"""
    _write(tree, "pkg/__init__.py")
    _write(tree, "pkg/pkg.lock")
    _write(tree, "pkg/.hidden.py")
    assert drift.run_full(tree) == []


# ── ② 缺卡目录 ────────────────────────────────────────────────────────


def test_missing_card_dir_detected(drift, tree: Path):
    _write(tree, "loose_dir/x.py")
    findings = drift.run_full(tree)
    kinds = {(f.kind, f.path) for f in findings}
    assert ("missing_card", "loose_dir") in kinds


def test_exempt_leaf_dir_not_reported(drift, tree: Path):
    _write(tree, "fixtures/baseline.json")
    assert drift.run_full(tree) == []


def test_parent_registration_covers_nested_dir(drift, tree: Path):
    _write(tree, "pkg/beta/deeper.py")
    findings = [f for f in drift.run_full(tree) if f.kind == "missing_card"]
    assert findings == []


def test_non_code_dir_not_reported(drift, tree: Path):
    _write(tree, "evidence/run.log")
    _write(tree, "evidence/shot.png")
    _write(tree, "evidence/payload.txt")
    assert drift.run_full(tree) == []


def test_excluded_dirs_pruned(drift, tree: Path):
    _write(tree, "logs/app.py")
    _write(tree, "node_modules/pkg/index.js")
    _write(tree, ".venv/lib/x.py")
    assert drift.run_full(tree) == []


# ── ③ 体量红线 ────────────────────────────────────────────────────────


def test_size_root_over_limit(drift, tree: Path):
    _write(tree, "AGENTS.md", _root_card(["pkg/AGENTS.md"]) + "#" * drift.LIMIT_ROOT_BYTES)
    findings = drift.run_full(tree)
    assert any(f.kind == "size_violation" and f.path == "AGENTS.md" for f in findings)


def test_size_sub_warn_zone_is_warn_only(drift, tree: Path):
    _write(tree, "pkg/AGENTS.md", _card(_MAP_MD) + "#" * 4000)
    findings = drift.run_full(tree)
    warns = [f for f in findings if f.kind == "size_warn"]
    assert len(warns) == 1 and warns[0].severity == "warn"


def test_size_sub_over_limit_is_error(drift, tree: Path):
    _write(tree, "pkg/AGENTS.md", _card(_MAP_MD) + "#" * 7000)
    findings = drift.run_full(tree)
    assert any(f.kind == "size_violation" and f.path == "pkg/AGENTS.md" for f in findings)


def test_warn_only_findings_exit_zero(drift, tree: Path, capsys):
    _write(tree, "pkg/AGENTS.md", _card(_MAP_MD) + "#" * 4000)
    assert drift.main(["--full", "--root", str(tree)]) == 0
    assert "0 漂移" in capsys.readouterr().out


# ── ④ 断链 ────────────────────────────────────────────────────────────


def test_broken_relative_link_detected(drift, tree: Path):
    _write(tree, "pkg/AGENTS.md", _card(_MAP_MD) + "参考 [缺失](./nope.md)。\n")
    findings = drift.run_full(tree)
    assert any(f.kind == "broken_link" for f in findings)


def test_remote_and_anchor_links_ignored(drift, tree: Path):
    _write(
        tree,
        "pkg/AGENTS.md",
        _card(_MAP_MD) + "[远程](https://a.b/c)｜[锚](#sec)｜[本地](alpha.py)。\n",
    )
    assert drift.run_full(tree) == []


# ── ⑤ 根卡导航一致性 ──────────────────────────────────────────────────


def test_root_nav_extra_and_missing(drift, tree: Path):
    _write(tree, "orphan/AGENTS.md", _card())  # 有卡未导航
    _write(tree, "AGENTS.md", _root_card(["pkg/AGENTS.md", "ghost/AGENTS.md"]))  # 导航幽灵卡
    findings = drift.run_full(tree)
    kinds = {(f.kind, f.path) for f in findings}
    assert ("nav_missing", "orphan/AGENTS.md") in kinds
    assert ("nav_extra", "ghost/AGENTS.md") in kinds


# ── --dir 快查与 --json ───────────────────────────────────────────────


def test_run_dir_on_carded_dir(drift, tree: Path):
    _write(tree, "pkg/newfile.py")
    findings = drift.run_dir(tree, tree / "pkg")
    assert any(f.kind == "map_unregistered" and f.path == "pkg/newfile.py" for f in findings)


def test_run_dir_on_cardless_dir_reports_missing_card_only(drift, tree: Path):
    _write(tree, "loose_dir/x.py")
    findings = drift.run_dir(tree, tree / "loose_dir")
    assert [f.kind for f in findings] == ["missing_card"]


def test_run_dir_clean_carded_dir_empty(drift, tree: Path):
    assert drift.run_dir(tree, tree / "pkg") == []


def test_run_dir_reads_bounded_cards_not_whole_repo(drift, tmp_path: Path, monkeypatch):
    """--dir 快查不得全仓 walk 读卡：有卡分支只读目标卡 1 张，无卡分支只读祖先链。

    树里埋 30 张无关卡；对目标目录 run_dir 的读卡次数必须有界（≤6）。
    """
    nav = [f"pad{i}/AGENTS.md" for i in range(30)] + ["pkg/AGENTS.md"]
    _write(tmp_path, "AGENTS.md", _root_card(nav))
    for i in range(30):
        _write(tmp_path, f"pad{i}/AGENTS.md", _card("| `m.py` | 模块 |"))
        _write(tmp_path, f"pad{i}/m.py")
    _write(tmp_path, "pkg/AGENTS.md", _card(_MAP_MD))
    _write(tmp_path, "pkg/alpha.py")
    _write(tmp_path, "pkg/beta/inner.py")

    calls: "list[str]" = []
    real_read = drift._read_text

    def counting_read(path):
        calls.append(str(path))
        return real_read(path)

    monkeypatch.setattr(drift, "_read_text", counting_read)

    # 有卡分支：只读目标卡 1 张
    assert drift.run_dir(tmp_path, tmp_path / "pkg") == []
    assert len(calls) == 1, f"有卡分支读卡数={len(calls)}（应恰为 1）"

    # 无卡分支：只沿祖先链读（深度 3 → ≤4 张，远小于全仓 32 张）
    _write(tmp_path, "deep1/deep2/deep3/x.py")
    calls.clear()
    findings = drift.run_dir(tmp_path, tmp_path / "deep1" / "deep2" / "deep3")
    assert [f.kind for f in findings] == ["missing_card"]
    assert 1 <= len(calls) <= 6, f"无卡分支读卡数={len(calls)}（应沿祖先链有界）"


def test_main_exit_codes(drift, tree: Path, capsys):
    assert drift.main(["--full", "--root", str(tree)]) == 0
    _write(tree, "pkg/drift.py")
    assert drift.main(["--full", "--root", str(tree)]) == 1
    assert drift.main(["--dir", str(tree / "pkg"), "--root", str(tree)]) == 1


def test_main_normalizes_symlinked_dir_path(drift, tree: Path, capsys):
    """macOS /tmp→/private/tmp 前缀失配回归：--dir 走软链前缀也要报出漂移。"""
    _write(tree, "pkg/drift.py")
    link = tree / "link-to-pkg"
    link.symlink_to(tree / "pkg", target_is_directory=True)
    assert drift.main(["--dir", str(link), "--root", str(tree)]) == 1
    assert drift.main(["--dir", str(link), "--root", str(tree)]) == 1
    capsys.readouterr()  # 冲掉前两次 human 输出，缓冲只留本次 JSON
    assert drift.main(["--dir", str(link), "--json", "--root", str(tree)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["error"] == 1


def test_json_payload_shape(drift, tree: Path, capsys):
    _write(tree, "pkg/drift.py")
    code = drift.main(["--full", "--json", "--root", str(tree)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["ok"] is False
    assert payload["cards"] >= 2
    assert payload["counts"]["error"] >= 1
    item = payload["findings"][0]
    assert {"kind", "severity", "card", "path", "message"} <= set(item)


def test_detector_readonly(drift, tree: Path):
    """检测器只读：跑完前后整棵树文件名清单不变。"""
    before = sorted(str(p.relative_to(tree)) for p in tree.rglob("*"))
    drift.run_full(tree)
    after = sorted(str(p.relative_to(tree)) for p in tree.rglob("*"))
    assert before == after


def test_script_is_stdlib_only(drift):
    """脚本的 import 面必须是纯 stdlib（hook 以裸 python3 运行，无三方依赖）。"""
    source = _SCRIPT_PATH.read_text(encoding="utf-8")
    banned = ("import pytest", "import requests", "from dotenv", "import yaml")
    assert not any(b in source for b in banned)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))

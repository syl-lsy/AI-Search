"""unit：scripts/hotswap_spec_memory.py 的差异白名单/合并/幂等/DRY_RUN/凭据门（零网络零凭据）。

- 键值单一事实源=动态读取 defaults.py（不复制键值）；
- 差异键白名单恰为 memory.profile_max_tokens / memory.inventory（含子键），白名单外中止；
- inventory 子节合并保留运行态已有键（幂等，不回冲手动热更值）；
- 默认 DRY_RUN（不发布），--apply 才发布；
- 回读不一致 → 退出码 1；
- 缺管理员凭据 → fail-fast 零网络。
"""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

from app.config_center.defaults import SPEC_CONFIG

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT_PATH = _REPO / "scripts" / "hotswap_spec_memory.py"


@pytest.fixture(scope="module")
def hotswap():
    spec = importlib.util.spec_from_file_location("hotswap_spec_memory_unit", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _serialized(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _old_runtime_spec() -> dict:
    """修复前运行态：profile_max_tokens=300、无 inventory 子节 + 运行态手动键。"""
    current = copy.deepcopy(SPEC_CONFIG)
    current["memory"]["profile_max_tokens"] = 300
    current["memory"].pop("inventory", None)
    current["fast"]["turn_timeout_s"] = 180  # 模拟运行态手动热更键（须逐字节保留）
    return current


@pytest.fixture
def runtime_env(hotswap, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("NACOS_INIT_USER", "unit-admin")
    monkeypatch.setenv("NACOS_INIT_PASS", "unit-pass")
    monkeypatch.setattr(hotswap, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(hotswap, "BACKUP_PATH", tmp_path / "backup-spec-memory.json")
    monkeypatch.setattr(hotswap.ni, "login", lambda user, password: "unit-token")

    state: dict = {"current": _serialized(_old_runtime_spec())}
    publish_calls: list[dict] = []
    readback_override: dict = {"enabled": False}

    def fake_fetch(token: str, data_id: str):
        return state["current"], 200

    def fake_publish(token: str, data_id: str, payload: dict):
        publish_calls.append({"data_id": data_id, "payload": payload})
        if not readback_override["enabled"]:
            state["current"] = _serialized(payload)
        return True, 200

    monkeypatch.setattr(hotswap.ni, "fetch_current", fake_fetch)
    monkeypatch.setattr(hotswap.ni, "publish", fake_publish)

    def set_current(payload: dict) -> None:
        state["current"] = _serialized(payload)

    yield {
        "state": state,
        "publish_calls": publish_calls,
        "set_current": set_current,
        "readback_override": readback_override,
    }


def test_default_is_dry_run_no_publish(hotswap, runtime_env) -> None:
    rc = hotswap.main([])
    assert rc == 0
    assert runtime_env["publish_calls"] == []
    saved = json.loads(hotswap.BACKUP_PATH.read_text(encoding="utf-8"))
    assert saved["memory"]["profile_max_tokens"] == 300  # 备份=运行态原样


def test_apply_merges_target_keys_and_preserves_runtime(hotswap, runtime_env) -> None:
    rc = hotswap.main(["--apply"])
    assert rc == 0
    assert len(runtime_env["publish_calls"]) == 1
    published = runtime_env["publish_calls"][0]["payload"]
    seed_memory = SPEC_CONFIG["memory"]
    assert published["memory"]["profile_max_tokens"] == seed_memory["profile_max_tokens"]
    assert published["memory"]["inventory"] == seed_memory["inventory"]
    assert published["memory"]["inventory"]["enabled"] is False  # U2 先落键不翻闸
    assert published["fast"]["turn_timeout_s"] == 180  # 运行态手动键保留
    assert published["memory"]["short_term"] == SPEC_CONFIG["memory"]["short_term"]


def test_merge_preserves_existing_runtime_inventory_keys(hotswap, runtime_env) -> None:
    current = _old_runtime_spec()
    current["memory"]["inventory"] = {"enabled": True, "keywords": ["自定义词"]}
    runtime_env["set_current"](current)
    rc = hotswap.main(["--apply"])
    assert rc == 0
    published = runtime_env["publish_calls"][0]["payload"]
    inv = published["memory"]["inventory"]
    assert inv["enabled"] is True  # 不回冲运行态翻闸值
    assert inv["keywords"] == ["自定义词"]  # 运行态调词保留
    assert inv["max_tokens"] == SPEC_CONFIG["memory"]["inventory"]["max_tokens"]  # 缺键补种子


def test_idempotent_when_already_aligned(hotswap, runtime_env) -> None:
    current = copy.deepcopy(SPEC_CONFIG)
    runtime_env["set_current"](current)
    rc = hotswap.main(["--apply"])
    assert rc == 0
    assert runtime_env["publish_calls"] == []


def test_out_of_whitelist_diff_aborts(hotswap, runtime_env) -> None:
    """白名单外差异（模拟合并逻辑 bug）→ 中止不发布。"""
    runtime_env["set_current"](_old_runtime_spec())
    # 篡改 _build_target 使其意外改动 fast 节 → 白名单预检拦截
    original = hotswap._build_target

    def _buggy(current, seed_profile, seed_inventory, **kwargs):
        target, err = original(current, seed_profile, seed_inventory, **kwargs)
        if target is not None:
            target["fast"]["turn_timeout_s"] = 999
        return target, err

    hotswap._build_target = _buggy
    try:
        rc = hotswap.main(["--apply"])
    finally:
        hotswap._build_target = original
    assert rc == 1
    assert runtime_env["publish_calls"] == []


def test_readback_mismatch_returns_nonzero(hotswap, runtime_env) -> None:
    """发布后回读仍为旧内容 → 退避后判失败（退出码 1）；用零退避加速测试。"""
    hotswap_backoffs = hotswap.READBACK_BACKOFFS_S
    hotswap.READBACK_BACKOFFS_S = (0.0, 0.0)
    runtime_env["readback_override"]["enabled"] = True  # publish 不改当前态
    try:
        rc = hotswap.main(["--apply"])
    finally:
        hotswap.READBACK_BACKOFFS_S = hotswap_backoffs
    assert rc == 1
    assert len(runtime_env["publish_calls"]) == 1


def test_missing_credentials_fail_fast(hotswap, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NACOS_INIT_USER", raising=False)
    monkeypatch.delenv("NACOS_INIT_PASS", raising=False)
    called = {"login": 0}
    monkeypatch.setattr(hotswap.ni, "login", lambda *a: called.__setitem__("login", 1))
    rc = hotswap.main([])
    assert rc == 1
    assert called["login"] == 0


def test_set_inventory_enabled_true_flips_and_publishes(hotswap, runtime_env) -> None:
    """U3 翻闸：--set-inventory-enabled true 与合并同路径发布。"""
    runtime_env["set_current"](_old_runtime_spec())
    rc = hotswap.main(["--set-inventory-enabled", "true", "--apply"])
    assert rc == 0
    assert len(runtime_env["publish_calls"]) == 1
    published = runtime_env["publish_calls"][0]["payload"]
    assert published["memory"]["inventory"]["enabled"] is True
    assert published["memory"]["profile_max_tokens"] == 800
    assert published["fast"]["turn_timeout_s"] == 180  # 运行态手动键保留


def test_set_inventory_enabled_false_rolls_back(hotswap, runtime_env) -> None:
    """回退门：--set-inventory-enabled false 单键翻回关闭（其余键零变更）。"""
    current = copy.deepcopy(SPEC_CONFIG)
    current["memory"]["inventory"]["enabled"] = True
    runtime_env["set_current"](current)
    rc = hotswap.main(["--set-inventory-enabled", "false", "--apply"])
    assert rc == 0
    published = runtime_env["publish_calls"][0]["payload"]
    assert published["memory"]["inventory"]["enabled"] is False
    assert (
        published["memory"]["inventory"]["keywords"]
        == current["memory"]["inventory"]["keywords"]
    )


def test_profile_manual_value_preserved_and_summarized(
    hotswap, runtime_env, capsys: pytest.CaptureFixture[str]
) -> None:
    """运行态 profile_max_tokens 已是手动值（非旧种子 300）→ 保留并在摘要明示。"""
    current = _old_runtime_spec()
    current["memory"]["profile_max_tokens"] = 500  # 运行态手动值
    runtime_env["set_current"](current)
    rc = hotswap.main(["--apply"])
    assert rc == 0
    published = runtime_env["publish_calls"][0]["payload"]
    assert published["memory"]["profile_max_tokens"] == 500  # 不静默抬升
    assert published["memory"]["inventory"] == SPEC_CONFIG["memory"]["inventory"]
    out = capsys.readouterr().out
    assert "保留 memory.profile_max_tokens 运行态手动值 500" in out

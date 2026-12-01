"""unit 层：评测 CLI 收口/汇总语义（评审修复轮 1 P1-2——experiment 收口防
eval_runs 永停 running、report A33 载体、降级子命令如实标注；monkeypatch 镜像函数
零真库）。"""

import json

import pytest

from app.benchmarks import cli, mirror as mirror_module


class _FakeSession:
    async def close(self) -> None:
        pass


def _patch_session_factory(monkeypatch):
    session = _FakeSession()
    monkeypatch.setattr(
        "app.db.session.get_session_factory", lambda: lambda: session
    )
    return session


def test_experiment_closes_running_row(monkeypatch, capsys):
    """experiment 收口语义：running 行置 failed（降级 reason 落 usage.error）。"""
    _patch_session_factory(monkeypatch)
    recorded: list[tuple[str, str]] = []

    async def fake_mark(session, run_id: str, reason: str) -> bool:
        recorded.append((run_id, reason))
        return True

    monkeypatch.setattr(mirror_module, "mark_run_failed", fake_mark)
    exit_code = cli.main(
        ["experiment", "--run-id", "run-1", "--benchmark", "kb_golden", "--dataset", "ds"]
    )
    assert exit_code == 0
    assert recorded == [("run-1", cli._EXPERIMENT_DOWNGRADE_REASON)]
    out = capsys.readouterr().out
    assert "收口完成" in out and "run-1" in out


def test_experiment_idempotent_skip_non_running(monkeypatch, capsys):
    """非 running 态 → 幂等跳过（exit 0 非错误；stderr 提示）。"""
    _patch_session_factory(monkeypatch)

    async def fake_mark(session, run_id: str, reason: str) -> bool:
        return False

    monkeypatch.setattr(mirror_module, "mark_run_failed", fake_mark)
    exit_code = cli.main(["experiment", "--run-id", "run-2"])
    assert exit_code == 0
    assert "跳过" in capsys.readouterr().err


def test_report_outputs_a33_carrier_json(monkeypatch, capsys):
    """report 最小面：runs 汇总 + 单维度计数、无 total 字段（A33 载体锁死）。"""
    _patch_session_factory(monkeypatch)

    class _Run:
        id = "r-1"
        benchmark = "kb_golden"
        mode = "fast"
        status = "completed"
        item_total = 2
        item_passed = 2
        score = 1.0

    class _Item:
        eval_run_id = "r-1"
        meta = {"dimension": "main"}
        passed = True

    async def fake_recent(session, limit: int = 50):
        return [_Run()]

    async def fake_items(session):
        return [_Item()]

    monkeypatch.setattr(mirror_module, "load_recent_runs", fake_recent)
    monkeypatch.setattr(mirror_module, "load_all_items", fake_items)
    exit_code = cli.main(["report", "--limit", "10"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["runs"][0]["benchmark"] == "kb_golden"
    assert payload["runs"][0]["dimensions"]["main"] == {"passed": 1, "failed": 0}

    def _no_total_key(node) -> None:  # A33：任何层级无独立 total 键（item_total 等契约字段除外——键名精确匹配）
        if isinstance(node, dict):
            assert "total" not in node
            for value in node.values():
                _no_total_key(value)
        elif isinstance(node, list):
            for value in node:
                _no_total_key(value)

    _no_total_key(payload)


def test_deferred_subcommands_exit_two(monkeypatch, capsys):
    for name in ("sync", "run", "contam", "judge-probe", "probes"):
        exit_code = cli.main([name])
        assert exit_code == 2, f"{name} 未实装子命令应如实退出 2"
        assert "降级标注" in capsys.readouterr().out


def test_subcommand_status_labels_ready():
    assert cli._SUBCOMMAND_STATUS["report"] == "ready"
    assert cli._SUBCOMMAND_STATUS["experiment"] == "ready:downgraded"

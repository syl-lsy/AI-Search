"""unit 层：评测实验子进程真实 spawn 路径（评审修复轮 1 P1-4）。

- 真实路径冒烟：spawn_experiment 在事件循环内直接调用（webhooks 端点形态）——
  不得抛 RuntimeError（旧实现 asyncio.run 嵌套在 running loop 内必炸，
  发生在 running 行已 commit 之后 → 500 + 孤儿 running 行锁死通道）；
- argv 形状（D3 逐字命令面）。
"""

import asyncio
import sys

from app.benchmarks.experiment_runner import (
    REPO_ROOT,
    _experiment_argv,
    spawn_experiment,
)


def test_experiment_argv_matches_d3_contract():
    """D3 钉字命令面逐字：[sys.executable, "-m", "app.benchmarks.cli",
    "experiment", --run-id, …]。"""
    argv = _experiment_argv("run-1", "kb_golden", "ds-1")
    assert argv[:4] == [sys.executable, "-m", "app.benchmarks.cli", "experiment"]
    assert argv[4:6] == ["--run-id", "run-1"]
    assert argv[6:8] == ["--benchmark", "kb_golden"]
    assert argv[8:10] == ["--dataset", "ds-1"]


def test_spawn_experiment_inside_running_loop_no_runtime_error():
    """真实路径冒烟（非 monkeypatch）：事件循环内 await spawn——asyncio.run 嵌套
    旧形态在此必抛 RuntimeError('asyncio.run() cannot be called from a running
    event loop')；新形态 asyncio.create_subprocess_exec 直投零异常。"""
    import time

    async def _scenario() -> None:
        # 端点同款形态：在 running loop 内直接 await spawn
        await spawn_experiment(f"smoke-{int(time.time())}", "smoke-bench", "smoke-ds")

    asyncio.run(_scenario())  # 不抛即过（子进程创建成功，不等退出）


def test_repo_root_is_repo_root():
    assert (REPO_ROOT / "Makefile").is_file(), "REPO_ROOT 应为仓库根（D3 cwd 钉字）"

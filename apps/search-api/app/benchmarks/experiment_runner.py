"""评测实验子进程 runner（D3：webhooks experiments 端点的子进程承载）。

argv = [sys.executable, "-m", "app.benchmarks.cli", "experiment", --run-id, ...]，
cwd=仓库根（D3 钉字）；fire-and-forget（端点 202 即返，实验结果经 eval_runs 行由
管线填充）。**async 直投形态**（评审修复轮 1 P1-4：端点在 running loop 内调用，
旧 `asyncio.run()` 嵌套形态必抛 RuntimeError——发生在 running 行已 commit 之后
→ 500 + 孤儿 running 行锁死通道；新形态 `asyncio.create_subprocess_exec` 在
端点事件循环内直投，冒烟测试 test_experiment_runner 锁死）。

测试缝：integration monkeypatch `spawn_experiment` 本身（协程替换）。
"""

import asyncio
import sys
from pathlib import Path

#: 仓库根（apps/search-api/app/benchmarks 上溯四级——冒烟测试
#  test_repo_root_is_repo_root 锁定 D3 cwd 钉字面）
REPO_ROOT = Path(__file__).resolve().parents[4]


def _experiment_argv(run_id: str, benchmark: str, dataset: str) -> list[str]:
    """子进程 argv 组装（参数列表形态，D3 钉字命令面）。"""
    return [
        sys.executable,
        "-m",
        "app.benchmarks.cli",
        "experiment",
        "--run-id",
        run_id,
        "--benchmark",
        benchmark,
        "--dataset",
        dataset,
    ]


async def spawn_experiment(run_id: str, benchmark: str, dataset: str) -> None:
    """起评测子进程（async 直投：端点事件循环内 create_subprocess_exec，
    fire-and-forget 不等待退出；失败向上抛——端点回滚置 failed）。"""
    await asyncio.create_subprocess_exec(
        *_experiment_argv(run_id, benchmark, dataset),
        cwd=str(REPO_ROOT),
    )

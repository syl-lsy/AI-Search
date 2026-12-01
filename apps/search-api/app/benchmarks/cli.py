"""评测 CLI 入口（D1：sync/run/report/contam/judge-probe/probes/experiment 子命令）。

**评审修复轮 1 P1-2 落地面**：
- `experiment`：**收口语义**（webhook 通道降级=记录留档，规格默认采纳项 3）——
  前置验证四项未验证按规格降级；子进程当前唯一动作=把 --run-id 指向的 running
  行置 failed 收口（防 eval_runs 永停 running 锁死幂等/冲突裁决），实验执行体
  live 归探针员段，实装后本注摘牌；
- `report`：**最小可执行面**（批末门禁 make eval-report）——读 eval_runs 最近行
  + items → report.build_compare_report 汇总输出（A33 禁跨维度聚合载体锁死）；
- 其余四子命令（sync/run/contam/judge-probe/probes）：如实降级标注（live 面
  归探针员；sync 的 Langfuse 导入未实装）——退出码 2，不硬凑可运行假象。

SQL 面：全部查询收口 mirror.py 单文件（编排面零 SQL token）。
"""

import argparse
import asyncio
import json
import sys
from typing import Sequence

#: 子命令 → 就绪状态（ready=本批可执行 / deferred=降级标注如实挂账）
_SUBCOMMAND_STATUS: dict[str, str] = {
    "sync": "deferred:s2",  # git 快照 → Langfuse Datasets 幂等导入（未实装）
    "run": "deferred:live",  # live 跑分（真实轮驱动——归探针员段）
    "report": "ready",  # eval_runs 汇总 → 对比报告（A33 载体）
    "contam": "deferred:s2",  # D8 量化污染影响（未实装）
    "judge-probe": "deferred:s3",  # D9 双模型抽样（未实装）
    "probes": "deferred:live",  # D10 探针族 live 跑分（归探针员段）
    "experiment": "ready:downgraded",  # webhooks 通道降级=记录留档收口
}

#: experiment 收口原因（契约 langfuse-webhooks.md v1.2 降级钉正面）
_EXPERIMENT_DOWNGRADE_REASON = (
    "通道降级=记录留档：webhook experiments 实验执行体未实装（规格默认采纳项 3，"
    "前置验证四项未验证），live 跑分归探针员段——本行按管线启动幂等恢复口径收口"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.benchmarks.cli",
        description="M4 评测回归管线入口（评测线不进 CI——live 经 make eval-* 人工触发）",
    )
    subparsers = parser.add_subparsers(dest="command")

    experiment = subparsers.add_parser(
        "experiment", help="webhook 实验收口（通道降级=记录留档：running 行置 failed）"
    )
    experiment.add_argument("--run-id", required=True, help="eval_runs.id（端点建行回传）")
    experiment.add_argument("--benchmark", default="", help="基准名（日志面）")
    experiment.add_argument("--dataset", default="", help="数据集名（日志面）")

    report = subparsers.add_parser("report", help="eval_runs 汇总 → 对比报告")
    report.add_argument("--limit", type=int, default=50, help="最近 N 行（缺省 50）")

    for name in ("sync", "run", "contam", "judge-probe", "probes"):
        sub = subparsers.add_parser(
            name, help=f"（降级标注：{_SUBCOMMAND_STATUS[name]}——未实装）"
        )
        sub.add_argument("--args", nargs="*", default=[], help="透传参数（实装后启用）")
    return parser


def _cmd_experiment(args: argparse.Namespace) -> int:
    """experiment 收口：--run-id 行置 failed（防永停 running 锁死幂等/冲突裁决）。"""
    from app.benchmarks.mirror import mark_run_failed
    from app.db.session import get_session_factory

    async def _finish() -> bool:
        session = get_session_factory()()
        try:
            return await mark_run_failed(session, args.run_id, _EXPERIMENT_DOWNGRADE_REASON)
        finally:
            await session.close()

    closed = asyncio.run(_finish())
    if closed:
        print(
            f"[cli] experiment 收口完成：run_id={args.run_id} status=failed "
            f"benchmark={args.benchmark!r} dataset={args.dataset!r}"
            f"（{_EXPERIMENT_DOWNGRADE_REASON}）"
        )
        return 0
    print(
        f"[cli] experiment 收口跳过：run_id={args.run_id} 非 running 态或不存在（已收口/竞态）",
        file=sys.stderr,
    )
    return 0  # 幂等收口：重复调用同 run_id 非错误


def _cmd_report(args: argparse.Namespace) -> int:
    """report：eval_runs 最近行 + items → build_compare_report（stdout 输出）。"""
    from app.benchmarks.mirror import load_all_items, load_recent_runs
    from app.benchmarks.pipeline import MAIN_DIMENSION
    from app.benchmarks.report import build_compare_report
    from app.db.session import get_session_factory

    async def _load() -> list[dict]:
        session = get_session_factory()()
        try:
            runs = await load_recent_runs(session, limit=args.limit)
            all_items = await load_all_items(session)
            items_by_run: dict[str, list[tuple[dict | None, bool | None]]] = {}
            for item in all_items:
                items_by_run.setdefault(str(item.eval_run_id), []).append(
                    (item.meta, item.passed)
                )
            summaries: list[dict] = []
            for run in runs:
                dimensions: dict[str, dict[str, int]] = {}
                for meta, passed in items_by_run.get(str(run.id), []):
                    name = str((meta or {}).get("dimension") or MAIN_DIMENSION)
                    bucket = dimensions.setdefault(name, {"passed": 0, "failed": 0})
                    if passed is True:
                        bucket["passed"] += 1
                    elif passed is False:
                        bucket["failed"] += 1
                summaries.append(
                    {
                        "benchmark": run.benchmark,
                        "mode": run.mode,
                        "status": run.status,
                        "item_total": run.item_total,
                        "item_passed": run.item_passed,
                        "score": float(run.score) if run.score is not None else None,
                        "dimensions": dimensions,
                    }
                )
            return summaries
        finally:
            await session.close()

    summaries = asyncio.run(_load())
    report = build_compare_report(summaries)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 入口（Makefile eval-* 目标的 python -m 消费面；退出码 2=降级标注未实装）。"""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.command:
        parser.print_help()
        return 2
    if args.command == "experiment":
        return _cmd_experiment(args)
    if args.command == "report":
        return _cmd_report(args)
    status = _SUBCOMMAND_STATUS.get(args.command, "deferred")
    print(f"[cli] 子命令 {args.command!r} 降级标注（{status}——未实装，如实挂账不硬凑）")
    return 2


if __name__ == "__main__":
    sys.exit(main())

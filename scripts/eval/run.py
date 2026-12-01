"""薄入口：委托 app.benchmarks.cli（main()）——D1 落位定案「判分库与编排进
app/benchmarks，scripts/eval 只留薄入口 run.py + datasets/ 快照」的 scripts 侧承载。

运行（仓库根）：uv run --package search-api python scripts/eval/run.py <子命令>
（search-api 包 editable 安载后 `import app` 全 venv 可达；typecheck-backend 经
scripts/ 自动覆盖本文件——pyright + ruff）。
"""

import sys

from app.benchmarks.cli import main

if __name__ == "__main__":
    sys.exit(main())

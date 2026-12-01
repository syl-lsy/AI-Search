"""数据集快照 IO（D12：git 快照 scripts/eval/datasets/<name>/{meta.json, items.jsonl}
→ Langfuse Datasets 幂等导入；s1 落快照读取形态，幂等导入与 manifest 校验归 s2）。

加密形态数据集（browsecomp_zh）：上游明文禁散布——git 快照只存密文；运行时逐行用
``meta.canary`` 内存解密（SHA-256(canary) 派生重复键 XOR base64，逐字对齐上游
browsecomp-zh-decrypt-parquet.py）。**本模块任何路径不写明文**：解密结果只在内存，
零落盘零入 git。
"""

import base64
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: 快照根（仓库根 scripts/eval/datasets/；meta 记 HF commit SHA revision + license）
DATASETS_DIRNAME = "datasets"

#: 仓库根（apps/search-api/app/benchmarks/ → 上溯 4 级）
REPO_ROOT = Path(__file__).resolve().parents[4]

#: 快照根默认值（仓库根 scripts/eval/，其下 datasets/<name>/——与 snapshot_dir 约定一致）
DATASETS_ROOT = REPO_ROOT / "scripts" / "eval"

#: 加密形态数据集名（逐行 meta.canary 运行时内存解密）
BROWSE_COMP_DATASET = "browsecomp_zh"



@dataclass
class DatasetSnapshot:
    """git 快照载核（meta.json + items.jsonl；s2 补 manifest 校验）。"""

    name: str
    meta: dict[str, Any] = field(default_factory=dict)
    items: list[dict[str, Any]] = field(default_factory=list)


def snapshot_dir(root: Path, name: str) -> Path:
    """快照目录路径（<root>/datasets/<name>）。"""
    return root / DATASETS_DIRNAME / name


def load_snapshot(root: Path, name: str) -> DatasetSnapshot:
    """读 git 快照（meta.json + items.jsonl；缺文件抛 FileNotFoundError 带修达示）。"""
    base = snapshot_dir(root, name)
    meta_path = base / "meta.json"
    items_path = base / "items.jsonl"
    if not meta_path.exists() or not items_path.exists():
        raise FileNotFoundError(
            f"快照不全：{base} 需 meta.json + items.jsonl（s2 数据集入库批产出）"
        )
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    items = [
        json.loads(line)
        for line in items_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return DatasetSnapshot(name=name, meta=meta, items=items)


def _derive_xor_key(canary: str, length: int) -> bytes:
    """上游算法：SHA-256(canary) 摘要按需重复/截断到密文字节长。"""
    digest = hashlib.sha256(canary.encode("utf-8")).digest()
    return digest * (length // len(digest)) + digest[: length % len(digest)]


def decrypt_browsecomp_text(ciphertext_b64: str, canary: str) -> str:
    """解密 browsecomp_zh 单字段（明文仅在返回值内存中，本函数零文件 IO）。

    算法逐字对齐上游 ``browsecomp-zh-decrypt-parquet.py``（simple-evals
    browsecomp.py 血统）：base64 解码 → SHA-256(canary) 派生重复键逐字节 XOR →
    utf-8 还原。非法 base64 抛 ``ValueError``（binascii.Error 子类）。
    """
    raw = base64.b64decode(ciphertext_b64, validate=True)
    if not raw:
        return ""
    key = _derive_xor_key(canary, len(raw))
    return bytes(a ^ b for a, b in zip(raw, key)).decode("utf-8")


def load_browsecomp_items(root: Path | None = None) -> list[dict[str, Any]]:
    """读 browsecomp_zh 本地快照并逐行内存解密（**不写明文**，零文件写）。

    ``root`` 为快照根（其下 ``datasets/browsecomp_zh/``；缺省 ``DATASETS_ROOT``
    =仓库根 ``scripts/eval/``）。返回内存结构（每项三键：item_ref / input /
    expected_output；``meta.canary`` 与密文元数据按设计丢弃，防外泄）。
    快照缺 meta.canary → ``ValueError``；快照缺 items.jsonl → ``FileNotFoundError``。
    """
    base = snapshot_dir(DATASETS_ROOT if root is None else root, BROWSE_COMP_DATASET)
    items_path = base / "items.jsonl"
    if not items_path.exists():
        raise FileNotFoundError(f"browsecomp 快照缺失：{items_path}（items.jsonl）")
    items: list[dict[str, Any]] = []
    for line in items_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        canary = str((row.get("meta") or {}).get("canary") or "")
        if not canary:
            raise ValueError(
                f"browsecomp 快照行缺 meta.canary：item_ref={row.get('item_ref')!r}"
            )
        items.append(
            {
                "item_ref": row["item_ref"],
                "input": decrypt_browsecomp_text(str(row["input"]), canary),
                "expected_output": decrypt_browsecomp_text(
                    str(row["expected_output"]), canary
                ),
            }
        )
    return items

"""unit 层：browsecomp_zh 解密纯函数与内存装载（D12 加密数据集运行时解密面）。

红线（明文禁散布）：本文件夹具全部为自造合成字符串——不含任何真实题面明文，
真实密文只做「非空 / utf-8 可解码 / ≠ 密文」形态断言，断言内不出现明文内容字面。
另锁：解密与装载函数零文件写（AST 哨兵）——明文仅运行时内存。

覆盖面：
- 冻结向量：canary 公开串 + SHA-256 派生重复键 XOR base64（与上游算法逐字同构，
  合成明文自造）；
- 合成数据 roundtrip（多长度跨 32 字节键环、空串、非法 base64、缺 canary）；
- load_browsecomp_items：tmp 合成快照逐行 meta.canary 解密（双行双 canary）+
  真实快照形态断言 + 返回结构零 canary/meta 键。
"""

import ast
import base64
import hashlib
import json
from pathlib import Path

import pytest

from app.benchmarks import datasets_io

REPO_ROOT = Path(__file__).resolve().parents[4]
REAL_SNAP = REPO_ROOT / "scripts/eval/datasets/browsecomp_zh"

#: 公开 canary 串（本题集 canary 列值即公开随文件分发；合成明文自造）
PUBLIC_CANARY = "BrowseComp-ZH"

#: 冻结向量（合成明文 → 上游算法密文；防派生算法被无意改动）
FROZEN_PLAINTEXT = "synthetic-plaintext-001"
FROZEN_CIPHERTEXT = "YsQLlJhEkMBAFFrPdW5sy29R8ROVPSA="
FROZEN_PLAINTEXT_CJK = "合成题面样例 alpha-002"
FROZEN_CANARY_CJK = "unit-test-canary"
FROZEN_CIPHERTEXT_CJK = "1wPTa3Uz6RzC4fh51DySQ1uLykCOFPvboz5zxQ=="


def _derive_key(password: str, length: int) -> bytes:
    """测试侧独立实现（与上游算法同构），仅服务合成夹具加密。"""
    digest = hashlib.sha256(password.encode()).digest()
    return digest * (length // len(digest)) + digest[: length % len(digest)]


def _encrypt(plaintext: str, canary: str) -> str:
    raw = plaintext.encode("utf-8")
    key = _derive_key(canary, len(raw))
    return base64.b64encode(bytes(a ^ b for a, b in zip(raw, key))).decode()


def _func_node(name: str) -> ast.AST:
    tree = ast.parse(Path(datasets_io.__file__).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} 不存在于 datasets_io")


def _called_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            func = sub.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _write_synthetic_snapshot(root: Path, rows: list[dict]) -> None:
    base = root / "datasets" / "browsecomp_zh"
    base.mkdir(parents=True, exist_ok=True)
    (base / "meta.json").write_text(
        json.dumps({"name": "browsecomp_zh", "encrypted": True}, ensure_ascii=False),
        encoding="utf-8",
    )
    (base / "items.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )


# ---- 解密纯函数：冻结向量（合成明文，算法逐字对齐上游）----


def test_decrypt_matches_frozen_vector_ascii() -> None:
    assert (
        datasets_io.decrypt_browsecomp_text(FROZEN_CIPHERTEXT, PUBLIC_CANARY)
        == FROZEN_PLAINTEXT
    )


def test_decrypt_matches_frozen_vector_utf8_multibyte() -> None:
    assert (
        datasets_io.decrypt_browsecomp_text(FROZEN_CIPHERTEXT_CJK, FROZEN_CANARY_CJK)
        == FROZEN_PLAINTEXT_CJK
    )


# ---- 解密纯函数：合成数据 roundtrip ----

ROUNDTRIP_PLAINTEXTS = [
    "a",  # 单字节
    "short-answer",  # < 32（键截断）
    "跨过三十二字节键环的合成题面" * 3,  # > 32（键重复）
    "0123456789" * 10,  # 恰为键长的整数倍
]


@pytest.mark.parametrize("plaintext", ROUNDTRIP_PLAINTEXTS)
def test_synthetic_roundtrip(plaintext: str) -> None:
    ciphertext = _encrypt(plaintext, FROZEN_CANARY_CJK)
    assert ciphertext != plaintext
    assert datasets_io.decrypt_browsecomp_text(ciphertext, FROZEN_CANARY_CJK) == plaintext


def test_empty_ciphertext_decrypts_to_empty_string() -> None:
    assert datasets_io.decrypt_browsecomp_text("", PUBLIC_CANARY) == ""


def test_invalid_base64_raises_value_error() -> None:
    with pytest.raises(ValueError):
        datasets_io.decrypt_browsecomp_text("!!!not-base64!!!", PUBLIC_CANARY)


# ---- 解密纯函数：零文件 IO（明文仅内存）----


def test_decrypt_and_loader_have_no_file_write_calls() -> None:
    banned = {"open", "write_text", "write_bytes", "dump", "dump_all"}
    for name in ("decrypt_browsecomp_text", "load_browsecomp_items"):
        assert _called_names(_func_node(name)) & banned == set(), f"{name} 出现文件写调用"


# ---- load_browsecomp_items：合成快照（tmp 目录，双行双 canary）----


def test_load_synthetic_snapshot_decrypts_per_row_canary(tmp_path: Path) -> None:
    canary_a, canary_b = "canary-public-a", "canary-public-b"
    plain_q_a, plain_a_a = "合成问题甲 alpha", "合成答案甲"
    plain_q_b, plain_a_b = "合成问题乙 beta", "合成答案乙"
    rows = [
        {
            "item_ref": "bczh:000",
            "input": _encrypt(plain_q_a, canary_a),
            "expected_output": _encrypt(plain_a_a, canary_a),
            "kind": "real",
            "meta": {"encrypted": True, "canary": canary_a},
        },
        {
            "item_ref": "bczh:001",
            "input": _encrypt(plain_q_b, canary_b),
            "expected_output": _encrypt(plain_a_b, canary_b),
            "kind": "real",
            "meta": {"encrypted": True, "canary": canary_b},
        },
    ]
    _write_synthetic_snapshot(tmp_path, rows)

    items = datasets_io.load_browsecomp_items(root=tmp_path)

    assert [i["item_ref"] for i in items] == ["bczh:000", "bczh:001"]
    assert [i["input"] for i in items] == [plain_q_a, plain_q_b]
    assert [i["expected_output"] for i in items] == [plain_a_a, plain_a_b]
    for item in items:
        assert set(item) == {"item_ref", "input", "expected_output"}, "返回结构不得带 canary/meta"


def test_load_snapshot_without_canary_raises(tmp_path: Path) -> None:
    rows = [
        {
            "item_ref": "bczh:000",
            "input": _encrypt("合成问题", PUBLIC_CANARY),
            "expected_output": _encrypt("合成答案", PUBLIC_CANARY),
            "kind": "real",
            "meta": {"encrypted": True},
        }
    ]
    _write_synthetic_snapshot(tmp_path, rows)
    with pytest.raises(ValueError):
        datasets_io.load_browsecomp_items(root=tmp_path)


def test_load_missing_snapshot_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        datasets_io.load_browsecomp_items(root=tmp_path)


# ---- load_browsecomp_items：真实快照（只做非明文形态断言）----


def test_load_real_snapshot_shape_without_plaintext_assertions() -> None:
    raw_rows = [
        json.loads(line)
        for line in (REAL_SNAP / "items.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    items = datasets_io.load_browsecomp_items()

    assert len(items) == len(raw_rows) == 50
    for item, raw in zip(items, raw_rows):
        assert item["item_ref"] == raw["item_ref"]
        assert item["item_ref"].startswith("bczh:")
        assert isinstance(item["input"], str) and item["input"].strip()
        assert isinstance(item["expected_output"], str) and item["expected_output"].strip()
        assert item["input"] != raw["input"], "input 未解密"
        assert item["expected_output"] != raw["expected_output"], "expected_output 未解密"
        # utf-8 可解码：decrypt 返回 str 即已通过 decode；此处再确认无替换符残留
        assert "\ufffd" not in item["input"] + item["expected_output"]
        assert set(item) == {"item_ref", "input", "expected_output"}

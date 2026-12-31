"""unit 层：amap 通道配置面（travel 批次 3——mcp.json 种子条目 + validator + settings + .env.example）。

钉住的语义：
- defaults.py MCP_CONFIG `amap` 条目逐字对齐（契约 §2 v1.77 键面 + 契约 §2 钉值
  timeout_s=30——per-source 既有键形态复用不新增键型；首跑种子 12 与契约相左已由
  盘点验收 P2 修复轮对齐契约，键面以契约为准禁止私改）；enabled=false 灰度=现状
  逐字节 G3；
- validator `travel_geo` 角色接受（v1.77「先同步 validator 再发 mcp.json」顺序红线）；
- scripts/nacos_init.py 双投影 parity（TestNacosInitScriptParity 同族显式锚）；
- core/config.py McpCredentialSettings 声明 amap_mcp_url/amap_web_key（.env 值进
  settings 单例；key=SecretStr 密钥类）；
- .env.example 两键名核对（探针 F2 已裁决键名 AMAP_MCP_URL/AMAP_WEB_KEY，勿改键名）。
"""

from pathlib import Path
from typing import Any

import pytest

from app.config_center.defaults import BUILTIN_DEFAULTS
from app.config_center.validator import validate_asset

MCP_DATA_ID = "ai_search.agent.mcp.json"

_REPO_ROOT = Path(__file__).resolve().parents[4]

#: 契约 §2 钉值（nacos-config.md §2 mcp.json amap 条目 timeout_s=30——盘点验收
#: P2 修复轮对齐：首跑种子 12 与契约相左，键面以契约为准禁止私改）
AMAP_SEED_TIMEOUT_S = 30


def _amap_seed() -> dict[str, Any]:
    return BUILTIN_DEFAULTS[MCP_DATA_ID]["servers"]["amap"]


class TestAmapSeedEntry:
    def test_entry_present_and_matches_contract_shape(self) -> None:
        """amap 条目在场且键面逐字对齐契约 §2 v1.77（http + 两指针 + 熔断节）。"""
        entry = _amap_seed()
        assert entry["enabled"] is False  # 灰度=现状逐字节 G3（翻键=用户动作）
        assert entry["role"] == "travel_geo"
        assert entry["transport"] == "http"
        assert entry["url_env"] == "AMAP_MCP_URL"
        assert entry["auth"] == "AMAP_WEB_KEY"
        assert entry["timeout_s"] == AMAP_SEED_TIMEOUT_S
        assert entry["circuit"] == {"failure_threshold": 3, "cooldown_s": 60}

    def test_seed_timeout_s_matches_contract_pin(self) -> None:
        """timeout_s=30 ≡ 契约 §2 mcp.json amap 条目钉值（盘点验收 P2 修复轮对齐——
        首跑种子 12 漂移清偿；键面以契约为准禁止私改）。"""
        assert _amap_seed()["timeout_s"] == 30

    def test_full_defaults_still_validate(self) -> None:
        """含 amap 条目的整份 mcp 种子过校验（发布前置条件）。"""
        payload = BUILTIN_DEFAULTS[MCP_DATA_ID]
        assert validate_asset(MCP_DATA_ID, payload) == payload


class TestAmapValidatorRole:
    def test_travel_geo_role_accepted(self) -> None:
        """validator McpRole 枚举已扩 travel_geo——amap 条目可发布的前提（v1.77 顺序红线）。"""
        entry = dict(_amap_seed())
        entry["enabled"] = True
        entry["role"] = "travel_geo"
        payload = {"schema_version": 1, "updated_at": "2026-12-30T00:00:00Z", "servers": {"amap": entry}}
        assert validate_asset(MCP_DATA_ID, payload) == payload

    def test_unknown_role_still_rejected(self) -> None:
        """未知角色照旧拒收（枚举扩容不放宽未知值）。"""
        entry = dict(_amap_seed())
        entry["role"] = "travel_geo_unknown"
        payload = {"schema_version": 1, "updated_at": "2026-12-30T00:00:00Z", "servers": {"amap": entry}}
        with pytest.raises(Exception):  # AssetValidationError
            validate_asset(MCP_DATA_ID, payload)


class TestAmapNacosInitParity:
    def test_nacos_init_amap_entry_identical_to_defaults(self) -> None:
        """nacos_init.py MCP_CONFIG amap 条目 ≡ defaults.py（双投影逐字——契约变更两处同步）。"""
        import importlib.util

        script_path = _REPO_ROOT / "scripts" / "nacos_init.py"
        spec = importlib.util.spec_from_file_location("nacos_init_amap_parity", script_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # 脚本有 __main__ 守卫，导入不触发发布
        assert module.MCP_CONFIG["servers"]["amap"] == _amap_seed()


class TestAmapSettingsDeclarations:
    def test_mcp_settings_declare_amap_pointers(self) -> None:
        """McpCredentialSettings 声明 amap_mcp_url/amap_web_key（.env 值进 settings 单例）。"""
        from app.core.config import McpCredentialSettings
        from pydantic import SecretStr

        fields = McpCredentialSettings(_env_file=None)
        assert fields.amap_mcp_url == ""  # 空默认=未配置态（凭证门 False）
        assert isinstance(fields.amap_web_key, SecretStr)
        assert fields.amap_web_key.get_secret_value() == ""

    def test_settings_env_mapping(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """AMAP_MCP_URL/AMAP_WEB_KEY 环境变量经字段名映射进 settings（无前缀组）。"""
        from app.core.config import McpCredentialSettings

        fields = McpCredentialSettings(
            _env_file=None, amap_mcp_url="https://mcp.amap.com/mcp", amap_web_key="K"
        )
        assert str(fields.amap_mcp_url).rstrip("/") == "https://mcp.amap.com/mcp"
        assert fields.amap_web_key.get_secret_value() == "K"


class TestEnvExampleKeyNames:
    def test_env_example_has_amap_key_lines(self) -> None:
        """⑦核对：.env.example 含 AMAP_WEB_KEY= 与 AMAP_MCP_URL= 两行（探针 F2 已裁决
        键名，勿改键名——键值占位不入库）。"""
        text = (_REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        lines = [line.strip() for line in text.splitlines()]
        assert any(line.startswith("AMAP_WEB_KEY=") for line in lines), "缺 AMAP_WEB_KEY= 行"
        assert any(line.startswith("AMAP_MCP_URL=") for line in lines), "缺 AMAP_MCP_URL= 行"

    def test_env_example_amap_mcp_url_seed_form(self) -> None:
        """AMAP_MCP_URL 种子值=探针定案装载形态 https://mcp.amap.com/mcp（无 key 内嵌）。"""
        text = (_REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.strip().startswith("AMAP_MCP_URL="):
                assert "mcp.amap.com/mcp" in line
                assert "key=" not in line  # key 走 auth 指针渠道（.env URL 值零内嵌）
                break
        else:
            pytest.fail("AMAP_MCP_URL= 行缺失")

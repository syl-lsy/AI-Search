"""unit 层：config_center 组装（__init__.py）——四级降级启动流程与热更换版。

钉住的语义（docs/contract/nacos-config.md §6/§7）：
- 启动：内置默认（L4）→ 磁盘快照（L3）→ 拉 Nacos（阻塞 ≤ NACOS_STARTUP_TIMEOUT_S）；
  失败降级继续启动（dev）；production 落到 L4 拒绝启动（503001）；
- 单 dataId 校验失败保留旧版、其余四个独立生效、日志逐级（L2/L3 WARN、L4/校验失败 ERROR）；
- 热更：md5 防抖 → 校验 → 原子换版（version++）→ 磁盘覆写 → INFO 留痕；
- gRPC 裸 JSON 口径（R15）：内容按裸 JSON 解析，HTTP 的 data.content 包装形态不拆包
  ——整份当非法结构拒收。
"""
import asyncio
import json
from pathlib import Path

import pytest

import app.config_center as config_center_module
from app.config_center import (
    AssetCenter,
    DegradationLevel,
    get_asset_center,
    start_asset_center,
)
from app.config_center.cache import canonical_text, read_disk_snapshot, write_disk_snapshot
from app.config_center.defaults import BUILTIN_DEFAULTS, DATA_IDS, SPEC_CONFIG
from app.core.config import NacosSettings
from app.exception import ConfigCenterException
from app.exception.handler.errors import ERROR_MAP

MCP_DATA_ID = "ai_search.agent.mcp.json"
SPEC_DATA_ID = "ai_search.agent.spec.json"
PROMPTS_DATA_ID = "ai_search.agent.prompts.json"


def _settings(tmp_path) -> NacosSettings:
    return NacosSettings(
        server_addr="127.0.0.1:8849",
        namespace="ai-search-dev",
        group="ai-search",
        username="ro-user",
        password="ro-pass",  # 测试夹具值，非真实凭据
        startup_timeout_s=1,
        snapshot_dir=str(tmp_path / "snapshot"),
    )


class FakeClient:
    """NacosAssetClient 假体：可控 start/fetch/延迟，不触网。"""

    def __init__(self, raw_by_data_id=None, start_error=None, start_delay=0.0):
        self.started = False
        self.closed = False
        self.raw_by_data_id = dict(raw_by_data_id or {})
        self.start_error = start_error
        self.start_delay = start_delay

    async def start(self) -> None:
        if self.start_delay:
            await asyncio.sleep(self.start_delay)
        if self.start_error is not None:
            raise self.start_error
        self.started = True

    async def fetch(self, data_id: str) -> str:
        return self.raw_by_data_id.get(data_id, "")

    async def close(self) -> None:
        self.closed = True


def _raw(payload: dict) -> str:
    # 紧凑形态模拟「格式与规范口径（cache.canonical_text，indent=2）不同」的历史/外部内容：
    # 空白不同 → md5 不同 → 走真实换版路径（version+1）。规范口径命中 md5 防抖的用例见
    # TestDiskSnapshotInvariant.test_initial_pull_identical_to_defaults_still_persists_disk
    return json.dumps(payload, ensure_ascii=False)


def _messages(log_records) -> list[str]:
    return [r["message"] for r in log_records]


# ---- 启动降级阶梯 ----


class TestStartupDegradation:
    async def test_dev_all_l4_when_client_fails(self, tmp_path):
        center = AssetCenter(
            settings=_settings(tmp_path),
            app_env="dev",
            client=FakeClient(start_error=RuntimeError("连接失败")),
        )
        await center.start()
        for data_id in DATA_IDS:
            assert center.level(data_id) is DegradationLevel.L4
            snap = center.snapshot(data_id)
            assert snap.version == 1
            assert dict(snap.payload) == BUILTIN_DEFAULTS[data_id]
        await center.close()

    async def test_l3_disk_snapshot_beats_l4(self, tmp_path, log_records):
        """进程重启且 Nacos 不可达 → 磁盘快照（L3）顶上（§7 阶梯）。"""
        snapshot_dir = tmp_path / "snapshot"
        disk_payload = dict(BUILTIN_DEFAULTS[MCP_DATA_ID])
        disk_payload["updated_at"] = "2026-11-02T00:00:00Z"
        write_disk_snapshot(snapshot_dir, MCP_DATA_ID, disk_payload)
        center = AssetCenter(
            settings=_settings(tmp_path),
            app_env="dev",
            client=FakeClient(start_error=RuntimeError("连接失败")),
        )
        await center.start()
        assert center.level(MCP_DATA_ID) is DegradationLevel.L3
        assert center.snapshot(MCP_DATA_ID).payload["updated_at"] == "2026-11-02T00:00:00Z"
        assert center.level(SPEC_DATA_ID) is DegradationLevel.L4  # 未落盘的仍 L4
        assert any(MCP_DATA_ID in m for m in _messages(log_records))
        await center.close()

    async def test_corrupt_disk_snapshot_falls_back_l4_with_error(self, tmp_path, log_records):
        snapshot_dir = tmp_path / "snapshot"
        snapshot_dir.mkdir(parents=True)
        (snapshot_dir / MCP_DATA_ID).write_text("{broken", encoding="utf-8")
        center = AssetCenter(
            settings=_settings(tmp_path),
            app_env="dev",
            client=FakeClient(start_error=RuntimeError("连接失败")),
        )
        await center.start()
        assert center.level(MCP_DATA_ID) is DegradationLevel.L4
        assert any(MCP_DATA_ID in m for m in _messages(log_records))
        await center.close()

    async def test_l1_full_pull(self, tmp_path):
        """Nacos 正常：五个 dataId 全部 L1，磁盘快照落盘。"""
        raws = {data_id: _raw(payload) for data_id, payload in BUILTIN_DEFAULTS.items()}
        center = AssetCenter(settings=_settings(tmp_path), app_env="dev", client=FakeClient(raws))
        await center.start()
        for data_id in DATA_IDS:
            assert center.level(data_id) is DegradationLevel.L1
            snap = center.snapshot(data_id)
            assert snap.version == 2  # L4 安装(1) → L1 拉取换版(2)
            assert dict(snap.payload) == BUILTIN_DEFAULTS[data_id]
            assert read_disk_snapshot(tmp_path / "snapshot", data_id) == BUILTIN_DEFAULTS[data_id]
        await center.close()

    async def test_single_data_id_invalid_keeps_old_others_l1(self, tmp_path, log_records):
        """单 dataId 校验失败保留旧版、其余四个独立生效（§7）。"""
        raws = {data_id: _raw(payload) for data_id, payload in BUILTIN_DEFAULTS.items()}
        broken = dict(BUILTIN_DEFAULTS[MCP_DATA_ID])
        broken.pop("schema_version")
        raws[MCP_DATA_ID] = _raw(broken)
        center = AssetCenter(settings=_settings(tmp_path), app_env="dev", client=FakeClient(raws))
        await center.start()
        assert center.level(MCP_DATA_ID) is DegradationLevel.L4  # 保留 L4 旧版
        assert center.snapshot(MCP_DATA_ID).version == 1
        assert center.level(SPEC_DATA_ID) is DegradationLevel.L1  # 其余独立生效
        assert any(
            MCP_DATA_ID in m for m in _messages(log_records)
        ), "校验失败必须 ERROR 留痕"
        await center.close()

    async def test_startup_timeout_degrades_instead_of_crashing(self, tmp_path):
        """拉取阻塞超过 NACOS_STARTUP_TIMEOUT_S → 降级继续启动（§6，dev 不拒启）。"""
        center = AssetCenter(
            settings=_settings(tmp_path),
            app_env="dev",
            client=FakeClient(start_delay=5.0),  # 远超 1s 预算
        )
        await center.start()
        assert center.level(SPEC_DATA_ID) is DegradationLevel.L4
        await center.close()

    async def test_late_callback_upgrades_to_l1(self, tmp_path):
        """拉取超时降级后，监听晚到回调仍可升级到 L1（SDK 最终一致，§6）。"""
        raws = {data_id: _raw(payload) for data_id, payload in BUILTIN_DEFAULTS.items()}
        client = FakeClient(raws, start_delay=5.0)
        center = AssetCenter(settings=_settings(tmp_path), app_env="dev", client=client)
        await center.start()
        assert center.level(SPEC_DATA_ID) is DegradationLevel.L4
        await center.apply_remote(SPEC_DATA_ID, raws[SPEC_DATA_ID])
        assert center.level(SPEC_DATA_ID) is DegradationLevel.L1
        await center.close()


class TestDiskSnapshotInvariant:
    """不变量：dataId 置 L1 ⇒ 磁盘快照存在（§7 阶梯：L3 预热依赖上一次 L1 落盘）。"""

    async def test_initial_pull_identical_to_defaults_still_persists_disk(self, tmp_path):
        """初始拉取内容与内置默认逐字相同（md5 防抖旁路）也必须落盘。

        生产实证（2026-11-08 真凭证首跑）：defaults.py 内置默认 = 契约初值逐字投影，
        scripts/nacos_init.py 以同一规范口径（cache.canonical_text，indent=2）发布，
        与 payload_md5 同一口径——Nacos 现值 == 初值时 digest 恒等，防抖分支直接置 L1
        返回；旧实现不写磁盘快照，稳态下 L3 永不落盘，重启+断网即跌 L4（production 拒启动）。

        口径分裂的代价（正则边界）：发布端若改缩进/空白而不联动 payload_md5，内容等价但
        md5 不等 → 每次启动都走换成版路径（version+1 + 落盘 + INFO 噪音），本用例即变红。
        """
        raws = {
            data_id: canonical_text(payload)  # 与 payload_md5 同口径（唯一序列化出口）
            for data_id, payload in BUILTIN_DEFAULTS.items()
        }
        center = AssetCenter(
            settings=_settings(tmp_path), app_env="dev", client=FakeClient(raws)
        )
        await center.start()

        assert center.level(PROMPTS_DATA_ID) is DegradationLevel.L1
        assert center.snapshot(PROMPTS_DATA_ID).version == 1  # 防抖：同内容不重复换版
        snapshot_dir = tmp_path / "snapshot"
        assert (snapshot_dir / PROMPTS_DATA_ID).is_file(), (
            "L1 成立但磁盘快照缺失：重启+断网会跌 L4（production 拒启动）"
        )
        assert read_disk_snapshot(snapshot_dir, PROMPTS_DATA_ID) == BUILTIN_DEFAULTS[PROMPTS_DATA_ID]
        await center.close()

    async def test_disk_write_oserror_does_not_break_swap(
        self, tmp_path, log_records, monkeypatch
    ):
        """磁盘写失败（OSError）不中断换版/监听链：不上抛、内存新版保留、level 仍 L1、ERROR 留痕。

        落盘是 L3 预热的手段而非换版前提——磁盘满/只读挂载时监听回调不能把整条链路打断；
        内存新版照常生效，等下一次成功换版自然收敛磁盘快照。
        """
        center = AssetCenter(
            settings=_settings(tmp_path),
            app_env="dev",
            client=FakeClient(start_error=RuntimeError("连接失败")),  # L4 起步
        )
        await center.start()
        assert center.level(SPEC_DATA_ID) is DegradationLevel.L4
        log_records.clear()  # 只留本次推送的日志，排除启动期 L4 降级 ERROR 干扰

        def boom(snapshot_dir, data_id, payload):
            raise OSError("磁盘满")

        monkeypatch.setattr(config_center_module, "write_disk_snapshot", boom)
        updated = dict(BUILTIN_DEFAULTS[SPEC_DATA_ID])
        updated["updated_at"] = "2026-11-08T00:00:00Z"
        await center.apply_remote(SPEC_DATA_ID, _raw(updated))  # 不上抛

        assert center.level(SPEC_DATA_ID) is DegradationLevel.L1
        assert (
            center.snapshot(SPEC_DATA_ID).payload["updated_at"] == "2026-11-08T00:00:00Z"
        )
        assert not (tmp_path / "snapshot" / SPEC_DATA_ID).exists()
        errors = [r for r in log_records if r["level"].name == "ERROR"]
        assert any(SPEC_DATA_ID in r["message"] for r in errors), (
            "磁盘写失败必须 ERROR 留痕且含 dataId（§7 不静默）"
        )
        await center.close()

    async def test_disk_write_typeerror_does_not_break_swap(
        self, tmp_path, log_records, monkeypatch
    ):
        """payload 不可序列化（TypeError）同样不上抛：换版/监听链不断、L1 仍置位、ERROR 留痕。

        编程错误（内置默认混入不可序列化常量）属防御性捕获面：落盘层 json.dumps 抛
        TypeError 时若逃逸，会经 apply_remote 冒泡打断 Nacos 监听回调链；语义与磁盘侧
        失败一致——内存新版保留，待下次成功换版收敛磁盘快照。
        """
        center = AssetCenter(
            settings=_settings(tmp_path),
            app_env="dev",
            client=FakeClient(start_error=RuntimeError("连接失败")),  # L4 起步
        )
        await center.start()
        assert center.level(SPEC_DATA_ID) is DegradationLevel.L4
        log_records.clear()  # 只留本次推送的日志，排除启动期 L4 降级 ERROR 干扰

        updated = dict(BUILTIN_DEFAULTS[SPEC_DATA_ID])
        updated["updated_at"] = "2026-11-08T00:00:00Z"
        raw = _raw(updated)  # 先序列化，再让 json.dumps 整体抛错（模拟不可序列化常量）

        def boom(*args, **kwargs):
            raise TypeError("Object of type object is not JSON serializable")

        monkeypatch.setattr(json, "dumps", boom)
        await center.apply_remote(SPEC_DATA_ID, raw)  # 不上抛

        assert center.level(SPEC_DATA_ID) is DegradationLevel.L1
        assert (
            center.snapshot(SPEC_DATA_ID).payload["updated_at"] == "2026-11-08T00:00:00Z"
        )
        assert not (tmp_path / "snapshot" / SPEC_DATA_ID).exists()
        errors = [r for r in log_records if r["level"].name == "ERROR"]
        assert any(SPEC_DATA_ID in r["message"] for r in errors), (
            "不可序列化（TypeError）必须 ERROR 留痕且含 dataId（§7 不静默）"
        )
        await center.close()


# ---- 内置默认可序列化护栏（defaults.py：L4 常量的 json 可写性）----


class TestBuiltinDefaultsSerializable:
    """BUILTIN_DEFAULTS 五份常量必须可 json 序列化——防「写入路径夹带不可序列化常量」。

    这类编程错误若漏进内置默认，会在首次启动/监听推送时崩（payload_md5 或落盘层
    json.dumps 抛 TypeError），此处前置固化：增改内置默认时立即红，不必等真栈验证。
    """

    @pytest.mark.parametrize("data_id", DATA_IDS)
    def test_builtin_default_is_json_serializable(self, data_id):
        text = json.dumps(BUILTIN_DEFAULTS[data_id], ensure_ascii=False)
        assert json.loads(text) == BUILTIN_DEFAULTS[data_id], (
            f"{data_id} 内置默认 json 往返不等价（含不可序列化常量或语义漂移）"
        )


class TestTurnTimeoutDefaults:
    """轮级预算初值（nacos-config §3 v1.25/v1.40）：fast 120s / deep 600s。

    fast 60→120 的语义（2026-11-16 用户裁决②）：P50 计时终点改为「首个正文内容事件」
    （PRD 5.1 v1.22）后正文时长不再被 30s 口径挤压，轮预算需给 3000 字慢侧留余量、
    避免长答案被截断成 degraded。
    deep 300→600 的语义（2026-11-21 用户裁决，nacos-config v1.40）：批次 6 探针
    completed 轮 239.6s 距 guards 熔断点（轮预算−45s≈255s）仅 ~15s 余量——真深度
    研究时长贴顶，放宽到 600 给慢侧留量；token_budget=500k 仍是独立的成本硬护栏。
    `scripts/nacos_init.py` 侧由 TestNacosInitScriptParity 兜住双投影。
    """

    def test_fast_turn_timeout_default_is_120(self):
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["fast"]["turn_timeout_s"] == 120

    def test_deep_turn_timeout_default_is_600(self):
        assert BUILTIN_DEFAULTS[SPEC_DATA_ID]["deep"]["turn_timeout_s"] == 600


class TestNacosInitScriptParity:
    """scripts/nacos_init.py 五份初值 ≡ defaults.py BUILTIN_DEFAULTS（同一契约 §1~§5 的双投影）。

    两处均声称【逐字】取自契约——投影一旦单侧漂移（某批次只改 defaults 或只改脚本），
    FORCE=1 重跑 nacos-init 会把旧结构初值覆盖发布（线上热更值被回滚为过时结构）。
    本测试锁死双投影一致：契约增量必须两处同步后才算闭环。
    """

    @staticmethod
    def _load_script_module():
        import importlib.util

        script_path = Path(__file__).resolve().parents[4] / "scripts" / "nacos_init.py"
        spec = importlib.util.spec_from_file_location("nacos_init_parity", script_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # 脚本有 __main__ 守卫，导入不触发发布
        return module

    def test_all_five_payloads_identical_to_defaults(self):
        module = self._load_script_module()
        script_payloads = dict(module.DATA_IDS)
        for data_id, defaults_payload in BUILTIN_DEFAULTS.items():
            assert script_payloads.get(data_id) == defaults_payload, (
                f"{data_id}：nacos_init.py 初值与 defaults.py 内置默认漂移——"
                "契约变更须两处同步（逐字投影），先修齐再发布"
            )

    def test_spec_safety_section_parity(self):
        """B13：SPEC_CONFIG safety 节双投影显式一致（整份 equality 已由上一用例覆盖，
        此处按节单独断言——safety 单侧漂移时给出可读性更好的失败定位）。"""
        module = self._load_script_module()
        script_spec = dict(module.DATA_IDS)[SPEC_DATA_ID]
        assert script_spec["safety"] == BUILTIN_DEFAULTS[SPEC_DATA_ID]["safety"]

    def test_spec_kb_section_parity(self):
        """§3 v1.43（M3）：SPEC_CONFIG kb 节双投影显式一致（safety 节同款——kb 单侧
        漂移时给出可读性更好的失败定位）。"""
        module = self._load_script_module()
        script_spec = dict(module.DATA_IDS)[SPEC_DATA_ID]
        assert script_spec["kb"] == BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]

    def test_spec_hitl_section_parity(self):
        """§3 v1.50（B22）：SPEC_CONFIG hitl 节双投影显式一致（kb 节同款——hitl
        单侧漂移时给出可读性更好的失败定位）。"""
        module = self._load_script_module()
        script_spec = dict(module.DATA_IDS)[SPEC_DATA_ID]
        assert script_spec["hitl"] == BUILTIN_DEFAULTS[SPEC_DATA_ID]["hitl"]

    def test_spec_file_gen_section_parity(self):
        """§3 v1.73（M7 file_gen.script_llm_timeout_s seed 30→90）：SPEC_CONFIG
        file_gen 节双投影显式一致（hitl 节同款——单侧漂移时给出可读性更好的失败
        定位；直读脚本模块 SPEC_CONFIG，锁未来种子单源漂移）。"""
        module = self._load_script_module()
        assert module.SPEC_CONFIG["file_gen"] == SPEC_CONFIG["file_gen"]

    def test_spec_deep_code_exec_keys_parity(self):
        """§3 v1.51（M4 批次 1 段 2）：code_exec 四键双投影显式一致 + validator
        消费面（defaults.py:199-202 / validator.py:725-728 / scripts/nacos_init.py
        :226-229 三源——缺省 false 灰度安全 OQ-13）。"""
        module = self._load_script_module()
        script_spec = dict(module.DATA_IDS)[SPEC_DATA_ID]
        for side in (script_spec["deep"], BUILTIN_DEFAULTS[SPEC_DATA_ID]["deep"]):
            assert side["code_exec_enabled"] is False
            assert side["code_exec_timeout_s"] == 120
            assert side["code_exec_cpu_limit"] == 1.0
            assert side["code_exec_mem_limit_mb"] == 1024

    def test_spec_deep_max_search_calls_parity(self):
        """§3 v1.54（deep web_search 预算帽，2026-12-01 用户裁决）：`max_search_calls`
        三源一致——defaults.py / scripts/nacos_init.py 双投影均 5 + validator DeepSpec
        缺省 5（≥1 拒收面见 test_config_center_validator.py 同键用例）。"""
        from app.config_center.validator import DeepSpec

        module = self._load_script_module()
        script_spec = dict(module.DATA_IDS)[SPEC_DATA_ID]
        for side in (script_spec["deep"], BUILTIN_DEFAULTS[SPEC_DATA_ID]["deep"]):
            assert side["max_search_calls"] == 5
        # validator 侧：键缺失 → pydantic 缺省 5（旧 spec 可过校验的回落口径）
        deep_payload = dict(BUILTIN_DEFAULTS[SPEC_DATA_ID]["deep"])
        deep_payload.pop("max_search_calls")
        assert DeepSpec.model_validate(deep_payload).max_search_calls == 5


class TestCodeExecPromptSeedParity:
    """§1 v1.51（M4 批次 1 段 2）：deep.planner 输出 schema 串含 needs_code_exec
    第七字段 + deep.report_writer 模板含 code_exec_block 注入位——prompts dataId
    双投影（defaults/nacos_init 整份 equality 由 TestNacosInitScriptParity 全量兜，
    本组按片段断言给可读失败定位；渲染器缺变量 fail-fast——发布次序=先码后 prompts）。"""

    _SCHEMA_FRAGMENT = '"needs_code_exec":false'

    @staticmethod
    def _prompts_of(side_source: str) -> dict:
        """prompts 载荷键面（defaults/nacos_init 同构：{"prompts": {key: text}}）。"""
        prompts_data_id = "ai_search.agent.prompts.json"
        if side_source == "defaults":
            return BUILTIN_DEFAULTS[prompts_data_id]["prompts"]
        import importlib.util

        script_path = Path(__file__).resolve().parents[4] / "scripts" / "nacos_init.py"
        spec = importlib.util.spec_from_file_location("nacos_init_prompt_parity", script_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return dict(module.DATA_IDS)[prompts_data_id]["prompts"]

    def test_deep_planner_schema_has_needs_code_exec_both_sides(self):
        for source in ("defaults", "nacos_init"):
            prompt = self._prompts_of(source)["deep.planner"]
            assert self._SCHEMA_FRAGMENT in prompt, source
            assert "needs_code_exec" in prompt, source

    def test_deep_report_writer_has_code_exec_block_placeholder_both_sides(self):
        for source in ("defaults", "nacos_init"):
            prompt = self._prompts_of(source)["deep.report_writer"]
            assert "{{code_exec_block}}" in prompt, source


class TestHitlSeedDefaults:
    """§3 hitl 节 v1.50 B22 HITL 审批门种子（11 键 → v1.59 增 literal_vet 子节=12 键，
    nacos-config.md §3 v1.59）。

    判定器纯确定性零 LLM——本节无判定模型键、无判定提示词键。缺省全灰度安全：
    enabled=false=现状逐字节（门不存在）；shadow=true（开启顺序=enabled+shadow
    跑基线→放行数字→shadow=false）；noise_floor enabled=false+双阈值 0.0=行为
    等价「不设」（OQ-17 缺省态；多信号形态=向量相似度腿主防线+rerank 分腿与
    组合，阈值批次 2 shadow 复测标定后热更开启）。两个「动作」键语义区分：
    no_hit_action=门判零命中去向（已裁决=web）；on_timeout=弹窗后用户未回应去向
    （hybrid=按两者都要继续）。
    """

    def test_hitl_seed_keys_and_defaults_match_contract(self):
        hitl = BUILTIN_DEFAULTS[SPEC_DATA_ID]["hitl"]
        assert set(hitl) == {
            "enabled",
            "deep_enabled",
            "shadow",
            "no_hit_action",
            "skip_query_types",
            "preview_count",
            "preview_chars",
            "timeout_s",
            "on_timeout",
            "note_max_chars",
            "noise_floor",
            # v1.59（REQ-071）专名字面验证子节
            "literal_vet",
            # v1.64（REQ-073）门三段置信带路由子节
            "zones",
        }
        assert hitl["enabled"] is False
        assert hitl["deep_enabled"] is False
        assert hitl["shadow"] is True
        assert hitl["no_hit_action"] == "web"
        assert hitl["skip_query_types"] == ["navigational", "temporal"]
        assert hitl["preview_count"] == 3
        assert hitl["preview_chars"] == 200
        assert hitl["timeout_s"] == 120
        assert hitl["on_timeout"] == "hybrid"
        assert hitl["note_max_chars"] == 500

    def test_hitl_noise_floor_seed_is_behaviorally_unset(self):
        """noise_floor 缺省态=行为等价「不设」（OQ-17）：enabled=false + 双阈值
        0.0——shadow 期仍按纯「Top K 有值」口径观测。"""
        floor = BUILTIN_DEFAULTS[SPEC_DATA_ID]["hitl"]["noise_floor"]
        assert floor == {"enabled": False, "vector_sim_min": 0.0, "rerank_top1_min": 0.0}

    def test_hitl_literal_vet_seed_is_behaviorally_unset(self):
        """literal_vet 缺省态（§3 v1.59 REQ-071）：enabled=false + 空 stoplist——
        G3 现状逐字节（不做字面验证）；stoplist 运营可扩充（与代码停用词表并集）。"""
        vet = BUILTIN_DEFAULTS[SPEC_DATA_ID]["hitl"]["literal_vet"]
        assert vet == {"enabled": False, "stoplist": []}

    def test_hitl_zones_seed_is_behaviorally_unset(self):
        """zones 缺省态（§3 v1.64 REQ-073 门三段置信带路由 + v1.65 双轴向量门）：
        enabled=false=现状二值逐字节 G3；阈值 0.95/0.80 + **vector_pure_min 0.70**
        （pure 判定的向量必要条件）+ ladder 内嵌 enabled=true（zones 开时缺省开）。
        zone-OQ-01~14 已裁决默认值。"""
        zones = BUILTIN_DEFAULTS[SPEC_DATA_ID]["hitl"]["zones"]
        assert zones == {
            "enabled": False,
            "pure_kb_min": 0.95,
            "gray_min": 0.80,
            "vector_pure_min": 0.70,
            "ladder": {"enabled": True, "widen_top_k_mult": 2, "widen_rerank_cap": 20},
        }

    def test_hitl_seed_field_names_avoid_secret_sniff(self):
        """命名纪律（§2 嗅探联动）：hitl 节键名零敏感字段名（key/secret/token/password）。"""
        import re

        hitl = BUILTIN_DEFAULTS[SPEC_DATA_ID]["hitl"]
        for field in hitl:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), field
        for field in hitl["noise_floor"]:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), field
        for field in hitl["literal_vet"]:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), field
        for field in hitl["zones"]:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), field
        for field in hitl["zones"]["ladder"]:
            assert not re.search(r"key|secret|token|password", field, re.IGNORECASE), field


class TestKbSeedDefaults:
    """§3 kb 节 v1.43 M3 混合检索扩容种子（13 键基线；v1.46→15 键、v1.59 增
    `supply_floor`→16 键，nacos-config.md §3 v1.59 / ADR-017）。

    现行两键保留不动（top_k_per_query 弃用迁移沿 type_query_map 先例，批次 4 切
    per_query_top_k 后可删）；11 新键建议值逐字对齐契约 §3 示例行。两处显式裁决：
    ① `ocr_engine` 初值钉 "paddleocr"——PRD v1.34 用户裁决（OQ-25 二选一落地）的
    传导，契约 §3 示例行现写 rapidocr 属确认点②建议值（探针后钉一属实施序、非审批
    面；RapidOCR 由 validator 枚举保留为合法值=M3+ 重场景复核线）；② `es_enabled=
    false` 灰度安全（pgvector 单通道=存量轮零行为变化，ES 通道启用前置=批次 3 B18）。
    `scripts/nacos_init.py` 侧由 TestNacosInitScriptParity.test_spec_kb_section_parity
    兜住双投影。
    """

    def test_kb_seed_keys_b19_surface(self):
        """kb 节键集锁定（nacos-config §3 v1.46 B19 增 `embedding_enabled` + `route`
        子节——13 → 15 键；v1.59 REQ-071 增 `supply_floor` 子节——15 → 16 键；v1.63
        REQ-072 增 `image` 子节——16 → 17 键；v1.68 REQ-074 增「检索质量优化键组」
        七键（六顶层 + literal_boost 子节）——17 → 23 键；键面扩容=文档性扩展，
        校验层全部 Optional 灰度安全）。"""
        kb = BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]
        assert len(kb) == 23
        assert set(kb) == {
            "top_k_per_query", "rerank_timeout_s",
            "per_query_top_k", "rrf_k", "kb_fuse_top_k", "max_rerank_candidates",
            "dual_channel_timeout_s", "es_enabled", "chunk_size", "chunk_overlap",
            "type_weights", "chunking", "normalizer",
            "embedding_enabled", "route",
            # v1.59（REQ-071）KB 相关性硬底线子节
            "supply_floor",
            # v1.63（REQ-072/A58）KB 图片管线子节（三段灰度缺省全关 = G3）
            "image",
            # v1.68（REQ-074）检索质量优化键组（七键缺省全=现状逐字节 G3）
            "rerank_input", "rerank_content_max_chars",
            "merge_group_keep", "merge_image_exempt", "sibling_attach_max",
            "literal_boost",
        }
        # v1.46 建议值（修订注 4：min_top1_score=0.012——单 query 双通道同命 rank1
        # =1/61≈0.0164 的阈值上浮；plan 0.05 不可达会致门控/纠错恒触发）
        assert kb["embedding_enabled"] is False
        assert kb["route"] == {
            "default": "hybrid",
            "correction_enabled": False,
            "min_kb_sources": 2,
            "min_top1_score": 0.012,
        }

    def test_kb_supply_floor_seed_is_behaviorally_unset(self):
        """supply_floor 缺省态（§3 v1.59 REQ-071，OQ-4）：enabled=false + min=0.0 +
        action=flag——G3 现状逐字节（min=0 语义=门条件关闭、不做任何过滤）；
        min 数值「评测数据标定后调」（批 4 标定报告给出建议值带）。"""
        floor = BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]["supply_floor"]
        assert floor == {"enabled": False, "min_rerank_score": 0.0, "action": "flag"}

    def test_deep_reflect_gate_seed(self):
        """deep.reflect_gate 子节（v1.46 B19——enabled 缺省 false 灰度；min_top1_score
        =0.3 按 rerank relevance 实测量级钉定）。"""
        deep = BUILTIN_DEFAULTS[SPEC_DATA_ID]["deep"]
        assert deep["reflect_gate"] == {
            "enabled": False,
            "min_sources": 5,
            "min_top1_score": 0.3,
            "max_failed_ratio": 0.2,
            "min_outline_coverage": 0.6,
        }

    def test_kb_legacy_two_keys_unchanged(self):
        kb = BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]
        assert kb["top_k_per_query"] == 8
        assert kb["rerank_timeout_s"] == 2

    def test_kb_funnel_and_chunk_seed_values_match_contract(self):
        kb = BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]
        assert kb["per_query_top_k"] == 30
        assert kb["rrf_k"] == 60
        assert kb["kb_fuse_top_k"] == 20
        assert kb["max_rerank_candidates"] == 30
        assert kb["dual_channel_timeout_s"] == 3
        assert kb["es_enabled"] is False
        assert kb["chunk_size"] == 800
        assert kb["chunk_overlap"] == 120

    def test_kb_type_weights_seed_matches_contract(self):
        kb = BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]
        assert kb["type_weights"] == {
            "factoid": [0.7, 0.3],
            "list": [0.5, 0.5],
            "comparison": [0.5, 0.5],
            "multi_facet": [0.3, 0.7],
            "temporal": [0.5, 0.5],
            "how_to": [0.4, 0.6],
            "navigational": [0.8, 0.2],
            "other": [0.5, 0.5],
        }

    def test_kb_chunking_seed_matches_contract(self):
        """§3 kb.chunking v1.45（2026-11-25 表格双工单契约批）：+table_group_max_chars
        行组字符预算（1600，与 table_agg_rows=10 并行生效、先到者断组；表头不计入预算）。"""
        kb = BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]
        assert kb["chunking"] == {
            "page_max_chars": 1200,
            "para_max_chars": 400,
            "sentence_max_chars": 200,
            "table_agg_rows": 10,
            "table_group_max_chars": 1600,
        }

    def test_kb_normalizer_seed_paddleocr_pinned(self):
        kb = BUILTIN_DEFAULTS[SPEC_DATA_ID]["kb"]
        assert kb["normalizer"] == {
            "pdf_engine": "docling",
            "ocr_enabled": True,
            "ocr_engine": "paddleocr",
        }


class TestProductionFloor:
    async def test_production_l4_refuses_start_503001(self, tmp_path):
        """§7 L4：production 拒绝启动（503001）。"""
        center = AssetCenter(
            settings=_settings(tmp_path),
            app_env="production",
            client=FakeClient(start_error=RuntimeError("连接失败")),
        )
        with pytest.raises(ConfigCenterException):
            await center.start()

    async def test_production_l3_allowed(self, tmp_path):
        """production 落到 L3 磁盘快照属合法降级——不拒启。"""
        snapshot_dir = tmp_path / "snapshot"
        for data_id, payload in BUILTIN_DEFAULTS.items():
            write_disk_snapshot(snapshot_dir, data_id, payload)
        center = AssetCenter(
            settings=_settings(tmp_path),
            app_env="production",
            client=FakeClient(start_error=RuntimeError("连接失败")),
        )
        await center.start()
        assert all(center.level(d) is DegradationLevel.L3 for d in DATA_IDS)
        await center.close()

    def test_error_code_503001_registered(self):
        """错误码表：ConfigCenterException → ("503001", 503, ...)（api.md §0）。"""
        assert ERROR_MAP[ConfigCenterException] == ("503001", 503, "配置中心不可达且无缓存")


# ---- 热更换版 ----


class TestHotUpdate:
    async def _started_center(self, tmp_path, log_records):
        raws = {data_id: _raw(payload) for data_id, payload in BUILTIN_DEFAULTS.items()}
        center = AssetCenter(settings=_settings(tmp_path), app_env="dev", client=FakeClient(raws))
        await center.start()
        return center, raws

    async def test_valid_push_swaps_snapshot(self, tmp_path, log_records):
        center, raws = await self._started_center(tmp_path, log_records)
        before = center.snapshot(SPEC_DATA_ID)
        updated = json.loads(raws[SPEC_DATA_ID])
        updated["fast"]["fuse_top_n"] = 20
        updated["updated_at"] = "2026-11-07T00:00:00Z"
        await center.apply_remote(SPEC_DATA_ID, _raw(updated))

        after = center.snapshot(SPEC_DATA_ID)
        assert after.version == before.version + 1
        assert after.payload["fast"]["fuse_top_n"] == 20
        assert before.payload["fast"]["fuse_top_n"] == 10  # 旧引用不被污染
        assert read_disk_snapshot(tmp_path / "snapshot", SPEC_DATA_ID)["fast"]["fuse_top_n"] == 20
        assert any(
            SPEC_DATA_ID in m and str(after.version) in m
            for m in _messages(log_records)
        ), "换版 INFO 日志须含 dataId 与 version（§6 留痕）"
        await center.close()

    async def test_md5_debounce_skips_identical_content(self, tmp_path, log_records):
        """§6：md5 比对防抖动——同内容重复推送不换版。"""
        center, raws = await self._started_center(tmp_path, log_records)
        before = center.snapshot(SPEC_DATA_ID)
        await center.apply_remote(SPEC_DATA_ID, raws[SPEC_DATA_ID])
        assert center.snapshot(SPEC_DATA_ID) is before
        await center.close()

    async def test_invalid_push_keeps_old_with_error(self, tmp_path, log_records):
        center, raws = await self._started_center(tmp_path, log_records)
        before = center.snapshot(SPEC_DATA_ID)
        broken = json.loads(raws[SPEC_DATA_ID])
        broken["fast"]["recursion_limit"] = -1
        await center.apply_remote(SPEC_DATA_ID, _raw(broken))
        assert center.snapshot(SPEC_DATA_ID) is before
        assert any(SPEC_DATA_ID in m for m in _messages(log_records))
        await center.close()

    async def test_wrapped_content_rejected_not_unwrapped(self, tmp_path, log_records):
        """R15 裸 JSON 口径：HTTP 形态的 data.content 包装不拆包——整份拒收。"""
        center, raws = await self._started_center(tmp_path, log_records)
        before = center.snapshot(SPEC_DATA_ID)
        wrapped = {"data": {"content": json.dumps(BUILTIN_DEFAULTS[SPEC_DATA_ID])}}
        await center.apply_remote(SPEC_DATA_ID, _raw(wrapped))
        assert center.snapshot(SPEC_DATA_ID) is before
        await center.close()

    async def test_unknown_data_id_ignored(self, tmp_path):
        center, _ = await self._started_center(tmp_path, None)
        await center.apply_remote("ai_search.agent.unknown.json", "{}")
        assert center.snapshot("ai_search.agent.unknown.json") is None
        await center.close()

    async def test_listen_registered_before_get(self, tmp_path):
        """R15 坑③：先注册监听后读值（否则初始回调永不触发）。"""
        order: list[str] = []

        class OrderRecordingClient(FakeClient):
            async def start(self) -> None:
                order.append("listeners-registered")
                await super().start()

            async def fetch(self, data_id: str) -> str:
                order.append(f"fetch:{data_id}")
                return self.raw_by_data_id.get(data_id, "")

        raws = {data_id: _raw(payload) for data_id, payload in BUILTIN_DEFAULTS.items()}
        center = AssetCenter(
            settings=_settings(tmp_path), app_env="dev", client=OrderRecordingClient(raws)
        )
        await center.start()
        assert order[0] == "listeners-registered"
        assert order[1:].count("fetch:ai_search.agent.prompts.json") == 1
        await center.close()


# ---- 持有者与依赖出口 ----


class TestHolderAndDependencies:
    async def test_get_asset_center_before_start_raises(self, monkeypatch):
        monkeypatch.setattr(config_center_module, "_asset_center", None)
        with pytest.raises(RuntimeError):
            get_asset_center()

    async def test_start_asset_center_registers_holder(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config_center_module, "_asset_center", None)
        center = await start_asset_center(
            settings=_settings(tmp_path), app_env="dev", client=FakeClient()
        )
        assert get_asset_center() is center
        await center.close()
        with pytest.raises(RuntimeError):
            get_asset_center()  # close 后持有者清空

    def test_dependencies_reexport(self, monkeypatch, tmp_path):
        """dependencies.get_asset_snapshot/get_asset_center 与 config_center 单一来源。"""
        from app import dependencies

        monkeypatch.setattr(config_center_module, "_asset_center", None)
        center = asyncio.run(_start(tmp_path))
        monkeypatch.setattr(config_center_module, "_asset_center", center)

        assert dependencies.get_asset_center is get_asset_center
        snap = dependencies.get_asset_snapshot(SPEC_DATA_ID)
        assert snap is center.snapshot(SPEC_DATA_ID)
        assert dependencies.get_asset_snapshot("ai_search.agent.unknown.json") is None

    async def test_snapshot_unknown_data_id_returns_none(self, tmp_path):
        center = await _start(tmp_path)
        assert center.snapshot("ai_search.agent.unknown.json") is None
        await center.close()


async def _start(tmp_path) -> AssetCenter:
    center = AssetCenter(settings=_settings(tmp_path), app_env="dev", client=FakeClient())
    await center.start()
    return center

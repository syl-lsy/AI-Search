"""unit 层：和风天气 REST 单通道件（travel 批次 3——OQ-13 天气主通道）。

钉住的语义（契约溯源，逐条对应测试）：
- **主机与认证**：`QWEATHER_API_URL` 必配（2024+ 专属主机 `*.re.qweatherapi.com`
  形态——探针实证，`docs/research/travel-probe-amap-qweather-20261226.md` §主机形态），
  缺失=快速失败（config 类失败形态，零网络零 devapi 硬编码回落）；认证 header
  `X-QW-Api-Key`（QWEATHER_API_KEY），键值零落日志/零进 URL/零进异常文本（脱敏覆盖
  key 在 URL query 串盲区——sanitize_log_text 同族纪律）；
- **端点面**（探针⑤矩阵）：geo `/geo/v2/city/lookup`（境内+出境，出境 id 五字符形态
  如实承载——零 id 形态校验）；now `/v7/weather/now`、24h `/v7/weather/24h`、daily 按
  forecast_days 桶选 7d/15d/30d 端点并切片到 forecast_days（30d 只取前 10 天防尾段
  失真——探针修正 5；短返回自适应不硬凑——探针修正 6）；warning `/v7/warning/now`
  仅境内，出境 400=结构性不支持→结构化空预警不报错；
- **indices 端点不接**（探针实测 403 Security Restriction=安全限制，MVP 削除）——
  紫外线/穿衣建议由 7d daily[0].uvIndex / 温度字段推导走 reminders 载荷（探针实证
  day0 键含 uvIndex）；
- **spec.travel.weather 三键消费**：enabled/cache_ttl_s=600 轮内缓存/forecast_days
  （nacos-config.md §3 v1.77 weather 子节；enabled 缺省 false=G3 关闸期零行为）；
- **降级出口**：单跳失败返回结构化失败形态（`ok=False` + `data_tier="unverified"`
  + 具名 error.category）供上层降级链消费（链序 和风→高德→web_search 在护栏集成轮
  组装——本件只出单通道件+失败形态）。

失败形态 error.category 值域：auth(401)/permission(403)/param(400)/rate_limit(429)/
upstream(5xx/2xx 但 code≠200)/timeout/network/parse/config(缺 BASE_URL)。

HTTP 全 mock（httpx.MockTransport 异步假体，零真网——unit 层纪律，test_health/
test_searxng_mcp 先例）。真实外呼联调归 integration（凭证缺失一律 skip，本件未写）。
"""

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.agent.tools.travel import qweather

BASE_URL = "https://abc123.re.qweatherapi.com"  # 形态示意值（专属主机形态，非真主机）
API_KEY = "test-qweather-key-0000000000000000"

#: 境内 id=9 位数字（探针：北京 101010100）；出境 id=五字符（探针：东京 65E77/曼谷 EDF82）
DOMESTIC_ID = "101010100"
OVERSEAS_ID = "65E77"


def _make_client(
    handler: Any,
    *,
    timeout_s: float = 10.0,
    cache_ttl_s: float = 600.0,
    clock: Any = None,
    base_url: str = BASE_URL,
    api_key: str = API_KEY,
) -> qweather.QWeatherClient:
    """MockTransport 注入缝（零网络；异步 handler 支持超时模拟）。

    工厂透传 timeout_s（生产缺省工厂同款语义——超时由 httpx 客户端承载）。"""

    def _factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout_s)

    kwargs: dict[str, Any] = {"timeout_s": timeout_s, "cache_ttl_s": cache_ttl_s}
    if clock is not None:
        kwargs["clock"] = clock
    return qweather.QWeatherClient(
        base_url, api_key, client_factory=_factory, **kwargs
    )


def _qweather_ok(body: dict[str, Any]) -> httpx.Response:
    """探针形态：v7/GeoAPI 成功体（code:"200" 字符串 + 业务键 + refer）。"""
    return httpx.Response(200, json={"code": "200", **body})


def _qweather_error(status: int, title: str, detail: str = "") -> httpx.Response:
    """探针形态：新 API 错误体（HTTP 状态码 + error 对象，无 code 字段）。"""
    body: dict[str, Any] = {
        "error": {"status": status, "title": title, "type": "https://dev.qweather.com/docs/resource/error-code/#x"}
    }
    if detail:
        body["error"]["detail"] = detail
    return httpx.Response(status, json=body)


# ---- 主机与认证 ----


class TestHostAndAuth:
    async def test_missing_base_url_fast_fails_zero_network(self) -> None:
        """缺 QWEATHER_API_URL=快速失败（config 类，零请求）——禁止硬编码 devapi 回落。"""
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return _qweather_ok({"now": {}})

        client = _make_client(handler, base_url="")
        out = await client.weather_now(DOMESTIC_ID)

        assert out["ok"] is False
        assert out["data_tier"] == "unverified"
        assert out["error"]["category"] == "config"
        assert calls == [], "缺 BASE_URL 不得发任何请求"

    async def test_auth_header_and_key_never_in_url(self) -> None:
        """认证走 header X-QW-Api-Key；键值零进 URL（query 串盲区封死）。"""
        captured: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["headers"] = dict(request.headers)
            captured["url"] = str(request.url)
            return _qweather_ok({"now": {"temp": "8"}})

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)

        assert out["ok"] is True
        assert captured["headers"].get("x-qw-api-key") == API_KEY
        assert API_KEY not in captured["url"]
        assert captured["url"].startswith(f"{BASE_URL}/v7/weather/now")
        assert "devapi.qweather.com" not in captured["url"]

    async def test_error_message_never_leaks_key(self) -> None:
        """异常/错误文本脱敏：401 文本与 URL 含键值形态必须被掩掉。"""
        secret_url = f"{BASE_URL}/v7/weather/now?location={DOMESTIC_ID}&key={API_KEY}"

        def handler(request: httpx.Request) -> httpx.Response:
            return _qweather_error(401, "Authentication failed")

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)

        assert out["ok"] is False
        # 失败形态 message 面不得出现键值；构造含键文本经脱敏函数也不得残留
        assert API_KEY not in json.dumps(out, ensure_ascii=False)
        redacted = qweather.redact_secret_text(secret_url, API_KEY)
        assert API_KEY not in redacted
        assert "key=" in redacted and "***" in redacted

    async def test_no_indices_endpoint_on_surface(self) -> None:
        """indices 端点不接（403=安全限制，MVP 削除）——客户端表面零 indices 方法。"""
        client = _make_client(lambda request: httpx.Response(200, json={}))
        for name in ("indices", "indices_1d", "indices_3d", "life_indices"):
            assert not hasattr(client, name), f"indices 面 {name} 不得出现在通道件上"


# ---- 端点面 ----


class TestEndpoints:
    async def test_geo_lookup_success_id_passthrough(self) -> None:
        """geo 境内+出境：id 形态如实承载（9 位境内 / 五字符出境零改写零校验）。"""
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            location = request.url.params["location"]
            if location == "东京":
                return _qweather_ok({"location": [{"id": OVERSEAS_ID, "name": "東京", "country": "JP"}]})
            return _qweather_ok({"location": [{"id": DOMESTIC_ID, "name": "北京"}]})

        client = _make_client(handler)
        domestic = await client.geo_lookup("北京")
        overseas = await client.geo_lookup("东京")

        assert domestic["ok"] is True and domestic["kind"] == "geo"
        assert domestic["payload"]["location"][0]["id"] == DOMESTIC_ID
        assert overseas["ok"] is True
        assert overseas["payload"]["location"][0]["id"] == OVERSEAS_ID
        assert len(OVERSEAS_ID) == 5
        assert seen and all(url.startswith(f"{BASE_URL}/geo/v2/city/lookup") for url in seen)

    async def test_geo_lookup_param_error_400(self) -> None:
        """geo 400（缺参数 invalidParams 形态）→ 失败形态 category=param。"""
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return _qweather_error(400, "Invalid Parameter", "location is required")

        client = _make_client(handler)
        out = await client.geo_lookup("")

        assert out["ok"] is False
        assert out["error"]["category"] == "param"
        assert out["error"]["http_status"] == 400

    async def test_weather_now_success_payload_passthrough(self) -> None:
        """now 成功：业务键透传 + 溯源对 (source, date) + data_tier=verified。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return _qweather_ok(
                {"now": {"obsTime": "2026-12-30T10:00+08:00", "temp": "8", "text": "晴"}}
            )

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)

        assert out["ok"] is True
        assert out["data_tier"] == "verified"
        assert out["source"] == "qweather"
        assert out["kind"] == "now"
        assert out["payload"]["now"]["temp"] == "8"
        assert out["payload"]["location_id"] == DOMESTIC_ID
        assert out["provenance"]["source"] == "qweather"
        assert len(out["provenance"]["date"]) == 10

    async def test_weather_24h_success(self) -> None:
        """24h 逐时：hourly 透传（含 pop 降水概率字段形态）。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return _qweather_ok({"hourly": [{"fxTime": "2026-12-30T12:00+08:00", "pop": "20"}]})

        client = _make_client(handler)
        out = await client.weather_24h(DOMESTIC_ID)

        assert out["ok"] is True and out["kind"] == "hourly_24h"
        assert out["payload"]["hourly"][0]["pop"] == "20"


class TestDailyBuckets:
    """forecast_days 桶选 7d/15d/30d + 切片 + 30d 帽 10 + 短返回自适应。"""

    @staticmethod
    async def _run(monkeypatch_ctx: Any, forecast_days: int, daily_len: int) -> tuple[dict[str, Any], str, dict[str, Any]]:
        seen: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            n = daily_len
            return _qweather_ok(
                {"daily": [{"fxDate": f"2026-12-{30 + i:02d}", "uvIndex": "2"} for i in range(n)]}
            )

        client = _make_client(handler)
        out = await client.weather_daily(DOMESTIC_ID, forecast_days)
        endpoint = (
            seen[0].split("/v7/weather/")[1].split("?")[0] if seen else ""
        )
        return out, endpoint, out.get("payload", {})

    async def test_bucket_7d(self) -> None:
        out, endpoint, payload = await self._run(None, forecast_days=3, daily_len=7)
        assert endpoint == "7d"
        assert out["ok"] is True
        assert len(payload["daily"]) == 3, "切片到 forecast_days"
        assert payload["requested_days"] == 3

    async def test_bucket_15d_slice(self) -> None:
        out, endpoint, payload = await self._run(None, forecast_days=12, daily_len=15)
        assert endpoint == "15d"
        assert len(payload["daily"]) == 12

    async def test_bucket_30d_capped_to_10(self) -> None:
        """30d 只取前 10 天防尾段失真（探针修正 5）——forecast_days=20 也只出 10。"""
        out, endpoint, payload = await self._run(None, forecast_days=20, daily_len=30)
        assert endpoint == "30d"
        assert len(payload["daily"]) == 10
        assert payload["requested_days"] == 20

    async def test_short_payload_adaptive_no_padding(self) -> None:
        """短返回自适应（探针修正 6——判长度降级，不硬凑不编造）：15d 实返 7 条→出 7。"""
        out, endpoint, payload = await self._run(None, forecast_days=12, daily_len=7)
        assert endpoint == "15d"
        assert len(payload["daily"]) == 7

    async def test_forecast_days_clamped(self) -> None:
        """forecast_days 域外钳制：0→1（7d 桶）、45→30 桶但帽 10。"""
        out_lo, endpoint_lo, payload_lo = await self._run(None, forecast_days=0, daily_len=7)
        assert endpoint_lo == "7d"
        assert len(payload_lo["daily"]) == 1
        out_hi, endpoint_hi, payload_hi = await self._run(None, forecast_days=45, daily_len=30)
        assert endpoint_hi == "30d"
        assert len(payload_hi["daily"]) == 10


class TestWarning:
    """warning 仅境内；出境=结构性不支持→结构化空预警不报错。"""

    async def test_domestic_success_passthrough(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert "/v7/warning/now" in str(request.url)
            return _qweather_ok({"warning": [{"title": "北京市气象台发布大风蓝色预警"}]})

        client = _make_client(handler)
        out = await client.warning_now(DOMESTIC_ID)

        assert out["ok"] is True and out["kind"] == "warning"
        assert out["payload"]["warning"][0]["title"].startswith("北京市气象台")

    async def test_overseas_flag_skips_call_structured_empty(self) -> None:
        """出境旗标：零请求直接出结构化空预警（结构性不支持，不报错不耗配额）。"""
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return _qweather_error(400, "Data Not Available")

        client = _make_client(handler)
        out = await client.warning_now(OVERSEAS_ID, overseas=True)

        assert calls == [], "出境预警不得发请求"
        assert out["ok"] is True
        assert out["payload"]["warning"] == []
        assert out["payload"]["structural_unsupported"] is True
        assert out["data_tier"] == "verified"

    async def test_provider_400_converted_to_structured_empty(self) -> None:
        """出境 id 直调撞 400（Data Not Available）→ 结构化空预警不报错。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return _qweather_error(400, "Data Not Available")

        client = _make_client(handler)
        out = await client.warning_now(OVERSEAS_ID)

        assert out["ok"] is True
        assert out["payload"]["warning"] == []
        assert out["payload"]["structural_unsupported"] is True


# ---- 失败形态与降级出口 ----


class TestFailureForms:
    async def test_auth_401_category_and_hint(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return _qweather_error(401, "Authentication failed")

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)

        assert out["ok"] is False
        assert out["data_tier"] == "unverified"
        assert out["error"]["category"] == "auth"
        assert out["fallback_hint"] == "amap", "降级链第二位=高德（链序在护栏集成轮组装）"

    async def test_permission_403_category(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return _qweather_error(403, "Security Restriction")

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)
        assert out["ok"] is False and out["error"]["category"] == "permission"

    async def test_rate_limit_429_category(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return _qweather_error(429, "Too Many Requests")

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)
        assert out["error"]["category"] == "rate_limit"

    async def test_upstream_500_category(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="boom")

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)
        assert out["error"]["category"] == "upstream"

    async def test_timeout_category(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.08)
            return _qweather_ok({"now": {}})

        client = _make_client(handler, timeout_s=0.02)
        out = await client.weather_now(DOMESTIC_ID)
        assert out["ok"] is False and out["error"]["category"] == "timeout"

    async def test_network_error_category(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)
        assert out["error"]["category"] == "network"

    async def test_non_json_2xx_parse_category(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>not json</html>")

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)
        assert out["ok"] is False and out["error"]["category"] == "parse"

    async def test_2xx_with_non_200_code_upstream(self) -> None:
        """2xx 但 body code≠"200"（探针约定：code 仅 2xx 读）→ upstream 失败形态。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"code": "402", "refer": {}})

        client = _make_client(handler)
        out = await client.weather_now(DOMESTIC_ID)
        assert out["ok"] is False and out["error"]["category"] == "upstream"


# ---- 轮内缓存（spec.travel.weather.cache_ttl_s）----


class TestCache:
    @staticmethod
    def _fake_clock() -> tuple[Any, list[float]]:
        now = [1000.0]

        def clock() -> float:
            return now[0]

        return clock, now

    async def test_cache_hit_within_ttl(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return _qweather_ok({"now": {"temp": "8"}})

        clock, now = self._fake_clock()
        client = _make_client(handler, cache_ttl_s=600, clock=clock)

        first = await client.weather_now(DOMESTIC_ID)
        second = await client.weather_now(DOMESTIC_ID)

        assert len(calls) == 1, "TTL 内第二次命中缓存"
        assert first == second

    async def test_cache_expires_after_ttl(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return _qweather_ok({"now": {"temp": "8"}})

        clock, now = self._fake_clock()
        client = _make_client(handler, cache_ttl_s=600, clock=clock)

        await client.weather_now(DOMESTIC_ID)
        now[0] += 601.0
        await client.weather_now(DOMESTIC_ID)

        assert len(calls) == 2, "TTL 过期重新拉取"

    async def test_failures_not_cached(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return _qweather_error(500, "boom")

        clock, _now = self._fake_clock()
        client = _make_client(handler, cache_ttl_s=600, clock=clock)

        first = await client.weather_now(DOMESTIC_ID)
        second = await client.weather_now(DOMESTIC_ID)

        assert len(calls) == 2, "失败形态不进缓存（上层重试/降链由消费面定夺）"
        assert first["ok"] is False and second["ok"] is False

    async def test_cache_key_separates_kinds_and_days(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return _qweather_ok({"daily": [{"fxDate": "2026-12-30"}]})

        clock, _now = self._fake_clock()
        client = _make_client(handler, cache_ttl_s=600, clock=clock)

        await client.weather_daily(DOMESTIC_ID, 3)
        await client.weather_daily(DOMESTIC_ID, 3)
        await client.weather_daily(DOMESTIC_ID, 12)

        assert len(calls) == 2, "不同 forecast_days 桶不共用缓存"


# ---- uvIndex / 穿衣推导（indices 403 的替代路径，走 reminders 载荷）----


class TestRemindersDerivation:
    def test_uv_reminder_from_daily0(self) -> None:
        assert qweather.derive_uv_reminder({"uvIndex": "2"}) is not None
        assert qweather.derive_uv_reminder({"uvIndex": "10"}) is not None
        assert qweather.derive_uv_reminder({"uvIndex": "7"}) is not None

    def test_uv_reminder_missing_key_returns_none(self) -> None:
        assert qweather.derive_uv_reminder({}) is None
        assert qweather.derive_uv_reminder({"uvIndex": "not-a-number"}) is None
        assert qweather.derive_uv_reminder(None) is None

    def test_clothing_reminder_from_temps(self) -> None:
        hot = qweather.derive_clothing_reminder({"tempMax": "35", "tempMin": "26"})
        cold = qweather.derive_clothing_reminder({"tempMax": "2", "tempMin": "-5"})
        mild = qweather.derive_clothing_reminder({"tempMax": "18", "tempMin": "12"})
        assert hot and cold and mild
        assert hot != cold

    def test_clothing_reminder_missing_keys_returns_none(self) -> None:
        assert qweather.derive_clothing_reminder({}) is None
        assert qweather.derive_clothing_reminder({"tempMax": "20"}) is None


# ---- spec.travel.weather 三键消费 ----


class TestWeatherConfig:
    def test_defaults_when_section_missing(self) -> None:
        """节缺失=缺省 (enabled=False, cache_ttl_s=600, forecast_days=7)——G3 关闸期。"""
        cfg = qweather.resolve_weather_config({})
        assert cfg["enabled"] is False
        assert cfg["cache_ttl_s"] == 600
        assert cfg["forecast_days"] == 7
        cfg_none = qweather.resolve_weather_config(None)
        assert cfg_none == cfg

    def test_overrides_from_spec(self) -> None:
        spec = {"travel": {"weather": {"enabled": True, "cache_ttl_s": 120, "forecast_days": 15}}}
        cfg = qweather.resolve_weather_config(spec)
        assert cfg == {"enabled": True, "cache_ttl_s": 120, "forecast_days": 15}

    def test_forecast_days_clamped_and_invalid_falls_back(self) -> None:
        spec = {"travel": {"weather": {"forecast_days": 99, "cache_ttl_s": 0}}}
        cfg = qweather.resolve_weather_config(spec)
        assert cfg["forecast_days"] == 30, "域外钳到 30（30d 端点上限）"
        assert cfg["cache_ttl_s"] == 600, "非法 TTL 回落缺省 600"


# ---- 配置声明与脱敏工具面 ----


class TestSettingsAndSanitizer:
    def test_mcp_settings_declares_qweather_fields(self) -> None:
        """core/config.py 声明 QWEATHER_API_URL/QWEATHER_API_KEY 两键（.env.example:323
        「Settings 声明随批次 2/3 接线补」兑现）；缺省空=未配置态，不携带任何真值。"""
        from app.core.config import mcp_settings

        assert hasattr(mcp_settings, "qweather_api_url")
        assert hasattr(mcp_settings, "qweather_api_key")

    def test_redact_covers_generic_query_secret_blind_spot(self) -> None:
        """key 在 URL query 串盲区：key/apikey/token= 形态通用掩码（无关键值也掩）。"""
        text = "GET https://host/path?key=abcdef123&x=1 failed; token=zzz9 in stack"
        out = qweather.redact_secret_text(text, "")
        assert "abcdef123" not in out and "zzz9" not in out
        assert "key=" in out and "token=" in out

    def test_redact_control_chars_and_length_cap(self) -> None:
        raw = "line1\nline2\ttab" + "x" * 500
        out = qweather.redact_secret_text(raw, "")
        assert "\n" not in out and "\t" not in out
        assert len(out) <= 200

    def test_redact_converges_to_log_record_wide_family(self) -> None:
        """残余 #5：掩码参数族收敛到 log_record.redact_secret_query 单一事实源——
        13 族全掩（password/passwd/credential/session_id/secret 等不再漏掩），
        本地副本正则已摘除。"""
        text = (
            "GET https://host/path?key=k1&password=p2&session_id=s3"
            "&credential=c4&secret=zz5&city=hangzhou"
        )
        out = qweather.redact_secret_text(text, "")
        for leaked in ("k1", "p2", "s3", "c4", "zz5"):
            assert f"={leaked}" not in out
        assert "password=***" in out and "session_id=***" in out
        assert "credential=***" in out and "secret=***" in out
        assert "city=hangzhou" in out  # 非密钥参数逐字保留
        assert not hasattr(qweather, "_QUERY_SECRET_RE")  # 本地副本正则已摘除


class TestQweatherReadyGate:
    """qweather_ready 就绪门（P2 修复轮补 unit 锁面——首跑零覆盖）：双指针在场
    判据，读 settings 单例值绝不外泄。"""

    @staticmethod
    def _set_credentials(
        monkeypatch: pytest.MonkeyPatch, *, url: str, key: str
    ) -> None:
        from pydantic import SecretStr

        from app.core.config import mcp_settings

        monkeypatch.setattr(mcp_settings, "qweather_api_url", url, raising=False)
        monkeypatch.setattr(mcp_settings, "qweather_api_key", SecretStr(key), raising=False)

    def test_both_pointers_missing_is_not_ready(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._set_credentials(monkeypatch, url="", key="")
        assert qweather.qweather_ready() is False

    def test_single_pointer_is_not_ready(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._set_credentials(monkeypatch, url=BASE_URL, key="")
        assert qweather.qweather_ready() is False
        self._set_credentials(monkeypatch, url="", key="unit-key")
        assert qweather.qweather_ready() is False

    def test_both_pointers_present_is_ready(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._set_credentials(monkeypatch, url=BASE_URL, key="unit-key")
        assert qweather.qweather_ready() is True

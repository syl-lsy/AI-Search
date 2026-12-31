"""和风天气 REST 单通道件（travel 批次 3——OQ-13 天气主通道）。

契约溯源（冻结，不改语义）：
- nacos-config.md §2 v1.77 `qweather` 条目：transport=`rest`（plain REST API 非 MCP
  协议）、`QWEATHER_API_URL`/`QWEATHER_API_KEY` 指针、timeout_s=10、
  enabled=false 灰度（翻键=用户动作）；§3 v1.77 `weather` 子节三键
  enabled/cache_ttl_s=600/forecast_days=7；
- 降级链钉字：**和风→高德→web_search→Tier「未验证」**（OQ-13；链序不设 fallback_chain
  热更键）——链序在护栏集成轮组装，本件只出单通道件+结构化失败形态（`data_tier`
  标注供上层消费）；
- 探针实证（`docs/research/travel-probe-amap-qweather-20261226.md` §探针⑤）：
  - 主机=2024+ 专属 API 主机 `*.re.qweatherapi.com` 形态——`QWEATHER_API_URL` 必配、
    **禁止硬编码 devapi 回落**（缺 BASE_URL=快速失败 config 类，零请求）；
  - 认证=header `X-QW-Api-Key`；错误体=新 API 风格（HTTP 状态码 + `error` 对象，
    **无 `code` 字段**——HTTP status 优先判据，body `code` 仅 2xx 读）；
  - geo 出境 id=五字符形态（东京 65E77/曼谷 EDF82）如实承载（零 id 形态校验）；
  - 15d/30d 实测 free 可用（**政策实测值可能收紧——按 `daily` 实际返回条数自适应，
    不硬编码 15**）；30d 只取前 10 天防尾段失真；
  - warning 仅境内：出境 400=结构性不支持（Data Not Available，非配额）→
    结构化空预警不报错；出境旗标直跳零请求（免费层 ~1000 次/日配额纪律）；
  - indices 403 Security Restriction（安全限制）→ **端点不接（MVP 削除）**——
    紫外线/穿衣建议由 daily[0].uvIndex / 温度字段推导走 `reminders[]` 载荷
    （探针实证 7d daily[0] 键集含 uvIndex）。

密钥纪律（AGENTS 安全铁律）：键值零落日志/零进 URL/零进异常文本——所有对外文本
经 `redact_secret_text`（键值字面替换 + URL query 串盲区通用掩码〔`log_record.redact_secret_query`
单一事实源〕+ sanitize_log_text 同族控制符剥离与限长）。本件无 AgentLog 出口（失败语义经返回值
结构化承载，由调用面决定留痕）。

HTTP 出口：仅 `QWEATHER_API_URL` 指向的专属主机（运维 .env 配置值，非用户输入——
searxng_mcp.py 同款受信配置口径）；入参 location 经 httpx params 编码，无 URL 拼接
注入面；scheme 白名单 http/https（构造时校验）。
"""

import asyncio
import time
from collections.abc import Callable
from typing import Any, Mapping

import httpx

from app.core.logger.log_record import redact_secret_query, sanitize_log_text

__all__ = [
    "FALLBACK_HINT",
    "QWeatherClient",
    "derive_clothing_reminder",
    "derive_uv_reminder",
    "qweather_ready",
    "redact_secret_text",
    "resolve_weather_config",
]

# ── 代码常量（与环境无关的纯逻辑值——配置三分法归代码层）──

FALLBACK_HINT = "amap"  # 降级链第二位（和风→高德→web_search 钉字，OQ-13；仅提示值）

#: forecast_days 桶界（探针⑤：free 层 7d/15d/30d 三端点实测可用）
_BUCKET_7D_MAX = 7
_BUCKET_15D_MAX = 15
_DAYS_HARD_MAX = 30  # 30d 端点为供应侧上限（域外值钳到 30）
_DAYS_30D_CAP = 10  # 30d 只取前 10 天防尾段失真（探针修正 5）

_SECRET_MASK = "***"
_TEXT_LIMIT = 200  # sanitize_log_text 缺省限长同口径


def redact_secret_text(raw: Any, secret: str | None = "", *, limit: int = _TEXT_LIMIT) -> str:
    """对外文本净化：键值字面替换 + URL query 密钥盲区通用掩码 + 控制符剥离限长。

    覆盖两类盲区（AGENTS 密钥纪律 + 探针报告高德侧 F6 同族教训）：
    1. 键值以明文出现在错误文本/异常栈（键值在手时字面替换）；
    2. key 在 URL query 串（`?key=…&token=…` 形态——常规 header 脱敏拦不住，
       键值不在手也按 `key/token=` 形态掩值）。
    query 掩码收敛 `log_record.redact_secret_query` 单一事实源（残余 #5——本地正则
    副本已摘除，13 密钥族与 amap/fliggy/guards 同口径）；**先掩码后截断**组合次序
    沿用（截断复用 `sanitize_log_text`）。
    """
    text = str(raw) if raw else ""
    if secret:
        text = text.replace(secret, _SECRET_MASK)
    return sanitize_log_text(redact_secret_query(text), limit=limit)


def resolve_weather_config(spec: Mapping[str, Any] | None) -> dict[str, Any]:
    """轮内 spec 快照 → weather 三键（enabled/cache_ttl_s/forecast_days）。

    节缺失=缺省 (False, 600, 7)——G3 关闸期零行为（nacos-config.md §3 v1.77
    weather 子节；validator TravelWeatherSpec 值域镜像）。域外值防御性钳制：
    forecast_days ∈ [1,30]、cache_ttl_s ≥1（非法回落 600）。
    """
    weather: Mapping[str, Any] = {}
    travel = (spec or {}).get("travel") if isinstance(spec, Mapping) else None
    if isinstance(travel, Mapping):
        section = travel.get("weather")
        if isinstance(section, Mapping):
            weather = section

    enabled = bool(weather.get("enabled", False))
    try:
        cache_ttl_s = int(weather.get("cache_ttl_s", 600))
    except (TypeError, ValueError):
        cache_ttl_s = 600
    if cache_ttl_s < 1:
        cache_ttl_s = 600  # 域外值回落缺省（validator ge=1 为发布门，此为运行面二道防线）
    try:
        forecast_days = int(weather.get("forecast_days", 7))
    except (TypeError, ValueError):
        forecast_days = 7
    forecast_days = max(1, min(_DAYS_HARD_MAX, forecast_days))
    return {"enabled": enabled, "cache_ttl_s": cache_ttl_s, "forecast_days": forecast_days}


def _daily_endpoint(forecast_days: int) -> str:
    """forecast_days → 端点桶（7d/15d/30d；域外值已由 resolve 层钳制，此为二道防线）。"""
    days = max(1, min(_DAYS_HARD_MAX, int(forecast_days)))
    if days <= _BUCKET_7D_MAX:
        return "7d"
    if days <= _BUCKET_15D_MAX:
        return "15d"
    return "30d"


def _uv_level(uv_index: int) -> str | None:
    """和风 uvIndex（0~11+ 整数刻度）→ 紫外线等级语（官方五级口径；域外值 None）。"""
    if uv_index <= 2:
        return "最弱"
    if uv_index <= 4:
        return "弱"
    if uv_index <= 6:
        return "中等"
    if uv_index <= 9:
        return "强"
    if uv_index <= 15:
        return "很强"
    return None


def derive_uv_reminder(daily0: Mapping[str, Any] | None) -> str | None:
    """daily[0] `uvIndex` → 紫外线防护提醒语（reminders[] 载荷供料）。

    indices 端点 403（安全限制）的替代路径——纯推导零网络；键缺失/非整数如实
    返回 None（不编造）。
    """
    if not isinstance(daily0, Mapping):
        return None
    raw = daily0.get("uvIndex")
    try:
        uv = int(str(raw))
    except (TypeError, ValueError):
        return None
    level = _uv_level(uv)
    if level is None:
        return None
    return f"紫外线{level}（指数 {uv}），出行注意{'' if uv <= 4 else '防晒'}防护"


def derive_clothing_reminder(daily0: Mapping[str, Any] | None) -> str | None:
    """daily[0] 双温 → 穿衣提醒语（确定性阈值入代码；键缺失如实 None）。"""
    if not isinstance(daily0, Mapping):
        return None
    try:
        temp_max = float(str(daily0.get("tempMax")))
        temp_min = float(str(daily0.get("tempMin")))
    except (TypeError, ValueError):
        return None
    if temp_max >= 32:
        return "白天高温，注意防暑补水"
    if temp_max >= 25:
        return "白天温暖，短袖轻薄即可"
    if temp_min <= 0:
        return "低温冰点上下，注意保暖防冻"
    if temp_min <= 10:
        return "早晚较凉，建议外套保暖"
    return "体感舒适，常规着装即可"


class QWeatherClient:
    """和风天气 REST 客户端（单通道件——单跳失败返回结构化失败形态，不向调用面抛异常）。

    - 每方法返回信封 dict：成功 `ok=True + data_tier="verified" + payload + 溯源对
      (source, date)`；失败 `ok=False + data_tier="unverified" + error{category,
      http_status, message} + fallback_hint`——message 全量经 `redact_secret_text`
      （键值零泄漏）；
    - 轮内缓存：spec.travel.weather.cache_ttl_s（构造参 cache_ttl_s；仅成功形态入
      缓存，失败不缓存——上层重试/降链自定夺）；缓存键含 kind+location+桶；
    - 出境预警：`warning_now(..., overseas=True)` 零请求直出结构化空预警（结构性
      不支持 + 免费层配额纪律）；境内直调撞 400 同样转结构化空预警（不报错）。

    timeout_s 对齐 nacos-config §2 qweather 条目 timeout_s=10。
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_s: float = 10.0,
        cache_ttl_s: float = 600.0,
        clock: Callable[[], float] = time.monotonic,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._base_url = (base_url or "").strip().rstrip("/")
        self._api_key = api_key or ""
        self._timeout_s = timeout_s
        self._cache_ttl_s = max(0.0, cache_ttl_s)
        self._clock = clock
        self._client_factory = client_factory or (
            lambda: httpx.AsyncClient(timeout=self._timeout_s)
        )
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    # ---- 内部 ----

    def _config_error(self, kind: str) -> dict[str, Any]:
        """缺 BASE_URL 快速失败形态（零请求、零 devapi 回落——探针部署要点）。"""
        return {
            "ok": False,
            "source": "qweather",
            "kind": kind,
            "data_tier": "unverified",
            "fetched_at": _now_iso(),
            "error": {
                "category": "config",
                "http_status": None,
                "message": (
                    "QWEATHER_API_URL is not set (dedicated host *.re.qweatherapi.com "
                    "required; no legacy devapi fallback). Set it in .env and restart."
                ),
            },
            "fallback_hint": FALLBACK_HINT,
        }

    async def _get(self, kind: str, path: str, params: dict[str, str]) -> dict[str, Any]:
        """单跳 GET：鉴权 header + 失败形态收口（异常不穿出本件）。"""
        if not self._base_url or not self._base_url.startswith(("http://", "https://")):
            return self._config_error(kind)
        cache_key = f"{kind}:{path}:{sorted(params.items())}"
        now = self._clock()
        cached = self._cache.get(cache_key)
        if cached is not None and now < cached[0] + self._cache_ttl_s:
            return cached[1]

        envelope = await self._fetch(kind, path, params)
        if envelope.get("ok") is True and self._cache_ttl_s > 0:
            self._cache[cache_key] = (now, envelope)
        return envelope

    async def _fetch(
        self, kind: str, path: str, params: dict[str, str]
    ) -> dict[str, Any]:
        headers = {"X-QW-Api-Key": self._api_key}
        # 超时包络在本层（registry.guarded_source_call 同款 asyncio.timeout 先例——
        # 不依赖 transport 层超时，Mock 假体与真客户端两形态语义一致）
        try:
            async with asyncio.timeout(self._timeout_s):
                async with self._client_factory() as client:
                    resp = await client.get(
                        f"{self._base_url}{path}", params=params, headers=headers
                    )
        except TimeoutError:
            return self._failure(
                kind, "timeout", None, f"request timed out after {self._timeout_s}s"
            )
        except httpx.TimeoutException:
            return self._failure(
                kind, "timeout", None, f"request timed out after {self._timeout_s}s"
            )
        except httpx.HTTPError as exc:
            # 网络类（连接/DNS/传输）——错误文本经脱敏（可能嵌完整 URL 盲区）
            return self._failure(
                kind, "network", None, f"{type(exc).__name__}: {exc}"
            )
        return self._parse(kind, resp)

    def _parse(self, kind: str, resp: httpx.Response) -> dict[str, Any]:
        """探针判据：HTTP status 优先；body `code` 仅 2xx 读（新 API 错误体无 code）。"""
        status = resp.status_code
        if status == 401:
            return self._failure(kind, "auth", status, resp.text)
        if status == 403:
            return self._failure(kind, "permission", status, resp.text)
        if status == 429:
            return self._failure(kind, "rate_limit", status, resp.text)
        if 400 <= status < 500:
            return self._failure(kind, "param", status, resp.text)
        if status >= 500:
            return self._failure(kind, "upstream", status, resp.text)

        try:
            body = resp.json()
        except ValueError:
            return self._failure(kind, "parse", status, "response is not valid JSON")
        if not isinstance(body, Mapping):
            return self._failure(kind, "parse", status, "response body is not an object")

        code = body.get("code")
        if code is not None and str(code) != "200":
            return self._failure(
                kind, "upstream", status, f"provider code={code}"
            )
        return self._success(kind, body)

    def _success(self, kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        fetched = _now_iso()
        return {
            "ok": True,
            "source": "qweather",
            "kind": kind,
            "data_tier": "verified",
            "fetched_at": fetched,
            "provenance": {"source": "qweather", "date": fetched[:10]},
            "payload": dict(payload),
        }

    def _failure(
        self,
        kind: str,
        category: str,
        http_status: int | None,
        raw_message: str,
    ) -> dict[str, Any]:
        """结构化失败形态（降级出口）——message 全量脱敏，键值零泄漏。"""
        return {
            "ok": False,
            "source": "qweather",
            "kind": kind,
            "data_tier": "unverified",
            "fetched_at": _now_iso(),
            "error": {
                "category": category,
                "http_status": http_status,
                "message": redact_secret_text(raw_message, self._api_key),
            },
            "fallback_hint": FALLBACK_HINT,
        }

    @staticmethod
    def _echo(payload: dict[str, Any], location_id: str) -> dict[str, Any]:
        """业务 payload 附位置回显（溯源消费面用；不覆盖供应侧同名键）。"""
        payload.setdefault("location_id", location_id)
        return payload

    # ---- 端点面（探针⑤矩阵——geo/now/24h/daily/warning；indices 不接）----

    async def geo_lookup(
        self, location: str, *, adm: str | None = None, lang: str | None = None
    ) -> dict[str, Any]:
        """城市查找 `/geo/v2/city/lookup`（境内+出境；出境 id 五字符形态如实承载）。"""
        params = {"location": location}
        if adm:
            params["adm"] = adm
        if lang:
            params["lang"] = lang
        return await self._get("geo", "/geo/v2/city/lookup", params)

    async def weather_now(self, location_id: str) -> dict[str, Any]:
        """实况 `/v7/weather/now`。"""
        envelope = await self._get("now", "/v7/weather/now", {"location": location_id})
        if envelope.get("ok") is True:
            envelope["payload"] = self._echo(dict(envelope["payload"]), location_id)
        return envelope

    async def weather_24h(self, location_id: str) -> dict[str, Any]:
        """24 小时逐时 `/v7/weather/24h`（hourly 含 pop 降水概率）。"""
        envelope = await self._get("hourly_24h", "/v7/weather/24h", {"location": location_id})
        if envelope.get("ok") is True:
            envelope["payload"] = self._echo(dict(envelope["payload"]), location_id)
        return envelope

    async def weather_daily(self, location_id: str, forecast_days: int) -> dict[str, Any]:
        """按 forecast_days 桶选 7d/15d/30d 端点并切片（30d 帽 10 天防尾段失真）。

        短返回自适应（探针修正 6——按 `daily` 实际条数出，不硬凑不编造）。
        """
        days = max(1, min(_DAYS_HARD_MAX, int(forecast_days)))
        bucket = _daily_endpoint(days)
        cap = min(days, _DAYS_30D_CAP) if bucket == "30d" else days
        envelope = await self._get(
            f"daily:{bucket}", f"/v7/weather/{bucket}", {"location": location_id}
        )
        if envelope.get("ok") is not True:
            return envelope
        payload = dict(envelope["payload"])
        daily = payload.get("daily")
        payload["daily"] = [dict(row) for row in daily[:cap]] if isinstance(daily, list) else []
        payload["requested_days"] = int(forecast_days)
        payload["endpoint"] = bucket
        envelope["payload"] = self._echo(payload, location_id)
        return envelope

    async def warning_now(self, location_id: str, *, overseas: bool = False) -> dict[str, Any]:
        """预警 `/v7/warning/now` 仅境内；出境=结构性不支持→结构化空预警不报错。

        - `overseas=True`：零请求直出空预警（探针实证出境恒 400 Data Not Available，
          免费层配额纪律——不盲打已知不支持面）；
        - 出境 id 直调撞 400：同样转结构化空预警（`structural_unsupported=True`）。
        """
        if overseas:
            return self._empty_warning(location_id)
        envelope = await self._get("warning", "/v7/warning/now", {"location": location_id})
        if envelope.get("ok") is not True and envelope.get("error", {}).get("category") == "param":
            # 400（Data Not Available / Invalid Parameter）=结构性不支持——空预警不报错
            return self._empty_warning(location_id)
        if envelope.get("ok") is True:
            envelope["payload"] = self._echo(dict(envelope["payload"]), location_id)
        return envelope

    def _empty_warning(self, location_id: str) -> dict[str, Any]:
        fetched = _now_iso()
        return {
            "ok": True,
            "source": "qweather",
            "kind": "warning",
            "data_tier": "verified",
            "fetched_at": fetched,
            "provenance": {"source": "qweather", "date": fetched[:10]},
            "payload": {
                "location_id": location_id,
                "warning": [],
                "structural_unsupported": True,
                "note": "provider does not supply warnings for this location (overseas)",
            },
        }


def _now_iso() -> str:
    """UTC ISO 时间戳（溯源 date=fetched_at[:10]；轮内时间权威在服务端）。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def qweather_ready() -> bool:
    """通道就绪门：QWEATHER_API_URL + QWEATHER_API_KEY 双指针在场（空值=缺失）。

    供批次 4 专家装配面/降级链消费（读 settings 单例——密钥语义不进进程环境，
    registry.credential_ready 同款纪律）；值绝不外泄。
    """
    from app.core.config import mcp_settings

    url = str(mcp_settings.qweather_api_url or "").strip()
    key = mcp_settings.qweather_api_key.get_secret_value().strip()
    return bool(url) and bool(key)

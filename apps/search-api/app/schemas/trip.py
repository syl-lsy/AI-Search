"""TripPlan 契约模型族（travel 批次 4——钉定书 §二落地；REQ-079/M8/ADR-026）。

契约溯源（冻结面，不改语义）：
- 钉定书 `docs/research/travel-b4-interface-sheet-20261231.md` §二：族结构 /
  溯源纪律 / 枚举面（pace 三值、archetype 六值、transport.leg 双腿）为本文件
  权威；**字段级明细以立项 §3.3 + 外部技能 trip-data.schema 蓝本为准**
  （travel-initiation-20261129.md §3.3）；
- **溯源对 (source, date) 强制**：凡 range/amount/rating/operatingStatus/weather
  一律成对强制（``Provenance`` 双字段必填、``PriceInfo`` 四元组必填）——技能
  「数据可溯源硬约束」的结构化形态，与项目引用溯源铁律同构；
- **GCJ-02 全链路**（R72 注记）：``GeoPoint`` docstring 钉坐标系——高德 MCP 原生
  输出 → TripPlan 存储 → 前端高德 JS API 打点，零转换损耗；
- **机械断言不进模型校验器**：双腿齐（r1/r2）/每日恰一主锚（r3）/坐标 ∈ bbox
  （r5）下沉冲突引擎（`app/agent/nodes/travel_conflict.py`）——立项 §3.3 钉字，
  防模型侧校验失败误伤结构化输出回喂；模型只做字段级校验；
- artifact JSON 形态 = ``TripPlan.to_artifact()``（= ``model_dump(by_alias=True)``，
  camelCase——钉定书 §二骨架键名 startDate/leadAnchor/researchLinks 同源）；
  契约 §1.9 trip 行（content_type='application/json'）同源；
- **专家 response_format=域捆绑模型四件**（钉定书 §二 Expert bundles）：
  TransportExpertOutput / HotelExpertOutput / AttractionExpertOutput（含
  weatherHints）/ DiningExpertOutput（含 specialties）——create_agent
  response_format 单 schema 限制，dining 双卡、多卡域必须捆绑。

**分层注（钉定书 §二）**：本文件是首次开设的 agent→schemas 受控依赖边（仅 trip
族）——TripPlan 族 40+ 字段被 response_format / artifact JSON / 批次 6 api.d.ts
镜像三面消费，单一事实源即本文件（双源禁令随钉定书废止，仅 trip 族）；schemas
为叶 DTO 层，分层链 ``api→services→agent→config_center`` 不被打破。

**构建决策登记（蓝本不在仓，字段级选择的明示面——归 architect 批次收尾批注）**：
1. ``Slot.duration_min``（缺省 60）：r4「日有效时长 ≥ Σ(slot+buffer)」与 r11
   「连续户外时长」需要 slot 时长承载，蓝本 slot 时间线语义的必需件；
2. ``TripPlan.attractions/dining/specialties`` 三个卡列表承载位：钉定书 §二骨架
   未列出，但 r7（booking）/r8（operatingStatus）/r9 与前端卡片渲染需消费完整
   卡对象——比照 transport/hotels 顶层列表形态补齐；
3. ``TransportCard.recommended_arrival/hard_cutoff`` 双锚：r1/r2 时刻锚定消费面
   （立项 §3.4 表判据字段）；
4. ``Backup.with_``：Python 关键字 ``with`` 的字段名转义，序列化别名恒 ``with``
   （钉定书 §二 Backup{trigger, replaces, with} 契约键名）。
"""

from typing import Annotated, Any, Literal

from pydantic import (
    AliasGenerator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)
from pydantic.alias_generators import to_camel

__all__ = [
    "AttractionCard",
    "AttractionExpertOutput",
    "Backup",
    "BBox",
    "BookingInfo",
    "Budget",
    "BudgetItem",
    "DataSource",
    "DayPlan",
    "DiningCard",
    "DiningExpertOutput",
    "GeoPoint",
    "HotelCard",
    "HotelExpertOutput",
    "OperatingStatus",
    "Party",
    "PriceInfo",
    "Provenance",
    "Rating",
    "SelfDriveInfo",
    "Slot",
    "SpecialtyCard",
    "Destination",
    "TransportCard",
    "TransportExpertOutput",
    "TripPlan",
    "WeatherDay",
    "WeatherHint",
]

# ── 纯逻辑值域常量（配置三分法归代码层）──

#: TripPace 三值（立项 §3.3 / nacos-config §3 travel.conflict.density_limits 键域）
Pace = Literal["leisurely", "standard", "compact"]

#: DayPlan.archetype 六值（立项 §3.3 封闭枚举
#: arrival|city|day-trip|weather-buffer|food-day|departure）
Archetype = Literal["arrival", "city", "day-trip", "weather-buffer", "food-day", "departure"]

#: TransportCard.leg 双腿值域（钉定书 §二「leg: Literal[outbound|return] 双腿」；
#: 双腿齐=引擎 r1/r2 机械断言面——模型只锁值域）
TransportLeg = Literal["outbound", "return"]

#: ISO 日期（YYYY-MM-DD）；时刻（HH:MM）——引擎时间算术的确定性承载
DateString = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
TimeString = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]

#: URL 协议白名单（项目安全铁律 http/https——dataSources/researchLinks 消费面）
UrlString = Annotated[str, StringConstraints(pattern=r"^https?://\S+$")]


def _camel_config() -> ConfigDict:
    """camelCase 序列化别名 + 字段名双向填充（validate 接受 snake/camel 两形态）。"""
    return ConfigDict(
        populate_by_name=True,
        alias_generator=AliasGenerator(validation_alias=to_camel, serialization_alias=to_camel),
    )


# ── 基础件 ──


class Provenance(BaseModel):
    """溯源对 (source, date)——凡 range/amount/rating/operatingStatus/weather 一律
    成对强制（钉定书 §二溯源纪律；date=该来源数据的获取/快照日，ISO 形态）。"""

    model_config = _camel_config()

    source: str = Field(min_length=1, description="来源标识（fliggy/amap/web/url 域名等）")
    date: DateString = Field(description="来源数据获取日（ISO YYYY-MM-DD）")


class GeoPoint(BaseModel):
    """GCJ-02 坐标点——坐标系注记（R72）：全链路零转换（高德 MCP 原生输出 →
    TripPlan 存储 → 前端高德 JS API 打点），禁与 WGS-84 混用（立项 §3.3 坐标口径）。

    值域锁经纬度合法区间；「坐标 ∈ destination.bbox」的机械断言归冲突引擎 r5。
    """

    model_config = _camel_config()

    lng: float = Field(ge=-180.0, le=180.0, description="经度（GCJ-02）")
    lat: float = Field(ge=-90.0, le=90.0, description="纬度（GCJ-02）")


class BBox(BaseModel):
    """目的地包围盒（GCJ-02）——对角两点；r5 地理一致性的判定域。"""

    model_config = _camel_config()

    sw: GeoPoint
    ne: GeoPoint


class PriceInfo(BaseModel):
    """价格区间 + (range, currency, source, date) 四元组强制（钉定书 §二
    「(range,currency,source,date) 溯源对强制」——TransportCard 消费形态）。"""

    model_config = _camel_config()

    range: str = Field(min_length=1, description="价格区间（如 800-1200）")
    currency: str = Field(min_length=1, description="币种（如 CNY）")
    source: str = Field(min_length=1, description="报价来源")
    date: DateString = Field(description="报价获取日")


class Rating(BaseModel):
    """评分值 + 溯源对强制（凡 rating 一律带 (source, date)）。"""

    model_config = _camel_config()

    score: float = Field(ge=0.0, le=5.0)
    source: str = Field(min_length=1)
    date: DateString


class OperatingStatus(BaseModel):
    """营业状态（DiningCard 消费面）——verified 之外一律带溯源对；closedDays 撞
    出行日=引擎 r8 判定域。"""

    model_config = _camel_config()

    verified: bool = Field(description="营业状态是否已验证（False=引擎 r8 硬冲突面）")
    closed_days: list[str] = Field(default_factory=list, description="休业日（monday/周一等别名形态）")
    provenance: Provenance


class BookingInfo(BaseModel):
    """预订可行性（AttractionCard/HotelCard 消费面）——must_book_by/release 日期
    vs 出行日=引擎 r7 判定域；status 为自由文本（未钉封闭枚举，禁私造枚举面）。"""

    model_config = _camel_config()

    status: str = Field(min_length=1, description="预订状态描述（自由文本）")
    must_book_by: DateString | None = Field(default=None, description="最晚预订日（早于出行日=提前量不足）")
    release: DateString | None = Field(default=None, description="放票/开售日（晚于到访日=预订不可行）")
    provenance: Provenance | None = None


class Party(BaseModel):
    """同行人（children=年龄段整值列表；含婴幼儿 ≤3 岁=引擎 r11 判定域）。"""

    model_config = _camel_config()

    adults: int = Field(default=1, ge=0)
    children: list[int] = Field(default_factory=list, description="儿童年龄段（周岁，0-17）")
    note: str | None = None

    @field_validator("children")
    @classmethod
    def _ages_in_range(cls, value: list[int]) -> list[int]:
        for age in value:
            if not 0 <= age <= 17:
                raise ValueError("children 年龄段须在 0-17 周岁内")
        return value


class Destination(BaseModel):
    """目的地（name + GCJ-02 包围盒）。"""

    model_config = _camel_config()

    name: str = Field(min_length=1)
    bbox: BBox


# ── 五域卡 ──


class TransportCard(BaseModel):
    """交通卡（9 字段 + leg 双腿；(range,currency,source,date) 溯源四元组强制）。

    双锚：``recommended_arrival``=出发日进城可用时刻（引擎 r1 向前锚）、
    ``hard_cutoff``=返程日硬截止（引擎 r2 向后锚）——立项 §3.4 规则 1/2 判据字段。
    """

    model_config = _camel_config()

    leg: TransportLeg
    date: DateString
    from_station: str = Field(min_length=1, description="出发地（站/场/港）")
    to_station: str = Field(min_length=1, description="到达地（站/场/港）")
    depart_time: TimeString
    arrive_time: TimeString
    carrier: str = Field(min_length=1, description="承运（航司/铁路局）")
    trip_no: str = Field(min_length=1, description="航班号/车次号")
    price: PriceInfo
    recommended_arrival: TimeString | None = Field(default=None, description="进城可用时刻（outbound 锚）")
    hard_cutoff: TimeString | None = Field(default=None, description="返程硬截止（return 锚）")


class HotelCard(BaseModel):
    """酒店卡（8 字段 + coord：GCJ-02）——预订可行性与备选酒店切换=引擎 r7 判定域。"""

    model_config = _camel_config()

    name: str = Field(min_length=1)
    check_in: DateString
    check_out: DateString
    address: str = Field(min_length=1)
    price: PriceInfo
    rating: Rating | None = None
    amenities: list[str] = Field(default_factory=list)
    booking: BookingInfo | None = None
    coord: GeoPoint


class AttractionCard(BaseModel):
    """景点卡（7 字段 + coord + booking.status）——must_book_by/release=引擎 r7；
    「每日恰一主锚」机械断言在引擎 r3（lead_anchor 与 slot 名匹配），本模型不锁。"""

    model_config = _camel_config()

    name: str = Field(min_length=1)
    city: str = Field(min_length=1)
    visit_date: DateString | None = None
    rating: Rating | None = None
    price: PriceInfo | None = None
    tips: list[str] = Field(default_factory=list)
    booking: BookingInfo
    coord: GeoPoint


class DiningCard(BaseModel):
    """餐饮卡（4+ 字段 + operatingStatus 强制）——营业状态强制验证（Strict 层禁
    编造）：verified=False=引擎 r8 硬冲突面（换 backup/调 slot 日期）。"""

    model_config = _camel_config()

    name: str = Field(min_length=1)
    city: str = Field(min_length=1)
    address: str = Field(min_length=1)
    signature: str | None = Field(default=None, description="签名菜（优先面）")
    price: PriceInfo | None = None
    rating: Rating | None = None
    operating_status: OperatingStatus


class SpecialtyCard(BaseModel):
    """特产卡（8 字段）。"""

    model_config = _camel_config()

    name: str = Field(min_length=1)
    origin: str = Field(min_length=1, description="产地")
    price: PriceInfo
    rating: Rating | None = None
    where_to_buy: str = Field(min_length=1, description="购买地点")
    shipping_note: str | None = Field(default=None, description="邮寄/携带提示")
    timing_hint: str | None = Field(default=None, description="时令提示")
    note: str | None = None


# ── 逐日行程 ──


class Slot(BaseModel):
    """slot 时间线段（coord=GCJ-02；buffer_min=段前换乘缓冲；duration_min=段时长
    ——构建决策 #1，r4/r11 消费面；researchLinks 引用 [n]↔dataSources 面）。"""

    model_config = _camel_config()

    period: str = Field(min_length=1, description="时段标签（morning/afternoon/evening 等自由形态）")
    name: str = Field(min_length=1)
    time: TimeString = Field(description="开始时刻（HH:MM）")
    coord: GeoPoint
    buffer_min: int = Field(default=15, ge=0, le=240, description="段前换乘缓冲（分钟）")
    duration_min: int = Field(default=60, ge=0, le=480, description="段时长（分钟）")
    research_links: list[UrlString] = Field(default_factory=list)


class SelfDriveInfo(BaseModel):
    """自驾强度（DayPlan.selfDrive）——driving_time vs ceiling_min=引擎 r9 判定域
    （intake ceiling 消费面）。"""

    model_config = _camel_config()

    driving_time: int = Field(ge=0, le=1440, description="当日自驾总时长（分钟）")
    ceiling_min: int = Field(ge=0, le=1440, description="用户可接受上限（分钟）")


class WeatherDay(BaseModel):
    """逐日天气（OQ-13）——溯源对强制；precip_prob/warning 超阈=引擎 r10（soft、
    缺省关）判定域；生活指数（穿衣/紫外线）走 TripPlan.reminders（OQ-13 削 indices）。"""

    model_config = _camel_config()

    summary: str = Field(min_length=1)
    temp_range: str = Field(min_length=1)
    precip_prob: int = Field(ge=0, le=100, description="降水概率（%）")
    wind: str = Field(min_length=1)
    warning: str | None = Field(default=None, description="灾害预警标志（非空=r10 触发面）")
    provenance: Provenance


class WeatherHint(BaseModel):
    """attraction 专家 weatherHints 条目（travel_weather 工具取得）——统筹折叠进
    days[].weather 前的中间形态（date 承载折叠对位键）。"""

    model_config = _camel_config()

    date: DateString
    summary: str = Field(min_length=1)
    temp_range: str | None = None
    precip_prob: int | None = Field(default=None, ge=0, le=100)
    wind: str | None = None
    warning: str | None = None
    provenance: Provenance


class BudgetItem(BaseModel):
    """预算分类项（amount=金额数值；带溯源对——凡 amount 一律 (source, date) 强制）。

    B4-06 评审修复：provenance 必填（原可空旁路与钉定书溯源纪律及本类 docstring
    相悖——对齐 Provenance/PriceInfo/Rating 已强制面；缺/None 均 ValidationError）。
    """

    model_config = _camel_config()

    category: str = Field(min_length=1)
    amount: float = Field(ge=0.0)
    currency: str = Field(default="CNY", min_length=1)
    provenance: Provenance


class Budget(BaseModel):
    """预算块——overage_percent>15%=引擎 r6 硬冲突（须 HITL，MVP 不自动修）判定域。"""

    model_config = _camel_config()

    region_band: str = Field(default="", description="区域消费档（自由形态）")
    categories: list[BudgetItem] = Field(default_factory=list)
    hidden_costs: list[str] = Field(default_factory=list)
    stated_budget: Provenance | None = None
    overage_percent: float = Field(default=0.0, ge=0.0, le=10.0, description="超支比例（0.15=15%）")


class Backup(BaseModel):
    """预置替补（trigger→replaces→with）——r5/r7/r8 修复动作的消费面。

    ``with`` 为 Python 关键字：字段名 ``with_``、序列化别名恒 ``with``（构建决策
    #4——本模型不走 camelCase 生成器，显式 alias 固定契约键名）。
    """

    model_config = ConfigDict(populate_by_name=True)

    trigger: str = Field(min_length=1, description="触发条件描述")
    replaces: str = Field(min_length=1, description="被替换项名（卡名/slot 名精确匹配）")
    with_: str = Field(alias="with", min_length=1, description="替补项名")


class DataSource(BaseModel):
    """数据源条目（[n] 内联引用编号面——researchLinks/answer_md 引用对位）。"""

    model_config = _camel_config()

    ref_no: int = Field(ge=1)
    url: UrlString = Field(description="协议白名单 http/https（安全铁律）")
    title: str = Field(min_length=1)
    date: DateString


class DayPlan(BaseModel):
    """逐日计划——archetype 六值封闭枚举；lead_anchor=每日恰一主锚（引擎 r3 机械
    断言面，模型不锁匹配）；weather=OQ-13 逐日天气（溯源对强制）。"""

    model_config = _camel_config()

    date: DateString
    weekday: str = Field(default="", description="星期标注（引擎按 date 重算，不采信自报值）")
    archetype: Archetype
    lead_anchor: str = Field(default="", description="当日主锚名（恰一——r3 判定域）")
    slots: list[Slot] = Field(default_factory=list)
    attractions: list[str] = Field(default_factory=list)
    dining: list[str] = Field(default_factory=list)
    specialties: list[str] = Field(default_factory=list)
    self_drive: SelfDriveInfo | None = None
    weather: WeatherDay | None = None


# ── TripPlan 根 ──


class TripPlan(BaseModel):
    """TripPlan 根对象（钉定书 §二骨架；artifact JSON=``to_artifact()`` camelCase）。

    attractions/dining/specialties 三个卡列表承载位为构建决策 #2（骨架未列出、
    r7/r8/r9 与前端渲染的必需消费面）；disclosures=批次 4 扩展（硬冲突/未验证域
    出票标注面）；reminders 含天气 uvIndex/穿衣推导（OQ-13 削 indices）。
    """

    model_config = _camel_config()

    title: str = Field(min_length=1)
    start_date: DateString
    end_date: DateString
    destination: Destination
    theme: list[str] = Field(default_factory=list)
    pace: Pace = "standard"
    party: Party = Field(default_factory=Party)
    assumptions: list[str] = Field(default_factory=list)
    transport: list[TransportCard] = Field(default_factory=list)
    hotels: list[HotelCard] = Field(default_factory=list)
    attractions: list[AttractionCard] = Field(default_factory=list)
    dining: list[DiningCard] = Field(default_factory=list)
    specialties: list[SpecialtyCard] = Field(default_factory=list)
    days: list[DayPlan] = Field(default_factory=list)
    budget: Budget = Field(default_factory=Budget)
    safety: list[str] = Field(default_factory=list)
    backups: list[Backup] = Field(default_factory=list)
    reminders: list[str] = Field(default_factory=list)
    data_sources: list[DataSource] = Field(default_factory=list)
    disclaimer: str = ""
    disclosures: list[str] = Field(default_factory=list, description="批次 4 扩展：硬冲突/未验证域出票标注面")

    def to_artifact(self) -> dict[str, Any]:
        """artifact JSON 形态（camelCase 契约面——TripItineraryView/api.d.ts 批次 6
        镜像同源；TripPlan.model_validate(artifact) 回灌幂等）。"""
        return self.model_dump(by_alias=True)


# ── 专家 response_format 域捆绑模型（钉定书 §二 Expert bundles）──


class TransportExpertOutput(BaseModel):
    """transport 专家 response_format（多卡域捆绑——create_agent 单 schema 限制）。"""

    model_config = _camel_config()

    transport: list[TransportCard] = Field(default_factory=list)


class HotelExpertOutput(BaseModel):
    """hotel 专家 response_format。"""

    model_config = _camel_config()

    hotels: list[HotelCard] = Field(default_factory=list)


class AttractionExpertOutput(BaseModel):
    """attraction 专家 response_format——weatherHints 经 travel_weather 取得，统筹
    折叠进 days[].weather（对位键 WeatherHint.date）。"""

    model_config = _camel_config()

    attractions: list[AttractionCard] = Field(default_factory=list)
    weather_hints: list[WeatherHint] = Field(default_factory=list)


class DiningExpertOutput(BaseModel):
    """dining 专家 response_format——dining 双卡域捆绑（餐饮 + 特产）。"""

    model_config = _camel_config()

    dining: list[DiningCard] = Field(default_factory=list)
    specialties: list[SpecialtyCard] = Field(default_factory=list)

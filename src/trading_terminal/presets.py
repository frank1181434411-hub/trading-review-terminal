"""Editable catalog defaults. No template represents a broker's confirmed terms."""

from dataclasses import dataclass
from functools import cache
from zoneinfo import available_timezones


@dataclass(frozen=True)
class Choice:
    label: str
    value: str
    aliases: tuple[str, ...] = ()


CURRENCIES = tuple(
    Choice(f"{code} · {name}", code, (name,))
    for code, name in (
        ("CNY", "人民币"),
        ("USD", "美元"),
        ("HKD", "港元"),
        ("EUR", "欧元"),
        ("JPY", "日元"),
        ("GBP", "英镑"),
        ("CHF", "瑞士法郎"),
        ("AUD", "澳元"),
        ("CAD", "加元"),
        ("NZD", "新西兰元"),
        ("SGD", "新加坡元"),
        ("CNH", "离岸人民币"),
    )
)
COMMON_ZONES = (
    ("Asia/Shanghai", "上海"),
    ("Asia/Hong_Kong", "香港"),
    ("Asia/Tokyo", "东京"),
    ("Asia/Singapore", "新加坡"),
    ("America/New_York", "纽约"),
    ("America/Chicago", "芝加哥"),
    ("Europe/London", "伦敦"),
    ("Europe/Paris", "巴黎"),
    ("Australia/Sydney", "悉尼"),
    ("Etc/UTC", "协调世界时"),
)


@cache
def timezone_choices():
    names = dict(COMMON_ZONES)
    popular = tuple(Choice(f"{zone} · {city}", zone, (city,)) for zone, city in COMMON_ZONES)
    return popular + tuple(Choice(zone, zone) for zone in sorted(available_timezones() - names.keys()))


PLATFORMS = tuple(
    Choice(n, n, aliases)
    for n, aliases in (
        ("MetaTrader 5", ("MT5",)),
        ("MetaTrader 4", ("MT4",)),
        ("Trader Workstation", ("TWS",)),
        ("富途牛牛", ("moomoo",)),
        ("同花顺", ()),
        ("通达信", ()),
        ("文华财经", ()),
        ("快期", ("Q7",)),
    )
)
BROKERS = tuple(
    Choice(n, n, aliases)
    for n, aliases in (
        ("盈透证券", ("IBKR", "Interactive Brokers")),
        ("富途证券", ()),
        ("华泰证券", ()),
        ("中信证券", ()),
        ("国泰海通", ()),
        ("永安期货", ()),
        ("南华期货", ()),
        ("中信期货", ()),
        ("OANDA", ()),
        ("IG", ()),
    )
)
MARKETS = ("黄金及贵金属", "外汇", "股票", "股指", "商品期货", "股指期货", "自定义")
EXCHANGES = tuple(
    Choice(f"{code} · {name}", code, (name, short))
    for code, name, short in (
        ("OTC", "场外市场", "场外"),
        ("SSE", "上海证券交易所", "上交所"),
        ("SZSE", "深圳证券交易所", "深交所"),
        ("BSE", "北京证券交易所", "北交所"),
        ("HKEX", "香港交易所", "港交所"),
        ("SHFE", "上海期货交易所", "上期所"),
        ("DCE", "大连商品交易所", "大商所"),
        ("CZCE", "郑州商品交易所", "郑商所"),
        ("CFFEX", "中国金融期货交易所", "中金所"),
        ("INE", "上海国际能源交易中心", "上期能源"),
        ("GFEX", "广州期货交易所", "广期所"),
        ("NYSE", "纽约证券交易所", "纽交所"),
        ("NASDAQ", "纳斯达克", ""),
        ("CME", "芝加哥商业交易所", ""),
    )
)


@dataclass(frozen=True)
class AccountPreset:
    label: str
    currency: str
    zone: str
    platform: str
    market: str


ACCOUNT_PRESETS = {
    "fx": AccountPreset("国际黄金／外汇账户", "USD", "America/New_York", "MetaTrader 5", "外汇"),
    "equity": AccountPreset("国内 A 股账户", "CNY", "Asia/Shanghai", "同花顺", "股票"),
    "futures": AccountPreset("国内期货账户", "CNY", "Asia/Shanghai", "快期", "商品期货"),
    "custom": AccountPreset("自定义账户", "CNY", "Asia/Shanghai", "", "自定义"),
}


@dataclass(frozen=True)
class InstrumentPreset:
    code: str
    name: str
    market: str
    currency: str
    exchange: str
    quantity_unit: str
    multiplier: str
    size: str
    tick: str
    price_point: str
    aliases: tuple[str, ...] = ()

    def defaults(self):
        local = self.exchange not in {"OTC", "NYSE", "NASDAQ", "CME", "HKEX"}
        zone = (
            "Asia/Shanghai"
            if local
            else "Asia/Hong_Kong"
            if self.exchange == "HKEX"
            else "America/Chicago"
            if self.exchange == "CME"
            else "America/New_York"
        )
        step = "0.01" if self.exchange == "OTC" else "1"
        calendar = {"SSE": "XSHG", "HKEX": "XHKG", "NYSE": "XNYS"}.get(self.exchange, "")
        return dict(
            code=self.code,
            name=self.name,
            market=self.market,
            currency=self.currency,
            exchange=self.exchange,
            quote=self.currency,
            quantity_unit=self.quantity_unit,
            multiplier=self.multiplier,
            size=self.size,
            tick=self.tick,
            price_point=self.price_point,
            min_qty=step,
            step=step,
            zone=zone,
            calendar=calendar,
        )


def fx(code, label, tick, aliases=()):
    return InstrumentPreset(code, label, "外汇", code[3:], "OTC", "手", "1", "100000", tick, tick, aliases)


def equity(code, label, exchange, currency="CNY", aliases=()):
    tick = "0.01" if exchange != "HKEX" else ""
    return InstrumentPreset(code, label, "股票", currency, exchange, "股", "1", "1", tick, tick, aliases)


def futures(code, label, exchange, size, tick, point, aliases=()):
    market = "股指期货" if exchange == "CFFEX" else "商品期货"
    multiplier, units = (size, "1") if market == "股指期货" else ("1", size)
    return InstrumentPreset(
        code, label, market, "CNY", exchange, "手", multiplier, units, tick, point, aliases
    )


INSTRUMENT_PRESETS = (
    InstrumentPreset(
        "XAUUSD",
        "现货黄金",
        "黄金及贵金属",
        "USD",
        "OTC",
        "手",
        "1",
        "100",
        "0.01",
        "0.01",
        ("黄金", "GOLD", "XAU/USD"),
    ),
    InstrumentPreset(
        "XAGUSD",
        "现货白银",
        "黄金及贵金属",
        "USD",
        "OTC",
        "手",
        "1",
        "5000",
        "0.001",
        "0.001",
        ("白银", "SILVER", "XAG/USD"),
    ),
    fx("EURUSD", "欧元兑美元", "0.00001", ("EUR/USD", "欧元")),
    fx("GBPUSD", "英镑兑美元", "0.00001", ("GBP/USD",)),
    fx("USDJPY", "美元兑日元", "0.001", ("USD/JPY",)),
    fx("USDCHF", "美元兑瑞郎", "0.00001", ("USD/CHF",)),
    fx("USDCAD", "美元兑加元", "0.00001", ("USD/CAD",)),
    fx("AUDUSD", "澳元兑美元", "0.00001", ("AUD/USD",)),
    fx("NZDUSD", "纽元兑美元", "0.00001", ("NZD/USD",)),
    fx("EURJPY", "欧元兑日元", "0.001", ("EUR/JPY",)),
    equity("600519", "贵州茅台", "SSE", aliases=("600519.SH", "SH600519")),
    equity("600036", "招商银行", "SSE", aliases=("600036.SH",)),
    equity("000001", "平安银行", "SZSE", aliases=("000001.SZ", "SZ000001")),
    equity("000858", "五粮液", "SZSE", aliases=("000858.SZ",)),
    equity("300750", "宁德时代", "SZSE", aliases=("300750.SZ",)),
    equity("0700", "腾讯控股", "HKEX", "HKD", ("0700.HK", "00700")),
    equity("AAPL", "苹果", "NASDAQ", "USD", ("Apple",)),
    equity("MSFT", "微软", "NASDAQ", "USD", ("Microsoft",)),
    futures("AU", "沪金期货", "SHFE", "1000", "0.02", "0.01", ("沪金", "SHFE.AU")),
    futures("AG", "沪银期货", "SHFE", "15", "1", "1", ("沪银", "SHFE.AG")),
    futures("CU", "沪铜期货", "SHFE", "5", "10", "1", ("沪铜", "SHFE.CU")),
    futures("RB", "螺纹钢期货", "SHFE", "10", "1", "1", ("螺纹钢", "SHFE.RB")),
    futures("M", "豆粕期货", "DCE", "10", "1", "1", ("豆粕", "DCE.M")),
    futures("SC", "原油期货", "INE", "1000", "0.1", "0.01", ("国内原油", "INE.SC")),
    futures("IF", "沪深 300 股指期货", "CFFEX", "300", "0.2", "1", ("沪深300", "CFFEX.IF")),
    futures("IC", "中证 500 股指期货", "CFFEX", "200", "0.2", "1", ("中证500", "CFFEX.IC")),
    futures("IM", "中证 1000 股指期货", "CFFEX", "200", "0.2", "1", ("中证1000", "CFFEX.IM")),
)
INSTRUMENT_ALIASES = {
    token.strip().casefold(): preset
    for preset in INSTRUMENT_PRESETS
    for token in (preset.code, preset.name, *preset.aliases)
}


def find_instrument_preset(query):
    return INSTRUMENT_ALIASES.get(query.strip().casefold())


def tag_presets():
    return (
        ("正确标签", "遵守交易计划", {}),
        ("正确标签", "按计划止损", {}),
        ("正确标签", "控制仓位", {}),
        ("正确标签", "按规则等待确认", {}),
        ("错误标签", "追涨杀跌", {}),
        ("错误标签", "超计划加仓", {}),
        ("错误标签", "移动止损扩大风险", {}),
        ("错误标签", "冲动入场", {}),
        ("数值检定", "首笔入场价符合计划", {"field": "first_entry", "operator": "接近", "tolerance": "0"}),
        ("数值检定", "开仓数量未超计划", {"field": "opened_qty", "operator": "不高于", "tolerance": "0"}),
        ("数值检定", "风险金额未超计划", {"field": "risk", "operator": "不高于", "tolerance": "0"}),
    )

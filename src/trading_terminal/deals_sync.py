from datetime import UTC, datetime, timedelta

from .finance import number
from .market_sync import TERMINAL_LOCK
from .providers import MetaTrader


def executions(deals, api, task):
    for fill in deals:
        task.check()
        if fill.type not in (api.DEAL_TYPE_BUY, api.DEAL_TYPE_SELL):
            continue
        if fill.entry not in (api.DEAL_ENTRY_IN, api.DEAL_ENTRY_OUT, api.DEAL_ENTRY_OUT_BY):
            raise ValueError(f"MT5 成交 {fill.ticket} 含合并反手，需要先拆成可验证的独立开平记录")
        if fill.position_id <= 0 or fill.ticket <= 0 or not fill.symbol or number(fill.volume) <= 0:
            raise ValueError("MT5 返回的成交编号、品种或数量无效")
        side = "open" if fill.entry == api.DEAL_ENTRY_IN else "close"
        sign = 1 if fill.type == api.DEAL_TYPE_BUY else -1
        stamp = datetime.fromtimestamp(fill.time_msc / 1000 if fill.time_msc else fill.time, UTC)
        yield {
            "external_id": str(fill.position_id),
            "execution_id": str(fill.ticket),
            "code": fill.symbol,
            "direction": sign if side == "open" else -sign,
            "timestamp": stamp,
            "side": side,
            "qty": str(fill.volume),
            "price": str(fill.price),
            "commission": str(-number(fill.commission)),
            "fee": str(-number(fill.fee)),
            "swap": str(fill.swap),
            "platform_pnl": str(fill.profit),
        }


def fetch_deals(start, end, path, task):
    if start >= end or end > datetime.now(UTC) or end - start > timedelta(days=366):
        raise ValueError("请选择有效的历史区间，跨度最多 366 天")
    task.report(0, 0, "正在查询 MetaTrader 5 历史成交")
    if not TERMINAL_LOCK.acquire(blocking=False):
        raise ValueError("另一项 MT5 作业仍在运行")
    try:
        with MetaTrader(path) as provider:
            rows = list(executions(provider.deals(start, end), provider.api, task))
            account = provider.request("account_info")
            for row in rows:
                row.update(cost_currency=account.currency, platform_currency=account.currency)
            return f"MT5 / {account.server} / {account.login}", rows
    finally:
        TERMINAL_LOCK.release()

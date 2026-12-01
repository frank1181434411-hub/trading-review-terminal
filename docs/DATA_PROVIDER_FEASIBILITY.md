# 行情源可行性

本机 Windows 11 x64 / Python 3.12.10 上安装并导入 MetaTrader5 5.0.6231。2026-12-01 运行官方初始化接口，返回 -10003。常见安装位置及当前进程未发现可连接终端。未取得已登录终端、历史订单、历史成交、真实 Tick 或 M1 数据，也未验证经纪商端的历史覆盖。官方 M1 数据受终端历史范围设置影响。

状态为尚未完成真实环境验证。行情回放、模拟撮合和自动策略回测保持未启用。MT4 官方支持账户历史 HTML 报告和 History Center 行情导出。当前成交导入支持归一化 CSV/XLSX，原生 MT4 HTML 和旧表自动映射待实现。

AKShare 1.20.70 开发探测实际读取了 A 股 600000 在 2024-11-01 至 2024-11-15 的 11 条日线，以及 RB2410 的 241 条历史日线。结果仅验证该次公开日线调用，对更宽区间、数据连续性及分钟/Tick 行情无结论。探测脚本未装入 EXE，也不改变 MT 门控。用户本地 CSV/XLSX 条形数据可独立验证并缓存。

- [MT5 官方 Python 接口](https://www.mql5.com/en/docs/python_metatrader5)
- [MT5 官方历史分钟 K 线](https://www.mql5.com/en/docs/python_metatrader5/mt5copyratesrange_py)
- [MT4 官方账户历史](https://www.metatrader4.com/en/trading-platform/help/overview/terminal/terminal_account_history)
- [MT4 官方 History Center](https://www.metatrader4.com/en/trading-platform/help/service/history_center)
- [AKShare 股票数据接口](https://akshare.akfamily.xyz/data/stock/stock.html)
- [AKShare 期货数据接口](https://akshare.akfamily.xyz/data/futures/futures.html)

# 行情源可行性

本机 Windows 11 x64 / Python 3.12.10 上已安装并导入 MetaTrader5 5.0.6231。2026-12-01 运行官方初始化接口，返回 -10003。常见安装位置及当前进程未发现可连接终端。未取得已登录终端、历史订单、历史成交、真实 Tick 或 M1 数据，也未验证经纪商的历史覆盖范围。

状态为尚未完成真实环境验证。回放、模拟撮合和自动策略回测保持未启用。没有生成模拟 Tick 或插值行情。MT4 官方支持账户历史 HTML 报告和 History Center 行情导出。当前手动导入仅支持归一化 CSV/XLSX 成交数据，原生 MT4 HTML 和旧表自动映射待实现。AKShare 尚未接入。

- [MT5 官方 Python 接口](https://www.mql5.com/en/docs/python_metatrader5)
- [MT5 官方历史分钟 K 线](https://www.mql5.com/en/docs/python_metatrader5/mt5copyratesrange_py)
- [MT4 官方账户历史](https://www.metatrader4.com/en/trading-platform/help/overview/terminal/terminal_account_history)
- [MT4 官方 History Center](https://www.metatrader4.com/en/trading-platform/help/service/history_center)

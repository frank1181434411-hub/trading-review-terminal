# 测试报告

执行环境为 Windows 11 x64、Python 3.12.10、独立虚拟环境、PySide6 6.10.1 和 PyInstaller 6.17.0。

- `.venv\Scripts\python.exe -m pytest -q -s` 通过 21 项测试。覆盖加权成本、跨日/跨年周期、点差滑点、资金流、真实日历规则、扩展字段、事务回滚、导入去重、截图、备份恢复、数据库迁移、桌面账户及成交、插件和 Excel。
- `.venv\Scripts\python.exe -m ruff check src tests migrations scripts main.py build_exe.py` 通过。
- 性能用例在临时 SQLite 库中写入 10,000 主交易和 20,000 子成交。一次实测写入 1.268 秒，读取和聚合 0.459 秒。
- `.venv\Scripts\python.exe scripts/verify_frozen.py` 用隔离工作区启动 Windows onedir 程序。通过 Qt 界面建立账户、主交易和子成交，重启后验证已保存净盈亏为 12，导出六 Sheet Excel 并验证嵌入的截图；纽约证券交易所提前收盘日历可在打包产物内运行；通过 MOD 管理页面授权工作区外置插件，重启验证页面及指标出现；安全模式启动通过。
- 从首轮 EXE 的隔离数据库复制一份 v1，运行新程序后通过 0002 升级，原主交易保留。
- pip check 通过。
- MT5 实机初始化返回 -10003，未验证真实订单或 Tick/M1。独立 AKShare 接口实际返回 A 股日线 11 行及期货日线 241 行。
- AI 请求未连接生产服务。未提供真实经纪商报告和旧版 47 字段 Excel 样本。

测试工作区及性能夹具与正式用户数据库隔离。

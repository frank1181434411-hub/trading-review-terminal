# 全市场交易复盘与策略回测终端

Windows 桌面软件。首先打开系统设置建立账户和品种，然后在交易记录建立主交易，添加开仓、加仓、减仓与平仓成交。复盘、Excel 导出、统计和 MOD 可离线使用。

- 双击 `dist/TradingReviewTerminal/TradingReviewTerminal.exe`。请保留程序目录中的 `_internal`。
- 开发启动用 `run.bat`。执行 `.venv\Scripts\python.exe -m pytest -q` 运行测试，执行 `build.bat` 打包。
- 默认数据库和用户文件位于项目目录的 `data`、`screenshots`、`exports`、`backups`、`mods` 等目录。
- 遇到 MOD 启动问题时可以用 `run.bat --safe-mode`。独立版也接受该参数。
- 把 `examples/example_mod` 放在独立版工作区的 `mods` 内，授权后重启。项目工作区已包含示例。
- 真实 MT4/MT5 行情尚未通过本机验证，行情回放和自动策略回测保持未启用。

详见 [使用指南](docs/USER_GUIDE.md)、[备份恢复](docs/BACKUP_RESTORE.md)、[已知限制](docs/KNOWN_LIMITATIONS.md) 和 [测试报告](docs/TEST_REPORT.md)。

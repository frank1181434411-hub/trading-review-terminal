# 全市场交易复盘与策略回测终端

第一阶段的账户向导、品种模板、标签字典及控件接口见 [基础设置开发说明](docs/SETTINGS_STAGE1.md)。

Windows 桌面软件。首先打开系统设置建立账户和品种，然后在交易记录建立主交易，添加开仓、加仓、减仓与平仓成交。复盘、Excel 导出、统计和 MOD 可离线使用。

- 双击 `dist/v1.1.0/TradingReviewTerminal/TradingReviewTerminal.exe`。请保留程序目录中的 `_internal`。
- 便携包位于 `dist/TradingReviewTerminal-1.1.0-win-x64.zip`，完整解压后双击包内 EXE。
- 开发启动用 `run.bat`。执行 `.venv\Scripts\python.exe -m pytest -q` 运行测试，执行 `build.bat` 打包，随后运行 `.venv\Scripts\python.exe scripts\package_windows.py` 生成并验证便携 ZIP。
- 默认数据库和用户文件位于项目目录的 `data`、`screenshots`、`exports`、`backups`、`mods` 等目录。
- 遇到 MOD 启动问题时可以用 `run.bat --safe-mode`。独立版也接受该参数。
- 把 `examples/example_mod` 放在独立版工作区的 `mods` 内，授权后重启。项目工作区已包含示例。
- MT5 同步在「数据导入导出」中发起。本机初始化仍返回 -10003，行情回放和自动策略回测保持未启用。导入真实 CSV/XLSX 后可在「历史行情图表」离线分析。
- 新增历史汇率、品种费率、固定开仓基准、每日净值快照、启动滚动备份及数据库与截图 ZIP 恢复，见 [系统更新](docs/SYSTEM_UPDATE.md)。

详见 [使用指南](docs/USER_GUIDE.md)、[备份恢复](docs/BACKUP_RESTORE.md)、[已知限制](docs/KNOWN_LIMITATIONS.md) 和 [测试报告](docs/TEST_REPORT.md)。

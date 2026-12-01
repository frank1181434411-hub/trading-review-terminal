# 系统修复进度

## 数值和表单

统一 Decimal 解析、金额上限、聚焦原值和失焦分组显示。新增字段级校验、简体中文表单按钮、滚动定位、滚轮保护和放弃更改确认。Ruff 与 24 项测试通过。

## 账务与历史基准

0003 迁移保留核心表和 MOD 接口，新增成交费用、历史汇率、订单状态、开仓基准、净值快照与标记历史。点差和滑点保留鉴别，不二次扣除。账户币种锁定，净值数据不足留空。支持显式交易所夜盘时段、首笔或加权开仓价检定、品种费率优先于账户值。

## 后台、缓存和备份

行情写入每 5,000 根一个 DuckDB Parquet 分片，按元数据裁剪查询；原始和前复权价格隔离。后台作业支持进度和协作式取消，AI 网络请求可中止。Excel 真正压缩嵌入图，图片超过 100 张切换为链接。新增带截图 ZIP 备份恢复，启动 SQLite 自动备份保留最近 7 份。

## 真实数据门控、回放和策略

MT5 同步保存有效合约规格与报价来源。真实 Tick 样本优先生成 30 秒，不可用时只读取真实 M1。标准 MT4 已平仓 HTML 和映射后的交易报告可导入。已验证原始数据才允许回放或调用独立策略子进程。本机 MT5 实测仍返回 -10003，门控维持关闭。36 项测试通过，包括降级、先后时序、保守撮合与强制终止策略。

## 界面与发行

新增截图多选上传、双击及滚轮缩放、标签分组搜索、周期树右键补录和撤销归档、账户与交易所时区联动。发布目录按版本隔离，Qt 简体中文资源随包安装。主数据库、截图、外部 MOD 继续使用工作区；仅运行时资源位于 _internal。

## 主要修改文件

| 模块 | 文件 |
| --- | --- |
| 输入与编辑 | src/trading_terminal/numeric.py、ui/common.py、ui/trade_dialog.py |
| 账务与迁移 | accounting.py、finance.py、store.py、periods.py、migrations/versions/0003_accounting.py |
| 后台、行情和恢复 | tasks.py、market.py、backup.py、bundle_backup.py、excel.py、ui/network.py |
| 数据同步、回放与策略 | providers.py、reports_import.py、market_sync.py、deals_sync.py、replay.py、strategy_worker.py、ui/history.py |
| 界面 | ui/journal.py、ui/analytics.py、ui/image_view.py、ui/tag_picker.py、ui/settings.py |
| 发行与验证 | build_exe.py、scripts/package_windows.py、scripts/verify_frozen.py、tests |

Python 模块路径以 src/trading_terminal 为基准。逐条状态见需求追踪、测试报告和已知限制。

# 需求追踪矩阵

## 数据库与底层架构第二阶段

- 并发读写、排队、关闭、旧库升级、幂等与失败恢复见 `test_database_stage2.py`。
- UTC 毫秒、经纪商时区、NTP 缓存、任务与工作区路径见 `test_time_tasks_paths_stage2.py`。GUI 的大规模统计走后台线程见 `test_gui_stage2.py`。
- 迁移与 API 兼容策略见 [第二阶段记录](DATABASE_STAGE2.md)。

## 基础设置第一阶段

控件、预设、账务公式与兼容性实现见 [第一阶段记录](SETTINGS_STAGE1.md)。对应自动化验证集中于 `tests/test_settings_stage1.py`，并运行现有全部测试。

## 1.1.0 增量更新

| 模块 | 状态及验证 |
| --- | --- |
| 数值编辑与校验 | 千分位、原始值、字段焦点、放弃提示及滚轮保护，见 test_numeric_form.py。 |
| 账务迁移与费用 | 0003–0005 迁移，成交分项费用、历史汇率、固定风险/权益、订单状态和日结快照，见 test_accounting_update.py、test_release_regressions.py。 |
| 后台任务与工作区安全 | Parquet 分片、Excel 压缩与原图链接、进度取消、SQLite 备份和 ZIP 恢复，见 test_storage_jobs.py。 |
| 数据入口 | MT5 官方成交和合约同步、标准 MT4 与映射 HTML/CSV/XLSX，见 test_import_transactions.py。MT5 实机初始化失败，生产经纪商权限未验证。 |
| 回放与回测 | 已测试真实行情门控、30 秒/M1 精度降级、逐根策略与子进程强制终止；缺少合格 MT 行情时禁用。 |
| 界面与 EXE | 截图、标签、周期菜单和交易时区已接入；版本化输出与便携 ZIP，实机结果见 TEST_REPORT.md。 |

## 原始交付基线

| 编号 | 需求 | 代码 | 测试 / 验证 | 状态 | 限制 |
| --- | --- | --- | --- | --- | --- |
| 01 | Windows、独立虚拟环境、版本配置、本地 Git | pyproject.toml、requirements.txt、main.py | Windows 启动检查、pip check | 已实现并通过测试 | Python 3.12 x64 |
| 02 | 核心库、SQLAlchemy 连接、Alembic、事务和索引 | database.py、migrations、store.py | test_foundation.py | 已实现并通过测试 | 数据访问采用显式 SQL |
| 03 | PySide6 导航和离线 GUI | ui/app.py、ui/theme.py | test_gui_and_plugins.py、verify_frozen.py | 已实现并通过测试 | 回放两入口未启用 |
| 04a | 主题、颜色、分页、排序、列操作、快捷键 | ui/common.py、ui/journal.py | test_gui_and_plugins.py、test_performance.py | 已实现并通过测试 | 排序限当前分页 |
| 04b | 复原各工作表列布局 | ui/common.py | — | 未实现 | 会话内可调整 |
| 05 | 多账户、资金分类、划转、联合汇率和独立余额/盈亏 | store.py、periods.py、ui/settings.py | test_store.py、test_reporting.py | 已实现并通过测试 | 手工录入固定汇率 |
| 06a | 多市场品种、合约乘数和每手数量 | store.py、finance.py、ui/settings.py | test_store.py、test_finance.py | 已实现并通过测试 | 线性金额公式 |
| 06b | 品种费税规则自动求值、Tick 步长强制校验 | ui/settings.py | — | 未实现 | 多数额外品种字段作为元数据保存 |
| 07 | 主单与任意成交、加权成本、跨日分批、反向拆单约束 | store.py、finance.py、ui/trade_dialog.py | test_finance.py、test_store.py、test_reporting.py | 已实现并通过测试 | 平台盈亏用于比对 |
| 08a | 四阶段表单、手工评级、截图、策略与 Checklist 定义 | review_fields.py、extensions.py、ui/trade_dialog.py | test_gui_and_plugins.py、test_store.py | 已实现并通过测试 | 阶段之间独立保存 |
| 08b | Checklist 逐项执行、评分标准应用、持仓净值轨迹 | — | — | 未实现 | MAE/MFE 可手工录入 |
| 09 | 扩展定义、标签、停用保留、动态规则及方向 | extensions.py、finance.py、ui/trade_dialog.py | test_store.py、test_finance.py、test_operational.py | 已实现并通过测试 | 检定结果按规则快照动态生成 |
| 10a | UTC、IANA、交易所日历/修正、年/月/周/日边界、树和归档 | calendars.py、periods.py、ui/analytics.py | test_reporting.py、test_operational.py | 已实现并通过测试 | 归属按账户本地自然日 |
| 10b | NTP、夜盘交易日及个别经纪商特定日历 | — | — | 未实现 | 桌面时钟使用系统时间；支持手工日历修正 |
| 11a | Decimal 毛净损益、费用、滑点、R、期望、胜率、已实现回撤 | finance.py、periods.py | test_finance.py、test_reporting.py | 已实现并通过测试 | 点差和滑点为归因项，不重复扣除 |
| 11b | 手动持仓估值及计划风险 | finance.py、store.py、ui/trade_dialog.py | test_valuation.py | 已实现并通过测试 | 手动标价，自动 MAE/MFE 和净值回撤受真实行情限制 |
| 11c | 完整逐笔权益风险比和各执行类型自动参数 | — | — | 未实现 | 手工参考价格可计算有利/不利滑点 |
| 12a | 周期聚合、联合账户和多维筛选、逻辑一致率及问题排名 | periods.py、ui/analytics.py | test_reporting.py、test_operational.py | 已实现并通过测试 | 资金曲线维度见使用指南 |
| 12b | 数值异常独立对比页 | — | — | 未实现 | 数值规则可关联标签 |
| 13 | 报表图表、热力视图和空状态 | ui/analytics.py | test_gui_and_plugins.py | 已实现并通过测试 | 同一工作区选择图表 |
| 14a | MT5 适配器、官方调用、真实终端探测 | providers.py | 实机试连 | 已实现但尚未完成真实环境验证 | 初始化 -10003 |
| 14b | 通用导入映射预览、去重、原子错误回滚 | providers.py、ui/interchange.py | test_reporting.py | 已实现并通过测试 | CSV/XLSX 标准成交格式 |
| 14c | 本地真实 OHLC 缓存和数据边界验证 | market.py、ui/interchange.py | test_operational.py | 已实现并通过测试 | 原始来源由用户声明，缺口可包含休市 |
| 14d | AKShare 股票/期货数据可行性探测 | scripts/probe_other_markets.py | 实际取回 11 条股票与 241 条期货日线 | 已实现并通过测试 | 仅为可行性脚本 |
| 14e | MT4 原生 HTML、旧表自动映射、经纪流水自动同步、AKShare GUI | — | — | 未实现 | 无经纪商实际样表及账户 |
| 15 | 可验证数据门控和禁用回放入口 | ui/app.py、DATA_PROVIDER_FEASIBILITY.md | MT5 探测、EXE 启动 | 已实现并通过测试 | 未通过真实历史行情检查 |
| 16 | 多周期回放、图表、技术指标、模拟交易 | — | — | 因技术限制降级 | 依第 15 节保持未启用 |
| 17 | 自动策略、同棒撮合、策略模板及回测导入 | — | — | 因技术限制降级 | 依第 15 节保持未启用 |
| 18 | 配置、凭据、异步 AI 分析、用户确认和结果存储 | ai.py、ui/interchange.py、ui/settings.py | GUI 入口检查 | 已实现但尚未完成真实环境验证 | 未使用外部 API 凭据 |
| 19a | 六表 Excel、图表、周期备注、成交和截图 | excel.py | test_reporting.py、verify_frozen.py | 已实现并通过测试 | 日期范围只按关仓主单聚合 |
| 19b | 旧表专用兼容和全工作区数据 Excel 导出 | — | — | 未实现 | 支持用户字段映射，完整数据用备份 |
| 20a | 扫描、授权、ID/API/依赖验证、失败处理、安全模式、事件 | plugins.py、ui/settings.py | test_gui_and_plugins.py、verify_frozen.py | 已实现并通过测试 | 重启后生效 |
| 20b | 页面、指标、数据授权、插件命名空间 | plugins.py、mods/example_mod | test_gui_and_plugins.py、verify_frozen.py | 已实现并通过测试 | EXE 真实加载工作区外置插件 |
| 20c | 图表、字段、标签、校验、导入导出、周期模板 | plugins.py、extensions.py、ui | test_plugin_advanced.py | 已实现并通过测试 | 单独 UI 入口，测试覆盖注册与规则调用 |
| 20d | 策略和数据源扩展运行入口 | plugins.py | — | 因技术限制降级 | 保留注册槽 |
| 21a | SQLite 在线备份、定期保留、完整性、恢复和新路径迁移 | backup.py、ui/settings.py | test_gui_and_plugins.py、test_operational.py | 已实现并通过测试 | 恢复要求相同 schema 版本 |
| 21b | 工作区文件目录切换和数据自动搬迁 | ui/settings.py | — | 未实现 | 路径可切换，已有附件需独立复制 |
| 22 | 10,000 主交易、20,000 成交性能基线 | store.py、periods.py | test_performance.py | 已实现并通过测试 | 日志和性能仅针对当前 Windows 机器 |
| 23 | 自动化回归、GUI 和真实 EXE 测试 | tests、scripts/verify_frozen.py | pytest、Ruff、打包后二次启动 | 已实现并通过测试 | 分支和用例并未覆盖原清单全部项目 |
| 24 | 分阶段提交与进度说明 | Git、DEVELOPMENT_PROGRESS.md | git log | 已实现并通过测试 | 第五阶段受数据门控 |
| 25 | 二次审查与交付文档 | docs | FINAL_AUDIT.md | 已实现并通过测试 | 完整需求见本表及已知限制 |
| 26 | PyInstaller onedir、构建和启动脚本 | build_exe.py、build.bat、run.bat | verify_frozen.py | 已实现并通过测试 | 完整目录为交付物 |


## 第三阶段

| 需求 | 实现 | 验证 |
| --- | --- | --- |
| 历史参数、成交费用、历史换汇与授权修正 | `execution_terms.py`、`store.py`、Alembic 0007 | 历史设置修改、汇率更新、旧库升级、审计、GUI 授权 |
| 加减仓、成本、反向成交与平台原始金额 | `finance.py`、`store.py` | 多空、分批平仓、超额回滚、反向拆单、币种差异 |
| Initial 1R、Maximum Risk Exposure 与 Entry Equity | `ledger_finance.py`、`store.py` | 初始止损、移动止损、后续入金、缺失数据 |
| 账户余额、逐笔损益、已清仓统计和 MTM | `ledger_finance.py`、`periods.py` | 资金流隔离、无行情、历史估值、零分母和回撤 |

专项回归位于 `tests/test_financial_stage3.py`。规则及适用范围见 [金融计算规则](CALCULATION_RULES.md)。


## 第四阶段

| 需求 | 实现 | 验证 |
| --- | --- | --- |
| 四段复盘、Checklist 与评分标准快照 | `review_fields.py`、`extensions.py`、`ui/review_form.py`、`ui/trade_dialog.py` | 保存重开、模板修改停用、旧文本读取、GUI 评分说明 |
| 动态检定及单一统计口径 | `extensions.py`、`periods.py` | 多空、边界容差、缺值、授权历史修正、修订模板后沿用快照 |
| 周期树、跨月周、成交定位和历史重算 | `calendars.py`、`periods.py`、`ui/analytics.py` | 完整周与月内片段、分批入账、改期和删恢复、备注归档保留 |
| 截图、原子保存和旧账本可读 | `extensions.py`、`store.py` | 注入写入失败、批量图片失败、粘贴、导入、预览缩放、0007 原记录和 MOD 配置 |

专项验收在 `test_review_stage4.py`。延用 0007 表结构，快照写入现有复盘和标签的 JSON。

## 第五阶段

| 需求 | 实现 | 验证 |
| --- | --- | --- |
| Realized 与 MTM 双口径、周期估值完整性 | `daily_valuations.py`、`periods.py`、`ui/analytics.py` | 手算跨日持仓、分批平仓、费用、缺标价和汇率、GUI 模式切换 |
| 每日快照和自然日界线 | Alembic 0008、`daily_valuations.py` | 无成交日、跨月完整周、纽约 23/25 小时自然日 |
| 资金流与联合账户对账 | `daily_valuations.py`、`store.py` | 入金出金、内部转账、跨币种期初期末及对账 |
| 历史更正与原子重算 | `store.py`、`providers.py` | 改期、恢复、汇率更正、注入失败回滚、重复重算 |
| 旧账本和可逆迁移 | Alembic 0008 | 0007 隔离账本、旧快照及设置保留、降回 0007 |

专项验收见 `test_valuations_stage5.py`，计算口径见 [第五阶段计算说明](PERIOD_VALUATIONS.md)。


## 第六阶段

| 需求 | 实现 | 验证 |
| --- | --- | --- |
| 同源看板、周期分组及缺失估值断线 | `dashboard_report.py`、`ui/analytics.py` | 跨月自然周、累计已实现、未结日、无标价、补录和历史更正 |
| 当前看板三表 Excel | `excel.py`、`ui/analytics.py` | Qt 点击导出，逐行核对看板和工作簿 |
| Excel 原生类型和文件安全 | `excel.py` | 真实零值、原生日期、空值、空报表、同名保护、注入写盘失败 |

适用口径见 [使用指南](USER_GUIDE.md)，验收见 `tests/test_dashboard_stage6.py`。数据库版本维持 0008。

# 数据模型

账户与品种分别以一对多关联主交易，主交易以一对多关联成交、复盘、图片和扩展字段值。资金流水、周期和导入日志归属账户。插件存储按插件 ID 隔离。行情索引与核心交易独立。

初始表、外键和索引见 `migrations/versions/0001_initial.py`。0002 添加按主交易键关联的手动估值标记及 UTC 时刻。0003 增加账务规格、历史汇率、每日净值和标价历史，0004–0005 增加行情分片及数据源规格。

0006 为 11 张业务表的绝对时间添加 `*_utc_ms` INTEGER 列。已识别时间以 UTC 毫秒回填，旧文本保留。无法确认 UTC 时区的旧值记录到 `legacy_time_issues`，包含表名、列名、主键描述、原值与说明。日期型字段保持自然日语义。交易清仓、成交、资金、估值及行情分片索引按 UTC 整数比较。完整升级流程见 [第二阶段记录](DATABASE_STAGE2.md)。


0007 增加主单合约与默认规则快照 `trades.finance_terms`、逐成交费用及换汇快照 `executions.finance_snapshot`、保存计算结果的 `executions.finance_result`、返佣列和资金流水换汇快照 `cash.fx_snapshot`。新增 `risk_stops` 记录移动止损，`finance_corrections` 保留授权修正的审计记录，`financial_verification_issues` 显示待核实的历史数据。已有记录保留原列值，新增快照字段留空。迁移继续使用启动时的 SQLite 一致性备份和 Alembic 事务。详见 [金融计算规则](CALCULATION_RULES.md)。

0008 新增 `daily_valuations`。主键为账户及其自然日，记录账本币种、统计时区、两端的 UTC 毫秒、两套损益、资金流、其他权益、对账差额及估值异常。新增 `cash_corrections` 保留授权更正流水的原记录与修正记录。旧 `daily_equity` 数据留在原表，新的周期页使用 0008 快照。降级移除两张新增表，保留旧表和源账本。详见 [第五阶段计算说明](PERIOD_VALUATIONS.md)。

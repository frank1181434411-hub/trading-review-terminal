# 插件 API 1.0

入口 register(api) 在程序初始化阶段执行。宿主公开的扩展接口：

| 接口 | 参数 |
| --- | --- |
| register_page | 名称、无参 QWidget 工厂 |
| register_metric | 名称、输入为已关闭交易字典序列的函数 |
| subscribe_event | 事件名、接收一个 payload 字典的回调 |
| closed_trades | 账户 ID，需要声明 trades:read |
| get / set | 字符串键、JSON 可序列化对象 |
| register_chart | 名称、(PlotWidget, records) 渲染回调 |
| register_trade_field / register_label | 名称、阶段字段配置或正确/错误标签分类 |
| register_validator | 名称、(actual, target, tolerance, direction)，金额参数为 Decimal，返回四种检定状态之一 |
| register_importer | 名称、按文件 Path 返回归一化成交记录的读取器 |
| register_exporter | 名称、(二进制输出流, records) 写入器 |
| register_period_template | 名称，包含 summary、notes、issues 或 improvement 的文本字典 |

已关闭交易的字段包括 id、account_id、code、direction、date、currency、毛/净盈亏 gross/net、初始风险 initial_risk、R 倍数 r、误操作标签 错误标签 等。金额有 Decimal 或原始精确字符串，None 表示无可用值。指标回调应快速完成。事件回调可能在后台线程收到导入或导出事件，跨线程修改 Qt 界面需通过信号排队。

事件名 application_started、application_closing、account_created、account_changed、trade_created、trade_updated、trade_closed、trade_deleted、execution_added、period_archived、period_reopened、statistics_updated、data_imported、data_exported。部分事件含 id、account、accounts、count、path、kind 或 date，批量导入发出 data_imported。

register(slot, name, impl) 同时接收 page、metric、chart、trade_field、label、validator、strategy、data_provider、importer、exporter、period_template。除 strategy 和 data_provider 外，表中注册点已接入桌面宿主。字段与标签定义需要用户在系统设置显式导入。校验规则配置可提供 plugin 扩展名称，对已有历史有效。导入器沿用核心成交校验、事务和去重。未声明 trades:read 的分析和导出回调只接收有限的金融字段。插件之间的依赖通过 manifest 的 dependencies 指定其他 MOD ID。

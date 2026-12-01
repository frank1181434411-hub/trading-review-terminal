# 第一阶段：公共控件、预设与基础设置

## 使用方式

在「系统设置 → 账户 → 新增」选择国际黄金／外汇、国内 A 股、国内期货或自定义模板。模板填入可修改的结算币、统计时区、交易软件平台及主要市场。券商或经纪商、交易软件、市场类别与主要交易所各自保存。原有交易锁定基础结算币种的规则仍适用。

在「系统设置 → 品种 → 新增」搜索代码、中文名称或别名，选择结果或点击「应用品种模板」。可用 `GOLD`、`EUR/USD`、`600519.SH` 或「沪金」查找。目前内置 27 个模板。保存前请按券商或交易所的具体规格核对。期货模板代码为品种根代码，交易时可改为实际交割月代码。模板不填充经纪商费率。

在「系统设置 → 复盘定义」可新增或编辑自己的字段与标签，也可点击「添加内置预设标签」。重复导入会跳过同类同名条目，保留已有内容和启停状态。导入 MOD 定义入口维持可用。

## 公共控件

控件位于 `src/trading_terminal/ui/controls.py`。控件可单独实例化，也能交给现有 `Form` 渲染、校验和定位。

| 控件 | 用法 |
| --- | --- |
| NumericInput | `NumericInput("10,622.64", REQUIRED_MONEY)`。失焦格式化，聚焦编辑原值，`decimal_value()` 返回 Decimal；可选空值返回 None。 |
| DecimalPriceSpin | `DecimalPriceSpin("0.05", "10.10")`。`set_tick()` 可更新精度与按键步长。成交表单使用 `PriceField(tick, spec)`。 |
| SearchableDictCombo | `SearchableDictCombo(PLATFORMS, allow_custom=True)`。从 `Choice(label, value, aliases)` 建立下拉和补全，`value()` 返回规范值或允许的自定义值。 |
| StrictEnumCombo | `StrictEnumCombo(("实盘", "模拟"), "模拟")`。固定选项；`currentData()` 返回保存值。 |
| TimezoneCombo | `TimezoneCombo("Asia/Shanghai")`。使用可用 IANA 时区，常用城市支持中文别名。 |

`Form(..., sections=((标题, 字段键元组, 是否默认展开), ...))` 支持分组。服务校验可抛出 `FieldError("字段键", "中文提示")`，表单会展开该组、标记对应字段并滚动定位。

## 合约口径和兼容性

- 交易记账合约系数 = 合约乘数 × 每成交单位包含的基础数量。
- 每成交单位的 Tick 价值 = Tick × 合约系数。每成交单位的 Point 价值 = 每 Point 对应的价格差 × 合约系数。两个输入可独立配置。价值栏优先使用报价币展示；本阶段沿用现有损益换汇口径。
- 未提供 Tick 时仍可键入精确价格。提供 Tick 时，上下键或按钮按最小价格变动步进。已有的更高精度报价或历史成交允许原样编辑。
- 当前合约系数用于新建交易。旧交易继续读取已存的合约系数；旧 `specs.point` 和不在新表单中的自定义规格仍保留。
- 账户附加资料存为原有 settings 表中的 `account-profile/<id>` JSON，账户与附加资料在同一事务中保存。未新增数据库迁移，现有数据和 MOD 接口保持兼容。
- 常见场外合约规格、股数单位及交易所期货规格是可编辑的示例。模板没有经纪商动态参数或按价格区间更新 Tick 的能力。官方规则参考：[上交所交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)、[上期所黄金期货合约](https://www.shfe.com.cn/products/futures/metal/ferrousandpreciousmetal/)、[能源中心原油期货手册](https://www.ine.cn/upload/20180320/1521527260865.pdf#page=68)。

## 文件及验证

- 新增 `presets.py`、`instrument_terms.py`、`ui/controls.py`、`ui/settings_forms.py` 和 `tests/test_settings_stage1.py`。
- 修改 `numeric.py`、`store.py`、`extensions.py`、`ui/common.py`、`ui/settings.py`、`ui/trade_dialog.py` 与 `ui/theme.py`。
- 现有和新增自动化测试合计 51 项通过。验收使用隔离工作区及测试数据库。在 Windows 下以 Qt 125% 和 150% 缩放分别启动源码 GUI，并通过真实设置操作新建账户、应用品种模板、添加标签，检查保存按钮实际位于对话框内。

import json
from collections import defaultdict
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.drawing.image import Image
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from PIL import Image as Raster

from .extensions import Extensions
from .finance import execution_slippage
from .periods import bounds
from .review_fields import STAGES
from .tasks import Task


def append(sheet, values):
    values = tuple(float(value) if isinstance(value, Decimal) else value for value in values)
    sheet.append(values)
    # openpyxl tracks the appended row directly without scanning the sheet.
    index = sheet._current_row
    for column, value in enumerate(values, 1):
        if isinstance(value, str):
            sheet.cell(index, column).data_type = "s"
    return index


def export_xlsx(
    path,
    reporting,
    accounts,
    start=None,
    end=None,
    currency=None,
    filters=None,
    *,
    task=None,
    image_mode="auto",
):
    if image_mode not in {"auto", "link"}:
        raise ValueError("图片导出方式无效")
    task = task or Task()
    task.report(0, 0, "正在计算交易报表")
    path = Path(path)
    records = reporting.campaign_rows(accounts, start, end, currency, filters)
    totals = reporting.report(records)
    book = Workbook()
    overview = book.active
    overview.title = "1_汇总看板与图表"
    append(overview, ["指标", "结果", "平仓日", "累计净盈亏"])
    running = Decimal(0)
    for item in totals.items():
        append(overview, item)
    for index, row in enumerate(records, 2):
        task.check()
        running += row["net"]
        overview.cell(index, 3, row["date"])
        overview.cell(index, 4, float(running))
    if records:
        line = LineChart()
        line.title = "累计净盈亏"
        line.add_data(
            Reference(overview, min_col=4, min_row=1, max_row=len(records) + 1), titles_from_data=True
        )
        overview.add_chart(line, "F2")
        pie = PieChart()
        pie.title = "盈利、亏损与保本笔数"
        pie.add_data(Reference(overview, min_col=2, min_row=3, max_row=5))
        pie.set_categories(Reference(overview, min_col=1, min_row=3, max_row=5))
        overview.add_chart(pie, "F18")
    account_labels = {a["id"]: a["name"] for a in reporting.store.list("accounts")}
    for i, kind in enumerate(("年", "月", "周", "日"), 2):
        sheet = book.create_sheet(f"{i}_{dict(年='年度', 月='月度', 周='周度', 日='每日')[kind]}汇总")
        append(sheet, ("开始", "结束", *totals.keys(), "账户与手动总结", "备注", "问题", "改进"))
        groups = defaultdict(list)
        for row in records:
            groups[bounds(row["date"], kind)].append(row)
        # The export retains independently saved manual summaries even when a period contains no trades.
        manual = defaultdict(list)
        for acct in accounts:
            with reporting.db.read() as conn:
                for anchor, summary, notes, issues, improvement in conn.execute(
                    "SELECT start,summary,notes,issues,improvement FROM periods WHERE account_id=? AND kind=?",
                    (acct, kind),
                ):
                    from datetime import date

                    window = bounds(date.fromisoformat(anchor), kind)
                    if (start and window[1] < start) or (end and window[0] > end):
                        continue
                    label = account_labels[acct]
                    manual[window].append((label, summary, notes, issues, improvement))
        for left, right in sorted(groups.keys() | manual.keys()):
            report = reporting.report(groups[left, right])
            clipped_left, clipped_right = max(start or left, left), min(end or right, right)
            if kind == "周":
                label = "完整自然周" if (left, right) == (clipped_left, clipped_right) else "筛选范围周片段"
                left_value = f"{clipped_left} ({label})"
            else:
                left_value = clipped_left.isoformat()
            saved = manual[left, right]
            append(
                sheet,
                (
                    left_value,
                    clipped_right.isoformat(),
                    *report.values(),
                    *["\n".join(f"{item[0]} {item[j]}" for item in saved) for j in range(1, 5)],
                ),
            )
        if groups and kind == "日":
            chart = BarChart()
            chart.title = "日净盈亏"
            index = list(totals).index("净盈亏") + 3
            chart.add_data(
                Reference(sheet, min_col=index, min_row=1, max_row=sheet.max_row), titles_from_data=True
            )
            chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=sheet.max_row))
            sheet.add_chart(chart, "AB2")
    sheet = book.create_sheet("6_原始交易明细")
    stage_fields = [field for group in STAGES.values() for field in group]
    append(
        sheet,
        [
            "行类型",
            "账户",
            "主单",
            "品种",
            "方向",
            "清仓日期",
            "结算币",
            "净盈亏",
            "初始 R",
            "成交时刻",
            "开平",
            "数量",
            "价格",
            "手续费",
            "点差",
            "滑点",
            "隔夜",
            "调整",
            "平台盈亏",
            "来源",
            "成交编号",
            "成交备注",
            "税费",
            "佣金",
            "截图",
            "扩展字段和标签",
            *stage_fields,
        ],
    )
    ext = Extensions(reporting.store)
    raw_records = list(records)
    if start is None and end is None and not filters:
        for account in accounts:
            offset = 0
            while page := reporting.store.trades(account, status="incomplete", offset=offset, limit=500):
                for trade in page:
                    task.check()
                    result = json.loads(trade["result"])
                    fields = dict.fromkeys(stage_fields)
                    for stage in reporting.store.reviews(trade["id"]).values():
                        fields.update(stage)
                    raw_records.append(
                        {
                            **trade,
                            **fields,
                            "account": account_labels[account],
                            "date": None,
                            "net": None,
                            "r": result.get("r"),
                        }
                    )
                offset += len(page)
    images = {}
    for trade in raw_records:
        task.check()
        images[trade["id"]] = ext.images(trade["id"])
    embed = image_mode == "auto" and sum(map(len, images.values())) <= 100
    screenshot_dir = ext.screenshot_dir()
    for index, trade in enumerate(raw_records, 1):
        if index == 1 or index % 50 == 0:
            task.report(index, len(raw_records), f"正在写入交易明细 {index:,}/{len(raw_records):,}")
        record, legs = reporting.store.details(trade["id"])
        base = [trade[k] for k in ("account", "id", "code", "direction", "date", "currency")]
        append(
            sheet,
            [
                "主交易",
                *base,
                trade["net"],
                trade["r"],
                *[None] * 16,
                json.dumps(ext.values(trade["id"]), ensure_ascii=False),
                *[trade.get(name) for name in stage_fields],
            ],
        )
        for image in images[record["id"]]:
            task.check()
            src = (screenshot_dir / image["filename"]).resolve()
            image_row = append(sheet, ["截图", *base, None, None, image["stage"], *[None] * 14, str(src)])
            if not src.is_file():
                continue
            cell = sheet[f"Y{image_row}"]
            cell.hyperlink = src.as_uri()
            cell.style = "Hyperlink"
            if embed:
                with Raster.open(src) as original:
                    reduced = original.convert("RGB")
                    reduced.thumbnail((260, 150), Raster.Resampling.LANCZOS)
                    content = BytesIO()
                    reduced.save(content, format="JPEG", quality=79, optimize=True)
                    content.seek(0)
                thumbnail = Image(content)
                sheet.add_image(thumbnail, f"Z{image_row}")
                sheet.row_dimensions[image_row].height = thumbnail.height * 0.75
        for leg in legs:
            leg = {**leg, "slippage": execution_slippage(leg, record["direction"], record["factor"])}
            append(
                sheet,
                [
                    "子成交",
                    *base,
                    None,
                    None,
                    *[
                        leg[k]
                        for k in (
                            "timestamp",
                            "side",
                            "qty",
                            "price",
                            "fee",
                            "spread",
                            "slippage",
                            "swap",
                            "adjustment",
                            "platform_pnl",
                            "source",
                            "external_id",
                            "notes",
                            "tax",
                            "commission",
                        )
                    ],
                ],
            )
    for current in book:
        current.freeze_panes = "B2"
        current.auto_filter.ref = current.dimensions
        for cell in current[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="21465B")
            current.column_dimensions[get_column_letter(cell.column)].width = 24
    task.report(0, 0, "正在压缩 Excel 文件")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(path)
    with TemporaryDirectory(prefix=".excel-", dir=path.parent) as folder:
        staged = Path(folder) / path.name
        book.save(staged)
        task.commit_boundary()
        staged.rename(path)
    reporting.store.emit("data_exported", path=str(path), count=len(records))
    return len(records)


def export_dashboard_xlsx(path, report, grouping, *, task=None):
    """Export the displayed dashboard snapshot without querying the live ledger."""
    import os
    from datetime import date

    from .dashboard_report import DAILY_COLUMNS, PERIOD_COLUMNS, SUMMARY_COLUMNS

    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise ValueError("看板报表须保存为 .xlsx")
    if path.exists():
        raise FileExistsError(f"目标文件已存在 {path}")
    task = task or Task()
    book = Workbook()
    overview = book.active
    overview.title = "汇总"
    append(overview, ("项目", "结果"))
    details = report.summarize(report.daily, report.campaigns)
    scope = (
        ("账户", "、".join(name for name, _ in report.accounts)),
        ("账本时区", "、".join(f"{name} · {zone}" for name, zone in report.accounts)),
        ("范围开始（空白为不限）", report.start),
        ("范围结束（空白为不限）", report.end),
        ("实际首日", report.daily[0]["day"] if report.daily else None),
        ("实际末日", report.daily[-1]["day"] if report.daily else None),
        ("计价币", report.currency),
        ("统计截止 UTC", report.as_of),
        ("周期分组", grouping),
        ("主单筛选", "；".join(f"{name}={value}" for name, value in report.filters) or "全部"),
        ("统计口径", "Realized 含当日入账成交；MTM、净值及资金流按已结日；交易维度筛选用于主单指标"),
        ("估值状态", details["status"]),
    )
    for label, value in scope:
        append(overview, (label, value))
    for label, key in SUMMARY_COLUMNS:
        append(overview, (label, details[key]))
    for index, reason in enumerate(dict.fromkeys(filter(None, report.errors)), 1):
        append(overview, (f"数据说明 {index}", reason))

    for name, columns, data in (
        ("周期统计", PERIOD_COLUMNS, report.periods(grouping)),
        ("每日明细", DAILY_COLUMNS, report.daily),
    ):
        sheet = book.create_sheet(name)
        append(sheet, (label for label, _ in columns))
        for index, item in enumerate(data, 1):
            if index == 1 or index % 250 == 0:
                task.report(index, len(data), f"正在填写{name}")
            append(sheet, (item[key] for _, key in columns))
    for sheet in book:
        sheet.freeze_panes = "B2"
        if sheet is not overview:
            sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="21465B")
            width = 54 if cell.value == "估值状态" else 22
            sheet.column_dimensions[get_column_letter(cell.column)].width = width
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, date):
                    cell.number_format = "yyyy-mm-dd"
                elif cell.data_type == "n" and isinstance(cell.value, float):
                    cell.number_format = "#,##0.00########;[Red](#,##0.00########);0.00"
    overview.column_dimensions["A"].width = 32
    overview.column_dimensions["B"].width = 84
    from openpyxl.styles import Alignment

    for row in overview.iter_rows(min_row=2, min_col=2, max_col=2):
        cell = row[0]
        if isinstance(cell.value, str) and len(cell.value) > 42:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            overview.row_dimensions[cell.row].height = 32
    task.report(0, 0, "正在保存看板 Excel")
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".dashboard-", dir=path.parent) as folder:
        staged = Path(folder) / path.name
        book.save(staged)
        task.commit_boundary()
        if os.name == "nt":
            staged.rename(path)
        else:
            os.link(staged, path)
    return len(report.daily)

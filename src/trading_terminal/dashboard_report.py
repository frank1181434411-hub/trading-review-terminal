"""Presentation snapshot shared by the dashboard and its three-sheet workbook."""

from collections import defaultdict
from dataclasses import dataclass

from .daily_valuations import period_summary, total
from .finance import ZERO, ratio
from .periods import bounds

SUMMARY_COLUMNS = (
    ("Realized 净盈亏", "realized"),
    ("MTM 盯市盈亏", "mtm"),
    ("期初净值", "opening_equity"),
    ("期末净值", "closing_equity"),
    ("净资金流（已结日）", "net_cash"),
    ("已关闭主单", "closed_count"),
    ("筛选主单净盈亏", "closed_net"),
)
DAILY_COLUMNS = (
    ("日期", "day"),
    ("期初净值", "opening_equity"),
    ("期末净值", "closing_equity"),
    ("Realized 净盈亏", "realized"),
    ("MTM 盯市盈亏", "mtm"),
    ("期初浮动", "opening_unrealized"),
    ("期末浮动", "closing_unrealized"),
    ("净资金流", "net_cash"),
    ("其他权益", "other_equity"),
    ("对账差额", "reconciliation"),
    ("估值状态", "status"),
    ("累计已实现盈亏", "cumulative"),
)
PERIOD_COLUMNS = (
    ("周期起日", "period_start"),
    ("周期止日", "period_end"),
    ("范围起日", "range_start"),
    ("范围止日", "range_end"),
    *SUMMARY_COLUMNS,
    ("估值状态", "status"),
)


@dataclass(frozen=True)
class DashboardReport:
    accounts: tuple
    currency: str
    start: object
    end: object
    as_of: str
    filters: tuple
    daily: tuple
    campaigns: tuple
    errors: tuple

    def summarize(self, daily, campaigns):
        settled = [row for row in daily if row["settled"]]
        result = period_summary(settled)
        messages = {issue for row in daily for issue in row["issues"]}
        if not settled:
            messages.add("无已结日估值")
        realized = total(row["realized"] for row in daily) if daily else None
        opening = daily[0].get("opening_balance") if daily else None
        result.update(
            realized=realized,
            realized_return=ratio(realized, opening)
            if realized is not None and opening and opening > 0
            else None,
            closed_count=len(campaigns) if not self.errors[1] else None,
            closed_net=total(row["net"] for row in campaigns) if not self.errors[1] else None,
            status="；".join(sorted(messages)) if messages else "完整",
        )
        return result

    def periods(self, kind):
        groups = defaultdict(lambda: [[], []])
        for row in self.daily:
            groups[bounds(row["day"], kind)][0].append(row)
        for row in self.campaigns:
            groups[bounds(row["date"], kind)][1].append(row)
        return [
            {
                "period_start": first,
                "period_end": last,
                "range_start": max(self.start or first, first),
                "range_end": min(self.end or last, last),
                **self.summarize(daily, campaigns),
            }
            for (first, last), (daily, campaigns) in sorted(groups.items())
        ]


def assemble(
    accounts,
    start,
    end,
    currency,
    filters,
    as_of,
    values,
    curve,
    campaigns,
    errors,
    activity=(),
    *,
    beginning=None,
):
    series = {}
    prior = ZERO
    openings = {}
    for day, balance, cumulative in curve:
        series[day] = cumulative - prior
        openings[day] = beginning
        prior, beginning = cumulative, balance
    settled = {row["day"]: row for row in values}
    daily = []
    cumulative = ZERO
    for day in sorted(set(settled) | set(series) | set(activity)):
        if day in settled:
            raw = settled[day]
            issues = list(raw["issues"])
        else:
            raw = {key: None for _, key in DAILY_COLUMNS}
            raw.update(day=day, realized=series.get(day), opening_balance=openings.get(day))
            issues = [errors[0] or "未结日 · 仅 Realized"]
            if day not in series and errors[2]:
                issues.append(errors[2])
        realized = raw["realized"]
        cumulative = cumulative + realized if cumulative is not None and realized is not None else None
        daily.append(
            dict(
                raw,
                cumulative=cumulative,
                settled=day in settled,
                issues=issues,
                status="；".join(issues) if issues else "完整",
            )
        )
    return DashboardReport(
        tuple((item["name"], item["zone"]) for item in accounts),
        currency or (accounts[0]["currency"] if accounts else ""),
        start,
        end,
        as_of,
        tuple(sorted((key, value) for key, value in filters.items() if value not in (None, ""))),
        tuple(daily),
        tuple(campaigns),
        tuple(errors),
    )

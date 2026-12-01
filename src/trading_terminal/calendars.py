from datetime import date

from .periods import bounds


def describe_session(day: date, calendar_id, overrides):
    if day.isoformat() in overrides:
        return overrides[day.isoformat()]
    if not calendar_id:
        return "未知"
    try:
        import exchange_calendars

        cal = exchange_calendars.get_calendar(calendar_id)
        if cal.is_session(day.isoformat()):
            session = cal.date_to_session(day.isoformat())
            return "提前收盘" if session in cal.early_closes else "正常交易日"
        return "周末休市" if day.weekday() > 4 else "休市（以交易所日历为准）"
    except (ImportError, ValueError, KeyError, IndexError):
        return "未知"


def archive_path(day):
    monday, sunday = bounds(day, "周")
    first, last = bounds(day, "月")
    return (
        str(day.year),
        day.strftime("%Y-%m"),
        f"{max(first, monday)} 至 {min(last, sunday)}",
        day.isoformat(),
    )

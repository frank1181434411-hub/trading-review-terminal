"""UTC instants are exact, signed milliseconds since 1970-01-01T00:00:00Z."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .numeric import FieldError

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
SUFFIX = "_utc_ms"


def as_utc(value):
    try:
        if type(value) is int:
            return EPOCH + timedelta(milliseconds=value)
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise FieldError("timestamp", "请输入含 UTC 偏移的有效时间") from exc
    raise FieldError("timestamp", "时间必须含 UTC 偏移或为 UTC 毫秒时间戳")


def utc(value):
    return as_utc(value).isoformat(timespec="microseconds")


def now():
    return utc(datetime.now(UTC))


def utc_ms(value):
    if type(value) is int:
        as_utc(value)
        return value
    delta = as_utc(value) - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def known_legacy_ms(value):
    # Legacy integer values have no declared precision.
    if not isinstance(value, str):
        return None
    try:
        return utc_ms(value)
    except FieldError:
        return None


def project_instants(row):
    for field in tuple(row):
        if field.endswith(SUFFIX):
            value = row.pop(field)
            original = field.removesuffix(SUFFIX)
            if value is not None and original in row:
                mirror = row[original]
                # Preserve sub-millisecond text for existing integrations if it agrees with the stored instant.
                try:
                    precise = as_utc(mirror)
                    row[original] = utc(precise) if utc_ms(precise) == value else utc(value)
                except FieldError:
                    row[original] = utc(value)
    return row


def in_zone(value, zone):
    return as_utc(value).astimezone(ZoneInfo(zone) if isinstance(zone, str) else zone)


def wall_time_to_utc(value, zone, *, fold=None):
    if isinstance(value, str):
        if len(value) > 9 and value[4] == ".":
            value = value.replace(".", "-", 2)
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise FieldError("timestamp", "本地时间格式无效") from exc
    if not isinstance(value, datetime):
        raise FieldError("timestamp", "本地时间格式无效")
    if value.tzinfo is not None:
        return utc(value)
    try:
        zone = ZoneInfo(zone) if isinstance(zone, str) else zone
    except (KeyError, ValueError) as exc:
        raise FieldError("zone", "请选择标准 IANA 时区") from exc
    if not isinstance(zone, ZoneInfo) or fold not in (None, 0, 1):
        raise FieldError("zone", "本地时间转换需要 IANA 时区和有效折叠值")
    choices = {}
    for candidate in (0, 1):
        offset_time = value.replace(tzinfo=zone, fold=candidate).astimezone(UTC)
        if offset_time.astimezone(zone).replace(tzinfo=None) == value:
            choices[candidate] = offset_time
    if not choices or (fold is not None and fold not in choices):
        raise FieldError("timestamp", "时间位于夏令时跳过区间")
    if fold is None and len(set(choices.values())) != 1:
        raise FieldError("timestamp", "时间位于夏令时重复区间，请提供 UTC 偏移或明确选择第一次或第二次")
    return utc(choices[fold] if fold is not None else next(iter(choices.values())))


def broker_time_to_utc(value, server_zone, *, fold=None):
    """Convert a broker wall time with its configured historical IANA rules."""
    return wall_time_to_utc(value, server_zone, fold=fold)

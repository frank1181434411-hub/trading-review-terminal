"""Shared order-unit math for persisted instruments and settings forms."""

from decimal import localcontext

from .numeric import FieldError, number


def positive_field(key, value, *, default=None):
    if value in ("", None):
        if default is not None:
            return default
        raise FieldError(key, "不能为空")
    try:
        result = number(value)
    except ValueError as exc:
        raise FieldError(key, str(exc)) from exc
    if result <= 0:
        raise FieldError(key, "必须大于 0")
    return result


def contract_factor(multiplier, size):
    multiplier = positive_field("multiplier", multiplier)
    size = positive_field("size", size, default=number(1))
    with localcontext() as ctx:
        ctx.prec = max(28, len(multiplier.as_tuple().digits) + len(size.as_tuple().digits))
        try:
            return number(multiplier * size)
        except ValueError as exc:
            raise FieldError("multiplier", "合约乘数与每成交单位数量的乘积超出范围") from exc


def price_values(multiplier, size, tick=None, point=None):
    factor = contract_factor(multiplier, size)
    if tick not in ("", None):
        tick = positive_field("tick", tick)
    if point not in ("", None):
        point = positive_field("price_point", point)
    with localcontext() as ctx:
        ctx.prec = max(
            28,
            len(factor.as_tuple().digits)
            + max(
                (len(value.as_tuple().digits) for value in (tick, point) if value not in ("", None)),
                default=0,
            ),
        )
        return factor, tick * factor if tick else None, point * factor if point else None


def validate_specs(specs, previous=None):
    values = dict(specs)
    for key in ("size", "tick", "price_point", "min_qty", "step"):
        raw = values.get(key)
        if raw not in ("", None) and (previous is None or raw != previous.get(key)):
            values[key] = str(positive_field(key, raw))
    return values

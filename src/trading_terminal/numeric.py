import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

MONEY_LIMIT = Decimal("999999999.99")
GROUPED = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d*)?\Z")
TRANSLATION = str.maketrans("０１２３４５６７８９，．－＋−", "0123456789,.-+-")


class FieldError(ValueError):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def number(value):
    raw = str(value).strip().translate(TRANSLATION)
    raw = raw.replace("\u00a0", ",").replace("\u202f", ",").replace("\u2009", ",")
    if "," in raw:
        if not GROUPED.fullmatch(raw):
            raise ValueError("千分位格式无效，请输入例如 1,234.56")
        raw = raw.replace(",", "")
    if "_" in raw:
        raise ValueError("请输入有效数字")
    try:
        result = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("请输入有效数字") from exc
    if not result.is_finite():
        raise ValueError("数字必须为有限值")
    if abs(result.as_tuple().exponent) > 150 or result.adjusted() > 150:
        raise ValueError("数字位数超出支持范围")
    return result


def format_number(value, grouped=True):
    return format(number(value), ",f" if grouped else "f")


@dataclass(frozen=True)
class DecimalField:
    required: bool = False
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    strict_minimum: bool = False

    def parse(self, text):
        if text is None or str(text).strip() == "":
            if self.required:
                raise ValueError("不能为空")
            return ""
        value = number(text)
        if self.minimum is not None and (
            value < self.minimum or self.strict_minimum and value == self.minimum
        ):
            comparison = "大于" if self.strict_minimum else "不低于"
            raise ValueError(f"须{comparison} {format_number(self.minimum)}")
        if self.maximum is not None and abs(value) > self.maximum:
            raise ValueError(f"绝对值不得超过 {format_number(self.maximum)}")
        return format_number(value, grouped=False)


MONEY = DecimalField(maximum=MONEY_LIMIT)
REQUIRED_MONEY = DecimalField(required=True, maximum=MONEY_LIMIT)
RISK = DecimalField(minimum=Decimal(0), maximum=MONEY_LIMIT)
POSITIVE = DecimalField(minimum=Decimal(0), strict_minimum=True)
REQUIRED_POSITIVE = DecimalField(required=True, minimum=Decimal(0), strict_minimum=True)
NONNEGATIVE = DecimalField(minimum=Decimal(0))
REQUIRED_NONNEGATIVE = DecimalField(required=True, minimum=Decimal(0), maximum=MONEY_LIMIT)
SCORE = DecimalField(minimum=Decimal(1), maximum=Decimal(10))

from decimal import Decimal

import pytest

from trading_terminal.finance import calculate, drawdown, summarize, validate_rule

TIME = "2025-12-31T09:00:00+00:00"
NEXT = "2026-01-01T10:00:00+00:00"


@pytest.mark.parametrize(
    ("direction", "exit_price", "expected"),
    [
        (1, 120, 40),
        (1, 80, -40),
        (-1, 80, 40),
        (-1, 120, -40),
        (1, 100, 0),
    ],
)
def test_directions(direction, exit_price, expected):
    result, _ = calculate(
        [
            {"timestamp": TIME, "side": "open", "price": 100, "qty": 2},
            {"timestamp": NEXT, "side": "close", "price": exit_price, "qty": 2},
        ],
        direction,
        1,
    )
    assert result.net == expected
    assert result.r is None


def test_weighted_cost_and_friction():
    legs = [
        dict(timestamp=TIME, side="open", qty=1, price=100, reference=101, fee=1, spread=2),
        dict(timestamp=TIME, side="open", qty=3, price=120, reference=119, fee=-1, spread=3),
        dict(timestamp=TIME, side="close", qty=2, price=110, reference=111, swap=-2),
        dict(
            timestamp=NEXT,
            side="close",
            qty=2,
            price=125,
            reference=124,
            manual_slippage=True,
            slippage=-7,
            swap=3,
        ),
    ]
    result, activity = calculate(legs, 1, 2, 11, 10)
    assert result.average == 115
    assert result.closed == NEXT and result.seconds == 90000
    assert result.gross == 20 and result.net == 21
    assert result.r == Decimal(21) / 11 and result.total_r == 1
    assert result.spread == 5 and result.slippage == 1
    assert [delta for _, delta in activity] == [-1, 1, -22, 43]
    legs[3]["qty"] = 3
    with pytest.raises(ValueError, match="超过"):
        calculate(legs, 1, 2)


def test_statistics_and_logic():
    report = summarize([{"net": "8"}, {"net": "4"}, {"net": "-3"}, {"net": 0}])
    assert report["胜率"] == Decimal(".5")
    assert report["总盈亏比"] == 4 and report["平均盈亏比"] == 2
    assert report["期望"] == Decimal("2.25")
    assert summarize([])["期望"] is None
    assert summarize([{"net": 4}])["总盈亏比"] is None
    assert drawdown(list(map(Decimal, (100, 120, 90, 110)))) == (30, Decimal(".25"))
    assert validate_rule(98, 100, "沿方向", 0, -1) == "一致"
    assert validate_rule(98, 100, "沿方向", 0, 1) == "矛盾"
    assert validate_rule(None, 100, "接近") == "数据不足"
    assert validate_rule(None, 100, "接近", applicable=False) == "不适用"

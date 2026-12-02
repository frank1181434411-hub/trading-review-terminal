"""Capture inputs for execution accounting without reading live defaults during replay."""

import json
from datetime import date
from decimal import Decimal

from .finance import number
from .instrument_terms import contract_factor
from .timebase import in_zone


def historical_fx(conn, source, target, day):
    snapshot = {"source": source, "target": target, "requested_day": day.isoformat()}
    if source == target:
        return {**snapshot, "rate": "1", "day": day.isoformat(), "provenance": "同币种"}
    row = conn.execute(
        """SELECT source,target,day,rate,provenance FROM fx_rates
        WHERE ((source=? AND target=?) OR (source=? AND target=?)) AND day<=?
        ORDER BY day DESC, source=? DESC LIMIT 1""",
        (source, target, target, source, day.isoformat(), source),
    ).fetchone()
    if not row or not row[4].strip():
        return {**snapshot, "rate": None}
    rate = number(row[3])
    if rate <= 0:
        return {**snapshot, "rate": None}
    return {
        **snapshot,
        "rate": str(rate if row[0] == source else Decimal(1) / rate),
        "day": row[2],
        "pair": f"{row[0]}/{row[1]}",
        "provenance": row[4],
    }


def contract(asset, specs):
    return {
        "factor": str(contract_factor(asset["multiplier"], specs.get("size"))),
        "multiplier": asset["multiplier"],
        "size": specs.get("size") or "1",
        "tick": specs.get("tick") or None,
        "point": specs.get("price_point") or None,
        "currency": asset["currency"],
        "quote": specs.get("quote") or None,
        "market": asset["market"],
        "money_decimals": specs.get("money_decimals"),
        "money_rounding": specs.get("money_rounding"),
    }


def snapshot(conn, terms, fees, timestamp, base, zone, *, verified, provenance, platform_currency):
    day = in_zone(timestamp, zone).date()
    return {
        "contract": terms,
        "fees": fees,
        "account_zone": zone,
        "verified": verified,
        "provenance": provenance,
        "fx": historical_fx(conn, terms["currency"], base, day),
        "quote_fx": historical_fx(conn, terms["quote"], terms["currency"], day)
        if terms.get("quote") and terms["quote"] != terms["currency"]
        else None,
        "platform_currency": platform_currency,
    }


def booked_rate(leg, source, target):
    if source == target:
        return Decimal(1)
    saved = (leg.get("snapshot") or {}).get("fx") or {}
    if (saved.get("source"), saved.get("target")) == (source, target) and saved.get("rate") is not None:
        return number(saved["rate"])
    return None


def validated_fx(raw, source, target, day):
    if source == target:
        return {
            "source": source,
            "target": target,
            "requested_day": day,
            "day": day,
            "rate": "1",
            "provenance": "同币种",
        }
    rate = number(raw.get("rate"))
    actual = date.fromisoformat(raw["day"])
    provenance = raw.get("provenance", "").strip()
    if rate <= 0 or actual > date.fromisoformat(day) or not provenance:
        raise ValueError("历史汇率修正须填写正数汇率、有效日期和来源")
    return {
        "source": source,
        "target": target,
        "requested_day": day,
        "day": actual.isoformat(),
        "rate": str(rate),
        "provenance": provenance,
    }


def risk_rate(leg, source, target, quote):
    rate = booked_rate(leg, source, target)
    if quote == source or rate is None:
        return rate
    saved = (leg.get("snapshot") or {}).get("quote_fx") or {}
    if (saved.get("source"), saved.get("target")) == (quote, source) and saved.get("rate"):
        return rate * number(saved["rate"])
    return None


def specs_for_trade(row):
    if row.get("finance_terms"):
        return json.loads(row["finance_terms"]).get("session", {})
    return {}

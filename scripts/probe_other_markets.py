"""Fetch only public daily data for a small feasibility check."""

import argparse

import akshare as ak


def probe_stock():
    frame = ak.stock_zh_a_hist_em(symbol="600000", period="daily", start_date="20241101", end_date="20241115")
    print("A-share daily rows:", len(frame), flush=True)


def probe_futures():
    frame = ak.futures_zh_daily_sina(symbol="RB2410")
    print("Futures daily rows:", len(frame), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("market", choices=("stocks", "futures"))
    args = parser.parse_args()
    (probe_stock if args.market == "stocks" else probe_futures)()

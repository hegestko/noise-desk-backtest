"""Künstliche 5-Minuten-Kurse eines S&P-Futures, nur zum Testen ohne Internet.

Die Volatilität folgt dem typischen U-Muster des Handelstags, und an manchen Tagen
gibt es einen Trend. Die Ergebnisse auf diesen Daten sagen nichts über die echte Strategie aus.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def make_session_data(days: int = 60, start_price: float = 6000.0, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(end=pd.Timestamp("2026-11-27"), periods=days)
    slots = np.arange(78)
    u_shape = 1.0 + 1.2 * np.exp(-slots / 6) + 0.6 * np.exp(-(77 - slots) / 6)
    rows = []
    price = start_price
    for d in dates:
        price *= 1 + rng.normal(0, 0.004)  # Overnight-Lücke
        day_vol = 0.0007 * rng.uniform(0.6, 1.6)
        drift = rng.choice([0.0, 0.0, 0.00012, -0.00012])  # manche Tage laufen in eine Richtung
        for s in slots:
            ts = pd.Timestamp(d.date()).tz_localize("America/New_York") + pd.Timedelta(minutes=570 + 5 * int(s))
            o = price
            ret = drift + rng.normal(0, day_vol * u_shape[s])
            c = o * (1 + ret)
            wick = abs(rng.normal(0, day_vol * u_shape[s] * 0.6)) * o
            h = max(o, c) + wick * rng.uniform(0, 1)
            lo = min(o, c) - wick * rng.uniform(0, 1)
            tick = 0.25
            o, h, lo, c = (round(x / tick) * tick for x in (o, h, lo, c))
            vol = int(rng.uniform(2000, 9000) * u_shape[s])
            rows.append((ts, o, h, lo, c, vol))
            price = c
    df = pd.DataFrame(rows, columns=["datetime", "open", "high", "low", "close", "volume"]).set_index("datetime")
    return df

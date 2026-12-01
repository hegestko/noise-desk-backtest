"""Kursdaten laden: 5-Minuten-Kerzen der regulären US-Sitzung (9:30 bis 16:00 New York).

Quellen:
- "yfinance": kostenlos, Yahoo Finance liefert 5-Minuten-Daten nur für die letzten ~60 Tage.
- "csv": eigene Datei mit Spalten datetime, open, high, low, close, volume.
- "synthetic": künstliche Kurse zum Testen ohne Internet (siehe synthetic.py).
"""
from __future__ import annotations

import pandas as pd

NY = "America/New_York"
COLS = ["open", "high", "low", "close", "volume"]


def _regular_session(df: pd.DataFrame, keep_partial_last: bool = False) -> pd.DataFrame:
    """Nur Kerzen, die zwischen 9:30 und 15:55 öffnen (78 Kerzen pro Tag).

    keep_partial_last=True behält den letzten Tag auch unvollständig (Papiergeld-Modus).
    """
    idx = df.index
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    df = df.copy()
    df.index = idx.tz_convert(NY)
    minutes = df.index.hour * 60 + df.index.minute
    df = df[(minutes >= 570) & (minutes < 960)]
    df = df[~df.index.duplicated(keep="last")].sort_index()
    # Tage mit Lücken am Anfang (kein 9:30-Bar) taugen nicht für die erste Kerze
    days = df.groupby(df.index.date)
    last = max(df.index.date) if len(df) else None
    keep = [d for d, g in days if (g.index[0].hour, g.index[0].minute) == (9, 30)
            and (len(g) >= 60 or (keep_partial_last and d == last))]
    return df[pd.Index(df.index.date).isin(keep)]


def load_yfinance(symbol: str = "ES=F", period: str = "60d", keep_partial_last: bool = False) -> pd.DataFrame:
    import yfinance as yf

    raw = yf.download(symbol, period=period, interval="5m", progress=False,
                      prepost=False, auto_adjust=False, multi_level_index=False)
    if raw.empty:
        raise RuntimeError(f"Keine Daten von Yahoo für {symbol}.")
    raw = raw.rename(columns=str.lower)[COLS]
    return _regular_session(raw, keep_partial_last)


def load_csv(path: str) -> pd.DataFrame:
    raw = pd.read_csv(path, parse_dates=["datetime"], index_col="datetime")
    raw = raw.rename(columns=str.lower)[COLS]
    return _regular_session(raw)


def load(source: str, symbol: str = "ES=F", csv_path: str | None = None, seed: int = 7) -> pd.DataFrame:
    if source == "yfinance":
        return load_yfinance(symbol)
    if source == "csv":
        if not csv_path:
            raise ValueError("--csv fehlt")
        return load_csv(csv_path)
    if source == "synthetic":
        from .synthetic import make_session_data

        return make_session_data(seed=seed)
    raise ValueError(f"Unbekannte Quelle: {source}")

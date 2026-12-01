"""Die 10-$-Challenge und Kennzahlen.

Challenge wie im Video: Startguthaben 10 $, pro Trade werden 10 % riskiert. Ein Treffer
mit 10R verdoppelt das Guthaben (1 + 0,10 x 10 = 2). Schließt ein Trade im Minus, ist die
Challenge vorbei. Zum Vergleich läuft dieselbe Rechnung ohne Abbruch weiter, und es gibt
den Dollar-Verlauf mit einem MES-Kontrakt.
"""
from __future__ import annotations

import math

import numpy as np


def challenge(trades: list[dict], start: float = 10.0, risk_frac: float = 0.10, stop_on_loss: bool = True) -> dict:
    bal = start
    path = [round(bal, 2)]
    doubles = 0
    peak = start
    bust_at = None
    for k, t in enumerate(trades):
        bal *= 1 + risk_frac * t["r_net"]
        bal = max(bal, 0.0)
        path.append(round(bal, 2))
        peak = max(peak, bal)
        while bal >= start * 2 ** (doubles + 1):
            doubles += 1
        if stop_on_loss and t["pts"] < 0:
            bust_at = k
            break
    return {"start": start, "risk_frac": risk_frac, "final": round(bal, 2), "peak": round(peak, 2),
            "max_doubles": int(math.floor(math.log2(peak / start))) if peak >= start else 0,
            "doubles_now": int(math.floor(math.log2(bal / start))) if bal >= start else 0,
            "bust_trade": bust_at, "path": path}


def stats(trades: list[dict], point_value: float = 5.0) -> dict:
    if not trades:
        return {"n": 0}
    r = np.array([t["r_net"] for t in trades])
    usd = np.array([t["pnl_usd"] for t in trades])
    eq = np.cumsum(usd)
    dd = float(np.max(np.maximum.accumulate(np.concatenate([[0], eq]))[1:] - eq)) if len(eq) else 0.0
    reasons: dict[str, int] = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    wins = r[r > 0]
    losses = r[r <= 0]
    return {
        "n": int(len(r)),
        "win_rate": round(float((r > 0).mean()), 3),
        "avg_r": round(float(r.mean()), 3),
        "sum_r": round(float(r.sum()), 2),
        "best_r": round(float(r.max()), 2),
        "worst_r": round(float(r.min()), 2),
        "profit_factor": round(float(wins.sum() / -losses.sum()), 2) if losses.sum() < 0 else None,
        "pnl_1mes_usd": round(float(usd.sum()), 2),
        "max_drawdown_1mes_usd": round(dd, 2),
        "equity_1mes_usd": [round(float(x), 2) for x in eq],
        "exits": reasons,
        "momentum_trades": sum(1 for t in trades if t["kind"] == "Momentum"),
        "target_hits": sum(v for k, v in reasons.items() if k.startswith("ZIEL")),
    }


def attempts(trades: list[dict], start: float = 10.0, risk_frac: float = 0.10) -> list[dict]:
    """Startet die Challenge nach jedem Verlust neu mit 10 $. So sieht man, wie oft es klappt."""
    runs, k = [], 0
    while k < len(trades):
        res = challenge(trades[k:], start, risk_frac, stop_on_loss=True)
        n = (res["bust_trade"] + 1) if res["bust_trade"] is not None else len(trades) - k
        runs.append({"from_trade": k, "trades": n, "start_day": trades[k]["day"],
                     "peak": res["peak"], "final": res["final"], "max_doubles": res["max_doubles"],
                     "busted": res["bust_trade"] is not None})
        k += n
    return runs

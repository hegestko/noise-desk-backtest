"""Die Strategie aus dem Video als Backtest.

Regeln (Quelle: Blogbeitrag des Creators, dort als TradingView-Skript):
- Paper 1, Zarattini & Aziz (2023): Die erste 5-Minuten-Kerze (9:30 bis 9:35) gibt die Richtung vor.
  Stop am anderen Ende dieser Kerze, Ziel 10R.
- Paper 2, Barbon, Aziz & Zarattini (2024): "Noise Band" je Tageszeit aus der durchschnittlichen
  absoluten Bewegung seit Tagesöffnung der letzten 14 Tage. Geprüft wird nur halbstündlich
  (10:00 bis 15:30). Einstieg nur, wenn der Schlusskurs außerhalb des Bands liegt.
  Ausstieg, wenn der Kurs bei einem späteren Check wieder hinter Band bzw. VWAP fällt.
- Hausregeln: Gebühren max. 10 % von 1R (20 % beim Momentum-Override), Stop auf Einstand bei +3R,
  max. 5 Trades pro Tag, alles zu bis 15:55.
- Momentum-Override: Bruch des Bands wird auch gegen die erste Kerze gehandelt,
  Stop dann am weiter entfernten Wert von Bandkante und VWAP.

Alles läuft auf Punkten. MES = 5 $ pro Punkt und Kontrakt.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, asdict

import numpy as np
import pandas as pd

GATE_NAMES = ["SCAN", "NEWS", "NOISE", "AGREE", "COST", "STRESS", "RECORD", "TICKET"]


@dataclass
class Config:
    name: str = "Wie im Video"
    band_mult: float = 1.0
    lookback: int = 14
    target_r: float = 10.0
    flat_ticks: int = 1
    tick: float = 0.25
    breakeven_r: float = 3.0
    cost_pts: float = 0.75          # Gebühren + Slippage hin und zurück, in Punkten
    max_cost_share: float = 0.10
    override_cost_share: float = 0.20
    max_trades: int = 5
    momentum_override: bool = True
    news_dates: tuple[str, ...] = ()
    skip_news: bool = False
    point_value: float = 5.0        # MES

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Trade:
    day: str
    side: str
    kind: str
    entry_time: str
    entry: float
    stop: float
    target: float
    risk_pts: float
    exit_time: str = ""
    exit: float = float("nan")
    reason: str = ""
    breakeven: bool = False
    pts: float = 0.0
    r_net: float = 0.0
    pnl_usd: float = 0.0


@dataclass
class _Pos:
    trade: Trade
    dir: int
    stop: float
    be_armed: bool = False
    entry_i: int = 0


def _hhmm(ts: pd.Timestamp) -> str:
    return ts.strftime("%H:%M")


def _gate(state: str, detail: str) -> dict:
    return {"state": state, "detail": detail}


def _fill_skips(gates: list[dict]) -> list[dict]:
    out = list(gates)
    while len(out) < len(GATE_NAMES):
        out.append(_gate("SKIP", ""))
    return [dict(id=f"{i:02d}", name=GATE_NAMES[i], **g) for i, g in enumerate(out)]


def run_backtest(df: pd.DataFrame, cfg: Config, live: bool = False) -> dict:
    """Spielt die Regeln Kerze für Kerze durch. Gibt Trades, Check-Protokoll und Tagesdaten zurück.

    live=True: Der letzte Tag darf unvollständig sein (Papiergeld-Modus). Eine offene Position
    bleibt dann offen und steht unter "open_trade".
    """
    history: deque[np.ndarray] = deque(maxlen=cfg.lookback)
    trades: list[Trade] = []
    checks: list[dict] = []
    days_out: list[dict] = []
    prev_close: float | None = None
    open_trade = None
    all_days = sorted(set(df.index.date))
    last_day = all_days[-1] if all_days else None

    for day, g in df.groupby(df.index.date):
        day_str = str(day)
        g = g.sort_index()
        minutes = (g.index.hour * 60 + g.index.minute).to_numpy()
        slots = (minutes - 570) // 5
        o, h, lo, c, v = (g[col].to_numpy(dtype=float) for col in ["open", "high", "low", "close", "volume"])
        n = len(g)
        unfinished = live and day == last_day and minutes[-1] < 955

        day_open = o[0]
        ref_hi = max(day_open, prev_close) if prev_close is not None else day_open
        ref_lo = min(day_open, prev_close) if prev_close is not None else day_open
        warm = len(history) >= cfg.lookback
        if history:
            hist = np.vstack(list(history))
            with np.errstate(all="ignore"):
                sigma_by_slot = np.nanmean(hist, axis=0)
        else:
            sigma_by_slot = np.full(78, np.nan)
        sigma = sigma_by_slot[slots]
        upper = ref_hi * (1 + cfg.band_mult * sigma)
        lower = ref_lo * (1 - cfg.band_mult * sigma)

        hlc3 = (h + lo + c) / 3
        vol = np.where(v > 0, v, 1.0)
        vwap = np.cumsum(hlc3 * vol) / np.cumsum(vol)

        body = c[0] - o[0]
        flat_lim = cfg.flat_ticks * cfg.tick
        bias = 1 if body > flat_lim else -1 if -body > flat_lim else 0
        or_hi, or_lo = h[0], lo[0]
        bias_txt = {1: "GRÜN, Richtung LONG", -1: "ROT, Richtung SHORT", 0: "FLACH, keine Richtung"}[bias]
        news_day = day_str in cfg.news_dates

        pos: _Pos | None = None
        trades_today = 0
        target_label = f"ZIEL {cfg.target_r:g}R"
        marks: list[dict] = []

        def close_pos(i: int, price: float, reason: str):
            nonlocal pos
            t = pos.trade
            t.exit_time = _hhmm(g.index[i] + pd.Timedelta(minutes=5)) if reason in ("NOISE EXIT", "BELL") else _hhmm(g.index[i])
            t.exit = float(price)
            t.reason = reason
            t.breakeven = pos.be_armed
            t.pts = float((price - t.entry) * pos.dir)
            t.r_net = float((t.pts - cfg.cost_pts) / t.risk_pts)
            t.pnl_usd = float((t.pts - cfg.cost_pts) * cfg.point_value)
            marks.append({"i": i, "type": "exit", "price": float(price), "reason": reason})
            pos = None

        for i in range(n):
            close_t = minutes[i] + 5
            is_check = close_t % 30 == 0 and 600 <= close_t <= 930
            last_bar = minutes[i] == 955 or (i == n - 1 and not unfinished)

            # 1) offene Position: Stop und Ziel innerhalb der Kerze
            if pos is not None and i > pos.entry_i:
                t, d = pos.trade, pos.dir
                if d == 1:
                    if lo[i] <= pos.stop:
                        close_pos(i, min(o[i], pos.stop), "BREAKEVEN" if pos.be_armed else "STOP")
                    elif h[i] >= t.target:
                        close_pos(i, max(o[i], t.target), target_label)
                else:
                    if h[i] >= pos.stop:
                        close_pos(i, max(o[i], pos.stop), "BREAKEVEN" if pos.be_armed else "STOP")
                    elif lo[i] <= t.target:
                        close_pos(i, min(o[i], t.target), target_label)
                # Stop auf Einstand bei +3R (gilt ab der nächsten Kerze)
                if pos is not None and not pos.be_armed:
                    favorable = (h[i] - t.entry) if d == 1 else (t.entry - lo[i])
                    if favorable >= cfg.breakeven_r * t.risk_pts:
                        pos.be_armed = True
                        pos.stop = t.entry
                        marks.append({"i": i, "type": "be", "price": float(t.entry)})

            # 2) Halbstunden-Check
            if is_check:
                time_str = _hhmm(g.index[i] + pd.Timedelta(minutes=5))
                gates: list[dict] = []
                verdict, why, ticket = "WAIT", "", None
                if pos is not None and i > pos.entry_i:
                    t, d = pos.trade, pos.dir
                    trail = max(upper[i], vwap[i]) if d == 1 else min(lower[i], vwap[i])
                    open_r = (c[i] - t.entry) * d / t.risk_pts
                    gates = [_gate("PASS", bias_txt), _gate("PASS", "Newstag" if news_day else "kein Termin hinterlegt")]
                    behind = (c[i] < trail) if d == 1 else (c[i] > trail)
                    if behind:
                        gates.append(_gate("FAIL", f"Kurs {c[i]:.2f} wieder hinter Band/VWAP {trail:.2f}"))
                        verdict, why = "EXIT", "Kurs ist zurück im Rauschen, Ausstieg nach Paper 2."
                        close_pos(i, c[i], "NOISE EXIT")
                    else:
                        gates.append(_gate("PASS", f"Kurs {c[i]:.2f} hält sich vor {trail:.2f}"))
                        gates += [_gate("SKIP", ""), _gate("SKIP", ""), _gate("SKIP", ""),
                                  _gate("WAIT", f"Trade offen, {open_r:+.2f}R" + (", Stop auf Einstand" if pos.be_armed else ""))]
                        verdict, why = "HOLD", f"Trade läuft mit {open_r:+.2f}R, Stop und Ziel liegen."
                    checks.append(dict(day=day_str, time=time_str, i=i, mode="MANAGE", price=float(c[i]),
                                       upper=float(upper[i]), lower=float(lower[i]), vwap=float(vwap[i]),
                                       gates=_fill_skips(gates), verdict=verdict, why=why, ticket=None))
                elif pos is None:
                    # 00 SCAN
                    if bias == 0 and not cfg.momentum_override:
                        gates.append(_gate("FAIL", bias_txt))
                    else:
                        gates.append(_gate("PASS", f"{bias_txt}, Hoch {or_hi:.2f} / Tief {or_lo:.2f}"))
                    # 01 NEWS
                    if gates[-1]["state"] == "PASS":
                        if news_day and cfg.skip_news:
                            gates.append(_gate("FAIL", "Newstag, heute kein Trade"))
                        else:
                            gates.append(_gate("PASS", "Newstag, mit Vorsicht" if news_day else "kein Termin hinterlegt"))
                    # 02 NOISE
                    broke_up = broke_dn = False
                    if gates[-1]["state"] == "PASS":
                        if not warm:
                            gates.append(_gate("WAIT", f"Aufwärmen {len(history)}/{cfg.lookback} Tage"))
                        else:
                            broke_up, broke_dn = c[i] > upper[i], c[i] < lower[i]
                            if broke_up or broke_dn:
                                side = "über" if broke_up else "unter"
                                gates.append(_gate("PASS", f"Schluss {c[i]:.2f} {side} dem Band ({lower[i]:.2f} bis {upper[i]:.2f})"))
                            else:
                                gates.append(_gate("WAIT", f"Schluss {c[i]:.2f} im Band ({lower[i]:.2f} bis {upper[i]:.2f})"))
                    # 03 AGREE
                    d = 0
                    is_ov = False
                    if gates[-1]["state"] == "PASS":
                        d = 1 if broke_up else -1
                        if d == bias:
                            gates.append(_gate("PASS", "Ausbruch passt zur ersten Kerze"))
                        elif cfg.momentum_override:
                            is_ov = True
                            gates.append(_gate("PASS", "Momentum-Override: Ausbruch gegen die erste Kerze"))
                        else:
                            gates.append(_gate("FAIL", "Papers widersprechen sich, kein Trade"))
                    # 04 COST
                    r_pts = 0.0
                    stop_px = float("nan")
                    if gates[-1]["state"] == "PASS" and len(gates) == 4:
                        if is_ov:
                            stop_px = min(upper[i], vwap[i]) if d == 1 else max(lower[i], vwap[i])
                        else:
                            stop_px = or_lo if d == 1 else or_hi
                        r_pts = (c[i] - stop_px) * d
                        cap = cfg.override_cost_share if is_ov else cfg.max_cost_share
                        if r_pts <= 0:
                            gates.append(_gate("FAIL", "Stop läge auf der falschen Seite"))
                        else:
                            share = cfg.cost_pts / r_pts
                            gates.append(_gate("PASS" if share <= cap else "FAIL",
                                               f"1R = {r_pts:.2f} Pkt, Gebühren {share:.0%} von 1R (max {cap:.0%})"))
                    # 05 STRESS
                    if gates[-1]["state"] == "PASS" and len(gates) == 5:
                        cap = cfg.override_cost_share if is_ov else cfg.max_cost_share
                        share2 = 2 * cfg.cost_pts / r_pts
                        gates.append(_gate("PASS" if share2 <= 2 * cap else "FAIL",
                                           f"doppelte Gebühren {share2:.0%} von 1R"))
                    # 06 RECORD
                    if gates[-1]["state"] == "PASS" and len(gates) == 6:
                        if trades_today >= cfg.max_trades:
                            gates.append(_gate("FAIL", f"schon {trades_today} Trades heute"))
                        else:
                            gates.append(_gate("PASS", f"Trade {trades_today + 1} von max. {cfg.max_trades}"))
                    # 07 TICKET
                    if gates[-1]["state"] == "PASS" and len(gates) == 7:
                        target = c[i] + d * cfg.target_r * r_pts
                        side = "LONG" if d == 1 else "SHORT"
                        ticket = dict(side="KAUF" if d == 1 else "VERKAUF", entry=float(c[i]), stop=float(stop_px),
                                      target=float(target), risk_pts=float(r_pts),
                                      risk_usd=float(r_pts * cfg.point_value),
                                      breakeven_at=float(c[i] + d * cfg.breakeven_r * r_pts))
                        gates.append(_gate("PASS", f"{ticket['side']} {c[i]:.2f}, Stop {stop_px:.2f}, Ziel {target:.2f}"))
                        trade = Trade(day=day_str, side=side, kind="Momentum" if is_ov else "Normal",
                                      entry_time=time_str, entry=float(c[i]), stop=float(stop_px),
                                      target=float(target), risk_pts=float(r_pts))
                        trades.append(trade)
                        pos = _Pos(trade=trade, dir=d, stop=float(stop_px), entry_i=i)
                        trades_today += 1
                        marks.append({"i": i, "type": "entry", "price": float(c[i]), "side": side})
                        verdict = "TRADE"
                        why = ("Momentum-Ausbruch " if is_ov else "Ausbruch ") + ("nach oben" if d == 1 else "nach unten") + ", alle Prüfungen bestanden."
                    else:
                        states = [x["state"] for x in gates]
                        if "FAIL" in states:
                            verdict = "NO TRADE"
                            why = gates[states.index("FAIL")]["detail"]
                        else:
                            verdict = "WAIT"
                            why = gates[-1]["detail"] if gates else ""
                    checks.append(dict(day=day_str, time=time_str, i=i, mode="CHECK", price=float(c[i]),
                                       upper=float(upper[i]), lower=float(lower[i]), vwap=float(vwap[i]),
                                       gates=_fill_skips(gates), verdict=verdict, why=why, ticket=ticket))

            # 3) Glocke: alles zu
            if pos is not None and last_bar and i > pos.entry_i:
                close_pos(i, c[i], "BELL")

        if pos is not None and unfinished:
            open_trade = dict(asdict(pos.trade), stop_now=float(pos.stop), breakeven=pos.be_armed,
                              last=float(c[-1]), open_r=float((c[-1] - pos.trade.entry) * pos.dir / pos.trade.risk_pts))
            trades.remove(pos.trade)
        elif pos is not None:  # sollte nicht passieren, Sicherheitsnetz
            close_pos(n - 1, c[n - 1], "BELL")

        with np.errstate(all="ignore"):
            history.append(np.array([np.nan] * 78))
            history[-1][slots] = np.abs(c / day_open - 1)
        prev_close = float(c[-1])

        def r2(a):
            return [None if (x is None or np.isnan(x)) else round(float(x), 2) for x in a]

        days_out.append(dict(day=day_str, bias=bias, or_hi=float(or_hi), or_lo=float(or_lo), warm=warm,
                             times=[_hhmm(t) for t in g.index], open=r2(o), high=r2(h), low=r2(lo), close=r2(c),
                             upper=r2(upper), lower=r2(lower), vwap=r2(vwap), marks=marks))

    return {"config": cfg.to_dict(), "trades": [asdict(t) for t in trades], "checks": checks, "days": days_out,
            "open_trade": open_trade}

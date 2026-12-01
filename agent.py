"""Claude als Trading-Desk, wie im Video. Nur Papiergeld.

Während der US-Sitzung (9:30 bis 16:00 New York, 15:30 bis 22:00 deutscher Zeit) läuft das hier auf deinem Rechner:
- alle 5 Minuten neue Kurse von Yahoo (rund 10 Minuten verzögert), Stop, Ziel und Einstand werden nachgezogen
- zur vollen und halben Stunde (10:00 bis 15:30) bekommt Claude Chart, Noise Band, VWAP, das Urteil des
  Regelwerks und aktuelle Schlagzeilen und entscheidet: KAUF, VERKAUF, NICHTS, HALTEN oder AUSSTEIGEN
- die Spinne in dashboard/agent.html zeigt Claudes Gates (Seite im Browser neu laden)
- Telegram meldet Einstiege, Ausstiege und den Tagesabschluss, wenn TELEGRAM_BOT_TOKEN und TELEGRAM_CHAT_ID gesetzt sind

Sicherheitsregeln im Code, egal was Claude sagt: immer genau 1 MES, Stop ist Pflicht, Einstieg nur bei Schluss
außerhalb des Bands, höchstens 5 Trades am Tag, um 15:55 ist alles zu. Es gibt keinen Broker.

    python agent.py           # läuft, bis du Strg+C drückst
    python agent.py --test    # einmal Claude zum letzten Check fragen, ohne etwas zu buchen

Braucht ANTHROPIC_API_KEY in der Datei .env (siehe .env.example).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from noisedesk import data, ledger
from noisedesk.strategy import GATE_NAMES, Config, run_backtest
from run import build, write_outputs

NY = ZoneInfo("America/New_York")
ROOT = Path(__file__).parent
PAPER = ROOT / "paper"
STATE = PAPER / "agent_state.json"
CHECK_TIMES = {f"{h:02d}:{m:02d}" for h in range(10, 16) for m in (0, 30) if (h, m) <= (15, 30)}
CFG = Config(name="Claude-Desk")
CONTRACTS = 1  # fest, im Video waren es am Ende 30 Kontrakte ohne Stop


# ---------- Hilfen ----------

def load_env() -> None:
    """Liest .env (KEY=wert pro Zeile) in die Umgebung, ohne zusätzliche Pakete."""
    p = ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def telegram(text: str) -> None:
    from paper import telegram as send
    send(text)


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"position": None, "trades": [], "decisions": []}


def save_state(st: dict) -> None:
    PAPER.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1))


def headlines(n: int = 8) -> list[dict]:
    """Kostenlose Schlagzeilen von Yahoo zu S&P 500 und Nasdaq. Fehler sind egal."""
    out = []
    try:
        import yfinance as yf
        for sym in ("SPY", "QQQ"):
            for it in (yf.Ticker(sym).news or [])[:n]:
                c = it.get("content", it)
                title = c.get("title")
                if not title:
                    continue
                prov = (c.get("provider") or {}).get("displayName") or c.get("publisher", "")
                when = c.get("pubDate") or c.get("providerPublishTime", "")
                out.append({"titel": title, "quelle": prov, "zeit": str(when)})
    except Exception:
        pass
    seen, uniq = set(), []
    for h in out:
        if h["titel"] not in seen:
            seen.add(h["titel"])
            uniq.append(h)
    return uniq[:12]


# ---------- Papier-Broker ----------

def close_position(st: dict, day: dict, i: int, price: float, reason: str) -> dict:
    p = st["position"]
    pts = (price - p["entry"]) * p["dir"]
    t = {k: p[k] for k in ("day", "side", "kind", "entry_time", "entry", "stop", "target", "risk_pts")}
    t.update(exit_time=day["times"][i] if reason in ("STOP", "BREAKEVEN", "ZIEL 10R") else _after(day["times"][i]),
             exit=round(float(price), 2), reason=reason, breakeven=p["be_armed"], pts=round(pts, 2),
             r_net=round((pts - CFG.cost_pts) / p["risk_pts"], 3),
             pnl_usd=round((pts - CFG.cost_pts) * CFG.point_value * CONTRACTS, 2), who="Claude")
    st["trades"].append(t)
    st["position"] = None
    return t


def _after(hhmm: str) -> str:
    h, m = map(int, hhmm.split(":"))
    m += 5
    return f"{h + m // 60:02d}:{m % 60:02d}"


def manage_position(st: dict, day: dict) -> list[dict]:
    """Zieht Stop, Ziel und Einstand auf allen neuen Kerzen nach. Gibt geschlossene Trades zurück."""
    p, closed = st["position"], []
    if not p or p["day"] != day["day"]:
        return closed
    n = len(day["close"])
    for i in range(max(p["last_i"] + 1, p["entry_i"] + 1), n):
        o, h, lo, c = day["open"][i], day["high"][i], day["low"][i], day["close"][i]
        d = p["dir"]
        hit_stop = lo <= p["stop_now"] if d == 1 else h >= p["stop_now"]
        hit_tgt = h >= p["target"] if d == 1 else lo <= p["target"]
        if hit_stop:
            px = min(o, p["stop_now"]) if d == 1 else max(o, p["stop_now"])
            closed.append(close_position(st, day, i, px, "BREAKEVEN" if p["be_armed"] else "STOP"))
            return closed
        if hit_tgt:
            px = max(o, p["target"]) if d == 1 else min(o, p["target"])
            closed.append(close_position(st, day, i, px, "ZIEL 10R"))
            return closed
        fav = (h - p["entry"]) if d == 1 else (p["entry"] - lo)
        if not p["be_armed"] and fav >= CFG.breakeven_r * p["risk_pts"]:
            p["be_armed"], p["stop_now"] = True, p["entry"]
        p["last_i"] = i
        if day["times"][i] == "15:55":
            closed.append(close_position(st, day, i, c, "BELL"))
            return closed
    return closed


def make_ticket(day: dict, i: int, d: int) -> tuple[dict | None, str]:
    """Stop und Ziel nach den Regeln. Gibt (Ticket, Grund bei Ablehnung) zurück."""
    c, up, lo, vw = day["close"][i], day["upper"][i], day["lower"][i], day["vwap"][i]
    if up is None or lo is None:
        return None, "Noise Band noch nicht aufgewärmt"
    if (d == 1 and c <= up) or (d == -1 and c >= lo):
        return None, "Sicherheitsregel: Schluss liegt nicht außerhalb des Bands"
    with_bias = d == day["bias"]
    if with_bias:
        stop, cap, kind = (day["or_lo"] if d == 1 else day["or_hi"]), CFG.max_cost_share, "Normal"
    else:
        stop, cap, kind = (min(up, vw) if d == 1 else max(lo, vw)), CFG.override_cost_share, "Momentum"
    risk = (c - stop) * d
    if risk <= 0:
        return None, "Sicherheitsregel: Stop läge auf der falschen Seite"
    if CFG.cost_pts / risk > cap:
        return None, f"Sicherheitsregel: Gebühren {CFG.cost_pts / risk:.0%} von 1R, erlaubt {cap:.0%}"
    return {"side": "KAUF" if d == 1 else "VERKAUF", "entry": c, "stop": round(stop, 2),
            "target": round(c + d * CFG.target_r * risk, 2), "risk_pts": round(risk, 2),
            "risk_usd": round(risk * CFG.point_value * CONTRACTS, 2),
            "breakeven_at": round(c + d * CFG.breakeven_r * risk, 2), "kind": kind}, ""


# ---------- ein Check ----------

def context_for(day: dict, i: int, code_check: dict | None, st: dict, trades_today: int) -> dict:
    bars = [{"t": day["times"][k], "o": day["open"][k], "h": day["high"][k], "l": day["low"][k], "c": day["close"][k]}
            for k in range(i + 1)]
    p = st["position"]
    pos = None
    if p:
        pos = {"seite": p["side"], "einstieg": p["entry"], "seit": p["entry_time"], "stop_jetzt": p["stop_now"],
               "ziel": p["target"], "stand_R": round((day["close"][i] - p["entry"]) * p["dir"] / p["risk_pts"], 2),
               "stop_auf_einstand": p["be_armed"]}
    return {
        "zeit": f'{day["day"]} {_after(day["times"][i])} New York',
        "erste_kerze": {**bars[0], "farbe": {1: "grün", -1: "rot", 0: "flach"}[day["bias"]]},
        "kerzen_heute_5min": bars[-24:],
        "schluss_jetzt": day["close"][i],
        "noise_band": {"oben": day["upper"][i], "unten": day["lower"][i]},
        "vwap": day["vwap"][i],
        "offene_position": pos,
        "trades_heute": trades_today,
        "regelwerk_urteil": None if not code_check else {
            "urteil": code_check["verdict"], "begruendung": code_check["why"],
            "gates": [f'{g["id"]} {g["name"]} {g["state"]} {g["detail"]}' for g in code_check["gates"]]},
        "schlagzeilen": headlines(),
    }


def to_check(day: dict, i: int, dec: dict, verdict: str, why: str, ticket: dict | None, code_check: dict | None,
             mode: str) -> dict:
    by_id = {g.get("id"): g for g in dec.get("gates", [])}
    gates = [{"id": f"{k:02d}", "name": GATE_NAMES[k], "state": by_id.get(f"{k:02d}", {}).get("state", "SKIP"),
              "detail": by_id.get(f"{k:02d}", {}).get("note", "")} for k in range(8)]
    return {"day": day["day"], "time": _after(day["times"][i]), "i": i, "mode": mode, "price": day["close"][i],
            "upper": day["upper"][i], "lower": day["lower"][i], "vwap": day["vwap"][i], "gates": gates,
            "verdict": verdict, "why": why, "ticket": ticket, "news": dec.get("news", ""),
            "code_verdict": code_check["verdict"] if code_check else None, "action": dec.get("action")}


def run_check(st: dict, day: dict, i: int, code_check: dict | None, dry: bool = False) -> dict:
    from noisedesk.desk import decide_live

    trades_today = sum(1 for t in st["trades"] if t["day"] == day["day"]) + (1 if st["position"] else 0)
    ctx = context_for(day, i, code_check, st, trades_today)
    dec = decide_live(ctx, web_search=os.environ.get("NOISE_WEB_SEARCH", "1") != "0")
    action, why, ticket = dec.get("action", "NICHTS"), dec.get("why", ""), None
    p = st["position"]
    mode = "MANAGE" if p else "CHECK"
    if p:
        if action == "AUSSTEIGEN":
            verdict = "EXIT"
            if not dry:
                t = close_position(st, day, i, day["close"][i], "CLAUDE EXIT")
                telegram(f"Papier-Desk: Claude steigt aus. {t['side']} {t['entry']:.2f} bis {t['exit']:.2f}, "
                         f"{t['r_net']:+.2f}R. {why}")
        else:
            verdict = "HOLD"
    elif action in ("KAUF", "VERKAUF"):
        d = 1 if action == "KAUF" else -1
        ticket, reason = make_ticket(day, i, d)
        if trades_today >= CFG.max_trades:
            ticket, reason = None, f"Sicherheitsregel: schon {trades_today} Trades heute"
        if ticket:
            verdict = "TRADE"
            if not dry:
                st["position"] = {"day": day["day"], "side": "LONG" if d == 1 else "SHORT", "dir": d,
                                  "kind": ticket["kind"], "entry_i": i, "last_i": i, "entry_time": _after(day["times"][i]),
                                  "entry": ticket["entry"], "stop": ticket["stop"], "stop_now": ticket["stop"],
                                  "target": ticket["target"], "risk_pts": ticket["risk_pts"], "be_armed": False}
                telegram(f"Papier-Desk {_after(day['times'][i])} New York: {ticket['side']} 1 MES bei "
                         f"{ticket['entry']:.2f}, Stop {ticket['stop']:.2f}, Ziel {ticket['target']:.2f}.\n{why}")
        else:
            verdict, why = "NO TRADE", f"Claude wollte {action}, aber {reason}. {why}"
    else:
        states = [g.get("state") for g in dec.get("gates", [])]
        verdict = "NO TRADE" if "FAIL" in states else "WAIT"
    chk = to_check(day, i, dec, verdict, why, ticket, code_check, mode)
    if not dry:
        st["decisions"].append(chk)
    return chk


# ---------- Ablauf ----------

def today_frame(symbol: str) -> pd.DataFrame:
    now = pd.Timestamp(datetime.now(NY))
    df = data.load_yfinance(symbol, period="30d", keep_partial_last=True)
    return df[df.index + pd.Timedelta(minutes=5) <= now]


def write_dashboard(df: pd.DataFrame, st: dict, symbol: str) -> Path:
    payload = build(df, "yfinance", symbol, live=True)
    m = payload["main"]
    trades = st["trades"]
    m["checks"] = st["decisions"]
    m["trades"] = trades
    m.update({k: v for k, v in {"stats": ledger.stats(trades) if trades else {"n": 0},
                                 "challenge": ledger.challenge(trades),
                                 "challenge_free": ledger.challenge(trades, stop_on_loss=False),
                                 "attempts": ledger.attempts(trades)}.items()})
    m["open_trade"] = None
    if st["position"]:
        p = st["position"]
        last = m["days"][-1]["close"][-1]
        m["open_trade"] = {**p, "stop_now": p["stop_now"], "open_r": (last - p["entry"]) * p["dir"] / p["risk_pts"]}
    m["name"] = "Claude-Desk"
    payload["meta"]["agent"] = True
    payload["variants"] = [{"name": "Claude-Desk (Papier)", "stats": m["stats"], "challenge": m["challenge"],
                            "challenge_free": m["challenge_free"], "attempts": m["attempts"]}] + payload["variants"]
    return write_outputs(payload, "agent.html", results=False)


def step(symbol: str, st: dict) -> None:
    now = datetime.now(NY)
    df = today_frame(symbol)
    today = str(now.date())
    if df.empty or str(df.index[-1].date()) != today:
        print(f"{now:%H:%M} New York: noch keine Kurse von heute.")
        return
    res = run_backtest(df, CFG, live=True)
    day = res["days"][-1]
    if not day["warm"]:
        print("Noise Band braucht 14 Tage Vorlauf, Yahoo liefert gerade zu wenig.")
        return
    for t in manage_position(st, day):
        msg = f"Papier-Trade zu ({t['reason']}): {t['side']} {t['entry']:.2f} bis {t['exit']:.2f}, {t['r_net']:+.2f}R"
        print("  " + msg)
        telegram(msg)
    n = len(day["close"])
    done = {(d["day"], d["time"]) for d in st["decisions"]}
    for i in range(n):
        tm = _after(day["times"][i])
        if tm in CHECK_TIMES and (today, tm) not in done and i >= n - 2:
            code = next((c for c in res["checks"] if c["day"] == today and c["i"] == i), None)
            chk = run_check(st, day, i, code)
            print(f"{tm}  Claude: {chk['action']:<10} -> {chk['verdict']:<8} {chk['why']}")
            if chk.get("news"):
                print(f"       News: {chk['news']}")
    if st["position"] is None and day["times"][-1] == "15:55":
        todays = [t for t in st["trades"] if t["day"] == today]
        if todays and not st.get("summary_sent") == today:
            r = sum(t["r_net"] for t in todays)
            telegram(f"Papier-Desk Tagesabschluss {today}: {len(todays)} Trades, {r:+.2f}R, "
                     f"{sum(t['pnl_usd'] for t in todays):+.0f} $ mit 1 MES.")
            st["summary_sent"] = today
    save_state(st)
    out = write_dashboard(df, st, symbol)
    pos = st["position"]
    print(f"{now:%H:%M} New York | letzte Kerze {df.index[-1]:%H:%M} | "
          f"{pos['side'] + ' offen' if pos else 'keine Position'} | {out.name} aktualisiert")


def test(symbol: str) -> None:
    """Fragt Claude zum letzten Halbstunden-Check, ohne etwas zu buchen."""
    df = today_frame(symbol)
    res = run_backtest(df, CFG, live=True)
    day = next(d for d in reversed(res["days"]) if d["warm"])
    idx = [i for i in range(len(day["close"])) if _after(day["times"][i]) in CHECK_TIMES]
    i = idx[-1]
    code = next((c for c in res["checks"] if c["day"] == day["day"] and c["i"] == i), None)
    print(f"Test mit {day['day']} {_after(day['times'][i])} New York. Es wird nichts gebucht.")
    chk = run_check({"position": None, "trades": [], "decisions": []}, day, i, code, dry=True)
    for g in chk["gates"]:
        print(f"  {g['id']} {g['name']:<6} {g['state']:<4} {g['detail']}")
    print(f"Claude: {chk['action']} -> {chk['verdict']}. {chk['why']}")
    print(f"News: {chk['news']}")
    print(f"Regelwerk im Code: {chk['code_verdict']}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="ES=F")
    ap.add_argument("--test", action="store_true", help="einmal Claude fragen, nichts buchen")
    a = ap.parse_args()
    load_env()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ANTHROPIC_API_KEY fehlt. Lege eine Datei .env an (Vorlage: .env.example).")
    if a.test:
        test(a.symbol)
        return
    st = load_state()
    print("Claude-Desk, nur Papiergeld, 1 MES, Stop ist Pflicht. Strg+C beendet.")
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        print("Hinweis: ohne TELEGRAM_BOT_TOKEN gibt es keine Push-Meldungen, nur diese Ausgabe.")
    while True:
        now = datetime.now(NY)
        m = now.hour * 60 + now.minute
        if now.weekday() < 5 and 9 * 60 + 35 <= m <= 16 * 60 + 5:
            try:
                step(a.symbol, st)
            except Exception as e:  # ein Fehler soll den Desk nicht beenden
                print(f"{now:%H:%M} Fehler: {e}")
            nxt = now.replace(second=0, microsecond=0) + timedelta(minutes=5 - now.minute % 5)
            time.sleep(max(30, (nxt - datetime.now(NY)).total_seconds() + 45))
        else:
            print(f"{now:%a %H:%M} New York: Markt zu, warte.")
            time.sleep(600)


if __name__ == "__main__":
    main()

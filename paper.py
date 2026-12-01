"""Papiergeld-Modus: die Strategie live mitlaufen lassen, ohne Broker und ohne echtes Geld.

Läuft auf deinem Rechner während der US-Sitzung (9:30 bis 16:00 New York, also 15:30 bis 22:00
deutscher Zeit). Alle 5 Minuten holt es neue Kurse von Yahoo (rund 10 Minuten verzögert),
spielt die Regeln durch und schreibt:
- paper/journal.csv      alle Papier-Trades mit Ergebnis
- dashboard/live.html    das Spinnen-Dashboard mit dem heutigen Stand (Seite im Browser neu laden)

Optional schickt es jede Entscheidung per Telegram, wenn TELEGRAM_BOT_TOKEN und TELEGRAM_CHAT_ID
gesetzt sind (siehe README).

    python paper.py           # läuft, bis du Strg+C drückst
    python paper.py --once    # einmal prüfen und beenden

Es werden keine Orders platziert. Das Skript kennt keinen Broker.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from noisedesk import data, ledger
from run import build, write_outputs

NY = ZoneInfo("America/New_York")
ROOT = Path(__file__).parent
PAPER = ROOT / "paper"
STATE = PAPER / "state.json"
JOURNAL = PAPER / "journal.csv"
FIELDS = ["day", "side", "kind", "entry_time", "entry", "stop", "target", "risk_pts",
          "exit_time", "exit", "reason", "breakeven", "pts", "r_net", "pnl_usd"]


def telegram(text: str) -> None:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return
    body = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", body, timeout=10)
    except Exception as e:  # Telegram darf den Lauf nie stoppen
        print(f"  (Telegram ging nicht: {e})")


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"seen_checks": [], "journaled": []}


def journal(trades: list[dict], state: dict) -> list[dict]:
    new = [t for t in trades if f'{t["day"]} {t["entry_time"]}' not in state["journaled"]]
    if not new:
        return []
    first = not JOURNAL.exists()
    with JOURNAL.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if first:
            w.writeheader()
        for t in new:
            w.writerow({k: t[k] for k in FIELDS})
            state["journaled"].append(f'{t["day"]} {t["entry_time"]}')
    return new


def journal_trades() -> list[dict]:
    if not JOURNAL.exists():
        return []
    with JOURNAL.open() as f:
        return [dict(r, pts=float(r["pts"]), r_net=float(r["r_net"]), pnl_usd=float(r["pnl_usd"]))
                for r in csv.DictReader(f)]


def step(symbol: str) -> None:
    now = datetime.now(NY)
    df = data.load_yfinance(symbol, period="30d", keep_partial_last=True)
    # die gerade laufende Kerze ist noch nicht fertig, also weglassen
    df = df[df.index + pd.Timedelta(minutes=5) <= pd.Timestamp(now)]
    today = now.date()
    if df.empty or df.index[-1].date() != today:
        print(f"{now:%H:%M} New York: noch keine Kurse von heute.")
        return

    payload = build(df, "yfinance", symbol, live=True)
    main = payload["main"]
    state = load_state()

    for c in [c for c in main["checks"] if c["day"] == str(today)]:
        key = f'{c["day"]} {c["time"]}'
        if key in state["seen_checks"]:
            continue
        state["seen_checks"].append(key)
        line = f'{c["time"]}  {c["verdict"]:<8} {c["why"]}'
        print(line)
        if c["verdict"] in ("TRADE", "EXIT"):
            msg = f"Papier-Desk {c['time']} New York: {c['verdict']}. {c['why']}"
            if c.get("ticket"):
                t = c["ticket"]
                msg += f"\n{t['side']} MES {t['entry']:.2f}, Stop {t['stop']:.2f}, Ziel {t['target']:.2f}"
            telegram(msg)

    for t in journal([t for t in main["trades"] if t["day"] == str(today)], state):
        msg = f"Papier-Trade zu ({t['reason']}): {t['side']} {t['entry']:.2f} bis {t['exit']:.2f}, {t['r_net']:+.2f}R"
        print("  " + msg)
        telegram(msg)

    state["seen_checks"] = state["seen_checks"][-500:]
    STATE.write_text(json.dumps(state))
    out = write_outputs(payload, "live.html", results=False)

    ch = ledger.challenge(journal_trades())
    ot = main.get("open_trade")
    status = f"offen {ot['side']} {ot['open_r']:+.2f}R" if ot else "keine Position"
    print(f"{now:%H:%M} New York | letzte Kerze {df.index[-1]:%H:%M} | {status} | "
          f"Papier-Challenge {ch['final']:.2f} $ | {out.name} aktualisiert")


def seconds_to_next_poll(now: datetime) -> float:
    nxt = now.replace(second=0, microsecond=0) + timedelta(minutes=5 - now.minute % 5)
    return (nxt - now).total_seconds() + 45  # kurz warten, bis Yahoo die Kerze hat


def in_session(now: datetime) -> bool:
    m = now.hour * 60 + now.minute
    return now.weekday() < 5 and 9 * 60 + 35 <= m <= 16 * 60 + 5


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="ES=F")
    ap.add_argument("--once", action="store_true", help="einmal prüfen und beenden")
    a = ap.parse_args()
    from agent import load_env
    load_env()
    PAPER.mkdir(exist_ok=True)
    print("Papiergeld-Modus. Keine echten Orders. Strg+C beendet.")
    while True:
        now = datetime.now(NY)
        if in_session(now) or a.once:
            try:
                step(a.symbol)
            except Exception as e:
                print(f"{now:%H:%M} Fehler: {e}")
        else:
            print(f"{now:%a %H:%M} New York: Markt zu, warte.")
        if a.once:
            break
        time.sleep(seconds_to_next_poll(datetime.now(NY)) if in_session(datetime.now(NY)) else 300)


if __name__ == "__main__":
    main()

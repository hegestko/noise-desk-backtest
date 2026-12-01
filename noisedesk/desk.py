"""Optional: Claude als "Desk", so wie im Video.

Im Video schaut Claude alle 30 Minuten auf den Chart und geht die 8 Prüfungen durch.
Hier bekommt Claude zu einem Check dieselben Zahlen, die der Code gesehen hat, und gibt
sein eigenes Urteil ab. So sieht man, ob Claude und die Regeln im Code übereinstimmen.

Braucht einen eigenen API-Key in der Umgebungsvariable ANTHROPIC_API_KEY.
Jeder Aufruf kostet ein paar Cent. Es werden keine Orders platziert.
"""
from __future__ import annotations

import json
import os

MODEL = "claude-opus-5-5"

SYSTEM = """Du bist der Desk eines Papiergeld-Experiments mit dem Micro-S&P-Future (MES).
Es wird nie echtes Geld gehandelt. Du prüfst einen Halbstunden-Check nach festen Regeln:

00 SCAN: Richtung der ersten 5-Minuten-Kerze (grün = long, rot = short, flach = keine).
01 NEWS: Gibt es heute einen wichtigen Termin? Ohne Angabe gilt: keiner.
02 NOISE: Liegt der Schlusskurs außerhalb des Noise Bands? Im Band heißt warten.
03 AGREE: Passt der Ausbruch zur ersten Kerze? Wenn nicht, nur mit Momentum-Override.
04 COST: Gebühren (0,75 Punkte) höchstens 10 % von 1R, beim Override 20 %.
   Stop normal am anderen Ende der ersten Kerze, beim Override an Bandkante oder VWAP.
05 STRESS: Auch doppelte Gebühren müssen in den doppelten Rahmen passen.
06 RECORD: Höchstens 5 Trades pro Tag.
07 TICKET: Einstieg zum Schlusskurs, Ziel 10R, Stop auf Einstand ab +3R.

Gehe die Gates der Reihe nach durch und höre beim ersten auf, das nicht PASS ist.
Antworte nur mit JSON in dieser Form:
{"gates": [{"id": "00", "state": "PASS|FAIL|WAIT|SKIP", "note": "kurz"}, ...8 Einträge],
 "verdict": "TRADE|NO TRADE|WAIT", "side": "KAUF|VERKAUF|null", "why": "ein Satz auf Deutsch"}"""


def _context(check: dict, day: dict, cfg: dict, trades_today: int) -> str:
    upto = check["i"] + 1
    bars = [
        {"t": day["times"][k], "o": day["open"][k], "h": day["high"][k], "l": day["low"][k], "c": day["close"][k]}
        for k in range(upto)
    ]
    return json.dumps({
        "zeit": f'{check["day"]} {check["time"]} New York',
        "erste_kerze": bars[0],
        "letzte_kerzen": bars[-6:],
        "schluss": check["price"],
        "noise_band": {"oben": round(check["upper"], 2), "unten": round(check["lower"], 2)},
        "vwap": round(check["vwap"], 2),
        "trades_heute_bisher": trades_today,
        "regeln": {k: cfg[k] for k in ("target_r", "breakeven_r", "cost_pts", "max_cost_share",
                                       "override_cost_share", "max_trades", "momentum_override")},
    }, ensure_ascii=False)


def ask_claude(check: dict, day: dict, cfg: dict, trades_today: int = 0) -> dict:
    """Fragt Claude nach seinem Urteil zu einem Check. Gibt das geparste JSON zurück."""
    import anthropic

    client = anthropic.Anthropic()
    response = client.messages.create(
        model=MODEL,
        max_tokens=16000,
        thinking={"type": "adaptive"},
        system=SYSTEM,
        messages=[{"role": "user", "content": _context(check, day, cfg, trades_today)}],
    )
    if response.stop_reason == "refusal":
        return {"verdict": "?", "why": "Claude hat die Antwort verweigert.", "gates": []}
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    start, end = text.find("{"), text.rfind("}")
    try:
        return json.loads(text[start:end + 1])
    except (ValueError, json.JSONDecodeError):
        return {"verdict": "?", "why": "Antwort war kein gültiges JSON.", "raw": text[:500], "gates": []}


def review(result: dict, n: int = 10) -> list[dict]:
    """Lässt Claude die letzten n Checks mit Einstiegsentscheidung bewerten und vergleicht mit dem Code."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY fehlt. Ohne Key läuft der Backtest trotzdem, nur ohne Claude-Desk.")
    days = {d["day"]: d for d in result["days"]}
    picks = [c for c in result["checks"] if c["mode"] == "CHECK" and days[c["day"]]["warm"]]
    # bevorzugt Checks mit Ausbruch, damit es spannend ist
    interesting = [c for c in picks if c["gates"][2]["state"] == "PASS"] or picks
    out = []
    for c in interesting[-n:]:
        trades_today = sum(1 for t in result["trades"] if t["day"] == c["day"] and t["entry_time"] < c["time"])
        claude = ask_claude(c, days[c["day"]], result["config"], trades_today)
        out.append({"day": c["day"], "time": c["time"], "code": c["verdict"],
                    "claude": claude.get("verdict"), "why": claude.get("why", ""),
                    "agree": claude.get("verdict") == c["verdict"]})
    return out

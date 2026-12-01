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


# ---------------------------------------------------------------------------
# Live-Desk wie im Video: Claude entscheidet alle 30 Minuten selbst.
# ---------------------------------------------------------------------------

LIVE_SYSTEM = """Du bist der Trading-Desk eines Papiergeld-Experiments, nachgebaut nach einem YouTube-Video.
Gehandelt wird der Micro-S&P-Future (MES), immer genau 1 Kontrakt, nur auf Papier. Es gibt keinen Broker.

Die Strategie stammt aus zwei Studien von Zarattini und Aziz:
- Paper 1: Die erste 5-Minuten-Kerze ab 9:30 New York gibt die Richtung vor. Grün heißt kaufen, rot heißt verkaufen.
- Paper 2: Das Noise Band ist der normale Schwankungsbereich je Uhrzeit (Durchschnitt der letzten 14 Tage).
  Nur wenn der Kurs zur vollen oder halben Stunde außerhalb des Bands schließt, ist die Bewegung echt.
- Einstieg, wenn beide Papers übereinstimmen. Ausbruch gegen die erste Kerze nur als Momentum-Override bei klar starkem Trend.
- Ziel 10R. Stop bei Paper-1-Trades am anderen Ende der ersten Kerze, beim Override an Bandkante oder VWAP.
  Den Stop setzt der Code, er ist Pflicht. Ab +3R zieht der Code den Stop auf Einstand.
- Ausstieg, wenn der Kurs bei einem Check wieder hinter Band oder VWAP liegt. Um 15:55 ist alles zu.
- Gebühren höchstens 10 % von 1R (Override 20 %). Höchstens 5 Trades pro Tag.

Deine 8 Gates, in dieser Reihenfolge. Beim ersten Gate, das nicht PASS ist, ist Schluss, die restlichen sind SKIP:
00 SCAN   Richtung der ersten Kerze
01 NEWS   Nachrichtenlage: Gibt es heute Ereignisse mit großem Risiko (Fed, CPI, Arbeitsmarkt, große Earnings,
          Schocks)? Prüfe die mitgelieferten Schlagzeilen. Nutze die Websuche nur, wenn sie für die Entscheidung
          nötig ist, höchstens zweimal. Bei einem unmittelbar bevorstehenden großen Termin lieber FAIL.
02 NOISE  Schluss außerhalb des Bands?
03 AGREE  Passt der Ausbruch zur ersten Kerze oder ist der Override gerechtfertigt?
04 COST   Gebührenanteil an 1R im Rahmen?
05 STRESS Auch bei doppelten Gebühren noch im Rahmen?
06 RECORD Tageslimit frei?
07 TICKET Entscheidung

Ist eine Position offen, prüfst du nur 00 bis 02 (Hält der Kurs vor Band/VWAP? Hat sich die Nachrichtenlage
gedreht?) und entscheidest HALTEN oder AUSSTEIGEN. Die Gates 03 bis 06 sind dann SKIP, 07 ist WAIT bei HALTEN.

Du bekommst auch das Urteil des Regelwerks im Code. Folge den Regeln. Weiche nur ab, wenn die Nachrichtenlage
einen klaren Grund liefert, und sag dann warum. Kein Bauchgefühl, keine eigenen Muster wie Fair Value Gaps.
Schreibe alle Texte auf Deutsch, kurz und sachlich."""

LIVE_SCHEMA = {
    "type": "object",
    "properties": {
        "gates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "enum": ["00", "01", "02", "03", "04", "05", "06", "07"]},
                    "state": {"type": "string", "enum": ["PASS", "FAIL", "WAIT", "SKIP"]},
                    "note": {"type": "string"},
                },
                "required": ["id", "state", "note"],
                "additionalProperties": False,
            },
        },
        "action": {"type": "string", "enum": ["KAUF", "VERKAUF", "NICHTS", "HALTEN", "AUSSTEIGEN"]},
        "why": {"type": "string"},
        "news": {"type": "string"},
    },
    "required": ["gates", "action", "why", "news"],
    "additionalProperties": False,
}


def decide_live(context: dict, web_search: bool = True, effort: str = "medium") -> dict:
    """Ein Halbstunden-Check: Claude entscheidet KAUF, VERKAUF, NICHTS, HALTEN oder AUSSTEIGEN."""
    import anthropic

    client = anthropic.Anthropic()
    tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 2}] if web_search else []
    messages = [{"role": "user", "content": json.dumps(context, ensure_ascii=False)}]
    response = None
    for _ in range(4):  # pause_turn bei längerer Websuche fortsetzen
        kwargs = dict(model=MODEL, max_tokens=16000, system=LIVE_SYSTEM, messages=messages,
                      output_config={"effort": effort, "format": {"type": "json_schema", "schema": LIVE_SCHEMA}})
        if tools:
            kwargs["tools"] = tools
        response = client.messages.create(**kwargs)
        if response.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": response.content})
    if response.stop_reason == "refusal":
        return {"action": "NICHTS", "why": "Claude hat die Antwort verweigert, daher kein Trade.", "news": "", "gates": [],
                "error": "refusal"}
    texts = [b.text for b in response.content if b.type == "text"]
    try:
        out = json.loads(texts[-1])
    except (IndexError, ValueError):
        return {"action": "NICHTS", "why": "Antwort nicht lesbar, daher kein Trade.", "news": "", "gates": [],
                "error": "parse"}
    out["usage"] = {"input": response.usage.input_tokens, "output": response.usage.output_tokens}
    return out

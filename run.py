"""Backtest starten und das Spinnen-Dashboard bauen.

Beispiele:
    python run.py                       # echte Kurse von Yahoo (ES=F, letzte ~60 Tage)
    python run.py --source synthetic    # künstliche Kurse, nur zum Ausprobieren
    python run.py --source csv --csv meine_kurse.csv
    python run.py --claude-desk 10      # zusätzlich: Claude bewertet 10 Checks (API-Key nötig)

Ergebnis: results/results.json und dashboard/index.html (im Browser öffnen).
Nur Simulation. Es wird nichts an einen Broker geschickt.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from noisedesk import data, ledger
from noisedesk.strategy import Config, run_backtest

ROOT = Path(__file__).parent
TEMPLATE = ROOT / "dashboard" / "template.html"


def variants(base: Config) -> list[Config]:
    return [
        base,
        replace(base, name="Ohne Momentum-Override", momentum_override=False),
        replace(base, name="Band x1,5", band_mult=1.5),
        replace(base, name="Ziel 3R statt 10R", target_r=3.0),
    ]


def summarize(res: dict, with_curve: bool = False) -> dict:
    st = ledger.stats(res["trades"], res["config"]["point_value"])
    if not with_curve:
        st.pop("equity_1mes_usd", None)
    ch = ledger.challenge(res["trades"])
    free = ledger.challenge(res["trades"], stop_on_loss=False)
    if not with_curve:
        ch.pop("path", None)
        free.pop("path", None)
    return {"name": res["config"]["name"], "stats": st, "challenge": ch, "challenge_free": free,
            "attempts": ledger.attempts(res["trades"])}


def build(df, source: str, symbol: str, live: bool = False, desk_n: int = 0) -> dict:
    cfgs = variants(Config())
    main = run_backtest(df, cfgs[0], live=live)
    out_main = summarize(main, with_curve=True)
    out_main.update(trades=main["trades"], checks=main["checks"], days=main["days"],
                    config=main["config"], open_trade=main.get("open_trade"))
    others = [summarize(run_backtest(df, c)) for c in cfgs[1:]]

    warm_days = [d for d in main["days"] if d["warm"]]
    bh = None
    if warm_days:
        first, last = warm_days[0], warm_days[-1]
        pts = last["close"][-1] - first["open"][0]
        bh = {"from": first["day"], "to": last["day"], "pts": round(pts, 2), "usd_1mes": round(pts * 5, 2)}

    desk = None
    if desk_n:
        from noisedesk.desk import review
        desk = review(main, desk_n)

    return {
        "meta": {
            "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "source": source, "symbol": symbol, "synthetic": source == "synthetic", "live": live,
            "first_day": main["days"][0]["day"] if main["days"] else None,
            "last_day": main["days"][-1]["day"] if main["days"] else None,
            "n_days": len(main["days"]), "n_warm_days": len(warm_days),
        },
        "main": out_main,
        "variants": [{k: v for k, v in out_main.items() if k in ("name", "stats", "challenge", "challenge_free", "attempts")}]
        + others,
        "buy_hold": bh,
        "desk": desk,
    }


def write_outputs(payload: dict, dash_name: str = "index.html", results: bool = True) -> Path:
    (ROOT / "results").mkdir(exist_ok=True)
    slim = {k: v for k, v in payload.items() if k != "main"}
    slim["main"] = {k: v for k, v in payload["main"].items() if k not in ("checks", "days")}
    if results:
        (ROOT / "results" / "results.json").write_text(json.dumps(slim, ensure_ascii=False, indent=1))
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = "<!doctype html>\n<html lang=\"de\">\n" + TEMPLATE.read_text().replace("/*__NOISE_DATA__*/null", blob)
    out = ROOT / "dashboard" / dash_name
    out.write_text(html)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="yfinance", choices=["yfinance", "synthetic", "csv"])
    ap.add_argument("--symbol", default="ES=F", help="Yahoo-Symbol, ES=F ist der S&P-Future (MES bewegt sich gleich)")
    ap.add_argument("--csv", help="Pfad zur CSV bei --source csv")
    ap.add_argument("--claude-desk", type=int, default=0, metavar="N", help="Claude bewertet N Checks (kostet API-Guthaben)")
    a = ap.parse_args()

    df = data.load(a.source, a.symbol, a.csv)
    payload = build(df, a.source, a.symbol, desk_n=a.claude_desk)
    out = write_outputs(payload)

    m, st, ch = payload["meta"], payload["main"]["stats"], payload["main"]["challenge"]
    print(f"Daten: {m['source']} {m['symbol']}, {m['n_days']} Tage ({m['first_day']} bis {m['last_day']}), "
          f"davon {m['n_warm_days']} handelbar nach 14 Tagen Aufwärmen")
    if st.get("n"):
        print(f"Trades: {st['n']}, Trefferquote {st['win_rate']:.0%}, Summe {st['sum_r']:+.1f}R, "
              f"1 MES: {st['pnl_1mes_usd']:+,.0f} $")
        print(f"10-$-Challenge: {ch['max_doubles']} Verdopplungen, Höchststand {ch['peak']:,.2f} $, Ende {ch['final']:,.2f} $")
    else:
        print("Keine Trades.")
    print(f"Dashboard: {out}")


if __name__ == "__main__":
    main()

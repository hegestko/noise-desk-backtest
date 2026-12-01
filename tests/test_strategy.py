import pytest
import pandas as pd

from noisedesk import ledger
from noisedesk.strategy import Config, run_backtest
from noisedesk.synthetic import make_session_data


def test_synthetic_run_has_trades_and_valid_checks():
    res = run_backtest(make_session_data(days=40), Config())
    assert res["trades"], "auf 40 Tagen sollte es Trades geben"
    for c in res["checks"]:
        assert len(c["gates"]) == 8
        assert c["verdict"] in {"TRADE", "NO TRADE", "WAIT", "HOLD", "EXIT"}
    for t in res["trades"]:
        assert t["reason"] in {"STOP", "BREAKEVEN", "ZIEL 10R", "NOISE EXIT", "BELL"}
        assert t["entry_time"] >= "10:00" and t["exit_time"] <= "16:00"


def test_no_trades_during_warmup():
    res = run_backtest(make_session_data(days=40), Config())
    first_days = {d["day"] for d in res["days"][:14]}
    assert not any(t["day"] in first_days for t in res["trades"])


def test_ten_r_doubles_and_loss_ends_challenge():
    win = {"r_net": 10.0, "pts": 30.0}
    loss = {"r_net": -1.0, "pts": -3.0}
    ch = ledger.challenge([win, win, loss, win])
    assert ch["max_doubles"] == 2
    assert ch["bust_trade"] == 2
    assert ch["final"] == 36.0  # 40 $ minus 10 %


def test_live_mode_keeps_position_open():
    df = make_session_data(days=40)
    for cut in range(30, 70, 4):
        last_day = df.index[-1].date()
        part = pd.concat([df[df.index.date != last_day], df[df.index.date == last_day].iloc[:cut]])
        res = run_backtest(part, Config(), live=True)
        assert all(t["reason"] != "BELL" or t["day"] != str(last_day) for t in res["trades"])


def test_agent_guardrails_need_breakout_and_valid_stop():
    import agent

    day = {"bias": 1, "or_hi": 6010.0, "or_lo": 6000.0,
           "close": [6030.0], "upper": [6025.0], "lower": [5990.0], "vwap": [6012.0]}
    t, _ = agent.make_ticket(day, 0, 1)          # Ausbruch nach oben, passt zur grünen Kerze
    assert t and t["stop"] == 6000.0 and t["target"] == 6330.0 and t["kind"] == "Normal"
    assert agent.make_ticket(day, 0, -1)[0] is None   # Verkauf ohne Bruch unten: abgelehnt
    day["close"] = [6020.0]                       # im Band
    assert agent.make_ticket(day, 0, 1)[0] is None
    day.update(close=[5980.0])                    # Bruch nach unten gegen die grüne Kerze: Override
    t, _ = agent.make_ticket(day, 0, -1)
    assert t and t["kind"] == "Momentum" and t["stop"] == 6012.0  # weiter entfernt: VWAP

# Noise Desk

Nachbau des Experiments aus dem Video "How many Times can Claude Double $10 Day Trading" (Green Giraff3) und seinem Blogbeitrag. Ein kleiner Backtest mit Spinnen-Dashboard und einem Papiergeld-Modus.

**Nur Simulation und Papiergeld.** Der Code kennt keinen Broker, platziert keine Orders und ist keine Anlageberatung.

## Schnellstart

```bash
git clone https://github.com/hegestko/noise-desk-backtest.git
cd noise-desk-backtest
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run.py
open dashboard/index.html        # Windows: start dashboard\index.html
```

Ohne Internet oder zum Ausprobieren: `python run.py --source synthetic` (künstliche Kurse, im Dashboard als "Beispieldaten" markiert).

Eine GitHub Action rechnet den Backtest werktags nach US-Börsenschluss neu und legt `dashboard/index.html` und `results/results.json` ins Repo. Starten kannst du sie auch von Hand unter Actions, "Backtest mit echten Kursen", "Run workflow".

## Claude-Desk wie im Video

Wie beim Creator schaut Claude während der US-Sitzung alle 30 Minuten auf den Markt und entscheidet selbst. Statt den Bildschirm zu steuern, bekommt Claude die Zahlen direkt: die 5-Minuten-Kerzen des Tages, Noise Band, VWAP, das Urteil des Regelwerks und aktuelle Schlagzeilen. Bei Bedarf sucht Claude selbst im Web nach News wie Earnings oder Fed-Terminen. Dann geht Claude die 8 Gates durch und sagt KAUF, VERKAUF, NICHTS, HALTEN oder AUSSTEIGEN, mit Begründung.

Was der Code dabei festhält, egal was Claude sagt:
- immer genau 1 MES (im Video waren es am Ende 30 Kontrakte ohne Stop, daran ist die Challenge gescheitert)
- Stop ist Pflicht, Ziel 10R, ab +3R Stop auf Einstand, um 15:55 alles zu
- Einstieg nur, wenn der Kurs außerhalb des Noise Bands schließt, höchstens 5 Trades am Tag
- nur Papiergeld, es gibt keinen Broker

**Einrichten (einmal):**

1. API-Key holen: auf console.anthropic.com anmelden, unter Settings, API Keys einen Key erstellen und etwas Guthaben aufladen.
2. Im Repo-Ordner die Vorlage kopieren und den Key eintragen:

```bash
cp .env.example .env
# .env öffnen und ANTHROPIC_API_KEY=sk-ant-... eintragen
```

3. Optional Telegram eintragen (siehe unten), dann kommen Einstiege und Ausstiege aufs Handy.
4. Testen, ob alles klappt. Claude bewertet den letzten Check, gebucht wird nichts:

```bash
python agent.py --test
```

**Starten:** an einem Handelstag ab 15:30 deutscher Zeit (9:30 New York)

```bash
python agent.py
```

Das Fenster offen lassen, Strg+C beendet. Der Rechner darf nicht schlafen, auf dem Mac hilft `caffeinate -i python agent.py`. `dashboard/agent.html` zeigt die Spinne mit Claudes Gates und Begründung, einfach im Browser neu laden. Die Papier-Trades stehen in `paper/agent_state.json`.

**Kosten:** Claude wird bis zu 12 Mal am Tag gefragt. Geschätzt 1 bis 2 $ pro Handelstag, je nachdem wie oft Claude im Web sucht. `NOISE_WEB_SEARCH=0` in der `.env` schaltet die Websuche aus.

## Was der Creator gemacht hat

Er handelt den Micro-S&P-Future (MES) im Papiergeld-Konto von TradingView. Claude schaut alle 30 Minuten auf den Chart und geht 8 Prüfungen durch. Startkapital 10 $, jeder Trade riskiert 10 %. Ein Treffer bei 10R verdoppelt das Konto. Er berichtet von 10 Verdopplungen in etwa einem Monat, danach war alles weg.

## Die Strategie

Sie kombiniert zwei Studien von Carlo Zarattini und Andrew Aziz.

1. **Erste Kerze (Zarattini und Aziz, 2023).** Die erste 5-Minuten-Kerze ab 9:30 New York gibt die Richtung vor. Grün heißt long, rot heißt short. Der Stop liegt am anderen Ende dieser Kerze, das Ziel bei 10R (zehnmal das Risiko).
2. **Noise Band (Barbon, Aziz und Zarattini, 2024).** Für jede Uhrzeit wird gemessen, wie weit sich der Kurs an den letzten 14 Tagen im Schnitt von der Tageseröffnung entfernt hat. Das ist der normale Zappel-Bereich. Erst wenn der Kurs zur vollen oder halben Stunde außerhalb dieses Bands schließt, gilt die Bewegung als echt.
3. **Einstieg.** Nur wenn beides passt: Ausbruch aus dem Band in die Richtung der ersten Kerze. Läuft der Ausbruch gegen die erste Kerze, greift der Momentum-Override (hat der Creator mitten im Lauf eingeführt). Dann liegt der Stop an Bandkante oder VWAP.
4. **Ausstieg.** Ziel 10R, Stop, oder bei einem späteren Halbstunden-Check zurück hinter Band oder VWAP ("Noise Exit"). Ab +3R steht der Stop auf Einstand. Um 15:55 wird alles geschlossen.
5. **Hausregeln.** Gebühren und Schlupf (hier 0,75 Punkte hin und zurück) dürfen höchstens 10 % von 1R ausmachen, beim Override 20 %. Höchstens 5 Trades pro Tag.

### Die 8 Prüfungen (die Spinne)

| Gate | Frage |
|---|---|
| 00 SCAN | Welche Richtung hat die erste Kerze? |
| 01 NEWS | Gibt es heute einen wichtigen Termin? |
| 02 NOISE | Schließt der Kurs außerhalb des Bands? |
| 03 AGREE | Passt der Ausbruch zur ersten Kerze (oder Override)? |
| 04 COST | Sind die Gebühren klein genug im Verhältnis zu 1R? |
| 05 STRESS | Hält das auch bei doppelten Gebühren? |
| 06 RECORD | Ist das Tageslimit von 5 Trades noch frei? |
| 07 TICKET | Einstieg, Stop, Ziel und Einstand-Marke festlegen |

Jedes Gate ist PASS, FAIL, WAIT oder SKIP. Beim ersten, das nicht PASS ist, ist Schluss. Die Spinne im Dashboard läuft genau diese Kette ab.

### Die 10-$-Challenge

Pro Trade werden 10 % des Kontos riskiert. Ergebnis in R mal 10 % ist die Kontoveränderung: +10R verdoppelt, -1R kostet 10 %. Wie im Video endet die Runde beim ersten Trade, der im Minus schließt. Zum Vergleich zeigt das Dashboard auch, wie oft man mit Neustart nach jedem Verlust wieder hochkommt, und den Verlauf ganz ohne Abbruch.

## Das Dashboard

`dashboard/index.html` im Browser öffnen. Oben Tag und Halbstunden-Check wählen, dann läuft die Spinne vom Desk durch die Prüfungen. Rechts stehen die Gates mit Begründung und der Spec-Score, darunter der Tageschart mit Noise Band, VWAP und Trades, das Papier-Ticket, das Crawl-Log und die 10-$-Leiter bis 10.485.760 $. Weiter unten: Kennzahlen, Equity-Kurve mit 1 MES, Varianten und alle Trades. Ein Klick auf einen Trade springt zum passenden Check. "Auto" spielt einen Check nach dem anderen ab.

## Papiergeld-Modus (live)

```bash
python paper.py
```

Läuft während der US-Sitzung (15:30 bis 22:00 deutscher Zeit). Alle 5 Minuten holt es neue Kurse von Yahoo, prüft die Regeln und bucht Papier-Trades in `paper/journal.csv`. `dashboard/live.html` zeigt den heutigen Stand, einfach neu laden. Yahoo liefert Futures-Kurse etwa 10 Minuten verzögert.

### Telegram (optional, für agent.py und paper.py)

1. In Telegram mit `@BotFather` einen eigenen Bot anlegen (`/newbot`), der Bot-Token kommt als Antwort.
2. Dem neuen Bot eine Nachricht schicken, dann `https://api.telegram.org/bot<TOKEN>/getUpdates` im Browser öffnen und die `chat.id` ablesen.
3. Beides in die `.env` eintragen (`TELEGRAM_BOT_TOKEN=...` und `TELEGRAM_CHAT_ID=...`).

Dann kommt jeder Einstieg, jeder Ausstieg und der Tagesabschluss als Nachricht.

## Claude im Backtest (optional)

Im Video entscheidet Claude selbst. Hier entscheidet der Code nach festen Regeln, und Claude kann zum Vergleich gefragt werden:

```bash
pip install anthropic
export ANTHROPIC_API_KEY="..."
python run.py --claude-desk 10
```

Claude bekommt zu 10 Checks dieselben Zahlen und gibt sein eigenes Urteil ab. Das Dashboard zeigt, wo Claude und Code übereinstimmen. Kostet ein paar Cent API-Guthaben.

## Grenzen

- Yahoo liefert 5-Minuten-Kurse nur für die letzten etwa 60 Tage. Davon gehen 14 Tage fürs Aufwärmen des Noise Bands drauf, es bleiben gut 40 handelbare Tage.
- Gerechnet wird mit dem großen S&P-Future (ES=F). MES bewegt sich identisch, nur mit 5 $ statt 50 $ pro Punkt.
- Einstieg zum Schlusskurs der Check-Kerze, Stops und Ziele innerhalb der Kerze. Liegen Stop und Ziel in derselben Kerze, zählt der Stop (vorsichtig gerechnet).
- Termine wie CPI oder Fed-Sitzungen sind nicht hinterlegt. `Config.news_dates` kann man füllen.
- 40 Tage sind sehr wenig. Ein Ergebnis hier sagt kaum etwas darüber, ob die Strategie langfristig funktioniert.

## Dateien

```
run.py                  Backtest starten, Dashboard bauen
agent.py                Claude-Desk live wie im Video (Papiergeld)
paper.py                Papiergeld live nur mit festen Regeln, ohne Claude
noisedesk/strategy.py   Regeln und die 8 Gates
noisedesk/ledger.py     10-$-Challenge und Kennzahlen
noisedesk/data.py       Kurse laden (Yahoo, CSV, künstlich)
noisedesk/desk.py       Claudes Anweisungen und Entscheidungen
dashboard/template.html Spinnen-Dashboard
tests/                  pytest
```

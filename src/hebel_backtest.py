#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Forward-Test fuer die Hebel-Ampel (scorer.py::hebel_ampel()).

Misst, OB "gruen" (alle Kriterien erfuellt) tatsaechlich einen besseren
Forward-Return liefert als "gelb" (Markt/Trend intakt, aber noch nicht
reif) - unverzerrt, weil die Einstufung VOR dem Ergebnis feststand.
Gleiches Grundprinzip wie Signal-Hub/src/pivot_backtest.py (--log/
--evaluate), hier bewusst OHNE Retro-Modus: die Hebel-Ampel kombiniert
mehrere bereits fertige Fremd-Ampeln (Markt-Regime, Pivot-Status, Stage-2-
Trend, ...) - eine historische Walk-Forward-Rekonstruktion muesste all das
rueckwirkend neu bestimmen. Das lohnt sich fuer einen ersten Baustein
nicht; die Forward-Log-Stichprobe reift stattdessen einfach ueber
Kalenderzeit, wie es das Pivot-Vorbild vorgemacht hat.

  python3 src/hebel_backtest.py --log       # haengt heutige "gruen"/"gelb"-
        Ticker aus data/priceaction.json mit Datum+Kurs ans Forward-Logbuch
        (~/Library/Application Support/PriceActionHub/hebel_logbuch.json).
  python3 src/hebel_backtest.py --evaluate  # bewertet gereifte Picks
        (>=21/50/78 Kalendertage) gegen aktuelle Yahoo-Kurse, schreibt
        data/hebel_backtest.json.

run.py ruft log_und_evaluate() bei jedem Lauf auf (kein eigenes
Scheduling wie bei Signal-Hubs woechentlichem Pivot-Evaluations-Loop -
die Hebel-Stichprobe ist klein genug, um jedes Mal mitzulaufen).
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

import index_vergleich
import pfade
import kursdaten

HORIZONTE = [("4W", 21), ("8W", 50), ("12W", 78)]   # Mindest-KALENDERtage je Kohorte
DUBLETTEN = 0   # vom letzten evaluate() herausgefilterte Dubletten (seit 2026-10-04)
HAERTETEST = {}   # Zusatzauswertung des letzten evaluate() (seit 2026-12-29, index_vergleich.Haertetest)
STUFEN = ("gruen", "gelb")


def _stats(rets):
    if not rets:
        return {"n": 0, "win": None, "avg": None, "median": None}
    rets = sorted(rets)
    n = len(rets)
    win = sum(1 for r in rets if r > 0) / n
    avg = sum(rets) / n
    median = rets[n // 2] if n % 2 else (rets[n // 2 - 1] + rets[n // 2]) / 2
    return {"n": n, "win": round(win * 100, 1),
            "avg": round(avg * 100, 2), "median": round(median * 100, 2)}


def _bucket(elapsed_tage):
    """Kalendertage -> reifster Horizont (oder None, wenn noch zu jung)."""
    if elapsed_tage >= 78:
        return "12W"
    if elapsed_tage >= 50:
        return "8W"
    if elapsed_tage >= 21:
        return "4W"
    return None


# ---------------------------------------------------------------------------
def _logbuch_load():
    if os.path.exists(pfade.HEBEL_LOGBUCH):
        try:
            return json.load(open(pfade.HEBEL_LOGBUCH, encoding="utf-8"))
        except Exception:
            return []
    return []


def _logbuch_save(lb):
    with open(pfade.HEBEL_LOGBUCH, "w", encoding="utf-8") as f:
        json.dump(lb, f, ensure_ascii=False, indent=2)


def log_heute():
    if not os.path.exists(pfade.PRICEACTION_JSON):
        print("Keine priceaction.json -> nichts zu loggen.")
        return
    daten = json.load(open(pfade.PRICEACTION_JSON, encoding="utf-8"))
    heute = datetime.now().strftime("%Y-%m-%d")
    lb = _logbuch_load()
    # Doppel-Pruefung ueber den belegten Handelstag statt das Schreibdatum
    # (seit 2026-10-04, siehe index_vergleich.logbuch_schluessel): Sa-, So- und
    # Mo-Lauf sehen dieselben Freitagskurse und legen nur EINEN Eintrag an.
    bekannt = {index_vergleich.logbuch_schluessel(e, "ticker", "stufe") for e in lb}
    cache = kursdaten.lade_cache()
    idx_charts = index_vergleich.lade_index_charts(kursdaten.hole_chart_cached, cache, heute)
    neu = 0
    for t in daten.get("treffer", []):
        stufe = (t.get("hebel_ampel") or {}).get("stufe")
        if stufe not in STUFEN:
            continue
        eintrag = {
            "datum": heute, "ticker": t.get("ticker"),
            "yahoo_symbol": t.get("yahoo_symbol"), "markt": t.get("markt"),
            "stufe": stufe, "preis_signal": t.get("preis"),
        }
        ht = index_vergleich.handelstag_fuer(idx_charts, t.get("markt"),
                                             t.get("yahoo_symbol") or t.get("ticker"))
        if ht:
            eintrag["handelstag"] = ht
        key = index_vergleich.logbuch_schluessel(eintrag, "ticker", "stufe")
        if key in bekannt:
            continue
        lb.append(eintrag)
        bekannt.add(key)
        neu += 1
    kursdaten.speichere_cache(cache)
    # Aufbewahrung nach ALTER statt nach Eintragszahl (seit 2026-09-13). Die
    # fruehere Kappe "lb[-N:]" skalierte mit der Treffermenge: bei ~417
    # Hebel- bzw. ~172 Pivot-Eintraegen je Tag behielt sie in der Cloud nur
    # 12 bzw. 29 Tage und loeschte Episoden, bevor sie 4W/8W/12W erreichen
    # konnten (Hebel-Backtest dauerhaft n=0, Pivot nie 8W/12W; Pivot-
    # Episoden 02.07.-15.08.2026 dadurch unwiederbringlich verloren).
    # 120 Tage = laengster Horizont (78 Kalendertage) plus Puffer.
    aufbewahrung_tage = 120
    grenze = (datetime.now().date() - timedelta(days=aufbewahrung_tage)).isoformat()
    lb = [e for e in lb if (e.get("datum") or "") >= grenze]
    _logbuch_save(lb)
    print(f"Hebel-Forward-Logbuch: {neu} neue Picks ergaenzt (gesamt {len(lb)}).")


# ---------------------------------------------------------------------------
def evaluate():
    lb = _logbuch_load()
    if not lb:
        print("Hebel-Logbuch leer -> erst --log sammeln lassen.")
        return {}, []
    cache = kursdaten.lade_cache()
    heute_dt = datetime.now().date()
    heute_str = heute_dt.isoformat()
    eimer = {s: {h: [] for h, _ in HORIZONTE} for s in STUFEN}
    # Index-Vergleich (seit 2026-09-12, Systempruefung Punkt 5), siehe
    # muster_backtest.py - gleiche Methodik fuer alle Kohorten des Systems.
    eimer_edge = {s: {h: [] for h, _ in HORIZONTE} for s in STUFEN}
    idx_charts = index_vergleich.lade_index_charts(
        kursdaten.hole_chart_cached, cache, heute_str)
    haerte = index_vergleich.Haertetest(idx_charts)
    einzelfaelle = []
    charts = {}
    # Dubletten-Filter (seit 2026-10-04, siehe index_vergleich.ist_dublette):
    # eine Episode je Ticker, Kohorte und Startbar - Sa/So/Mo bzw. Feiertag +
    # Folgetag zaehlten vorher mehrfach mit identischem Ergebnis.
    global DUBLETTEN, HAERTETEST
    DUBLETTEN = 0
    gesehen = set()
    for e in lb:
        try:
            tage = (heute_dt - datetime.strptime(e["datum"], "%Y-%m-%d").date()).days
        except Exception:
            continue
        if e.get("stufe") not in eimer:
            continue
        sym = e.get("yahoo_symbol") or e.get("ticker")
        if sym not in charts:
            charts[sym] = kursdaten.hole_chart_cached(sym, cache, heute_str) or {}
        # Feste Fenster (seit 2026-09-13, Systempruefung Punkt 2), siehe
        # index_vergleich.fenster_returns: Signalkurs gegen den Schlusskurs genau
        # 21/50/78 Kalendertage spaeter. Die Episode zaehlt in jedem erreichten
        # Horizont; bk/ret meinen den laengsten davon (Einzelfall-Liste).
        start = index_vergleich.start_datum(e)
        rets = index_vergleich.fenster_returns(charts[sym], start, e.get("preis_signal"))
        bk, ret = index_vergleich.laengster_horizont(rets)
        if bk is None:
            continue
        if index_vergleich.ist_dublette(gesehen, charts[sym], start, sym, e["stufe"]):
            DUBLETTEN += 1
            continue
        edges = index_vergleich.fenster_edges(idx_charts, e.get("markt"), start, rets,
                                              pick_chart=charts[sym], ticker=sym)
        for h, r in rets.items():
            if r is None:
                continue
            eimer[e["stufe"]][h].append(r)
            if edges[h] is not None:
                eimer_edge[e["stufe"]][h].append(edges[h])
        haerte.lege(e["stufe"], index_vergleich.episoden_start(charts[sym], start), rets, edges,
                    haerte.beta(e.get("markt"), charts[sym], start, sym))
        edge = edges[bk]
        einzelfaelle.append({
            "ticker": e["ticker"], "yahoo_symbol": sym, "stufe": e["stufe"],
            "datum": e["datum"], "handelstag": e.get("handelstag"),
            "preis_signal": e["preis_signal"],
            "horizont": bk, "return_pct": round(ret * 100, 2),
            "edge_idx_pct": round(edge * 100, 2) if edge is not None else None,
            "fenster": {h: round(r * 100, 2) for h, r in rets.items() if r is not None},
        })
    kursdaten.speichere_cache(cache)
    HAERTETEST = haerte.auswertung()
    fr = {s: {h: index_vergleich.ergaenze_edge(_stats(eimer[s][h]), eimer_edge[s][h])
              for h, _ in HORIZONTE} for s in eimer}
    return fr, einzelfaelle


# ---------------------------------------------------------------------------
def _schreibe(out):
    with open(pfade.HEBEL_BACKTEST, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    with open(pfade.HEBEL_BACKTEST_JS, "w", encoding="utf-8") as f:
        f.write("window.HEBEL_BACKTEST_DATA = ")
        json.dump(out, f, ensure_ascii=False)
        f.write(";")


def _druck_tabelle(fr):
    print(f"{'Stufe':7s}{'Hor':5s}{'n':>5s}{'Win%':>7s}{'Ø%':>8s}{'ØvsIdx':>9s}{'>Idx%':>7s}")
    for stufe in STUFEN:
        for label, _ in HORIZONTE:
            s = fr.get(stufe, {}).get(label) or {}
            if not s.get("n"):
                continue
            # Index-Spalten (seit 2026-09-12), siehe muster_backtest.py
            e_avg = s.get("edge_idx_avg")
            e_win = s.get("edge_idx_win")
            print(f"{stufe:7s}{label:5s}{s['n']:5d}{s['win']:7.1f}{s['avg']:8.2f}"
                  f"{(e_avg if e_avg is not None else 0):+9.2f}"
                  f"{(e_win if e_win is not None else 0):7.1f}")


def log_und_evaluate():
    """Bequemer Einstiegspunkt fuer run.py: loggen + auswerten + schreiben in
    einem Aufruf."""
    log_heute()
    fr, einzelfaelle = evaluate()
    out = {
        "erstellt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "hinweis": ("Forward-Test mit festen Fenstern (seit 2026-09-13): Kurs am Signaltag "
                    "(hebel_ampel.stufe gruen/gelb) vs. Schlusskurs genau 21/50/78 "
                    "Kalendertage spaeter; eine Episode zaehlt in jedem erreichten Horizont, "
                    "ihr Wert bleibt danach fest. Unverzerrt (Einstufung stand vor dem "
                    "Ergebnis fest). Kein Retro-Modus (siehe Docstring in hebel_backtest.py). "
                    "Je Ticker, Kohorte und Starttag zaehlt nur eine Episode (seit 2026-10-04: "
                    "Sa/So/Mo bzw. Feiertag + Folgetag waren vorher Dubletten)."),
        "forward_realisiert": fr,
        "forward_einzelfaelle": einzelfaelle,
        "dubletten_gefiltert": DUBLETTEN,
        "haertetest": index_vergleich.haertetest_block(HAERTETEST),
    }
    _schreibe(out)
    if einzelfaelle:
        print(f"\n=== Hebel-Ampel Forward-Test ({len(einzelfaelle)} gereifte Einzelfaelle) ===")
        _druck_tabelle(fr)
    if DUBLETTEN:
        print(f"Dubletten herausgefiltert (gleicher Starttag): {DUBLETTEN}")
    print(f"Gespeichert: {pfade.HEBEL_BACKTEST}")
    return fr, einzelfaelle


def main():
    args = sys.argv[1:]
    if "--log" in args:
        log_heute()
        return
    if "--evaluate" in args:
        log_und_evaluate()
        return
    print("Nutzung: hebel_backtest.py --log | --evaluate")


if __name__ == "__main__":
    main()

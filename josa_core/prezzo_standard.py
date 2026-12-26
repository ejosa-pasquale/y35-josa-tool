"""Prezzo standard dell'energia (in azienda e a casa), senza IVA, aggiornato ogni 3 mesi.

Regola (decisione di Pasquale, 26/12/2026):
- prezzo = PUN medio degli ultimi 12 mesi x (1 + perdite di rete) + componenti della bolletta;
- in azienda le componenti sono quelle di ComponentiBolletta (fornitore, dispacciamento,
  trasporto e oneri, accisa; quota potenza esclusa) = 0,0845 EUR/kWh;
- a casa si conta solo il costo di ogni kWh in piu' (struttura ARERA domestici, senza quote fisse);
- il valore si aggiorna il 1 gennaio, 1 aprile, 1 luglio e 1 ottobre con i 12 mesi chiusi fino
  al mese prima; primo valore il 26/12/2026 con i 12 mesi fino a novembre 2026 (0,26 EUR/kWh);
- se a una data di aggiornamento mancano dei mesi nel file dati, resta il valore precedente
  e la tabella delle ipotesi lo segnala;
- uno studio gia' fatto tiene il prezzo e la data con cui e' stato calcolato (sono scritti
  nella sua tabella delle ipotesi e nel file dello studio): l'aggiornamento vale solo per i nuovi.

I PUN mensili stanno in dati/pun_mensile.json (GME).
"""
from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path

from josa_core.prezzi_mercato import ComponentiBolletta

FILE_PUN = Path(__file__).parent / "dati" / "pun_mensile.json"

PRIMO_CALCOLO = date(2026, 12, 26)          # valore approvato: 12 mesi fino a novembre 2026
MESI_TRIMESTRE = (1, 4, 7, 10)              # date di aggiornamento: il primo giorno di questi mesi

# Casa: costo di ogni kWh in piu' (EUR/kWh, senza IVA): fornitore, trasporto, oneri, accisa domestici
CASA_COMPONENTI = {"fornitore": 0.015, "trasporto": 0.0147, "oneri": 0.0332, "accisa": 0.0227}

MESI_IT = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
           "settembre", "ottobre", "novembre", "dicembre"]


def _mese_prima(anno: int, mese: int, n: int = 1) -> tuple[int, int]:
    k = anno * 12 + (mese - 1) - n
    return k // 12, k % 12 + 1


def _chiave(anno: int, mese: int) -> str:
    return f"{anno:04d}-{mese:02d}"


def _nome_mese(chiave: str) -> str:
    a, m = chiave.split("-")
    return f"{MESI_IT[int(m) - 1]} {a}"


@lru_cache(maxsize=4)
def _pun(path: str = str(FILE_PUN)) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def date_aggiornamento(fino_a: date) -> list[date]:
    """Primo calcolo e poi le date trimestrali, fino a 'fino_a' compreso."""
    out = [PRIMO_CALCOLO]
    a, m = PRIMO_CALCOLO.year, PRIMO_CALCOLO.month
    while True:
        a, m = (a + 1, 1) if m == 12 else (a, m + 1)
        if m not in MESI_TRIMESTRE:
            continue
        d = date(a, m, 1)
        if d > fino_a:
            return out
        out.append(d)


def _finestra(d: date) -> list[str]:
    """I 12 mesi chiusi fino al mese prima della data di aggiornamento."""
    a, m = _mese_prima(d.year, d.month)
    return [_chiave(*_mese_prima(a, m, n)) for n in range(11, -1, -1)]


def prezzo_azienda(pun_eur_mwh: float) -> float:
    return ComponentiBolletta().prezzo_acquisto(pun_eur_mwh)


def prezzo_casa(pun_eur_mwh: float) -> float:
    perdite = ComponentiBolletta().perdite_rete_pct / 100.0
    return pun_eur_mwh / 1000.0 * (1.0 + perdite) + sum(CASA_COMPONENTI.values())


def stato(oggi: date | None = None, dati: dict | None = None) -> dict:
    """Prezzo standard valido oggi, con PUN medio, mesi usati, data e prossimo aggiornamento."""
    oggi = oggi or date.today()
    dati = dati or _pun()
    serie = dati["eur_mwh"]
    valido, ritardo = None, None
    for d in date_aggiornamento(max(oggi, PRIMO_CALCOLO)):
        mesi = _finestra(d)
        mancanti = [k for k in mesi if k not in serie]
        if mancanti:
            ritardo = {"data": d.isoformat(), "mesi_mancanti": mancanti}
            continue                      # resta il valore precedente
        valido, ritardo = (d, mesi), None
    if valido is None:                   # file incompleto anche per il primo calcolo
        raise ValueError("pun_mensile.json non ha i 12 mesi del primo calcolo")
    d, mesi = valido
    pun = sum(serie[k] for k in mesi) / 12.0
    ultimo = max(serie)
    prossimo = next(x for x in date_aggiornamento(date(oggi.year + 1, 12, 31)) if x > oggi)
    return {
        "data_calcolo": d.isoformat(),
        "prossimo_aggiornamento": prossimo.isoformat(),
        "mesi": [mesi[0], mesi[-1]],
        "periodo": f"{_nome_mese(mesi[0])} - {_nome_mese(mesi[-1])}",
        "pun_medio_eur_kwh": round(pun / 1000.0, 4),
        "azienda_eur_kwh": round(prezzo_azienda(pun), 2),
        "azienda_esatto_eur_kwh": round(prezzo_azienda(pun), 4),
        "casa_eur_kwh": round(prezzo_casa(pun), 2),
        "casa_esatto_eur_kwh": round(prezzo_casa(pun), 4),
        # prova di sensibilita': ultimo mese pubblicato per tutto il periodo
        "ultimo_mese": ultimo,
        "ultimo_mese_nome": _nome_mese(ultimo),
        "pun_ultimo_mese_eur_kwh": round(serie[ultimo] / 1000.0, 4),
        "azienda_ultimo_mese_eur_kwh": round(prezzo_azienda(serie[ultimo]), 3),
        "aggiornamento_in_ritardo": ritardo,
        "fonte_pun": "dati GME",
        "url": dati.get("url", ""),
    }


def _num(x: float, d: int) -> str:
    return f"{x:.{d}f}".replace(".", ",")


def avviso(oggi: date | None = None) -> str:
    """Messaggio per il team Y35 se un aggiornamento trimestrale attende dei PUN mensili (non va nei report)."""
    r = stato(oggi)["aggiornamento_in_ritardo"]
    if not r:
        return ""
    return (f"L'aggiornamento del {r['data']} del prezzo standard dell'energia attende il PUN di "
            + ", ".join(_nome_mese(k) for k in r["mesi_mancanti"])
            + ": aggiungerlo in josa_core/dati/pun_mensile.json. Fino ad allora resta il valore precedente.")


def voci(oggi: date | None = None) -> dict:
    """Le voci della tabella ipotesi che dipendono dal PUN (sostituiscono quelle del file)."""
    s = stato(oggi)
    c = ComponentiBolletta()
    k_az = c.spread_fornitore_eur_kwh + c.dispacciamento_eur_kwh + c.trasporto_oneri_eur_kwh + c.accisa_eur_kwh
    per = 1 + c.perdite_rete_pct / 100
    nota = (f" Aggiornato ogni 3 mesi: calcolo del {s['data_calcolo']}, prossimo il {s['prossimo_aggiornamento']}.")
    pun = _num(s["pun_medio_eur_kwh"], 4)
    return {
        "prezzo_energia_aziendale_eur_kwh": {
            "descrizione": "Energia in azienda, senza IVA", "valore": s["azienda_eur_kwh"], "unita": "EUR/kWh",
            "fonte": (f"PUN medio {s['periodo']} ({s['fonte_pun']}, {pun} EUR/kWh) x {_num(per, 2)} di perdite di rete "
                      f"+ {_num(k_az, 4)} EUR/kWh di fornitore, dispacciamento, trasporto, oneri e accisa "
                      f"(quota potenza esclusa) = {_num(s['azienda_esatto_eur_kwh'], 3)}." + nota),
            "data": s["data_calcolo"], "url": s["url"], "iva_inclusa": False},
        "prezzo_energia_aziendale_prova_eur_kwh": {
            "descrizione": f"Prova di sensibilita': energia in azienda al PUN di {s['ultimo_mese_nome']} per tutto il periodo, senza IVA (non usata nel piano)",
            "valore": s["azienda_ultimo_mese_eur_kwh"], "unita": "EUR/kWh",
            "fonte": f"PUN {s['ultimo_mese_nome']} ({_num(s['pun_ultimo_mese_eur_kwh'], 3)} EUR/kWh), stesso metodo dello standard",
            "data": s["data_calcolo"], "url": s["url"], "iva_inclusa": False},
        "prezzo_energia_domestica_eur_kwh": {
            "descrizione": "Energia a casa del conducente, senza IVA (solo il costo di ogni kWh in piu', senza quote fisse)",
            "valore": s["casa_eur_kwh"], "unita": "EUR/kWh",
            "fonte": (f"Stima Y35: PUN medio {s['periodo']} ({pun} EUR/kWh) x {_num(per, 2)} + "
                      + " + ".join(f"{_num(v, 4)} {k}" for k, v in CASA_COMPONENTI.items())
                      + f" (struttura ARERA domestici) = {_num(s['casa_esatto_eur_kwh'], 3)}; con IVA 10% "
                      f"{_num(s['casa_esatto_eur_kwh'] * 1.1, 3)}." + nota),
            "data": s["data_calcolo"], "url": "https://www.arera.it/consumatori/prezzi-e-tariffe", "iva_inclusa": False},
    }

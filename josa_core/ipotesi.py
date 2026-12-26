"""Tabella unica delle ipotesi standard Y35 (consumi, km, giorni, costi), con fonte e data.

I valori stanno in ipotesi_y35.json; i prezzi dei carburanti in
confronto_costi/prezzi_riferimento.json (MIMIT, pubblicati IVA inclusa). Tutti i prezzi
standard dello studio sono senza IVA: ai carburanti l'IVA si toglie qui, una volta sola
(la pagina /confronto legge invece il file direttamente e gestisce l'IVA da se').
Si usano solo quando il cliente non indica il dato: chi li usa lo dichiara nella lista
delle ipotesi dello studio.
"""
from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path

QUI = Path(__file__).parent

_PREZZI = {"prezzo_gasolio_eur_l": ("gasolio", "Gasolio, prezzo medio self service, senza IVA"),
           "prezzo_benzina_eur_l": ("benzina", "Benzina, prezzo medio self service, senza IVA")}


def _voci() -> dict:
    # i prezzi dell'energia legati al PUN cambiano ogni 3 mesi: la tabella si ricalcola per data
    return _voci_del_giorno(date.today().isoformat())


@lru_cache(maxsize=2)
def _voci_del_giorno(giorno: str) -> dict:
    voci = dict(json.loads((QUI / "ipotesi_y35.json").read_text(encoding="utf-8"))["voci"])
    try:   # energia in azienda e a casa: PUN medio 12 mesi, aggiornato ogni 3 mesi
        from josa_core import prezzo_standard
        voci.update(prezzo_standard.voci(date.fromisoformat(giorno)))
    except (OSError, ValueError, KeyError):
        pass   # file PUN illeggibile: restano i valori scritti in ipotesi_y35.json
    try:
        rif = json.loads((QUI / "confronto_costi" / "prezzi_riferimento.json").read_text(encoding="utf-8"))
        prezzi = rif["prezzi"]
        iva_pct = float(rif.get("iva_pct_default", 22.0))
        for voce, (chiave, descr) in _PREZZI.items():
            p = prezzi.get(chiave)
            if p:
                valore, fonte = float(p["valore"]), p.get("fonte", "")
                if p.get("iva_inclusa"):
                    lordo = valore
                    valore = round(lordo / (1.0 + iva_pct / 100.0), 3)
                    num = lambda x, d: f"{x:.{d}f}".replace(".", ",")
                    fonte = (f"{fonte}: {num(lordo, 3)} EUR/l IVA inclusa / {num(1 + iva_pct / 100, 2)} = "
                             f"{num(valore, 3)} senza IVA")
                voci[voce] = {"descrizione": descr, "valore": valore, "unita": p.get("unita", "EUR/l"),
                              "fonte": fonte, "data": p.get("data", ""), "url": p.get("url", ""),
                              "iva_inclusa": False}
    except (OSError, ValueError, KeyError):
        pass
    return voci


def valore(voce: str, riserva=None):
    """Valore standard di una voce (riserva se la voce manca)."""
    v = _voci().get(voce)
    return v["valore"] if v is not None else riserva


def tabella(usate: dict | None = None) -> list[dict]:
    """Tutte le voci con fonte e data. usate: {voce: valore del cliente} per segnare
    le voci indicate dal cliente (origine 'cliente') al posto dello standard."""
    usate = usate or {}
    out = []
    for voce, v in _voci().items():
        riga = {"voce": voce, "descrizione": v.get("descrizione", voce), "valore": v["valore"],
                "unita": v.get("unita", ""), "fonte": v.get("fonte", ""), "data": v.get("data", ""),
                "url": v.get("url", ""), "origine": "standard"}
        if usate.get(voce) is not None:
            riga.update(valore=usate[voce], origine="cliente", fonte="Dato indicato dal cliente", data="", url="")
        out.append(riga)
    return out


def giorni_anno() -> int:
    """Giorni con cui i km giornalieri diventano km dell'anno (giorni lavorativi)."""
    return int(valore("giorni_lavorativi_anno", 220))

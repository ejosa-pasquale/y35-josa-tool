"""Tabella unica delle ipotesi standard Y35 (consumi, km, giorni, costi), con fonte e data.

I valori stanno in ipotesi_y35.json; i prezzi dei carburanti in
confronto_costi/prezzi_riferimento.json (MIMIT). Si usano solo quando il cliente non
indica il dato: chi li usa lo dichiara nella lista delle ipotesi dello studio.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

QUI = Path(__file__).parent

_PREZZI = {"prezzo_gasolio_eur_l": ("gasolio", "Gasolio, prezzo medio self service"),
           "prezzo_benzina_eur_l": ("benzina", "Benzina, prezzo medio self service")}


@lru_cache(maxsize=1)
def _voci() -> dict:
    voci = dict(json.loads((QUI / "ipotesi_y35.json").read_text(encoding="utf-8"))["voci"])
    try:
        prezzi = json.loads((QUI / "confronto_costi" / "prezzi_riferimento.json").read_text(encoding="utf-8"))["prezzi"]
        for voce, (chiave, descr) in _PREZZI.items():
            p = prezzi.get(chiave)
            if p:
                voci[voce] = {"descrizione": descr, "valore": p["valore"], "unita": p.get("unita", "EUR/l"),
                              "fonte": p.get("fonte", ""), "data": p.get("data", ""), "url": p.get("url", ""),
                              "iva_inclusa": p.get("iva_inclusa")}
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

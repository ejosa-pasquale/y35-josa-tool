"""Confronto costi Gasolio vs Elettrico e misura del risparmio (IPMVP, opzione B).

- calcolo.py: costo energetico per 100 km, prezzo di pareggio, risparmio per veicolo e
  per flotta in base a dove si ricarica, sensitivita'. CO2 evitata dal modulo carbon.
- ipmvp.py: piano di misura e verifica, base di partenza firmata, risparmio verificato
  e success fee.
- report_pdf.py: report PDF con il brand Y35.

I prezzi di riferimento stanno in prezzi_riferimento.json (fonte e data per ogni
valore): nessun prezzo di mercato e' scritto nel codice.
"""

from .calcolo import (
    CANALI,
    DICITURA_IPMVP,
    calcola_confronto,
    carica_prezzi_riferimento,
    costo_netto,
    eur,
    num,
)
from .ipmvp import base_di_partenza, piano_mv, verifica_risparmio

__all__ = [
    "CANALI",
    "DICITURA_IPMVP",
    "calcola_confronto",
    "carica_prezzi_riferimento",
    "costo_netto",
    "eur",
    "num",
    "piano_mv",
    "base_di_partenza",
    "verifica_risparmio",
]

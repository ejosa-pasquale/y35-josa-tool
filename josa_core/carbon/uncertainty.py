"""Valutazione quantitativa dell'incertezza (IPCC 2006, Vol. 1, cap. 3, Approach 1).

Ogni componente e' una grandezza moltiplicativa di un termine di emissione
(km, km/L, kWh, litri, fattore di emissione) con la sua incertezza relativa
(semi-ampiezza dell'intervallo al 95%, in %). Per un prodotto le incertezze
relative si sommano in quadratura; per una somma si sommano in quadratura le
incertezze assolute (u% x valore del termine).

- Componenti di sola baseline (km, km/L, fattore carburante) -> U(BE).
- Componenti di solo progetto (kWh per fonte, fattore elettrico, litri PHEV) -> U(PE).
- Componenti comuni ai due scenari (nell'ex-ante: i km dichiarati, da cui
  derivano sia i litri della baseline sia i kWh del progetto) agiscono sulla
  riduzione: U = u% x ER.

U(ER) = sqrt(U(BE)^2 + U(PE)^2 + U(comune)^2). Trattare BE e PE come
indipendenti sovrastima l'incertezza della differenza quando sono correlati
positivamente: la scelta e' conservativa.

I valori di u% arrivano dalla sezione 'incertezze' della libreria dei fattori
(factors_it.json), ognuno con fonte o motivazione.
"""

from __future__ import annotations

import math
from typing import Optional


def u_pct(tabella: dict, sezione: str, chiave: str) -> tuple[float, str]:
    """Incertezza relativa (%) e motivazione di una fonte dati o di un fattore."""
    voce = (tabella.get(sezione) or {}).get(chiave)
    if voce is None:
        raise ValueError(f"Incertezza non definita in libreria per '{sezione}.{chiave}'")
    return float(voce["valore_pct"]), str(voce.get("motivazione", ""))


class Bilancio:
    """Raccoglie le componenti e calcola le incertezze combinate."""

    def __init__(self, tabella: dict):
        self.tabella = tabella
        self.componenti: list[dict] = []

    def add(self, scenario: str, voce: str, sezione: str, chiave: str, tco2e: float) -> None:
        """scenario: 'baseline' | 'progetto' | 'comune'. tco2e: termine di emissione su cui
        agisce la componente (per 'comune': la riduzione lorda)."""
        if tco2e is None or abs(tco2e) <= 0:
            return
        u, mot = u_pct(self.tabella, sezione, chiave)
        self.componenti.append({
            "scenario": scenario, "voce": voce, "fonte": chiave, "tipo": sezione,
            "incertezza_pct": round(u, 3), "su_tco2e": round(abs(tco2e), 4),
            "incertezza_tco2e": round(abs(tco2e) * u / 100.0, 4), "motivazione": mot,
        })

    def _quad(self, scenario: str) -> float:
        return math.sqrt(sum((c["su_tco2e"] * c["incertezza_pct"] / 100.0) ** 2
                             for c in self.componenti if c["scenario"] == scenario))

    def risultato(self, be_t: float, pe_t: float, er_lorda_t: float, metodo: str,
                  incertezza_manuale_pct: float) -> dict:
        u_be = self._quad("baseline")
        u_pe = self._quad("progetto")
        u_com = self._quad("comune")
        u_er = math.sqrt(u_be ** 2 + u_pe ** 2 + u_com ** 2)
        calc_pct = (u_er / er_lorda_t * 100.0) if er_lorda_t > 0 else 0.0
        sconto = calc_pct if metodo == "calcolata" else float(incertezza_manuale_pct)
        sconto = max(0.0, min(100.0, sconto))
        return {
            "metodo": metodo,
            "riferimento": "IPCC 2006 Guidelines, Vol. 1, cap. 3, Approach 1 (propagazione in quadratura)",
            "livello_confidenza": "95%",
            "baseline_tco2e": round(u_be, 4),
            "baseline_pct": round(u_be / be_t * 100.0, 2) if be_t > 0 else 0.0,
            "progetto_tco2e": round(u_pe, 4),
            "progetto_pct": round(u_pe / pe_t * 100.0, 2) if pe_t > 0 else 0.0,
            "comune_tco2e": round(u_com, 4),
            "riduzione_tco2e": round(u_er, 4),
            "riduzione_pct_calcolata": round(calc_pct, 2),
            "intervallo_95_tco2e": [round(er_lorda_t - u_er, 3), round(er_lorda_t + u_er, 3)],
            "sconto_applicato_pct": round(sconto, 2),
            "per_fonte": self.componenti,
        }


def fonte_da_testo(testo: Optional[str], default: str, candidati: tuple[str, ...]) -> str:
    """Riconosce la fonte dati dal testo libero 'fonte_dati' di un periodo (es. 'contatore MID',
    'CPMS', 'telematica'); se non la riconosce usa il default."""
    t = (testo or "").lower()
    chiavi = {
        "contatore_mid": ("mid", "contatore"),
        "export_cpms": ("cpms", "ocpp"),
        "telematica": ("telematic", "gps"),
        "odometro": ("odometr",),
        "fatture_cpo": ("cpo", "fattur"),
        "wallbox_con_misura": ("wallbox",),
        "rimborsi_casa_stimati": ("rimbors",),
        "fuel_card": ("fuel card", "fuelcard"),
    }
    for c in candidati:
        if any(k in t for k in chiavi.get(c, ())):
            return c
    return default

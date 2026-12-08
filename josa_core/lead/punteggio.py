"""Punteggio "pronta a elettrificare" 0-100.

Tre parti, ognuna 0-100:
  adatta  (30%)  e' il cliente giusto per Y35? flotta 50-500 auto, regione pilota
  momento (40%)  c'e' una spinta nei prossimi 12 mesi? piani flotta, colonnine previste...
  intento (30%)  ci sta gia' pensando? ha usato il tool (dominio dell'email aziendale)

Il calcolo e' deterministico: il modello raccoglie i segnali con le fonti, il
punteggio lo fa questo file, cosi' ogni numero si spiega.
"""
from __future__ import annotations

from typing import Optional

PESI = {"adatta": 0.30, "momento": 0.40, "intento": 0.30}
REGIONI_PILOTA = ("emilia-romagna", "lombardia")

# Tipi di segnale pubblico e quanto spingono il "momento".
SEGNALI_MOMENTO = {
    "piano_flotta_con_date": (100, "Piano di elettrificazione della flotta con date"),
    "colonnine_previste": (85, "Colonnine di ricarica previste o in ampliamento"),
    "car_policy_recente": (75, "Car policy rinnovata di recente"),
    "nuova_sede": (70, "Nuova sede, ampliamento o ristrutturazione"),
    "annuncio_lavoro_flotta": (60, "Cerca fleet, mobility o energy manager"),
    "target_emissioni": (50, "Target pubblico di riduzione delle emissioni"),
    "altro": (35, "Altro segnale utile"),
    "flotta_gia_elettrica": (0, "Flotta gia' in gran parte elettrica"),
}
SENZA_SEGNALI = 15
TETTO_GIA_ELETTRICA = 20

# Azioni fatte nel tool (eventi.py) e quanto dicono dell'intento.
AZIONI_INTENTO = {
    "verifica_preventivo": (100, "Ha verificato un preventivo"),
    "analisi_completa": (80, "Ha fatto un'analisi completa"),
    "diagnosi": (70, "Ha fatto la diagnosi della sede"),
    "report_cliente": (70, "Report cliente generato"),
    "orchestrazione": (60, "Ha simulato l'orchestrazione 30 giorni"),
    "confronto_costi": (60, "Ha confrontato gasolio ed elettrico"),
    "progetto_elettrico": (60, "Ha preparato il progetto elettrico"),
    "valuta_sito": (50, "Ha valutato un sito"),
    "stima_co2": (40, "Ha fatto la stima CO2"),
    "chat": (30, "Ha usato la chat"),
    "accesso": (20, "Ha lasciato l'email"),
}


def _punti_auto(auto: Optional[int], dipendenti: Optional[int]) -> tuple[int, str]:
    if auto is not None and auto > 0:
        if 50 <= auto <= 500:
            return 100, f"{auto} auto aziendali (fascia ideale 50-500)"
        if 20 <= auto < 50:
            return 70, f"{auto} auto aziendali (flotta piccola)"
        if 500 < auto <= 1500:
            return 70, f"{auto} auto aziendali (flotta grande: partire da una sede)"
        if auto > 1500:
            return 50, f"{auto} auto aziendali (flotta molto grande)"
        return 30, f"{auto} auto aziendali (flotta molto piccola)"
    if dipendenti:
        if 100 <= dipendenti <= 3000:
            return 70, f"{dipendenti} dipendenti, numero di auto non pubblicato"
        return 50, f"{dipendenti} dipendenti, numero di auto non pubblicato"
    return 50, "Dimensione della flotta non trovata"


def punteggio_adatta(scheda: dict) -> tuple[int, list[str]]:
    base, motivo = _punti_auto(scheda.get("auto_aziendali"), scheda.get("dipendenti"))
    regione = (scheda.get("regione") or "").strip().lower()
    pilota = any(r in regione for r in REGIONI_PILOTA)
    punti = round(base * 0.8 + (20 if pilota else 5))
    motivi = [motivo, ("Regione pilota: " + scheda.get("regione")) if pilota else
              ("Fuori dalle regioni pilota" + (f" ({scheda.get('regione')})" if scheda.get("regione") else ""))]
    return min(100, punti), motivi


def punteggio_momento(scheda: dict) -> tuple[int, list[str]]:
    segnali = scheda.get("segnali") or []
    tipi = {s.get("tipo") for s in segnali if s.get("tipo") in SEGNALI_MOMENTO}
    quota = scheda.get("quota_elettrica_pct")
    gia_elettrica = "flotta_gia_elettrica" in tipi or (quota is not None and quota >= 80)
    attivi = sorted((SEGNALI_MOMENTO[t] for t in tipi if t != "flotta_gia_elettrica"), reverse=True)
    if attivi:
        punti = min(100, attivi[0][0] + 5 * (len(attivi) - 1))
        motivi = [m for _, m in attivi]
    else:
        punti, motivi = SENZA_SEGNALI, ["Nessun segnale pubblico recente"]
    if gia_elettrica:
        punti = min(punti, TETTO_GIA_ELETTRICA)
        motivi.insert(0, "Flotta gia' in gran parte elettrica: solo ottimizzazione")
    return punti, motivi


def punteggio_intento(eventi: list[dict]) -> tuple[int, list[str]]:
    azioni = [e.get("azione") for e in eventi or [] if e.get("azione") in AZIONI_INTENTO]
    if not azioni:
        return 0, ["Non ha ancora usato Y35"]
    migliori = sorted({AZIONI_INTENTO[a] for a in azioni}, reverse=True)
    punti = migliori[0][0] + (10 if len(azioni) >= 3 else 0)
    return min(100, punti), [m for _, m in migliori]


def calcola(scheda: dict, eventi: Optional[list[dict]] = None) -> dict:
    a, ma = punteggio_adatta(scheda)
    m, mm = punteggio_momento(scheda)
    i, mi = punteggio_intento(eventi or [])
    totale = round(PESI["adatta"] * a + PESI["momento"] * m + PESI["intento"] * i)
    return {
        "totale": totale, "adatta": a, "momento": m, "intento": i,
        "motivi": {"adatta": ma, "momento": mm, "intento": mi},
        "priorita": "alta" if totale >= 45 else ("media" if totale >= 30 else "bassa"),
    }

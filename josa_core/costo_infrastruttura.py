"""Costo dell'infrastruttura elettrica di sede (colonnine escluse): dorsale, quadri, linee di punto,
lavoro elettrico, scavi e opere civili, ingegneria e oneri della sicurezza.

Metodologia e prezzi del computo della linea del report Muno (dicembre 2026, Tab. 20-22):
- offerte EV Field Service 2023 attualizzate al 2026: indice ISTAT del costo di costruzione
  (113,9 -> 121,3, coefficiente 1,065) per quadri, lavoro, ingegneria e segnaletica; rame
  (coefficiente 1,30) per il cavo di dorsale;
- prezzi di fornitura 2026 (listino Megawatt, novembre 2026) con il 20% di ricarico per armadio di
  consegna, linee di punto (FG16OR16 4x10 + FS17 10 mm²);
- opere civili a misura a 42,6 €/h; produttivita', tubi, pozzetti e basamenti stimati, da verificare
  con il computo metrico;
- dorsale dimensionata come nel report: cos(phi) 0,95, caduta di tensione <= 1% (1,5% da 100 kW),
  portata >= corrente dell'interruttore, posa interrata;
- distribuzione in linea: un punto ogni 2,5 m, con quadro di campo in testa e una linea per punto.

Sul caso Muno il modello rifa' il computo di Palazzolo voce per voce (€ 49.415) e i totali di
Arzignano e Castelfranco entro il 3% (il report ne riporta solo i totali). I valori sono centrali:
l'intervallo di riferimento e' +-25%. Restano esclusi: colonnine (nel CAPEX dei punti), apparato DC,
adeguamento della fornitura con il distributore, imprevisti di scavo.
"""
from __future__ import annotations

import math
from typing import Any, Optional

from josa_core.progetto_elettrico.calcoli import (R20_CLASSE5, SEZIONI, PORTATE, TAGLIE_IN, X_KM,
                                                  corrente_impiego, sezione_pe)

TARIFFA_ORARIA_EUR = 42.6          # € 40 del 2023 x 1,065
INDICE_ISTAT = 1.065               # costo di costruzione, maggio 2023 -> luglio 2026
INDICE_RAME = 1.30                 # rame LME 2023 -> 2026
RICARICO_FORNITURA = 1.20          # prezzi di listino 2026 -> prezzo installato
FORBICE = 0.25

PREZZI = {
    # QUADRI (2026)
    "quadro_generale_eur": {63: 1750.0, 125: 3700.0, 9999: 5644.0},      # per In dell'interruttore di dorsale
    "quadro_generale_ore": {63: 12.0, 125: 20.0, 9999: 28.0},
    "misuratore_dlm_eur": 600.0,
    "quadro_campo_eur": 1491.0, "quadro_campo_ore": 17.0,
    "armadio_consegna_eur": 550.0 * RICARICO_FORNITURA,                 # ARE/E armadio Enel 30-200 kW
    "protezione_punto_ac_eur": 221.0,                                     # differenziale 4P 32 A tipo A
    "protezione_punto_dc_eur": 325.0,                                     # sezionatore 63 A per il DC
    "emergenza_eur": 96.0,
    # LINEE ELETTRICHE
    # FG16R16 fasi + neutro + PE, prezzo 2023 al metro = A + B x mm² di rame (4x10: 5,43; 4x95+1x50: 45,92)
    "dorsale_a_eur_m": 1.28, "dorsale_b_eur_mm2_m": 0.1038,
    "linea_punto_eur_m": (7.056 + 1.562) * RICARICO_FORNITURA,          # FG16OR16 4x10 + FS17 10 mm²
    "maggiorazione_dc_eur": 190.0,                                        # linea 5G16 per punto DC
    "cavo_dati_eur_m": 1.5,
    "dispersori_eur": 1200.0, "dispersori_ore": 4.0,
    # LAVORO ELETTRICO (ore)
    "posa_dorsale_ore_m_conduttore": 0.10, "terminazioni_dorsale_ore": 5.0,
    "posa_punti_ore_m": 0.06, "terminazioni_punto_ore": 2.0, "collaudo_punto_ore": 1.5,
    # SCAVI E OPERE CIVILI
    "scavo_ore_m": 0.75, "noli_ripristino_eur_m": 55.0,
    "tubi_dorsale_eur_m": {50: 22.7, 95: 25.2, 150: 28.0, 9999: 32.0},  # 2 tubi (cavo + riserva) + DN50 dati + pozzetti
    "tubi_distribuzione_eur_m": 30.0, "pozzetto_punto_eur": 83.0,
    "basamento_punto_eur": 125.0, "basamento_campo_eur": 43.0,
    "segnaletica_punto_eur": 300.0 * INDICE_ISTAT,
    # A CORPO
    "ingegneria_eur": 2500.0 * INDICE_ISTAT,
    "oneri_sicurezza_pct": 3.95,
    # GEOMETRIA
    "passo_stalli_m": 2.5, "testa_linea_m": 3.0, "risalita_linea_m": 3.8,
}

LUNGHEZZA_DORSALE_STANDARD_M = 30.0   # cabina/contatore -> parcheggio, se non indicata

# Domande sul cantiere (stime Y35 del 26/12/2026, da tarare sui consuntivi EV Field Service).
# Tipo di scavo: fattori su (ore di scavo, noli e ripristino, tubi). Non indicato = asfalto (prudente,
# e' il computo del report Muno).
SCAVO = {
    "asfalto": {"scavo": 1.0, "ripristino": 1.0, "tubi": 1.0, "testo": "scavo in asfalto"},
    "terra": {"scavo": 0.6, "ripristino": 0.45, "tubi": 1.0, "testo": "scavo in terra o verde"},
    "canalina": {"scavo": 0.0, "ripristino": 0.0, "tubi": 0.5, "testo": "canalina o cavidotto già presente, senza scavo"},
}
# Quadro esistente con spazio e potenza libera: al posto del quadro generale nuovo basta l'interruttore
# di partenza nel quadro esistente (quota del costo e delle ore del quadro generale).
QUOTA_QUADRO_CAPIENTE = 0.3

# Sede piccola (meno di 5 colonnine), correzioni decise con Pasquale il 26/12/2026: un solo quadretto
# al posto di quadro generale + quadro di campo, niente armadio Enel (contatore esistente), terra e
# segnaletica esistenti, protezioni / basamenti / terminazioni / collaudo di punto gia' nei 1.000 EUR di
# installazione della colonnina, ingegneria ridotta, niente ricarico del 20% sulle linee di punto (la posa
# e' gia' a ore). Prezzi del quadretto e dell'ingegneria: stime Y35 da tarare sui consuntivi.
SEDE_PICCOLA = {
    # quadretto = base (centralino IP65 con generale, SPD e bobina di lancio) + una partenza per colonnina
    # (magnetotermico e morsetti; il differenziale di punto e' nell'installazione): 800 EUR a 3 colonnine
    "quadretto_base_eur": 500.0, "quadretto_eur_punto": 100.0,      # stime Y35
    "quadretto_base_ore": 4.0, "quadretto_ore_punto": 0.5,
    "ingegneria_eur": 1500.0,        # progetto semplificato (Pasquale, 26/12/2026)
}


def tipo_scavo_norm(v) -> Optional[str]:
    """'asfalto' / 'terra' / 'canalina' dal testo dell'utente; None se non lo sa."""
    t = str(v or "").strip().lower()
    if not t or "non" in t and "so" in t:
        return None
    if "canal" in t or "cavidott" in t or "esist" in t or "gia" in t or "già" in t:
        return "canalina"
    if "terr" in t or "verde" in t or "prato" in t or "ghiaia" in t:
        return "terra"
    if "asfalt" in t or "cement" in t or "pav" in t or "betonell" in t:
        return "asfalto"
    return None


def _a_soglia(tab: dict, v: float) -> float:
    return next(x for k, x in sorted(tab.items()) if v <= k)


def _caduta_pct(ib: float, l_m: float, s: float, cosphi: float = 0.95) -> float:
    """Caduta di tensione trifase con la resistenza a 20 °C, come nel computo del report Muno
    (la relazione tecnica usa la resistenza a 80 °C: risultato piu' prudente, sezione a volte maggiore)."""
    sinphi = math.sqrt(1 - cosphi ** 2)
    return math.sqrt(3) * ib * (R20_CLASSE5[s] * cosphi + X_KM[s] * sinphi) * l_m / 1000.0 / 400.0 * 100


def dimensiona_dorsale(p_kw: float, l_m: float) -> dict:
    """Sezione della dorsale con i criteri del report: cos(phi) 0,95, caduta <= 1% (1,5% da 100 kW),
    portata (posa interrata) >= In dell'interruttore."""
    ib = corrente_impiego(p_kw, 3, 0.95)
    in_a = next((t for t in TAGLIE_IN if t >= ib - 1e-9), None)
    if in_a is None:
        raise ValueError(f"Dorsale da {p_kw:.0f} kW oltre gli interruttori gestiti: serve un progetto dedicato.")
    in_a = max(in_a, 63)                     # interruttore di dorsale minimo da 63 A, come nel report
    dv_max = 1.5 if p_kw >= 100 - 1e-9 else 1.0
    tab = PORTATE["interrata"][3]
    # oltre i 240 mm² si passa a 2-4 cavi in parallelo per fase (sezioni da 50 mm²)
    for n_par in (1, 2, 3, 4):
        for s in SEZIONI:
            if s < (16 if n_par == 1 else 50):
                continue
            dv = _caduta_pct(ib / n_par, l_m, s)
            if tab[s] * n_par >= in_a and dv <= dv_max:
                pe = sezione_pe(s)
                cavo = f"FG16R16 4x{s:g} + 1x{pe:g} (PE)"
                return {"potenza_kw": p_kw, "ib_a": round(ib, 1), "in_a": in_a, "sezione_mm2": s, "paralleli": n_par,
                        "pe_mm2": pe, "dv_pct": round(dv, 2), "cavo": cavo if n_par == 1 else f"{n_par} x ({cavo})"}
    raise ValueError(f"Dorsale di {l_m:.0f} m a {p_kw:.0f} kW oltre le sezioni gestite: serve un progetto dedicato.")


def costo_infrastruttura(n_ac: int, n_dc: int, potenza_dorsale_kw: float,
                         lunghezza_dorsale_m: Optional[float] = None, dlm: Optional[bool] = None,
                         sezione_mm2: Optional[float] = None, in_a: Optional[int] = None,
                         potenza_ac_kw: float = 11.0, prezzi: Optional[dict] = None,
                         tipo_scavo: Optional[str] = None, quadro_capiente: Optional[bool] = None,
                         sede_piccola: bool = False, nuovo_contatore: bool = False,
                         terra_nuova: bool = False, voci_installazione: bool = False) -> dict[str, Any]:
    """Computo della linea di una sede (colonnine escluse).

    n_ac / n_dc: punti da alimentare; potenza_dorsale_kw: potenza per cui si predispone la dorsale
    (limite del DLM + DC); lunghezza_dorsale_m: distanza quadro esistente/cabina -> quadro di campo
    (standard 30 m); dlm: misuratore e interfaccia DLM (default: se la potenza nominale dei punti AC
    supera la potenza di dorsale). sezione_mm2 / in_a: per imporre la dorsale di un progetto.
    Esclusi (decisione di Pasquale del 26/12/2026): protezioni, basamenti, terminazioni e collaudo di
    ogni punto (nei 1.000 EUR di installazione della colonnina), segnaletica e paracolpi, armadio di
    consegna Enel (solo con nuovo_contatore) e dispersori nuovi (solo con terra_nuova).
    voci_installazione=True rimette protezioni, basamenti, terminazioni, collaudo e segnaletica: con
    nuovo_contatore e terra_nuova rifa' il perimetro del computo del report Muno."""
    P = dict(PREZZI, **(prezzi or {}))
    scavo = SCAVO.get(tipo_scavo or "asfalto", SCAVO["asfalto"])
    P["scavo_ore_m"] = P["scavo_ore_m"] * scavo["scavo"]
    P["noli_ripristino_eur_m"] = P["noli_ripristino_eur_m"] * scavo["ripristino"]
    P["tubi_dorsale_eur_m"] = {k: v * scavo["tubi"] for k, v in P["tubi_dorsale_eur_m"].items()}
    P["tubi_distribuzione_eur_m"] = P["tubi_distribuzione_eur_m"] * scavo["tubi"]
    if quadro_capiente:
        P["quadro_generale_eur"] = {k: v * QUOTA_QUADRO_CAPIENTE for k, v in P["quadro_generale_eur"].items()}
        P["quadro_generale_ore"] = {k: v * QUOTA_QUADRO_CAPIENTE for k, v in P["quadro_generale_ore"].items()}
    n = int(n_ac) + int(n_dc)
    if n <= 0:
        return {"totale_eur": 0.0, "min_eur": 0.0, "max_eur": 0.0, "quota_fissa_eur": 0.0,
                "quota_variabile_eur": 0.0, "voci": [], "categorie": {}, "punti": 0}
    L = float(lunghezza_dorsale_m or LUNGHEZZA_DORSALE_STANDARD_M)
    dz = dimensiona_dorsale(float(potenza_dorsale_kw), L)
    if sezione_mm2:
        dz.update(sezione_mm2=float(sezione_mm2), pe_mm2=sezione_pe(float(sezione_mm2)),
                  cavo=f"FG16R16 4x{float(sezione_mm2):g} + 1x{sezione_pe(float(sezione_mm2)):g} (PE)")
    if in_a:
        dz["in_a"] = int(in_a)
    s = dz["sezione_mm2"]
    if dlm is None:
        dlm = n_ac * potenza_ac_kw > potenza_dorsale_kw + 1e-6
    h = TARIFFA_ORARIA_EUR

    # geometria della distribuzione in linea
    trincea = P["testa_linea_m"] + P["passo_stalli_m"] * (n - 1)
    l_linee = sum(P["testa_linea_m"] + P["passo_stalli_m"] * i + P["risalita_linea_m"] for i in range(n))

    voci = []

    def voce(cat, parte, fissa, nome, qta, importo):
        voci.append({"categoria": cat, "parte": parte, "fissa": fissa, "voce": nome, "quantita": qta,
                     "importo_eur": round(importo, 2)})

    if sede_piccola:
        SP = SEDE_PICCOLA
        q_eur = SP["quadretto_base_eur"] + SP["quadretto_eur_punto"] * n
        q_ore = SP["quadretto_base_ore"] + SP["quadretto_ore_punto"] * n
        nome_q = f"Quadretto EV IP65 (generale, scaricatore, bobina di lancio) con {n} partenze"
        if quadro_capiente:
            q_eur, q_ore = q_eur * QUOTA_QUADRO_CAPIENTE, q_ore * QUOTA_QUADRO_CAPIENTE
            nome_q = f"Interruttore di partenza {dz['in_a']} A nel quadro esistente (spazio e potenza liberi)"
        voce("Quadri", "Dorsale", True, nome_q, "1 a corpo", q_eur)
        if dlm:
            voce("Quadri", "Dorsale", True, "Misuratore e interfaccia per il DLM", "1 a corpo", P["misuratore_dlm_eur"])
        voce("Quadri", "Distribuzione", True, "Pulsante di emergenza con vetro frangibile", "1", P["emergenza_eur"])
        if nuovo_contatore:
            voce("Quadri", "Distribuzione", True, "Armadio di consegna Enel ARE 30-200 kW", "1", P["armadio_consegna_eur"])
        if terra_nuova:
            voce("Linee elettriche", "Dorsale", True, "Dispersori e collegamenti equipotenziali", "a corpo", P["dispersori_eur"])
        n_par = int(dz.get("paralleli") or 1)
        rame = 4 * s + dz["pe_mm2"]
        eur_m = (P["dorsale_a_eur_m"] + P["dorsale_b_eur_mm2_m"] * rame) * INDICE_RAME * n_par
        voce("Linee elettriche", "Dorsale", True, f"Cavo dorsale {dz['cavo']}", f"{L:.0f} m x € {eur_m:.2f}", L * eur_m)
        lp = P["linea_punto_eur_m"] / RICARICO_FORNITURA
        voce("Linee elettriche", "Distribuzione", False, "Linee di punto (FG16OR16 4x10 + FS17 10 mm²), listino senza ricarico",
             f"{l_linee:.0f} m x € {lp:.2f}", l_linee * lp)
        if n_dc:
            voce("Linee elettriche", "Distribuzione", False, "Maggiorazione linea DC (5G16)", f"{n_dc} a corpo", n_dc * P["maggiorazione_dc_eur"])
        voce("Linee elettriche", "Distribuzione", False, "Cavo dati, uno per punto", f"{l_linee:.0f} m", l_linee * P["cavo_dati_eur_m"])
        for parte, fissa, nome, o in [
            ("Dorsale", True, "Posa dei 5 conduttori in dorsale e terminazioni",
             5 * n_par * L * P["posa_dorsale_ore_m_conduttore"] + P["terminazioni_dorsale_ore"] * n_par),
            ("Dorsale", True, "Quadretto: montaggio, cablaggio e collaudo" + (" e interfaccia DLM" if dlm else ""), q_ore),
            ("Distribuzione", False, "Posa cavi di potenza e dati ai punti", 2 * l_linee * P["posa_punti_ore_m"]),
        ]:
            voce("Lavoro elettrico", parte, fissa, nome, f"{o:.1f} ore", o * h)
        voce("Scavi e opere civili", "Dorsale", True, "Dorsale: scavo e rinterro", f"{L * P['scavo_ore_m']:.1f} ore", L * P["scavo_ore_m"] * h)
        voce("Scavi e opere civili", "Dorsale", True, "Dorsale: noli, materiali e ripristino", f"{L:.0f} m", L * P["noli_ripristino_eur_m"])
        voce("Scavi e opere civili", "Dorsale", True, "Dorsale: tubi (cavo e riserva) + DN50 dati e pozzetti", f"{L:.0f} m",
             L * _a_soglia(P["tubi_dorsale_eur_m"], s) * (1 + 0.5 * (n_par - 1)))
        voce("Scavi e opere civili", "Distribuzione", False, "Distribuzione in linea: noli, materiali e ripristino", f"{trincea:.1f} m",
             trincea * P["noli_ripristino_eur_m"])
        voce("Scavi e opere civili", "Distribuzione", False, "Distribuzione: tubi e pozzetti di derivazione", f"{trincea:.1f} m, {n} pozzetti",
             trincea * P["tubi_distribuzione_eur_m"] + n * P["pozzetto_punto_eur"])
        voce("Scavi e opere civili", "Distribuzione", False, "Distribuzione: scavo e rinterro", f"{trincea * P['scavo_ore_m']:.1f} ore",
             trincea * P["scavo_ore_m"] * h)
        P["ingegneria_eur"] = SEDE_PICCOLA["ingegneria_eur"]
    else:
        # QUADRI
        voce("Quadri", "Dorsale", True, (f"Interruttore di partenza {dz['in_a']} A nel quadro esistente (spazio e potenza liberi)"
                                         if quadro_capiente else
                                         f"Quadro generale (scaricatore, differenziali, spie), interruttore {dz['in_a']} A"),
             "1 a corpo", _a_soglia(P["quadro_generale_eur"], dz["in_a"]))
        if dlm:
            voce("Quadri", "Dorsale", True, "Misuratore e interfaccia per il DLM", "1 a corpo", P["misuratore_dlm_eur"])
        voce("Quadri", "Distribuzione", True, "Quadro di campo IP55: carpenteria e generale con bobina di lancio",
             "1 a corpo", P["quadro_campo_eur"])
        if nuovo_contatore:
            voce("Quadri", "Distribuzione", True, "Armadio di consegna Enel ARE 30-200 kW", "1", P["armadio_consegna_eur"])
        if voci_installazione:
            voce("Quadri", "Distribuzione", False, "Protezioni di punto (differenziale 4P 32 A tipo A" + (", sezionatore 63 A per il DC)" if n_dc else ")"),
                 f"{n_ac} AC" + (f" + {n_dc} DC" if n_dc else ""), n_ac * P["protezione_punto_ac_eur"] + n_dc * P["protezione_punto_dc_eur"])
        voce("Quadri", "Distribuzione", True, "Pulsante di emergenza con vetro frangibile", "1", P["emergenza_eur"])
        # LINEE ELETTRICHE
        n_par = int(dz.get("paralleli") or 1)
        rame = 4 * s + dz["pe_mm2"]
        eur_m = (P["dorsale_a_eur_m"] + P["dorsale_b_eur_mm2_m"] * rame) * INDICE_RAME * n_par
        voce("Linee elettriche", "Dorsale", True, f"Cavo dorsale {dz['cavo']}", f"{L:.0f} m x € {eur_m:.2f}", L * eur_m)
        voce("Linee elettriche", "Distribuzione", False, "Linee di punto (FG16OR16 4x10 + FS17 10 mm²), una per punto",
             f"{l_linee:.0f} m", l_linee * P["linea_punto_eur_m"])
        if n_dc:
            voce("Linee elettriche", "Distribuzione", False, "Maggiorazione linea DC (5G16)", f"{n_dc} a corpo", n_dc * P["maggiorazione_dc_eur"])
        voce("Linee elettriche", "Distribuzione", False, "Cavo dati, uno per punto", f"{l_linee:.0f} m", l_linee * P["cavo_dati_eur_m"])
        if terra_nuova:
            voce("Linee elettriche", "Dorsale", True, "Dispersori e collegamenti equipotenziali", "a corpo", P["dispersori_eur"])
        # LAVORO ELETTRICO
        ore = [
            ("Dorsale", True, "Posa dei 5 conduttori in dorsale e terminazioni",
             5 * n_par * L * P["posa_dorsale_ore_m_conduttore"] + P["terminazioni_dorsale_ore"] * n_par),
            ("Dorsale", True, "Quadro generale: montaggio, cablaggio, collaudo" + (" e interfaccia DLM" if dlm else ""),
             _a_soglia(P["quadro_generale_ore"], dz["in_a"])),
            ("Distribuzione", True, "Quadro di campo: montaggio e cablaggio", P["quadro_campo_ore"]),
            ("Distribuzione", False, "Posa cavi di potenza e dati ai punti", 2 * l_linee * P["posa_punti_ore_m"]),
        ] + ([("Distribuzione", False, "Terminazioni linee e protezioni", n * P["terminazioni_punto_ore"]),
              ("Distribuzione", False, "Collaudo per punto", n * P["collaudo_punto_ore"])] if voci_installazione else []) \
          + ([("Dorsale", True, "Dispersori", P["dispersori_ore"])] if terra_nuova else [])
        for parte, fissa, nome, o in ore:
            voce("Lavoro elettrico", parte, fissa, nome, f"{o:.1f} ore", o * h)
        # SCAVI E OPERE CIVILI
        voce("Scavi e opere civili", "Dorsale", True, "Dorsale: scavo e rinterro", f"{L * P['scavo_ore_m']:.1f} ore", L * P["scavo_ore_m"] * h)
        voce("Scavi e opere civili", "Dorsale", True, "Dorsale: noli, materiali e ripristino", f"{L:.0f} m", L * P["noli_ripristino_eur_m"])
        voce("Scavi e opere civili", "Dorsale", True, "Dorsale: tubi (cavo e riserva) + DN50 dati e pozzetti", f"{L:.0f} m",
             L * _a_soglia(P["tubi_dorsale_eur_m"], s) * (1 + 0.5 * (n_par - 1)))
        voce("Scavi e opere civili", "Distribuzione", False, "Distribuzione in linea: noli, materiali e ripristino", f"{trincea:.1f} m",
             trincea * P["noli_ripristino_eur_m"])
        voce("Scavi e opere civili", "Distribuzione", False, "Distribuzione: tubi e pozzetti di derivazione", f"{trincea:.1f} m, {n} pozzetti",
             trincea * P["tubi_distribuzione_eur_m"] + n * P["pozzetto_punto_eur"])
        voce("Scavi e opere civili", "Distribuzione", False, "Distribuzione: scavo e rinterro", f"{trincea * P['scavo_ore_m']:.1f} ore",
             trincea * P["scavo_ore_m"] * h)
        voce("Scavi e opere civili", "Distribuzione", True, "Basamento del quadro di campo", "1", P["basamento_campo_eur"])
        if voci_installazione:
            voce("Scavi e opere civili", "Distribuzione", False, "Basamenti dei punti", f"{n}", n * P["basamento_punto_eur"])
            voce("Scavi e opere civili", "Distribuzione", False, "Segnaletica orizzontale e paracolpi", f"{n} x € {P['segnaletica_punto_eur']:.0f}",
                 n * P["segnaletica_punto_eur"])

    sottototale = sum(v["importo_eur"] for v in voci)
    sic = P["oneri_sicurezza_pct"] / 100.0
    fissa = sum(v["importo_eur"] for v in voci if v["fissa"]) * (1 + sic) + P["ingegneria_eur"]
    variabile = sum(v["importo_eur"] for v in voci if not v["fissa"]) * (1 + sic)
    totale = sottototale * (1 + sic) + P["ingegneria_eur"]
    categorie = {}
    for v in voci:
        categorie[v["categoria"]] = round(categorie.get(v["categoria"], 0.0) + v["importo_eur"], 2)
    return {
        "punti": n, "punti_ac": int(n_ac), "punti_dc": int(n_dc), "dlm": bool(dlm),
        "dorsale": dict(dz, lunghezza_m=L), "lunghezza_distribuzione_m": round(trincea, 1),
        "tipo_scavo": tipo_scavo, "quadro_capiente": quadro_capiente, "sede_piccola": bool(sede_piccola),
        "lunghezza_linee_punto_m": round(l_linee, 1),
        "voci": voci, "categorie": categorie,
        "sottototale_eur": round(sottototale, 2),
        "ingegneria_eur": round(P["ingegneria_eur"], 2),
        "oneri_sicurezza_eur": round(sottototale * sic, 2),
        "totale_eur": round(totale, 2),
        "quota_fissa_eur": round(fissa, 2), "quota_variabile_eur": round(variabile, 2),
        "min_eur": round(totale * (1 - FORBICE), 2), "max_eur": round(totale * (1 + FORBICE), 2),
        "metodo": ("Computo della linea come nel report Muno (dic. 2026): offerte EV Field Service 2023 attualizzate "
                   "al 2026 (ISTAT x1,065, rame x1,30), listino Megawatt 2026, opere civili a € 42,6/h. "
                   "Esclusi: colonnine con la loro installazione (protezioni, basamenti, collegamento e collaudo di ogni "
                   "punto), segnaletica e paracolpi, armadio Enel e dispersori nuovi (si usano contatore e terra "
                   "esistenti), apparato DC, adeguamento della fornitura e imprevisti di scavo. "
                   "Valore centrale, intervallo ±25%."),
    }


def _is_dc(nome: str) -> bool:
    return "DC" in str(nome).upper()


def costo_infrastruttura_da_config(config: dict, catalogo: list, policy: Optional[dict] = None,
                                   lunghezza_dorsale_m: Optional[float] = None,
                                   punti: Optional[dict] = None, tipo_scavo: Optional[str] = None,
                                   quadro_capiente: Optional[bool] = None, sede_piccola: bool = False) -> dict[str, Any]:
    """Dalla configurazione del motore: punti AC/DC (punti = solo i nuovi, se indicati), potenza di
    dorsale = limite DLM della sede (p_shaving, altrimenti p_rete) + potenza dei DC, senza superare
    la potenza nominale installata."""
    policy = policy or {}
    kw = {h.get("nome"): float(h.get("potenza_kw") or 0) for h in (catalogo or [])}
    cfg = punti if punti is not None else config
    n_ac = sum(int(v) for k, v in cfg.items() if v and not _is_dc(k))
    n_dc = sum(int(v) for k, v in cfg.items() if v and _is_dc(k))
    p_ac = sum(kw.get(k, 22.0) * int(v) for k, v in config.items() if v and not _is_dc(k))
    p_dc = sum(kw.get(k, 30.0) * int(v) for k, v in config.items() if v and _is_dc(k))
    limite = policy.get("p_shaving_kw") or policy.get("p_rete_kw")
    p_ac_dorsale = min(p_ac, float(limite)) if limite else p_ac
    p_dorsale = max(1.0, p_ac_dorsale + p_dc)
    if limite:
        p_dorsale = min(p_dorsale, max(float(limite), p_dc))
    ac_kw = max([kw.get(k, 22.0) for k, v in config.items() if v and not _is_dc(k)] or [22.0])
    return costo_infrastruttura(n_ac, n_dc, p_dorsale, lunghezza_dorsale_m,
                                dlm=(p_ac > p_ac_dorsale + 1e-6) if n_ac else False, potenza_ac_kw=ac_kw,
                                tipo_scavo=tipo_scavo, quadro_capiente=quadro_capiente, sede_piccola=sede_piccola)

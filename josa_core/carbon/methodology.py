"""Costanti di metodologia: versione, dicitura, confine di progetto (SSR).

Le due diciture sono le uniche formule ammesse per descrivere la metodologia
in UI, report ed export. Non vanno mai riscritte a mano altrove: si importano da qui.
- DICITURA_METODOLOGIA: risultati, UI, report e Piano di progetto GHG.
- DICITURA_ASSEVERAZIONE: solo nella Relazione tecnica asseverata dell'ex-post.
"""

METODOLOGIA_VERSIONE = "1.1.0"

DICITURA_METODOLOGIA = "Metodologia allineata alla ISO 14064-2, verificabile da terza parte"

DICITURA_ASSEVERAZIONE = ("Riduzione delle emissioni calcolata secondo la metodologia allineata alla ISO 14064-2 "
                          "e asseverata dal tecnico sottoscritto")

# Formule vietate in ogni documento ed export (verificate da test_carbon.py, punto 14).
FORMULE_VIETATE = ("certificato ISO", "certificazione ISO 14064", "verificato da terza parte")

# GWP a 100 anni (IPCC). Usati solo per fattori con gas separati (CH4, N2O);
# i fattori attuali in libreria sono gia' in CO2 o CO2e.
GWP = {
    "AR5": {"CO2": 1.0, "CH4": 28.0, "N2O": 265.0},
    "AR6": {"CO2": 1.0, "CH4": 29.8, "N2O": 273.0},
}


def _motivazione_ch4_n2o_elettricita(ref: dict | None, fe_el: float | None) -> str:
    """Motivazione quantitativa dell'esclusione di CH4 e N2O dal fattore elettrico (gas='co2')."""
    if not ref or ref.get("valore") is None:
        return "CH4 e N2O non inclusi nel fattore elettrico (fattore ISPRA dei consumi in sola CO2)."
    q = float(ref["valore"])
    it = lambda x, d: f"{x:.{d}f}".replace(".", ",")
    extra = (f" Sul fattore usato ({it(fe_el * 1000, 1)} g/kWh) equivalgono a circa {it(fe_el * 1000 * q / (1 - q), 1)} "
             "g CO2e/kWh." if fe_el else "")
    return (f"CH4 e N2O non inclusi: ISPRA (Rapporti 413/2025, Tab. 1.5, 2023) li quantifica in {it(q * 100, 2)}% "
            f"delle emissioni GHG della produzione termoelettrica ((0,65+1,08)/253,00 g CO2eq/kWh).{extra} "
            "Sono sotto la soglia di materialita' dell'1% delle emissioni di progetto e rientrano "
            "nell'incertezza del fattore elettrico usata nella valutazione dell'incertezza.")


def project_boundary(includi_wtt: bool, ha_phev: bool, metodo_elettricita: str,
                     elettricita_gas: str = "co2", ref_trascurabilita: dict | None = None,
                     fe_el: float | None = None) -> list[dict]:
    """Tabella SSR (sorgenti, assorbitori, serbatoi) inclusi ed esclusi, con motivazione."""
    gas_el = ["CO2", "CH4", "N2O"] if elettricita_gas == "co2e" else ["CO2"]
    mot_loc = ("Sorgente correlata. Metodo location-based con fattore ISPRA dei consumi elettrici in CO2e (CO2+CH4+N2O)."
               if elettricita_gas == "co2e" else
               "Sorgente correlata. Metodo location-based con fattore ISPRA dei consumi elettrici. "
               + _motivazione_ch4_n2o_elettricita(ref_trascurabilita, fe_el))
    rows = [
        {
            "ssr": "Combustione carburante nei veicoli (scarico)",
            "scenario": "baseline",
            "incluso": True,
            "gas": ["CO2"],
            "motivazione": "Sorgente principale controllata dal proponente. CH4 e N2O esclusi: "
                           "inferiori all'1% delle emissioni allo scarico, escluderli riduce la baseline (scelta conservativa).",
        },
        {
            "ssr": "Combustione benzina dei veicoli ibridi plug-in oltre l'autonomia elettrica",
            "scenario": "progetto",
            "incluso": True,
            "gas": ["CO2"],
            "motivazione": "Sorgente controllata dal proponente." + ("" if ha_phev else " Nessun ibrido plug-in nella flotta: contributo nullo."),
        },
        {
            "ssr": "Produzione dell'elettricita' prelevata dalla rete per la ricarica (deposito, casa, pubblica)",
            "scenario": "progetto",
            "incluso": True,
            "gas": gas_el if metodo_elettricita == "location" else ["CO2"],
            "motivazione": (mot_loc
                            if metodo_elettricita == "location" else
                            "Sorgente correlata. Metodo market-based: GO/PPA documentate a zero, residuo con fattore residual mix."),
        },
        {
            "ssr": "Perdite di trasmissione e distribuzione",
            "scenario": "progetto",
            "incluso": True,
            "gas": ["CO2"],
            "motivazione": "Gia' comprese nel fattore ISPRA dei consumi elettrici: non vengono aggiunte di nuovo.",
        },
        {
            "ssr": "Elettricita' da fotovoltaico in sito autoconsumata",
            "scenario": "progetto",
            "incluso": True,
            "gas": ["CO2"],
            "motivazione": "Emissioni operative nulle; conteggiata solo per la quota dichiarata e misurata.",
        },
        {
            "ssr": "Estrazione, raffinazione e trasporto dei carburanti; produzione a monte dei combustibili per l'elettricita' (well-to-tank)",
            "scenario": "baseline e progetto",
            "incluso": bool(includi_wtt),
            "gas": ["CO2e"],
            "motivazione": ("Incluso su richiesta, con fattore upstream dell'elettricita' fornito dall'utente."
                            if includi_wtt else
                            "Escluso: la baseline si riduce piu' del progetto, quindi l'esclusione e' conservativa."),
        },
        {
            "ssr": "Produzione di veicoli e batterie",
            "scenario": "baseline e progetto",
            "incluso": False,
            "gas": [],
            "motivazione": "Emissioni di ciclo di vita fuori dal perimetro operativo del progetto.",
        },
        {
            "ssr": "Costruzione e installazione dell'infrastruttura di ricarica",
            "scenario": "progetto",
            "incluso": False,
            "gas": [],
            "motivazione": "Emissione una tantum non significativa rispetto alle emissioni operative sull'orizzonte del progetto.",
        },
        {
            "ssr": "Gas refrigeranti dei climatizzatori",
            "scenario": "baseline e progetto",
            "incluso": False,
            "gas": [],
            "motivazione": "Equivalenti nei due scenari.",
        },
    ]
    return rows

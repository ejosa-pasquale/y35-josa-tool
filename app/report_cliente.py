"""
Report cliente Y35 ("Fleet Electrification Assessment") dall'analisi calibrata della chat.

Costruisce il contenuto del report, con la struttura e lo stile dei report che Y35 emette
ai clienti, come lista di blocchi (titoli, paragrafi, messaggi chiave, tabelle, grafici).
Lo stesso contenuto viene poi impaginato in Word e in PDF da josa_core.report_cliente.

Non ricalcola il dimensionamento: usa i numeri dell'analisi (run_chat_analysis) cosi'
come li ha visti il team. Le uniche elaborazioni aggiuntive sono di presentazione:
- profilo di potenza della giornata tipo (una simulazione della configurazione raccomandata);
- sensibilita' del business case (stessa funzione business_case_infrastruttura, con
  risparmio e CAPEX variati);
- CO2 evitata con i fattori della libreria carbon (ISPRA / MASE).
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Optional

from app import schemas, engine
from josa_core.chat_engine import profile_to_analysis_payload
from josa_core.tco_powertrain import business_case_infrastruttura

MESI = ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno", "Luglio", "Agosto",
        "Settembre", "Ottobre", "Novembre", "Dicembre"]

# Fattori di emissione (libreria carbon, factors_it.json)
EF_RETE_KG_KWH = 0.2347      # ISPRA 2023, consumi elettrici
EF_GASOLIO_KG_L = 2.63       # MASE, tabella parametri standard 2022-2024
EF_BENZINA_KG_L = 2.348


# ── formattazione italiana ────────────────────────────────────────────────

def num(v, dec: int = 0) -> str:
    if v is None:
        return "–"
    s = f"{float(v):,.{dec}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def eur(v) -> str:
    return "–" if v is None else ("− " if v < 0 else "") + "€ " + num(abs(v))


def pct(v, dec: int = 0) -> str:
    return "–" if v is None else num(v, dec) + "%"


def mesi_txt(m) -> str:
    return "oltre 5 anni" if m is None else f"{m} mesi"


def _is_dc(nome: str) -> bool:
    return "DC" in str(nome).upper()


def _n_ac(cfg: dict) -> int:
    return int(sum(v for k, v in (cfg or {}).items() if not _is_dc(k)))


def _n_dc(cfg: dict) -> int:
    return int(sum(v for k, v in (cfg or {}).items() if _is_dc(k)))


def _cfg_txt(cfg: dict) -> str:
    ac, dc = _n_ac(cfg), _n_dc(cfg)
    return f"{ac} AC" + (f" + {dc} DC" if dc else "")


def _elenco(nomi: list) -> str:
    nomi = [str(n) for n in nomi]
    return nomi[0] if len(nomi) == 1 else ", ".join(nomi[:-1]) + " e " + nomi[-1]


def slug(testo: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "", (testo or "").split(" ")[0]).upper()
    return s[:12] or "CLIENTE"


# ── documento a blocchi ───────────────────────────────────────────────────

class Doc:
    """Contenuto del report: blocchi neutri rispetto al formato (Word o PDF)."""

    def __init__(self, meta: dict):
        self.meta = meta
        self.blocchi: list[dict] = []
        self._tab = 0
        self._fig = 0

    def h1(self, testo):
        self.blocchi.append({"t": "h1", "testo": testo})

    def h2(self, testo):
        self.blocchi.append({"t": "h2", "testo": testo})

    def p(self, testo):
        self.blocchi.append({"t": "p", "testo": testo})

    def chiave(self, testo):
        self.blocchi.append({"t": "chiave", "testo": testo})

    def nota(self, testo):
        self.blocchi.append({"t": "nota", "testo": testo})

    def elenco(self, voci):
        voci = [v for v in voci if v]
        if voci:
            self.blocchi.append({"t": "elenco", "voci": voci})

    def tab(self, didascalia, intest, righe, allinea=None, larghezze=None, totale=False):
        self._tab += 1
        n = len(intest)
        self.blocchi.append({"t": "tab", "didascalia": f"Tab. {self._tab} – {didascalia}",
                             "intest": intest, "righe": [[str(c) for c in r] for r in righe],
                             "allinea": allinea or ("l" + "r" * (n - 1)),
                             "larghezze": larghezze or [1] * n, "totale": totale})

    def img(self, png: Optional[bytes], didascalia, larghezza=0.92):
        if not png:
            return
        self._fig += 1
        self.blocchi.append({"t": "img", "png": png, "didascalia": f"Fig. {self._fig} – {didascalia}",
                             "larghezza": larghezza})


# ── elaborazioni di presentazione ─────────────────────────────────────────

def _profilo_potenza(sede: dict) -> list:
    """Potenza in sede nella giornata tipo (10 min), con la configurazione raccomandata."""
    pu = sede.get("payload_usato") or {}
    try:
        r = engine.run_simulate(schemas.SimulateRequest(
            gruppi=[schemas.FleetGroup(**g) for g in pu.get("gruppi", [])],
            catalogo_hardware=[schemas.HardwareSpec(**h) for h in pu.get("catalogo_hardware", [])],
            policy=schemas.EnginePolicy(**(pu.get("policy") or {})),
            configurazione=schemas.HardwareConfig(quantita=sede["configurazione_raccomandata"])))
        return [float(x) for x in r.get("timeline_p_kw") or []]
    except Exception:
        return []


def _variante_bc(bc: dict, capex_tot: float, rete: float, risparmio: float, tasso: float,
                 k_capex: float = 1.0, k_risp: float = 1.0) -> dict:
    """Business case con CAPEX e risparmio variati, stessa rampa e stesso calendario."""
    capex_anni = [c * k_capex for c in (bc.get("capex_per_anno_eur") or [capex_tot])]
    if bc.get("adeguamento_rete_incluso"):
        capex_anni = [capex_anni[0] + rete] + capex_anni[1:]
    r = business_case_infrastruttura(capex_anni, risparmio * k_risp,
                                     rampa_adozione=tuple(bc.get("rampa_adozione") or (0.3, 0.9, 1.0)),
                                     tasso_sconto=tasso, capex_a_t0=False)
    return {"payback_mesi": r.payback_mesi, "van_eur": r.van_eur}


def _alimentazione_attuale(profilo: dict) -> str:
    a = str(profilo.get("alimentazione_attuale") or "").lower()
    return "benzina" if "benz" in a else "gasolio"


# ── costruzione del report ────────────────────────────────────────────────

def costruisci_report(analisi: dict, cliente: dict, grafici=None) -> Doc:
    """analisi: risposta di /api/v1/chat/analyze. cliente: ragione_sociale, referente,
    data_emissione (AAAA-MM-GG), riferimento, emesso_da, note_team, messaggio_chiave."""
    sedi = analisi.get("sedi") or []
    if not sedi:
        raise ValueError("Analisi senza sedi: avvia prima l'analisi dell'infrastruttura.")
    g = analisi.get("gruppo") or {}
    bc = g.get("business_case") or {}
    profilo = analisi.get("profilo_conversazionale") or {}
    metodo = analisi.get("metodo") or {}
    ipotesi = list(analisi.get("ipotesi") or [])
    tco = analisi.get("tco_modelli") or []
    cat0 = (sedi[0].get("payload_usato") or {}).get("catalogo_hardware")
    try:
        payload = profile_to_analysis_payload(profilo, cat0)
        econ = payload["economia"]
        extra_sedi = {s["nome"]: s for s in payload["sedi"]}
    except Exception:
        econ, extra_sedi = {}, {}

    nome = (cliente.get("ragione_sociale") or "").strip() or "Cliente"
    try:
        data = _dt.date.fromisoformat(str(cliente.get("data_emissione") or ""))
    except ValueError:
        data = _dt.date.today()
    rif = (cliente.get("riferimento") or "").strip() or f"Y35-{slug(nome)}-{data.year}-01"
    nomi_sedi = [s["nome"] for s in sedi]
    n_veicoli = int(g.get("n_veicoli") or sum(s["n_phev"] + s["n_bev"] for s in sedi))
    n_phev = sum(s["n_phev"] for s in sedi)
    n_bev = sum(s["n_bev"] for s in sedi)
    ac, dc = int(g.get("punti_ac", 0)), int(g.get("punti_dc", 0))
    tasso = float(metodo.get("tasso_sconto_pct", 10)) / 100.0
    rete = float(g.get("adeguamento_rete_eur") or 0)
    capex = float(g.get("capex_eur") or 0)
    risparmio = float(g.get("risparmio_a_regime_eur") or 0)
    giorni = int(econ.get("giorni_lavorativi_anno") or 220)
    multi = len(sedi) > 1
    esistenti = any((s.get("punti_esistenti") or {}).get("ac") or (s.get("punti_esistenti") or {}).get("dc") for s in sedi)

    meta = {
        "titolo": "Fleet Electrification Assessment",
        "cliente": nome,
        "sottotitolo": "Piano di transizione all'auto elettrica: baseline di flotta, infrastruttura di ricarica e "
                       "business case — " + ("sedi di " if multi else "sede di ") + _elenco(nomi_sedi),
        "preparato_da": "Preparato da EV Field Service Srl (brand Y35)",
        "referente": (cliente.get("referente") or "").strip(),
        "data": f"{MESI[data.month - 1]} {data.year}",
        "data_iso": data.isoformat(),
        "riferimento": rif,
        "emesso_da": (cliente.get("emesso_da") or "").strip(),
        "nota_copertina": f"Documento tecnico basato sui dati di flotta forniti da {nome} tramite il modulo di raccolta "
                          f"dati Y35. I parametri economici e tecnici non ancora comunicati sono valorizzati con le "
                          f"ipotesi standard della metodologia Y35, elencate nel Capitolo 2.",
        "intestazione": f"Fleet Electrification Assessment · {nome}",
        "piede": "EV Field Service Srl · Y35 · Pag. ",
    }
    d = Doc(meta)
    pb = bc.get("payback_mesi")
    van = bc.get("van_eur")
    con_rete = bc.get("con_adeguamento_rete") or {}
    senza_rete = bc.get("senza_adeguamento_rete") or {}
    rete_incl = bool(bc.get("adeguamento_rete_incluso"))
    e_sede = float(g.get("energia_sede_kwh_giorno") or 0)
    kwh_anno = sum(float(s["economia"].get("kwh_anno") or 0) for s in sedi)
    litri = sum(float(s["economia"].get("litri_evitati_anno") or 0) for s in sedi)
    carb_evitato = sum(float(s["economia"].get("carburante_evitato_eur_anno") or 0) for s in sedi)
    verificate = bool(g.get("tutte_verificate"))
    toll = metodo.get("tolleranza_tra_veicoli_min", 60)
    stress = g.get("stress_wallbox_non_usata")

    # ── Executive Summary ──
    d.h1("Executive Summary")
    chiave = (cliente.get("messaggio_chiave") or "").strip()
    if not chiave:
        chiave = (f"{nome} può elettrificare {n_veicoli} veicoli " + (f"su {len(sedi)} sedi " if multi else "") +
                  f"con {ac} punti AC" + (f" e {dc} DC" if dc else "") +
                  " in sede, nel numero minimo calcolato dall'algoritmo Y35 e verificato su settimane simulate. "
                  f"Il piano richiede {eur(capex)} di hardware e genera un risparmio di {eur(risparmio)} l'anno a regime: "
                  f"rientro in {mesi_txt(pb)} e VAN a 5 anni di {eur(van)} (sconto {num(tasso * 100)}%).")
    d.chiave(chiave)
    d.tab("Il filo logico del report", ["Domanda", "Risposta di sintesi", "Dove"], [
        ["1. Da dove partiamo?", f"{n_veicoli} veicoli" + (f" su {len(sedi)} sedi" if multi else "") +
         f", {n_phev} PHEV e {n_bev} BEV nel piano", "Cap. 1–2"],
        ["2. Quanta energia e potenza servono?", f"{num(e_sede)} kWh al giorno in sede; potenza gestita dal DLM "
         f"entro {num(sum(float(s.get('picco_kw') or 0) for s in sedi))} kW", "Cap. 3–6"],
        ["3. Quanti punti?", f"{ac} punti AC" + (f" + {dc} DC" if dc else "") + " calcolati con l'algoritmo Y35", "Cap. 6"],
        ["4. Conviene?", f"CAPEX {eur(capex)}, risparmio {eur(risparmio)}/anno, rientro {mesi_txt(pb)}", "Cap. 7"],
        ["5. Quanto è robusto?", "Verifica settimanale, stress test e sensibilità economica", "Cap. 10"],
        ["6. Come si procede?", "Percorso a gate e KPI di governo", "Cap. 8, 12"],
    ], allinea="lll", larghezze=[2.6, 5.4, 1.2])
    righe_flotta = [
        ["Veicoli nel piano", f"{n_veicoli} ({n_phev} PHEV, {n_bev} BEV)"],
        ["Sedi", ", ".join(f"{s['nome']} ({s['n_phev'] + s['n_bev']} veicoli)" for s in sedi)],
        ["Percorrenza media", ", ".join(f"{s['nome']} {num(s['km_giornalieri'])} km/giorno" for s in sedi)],
        ["Ricarica a casa", ", ".join(f"{s['nome']} {pct(s['pct_casa'])}" for s in sedi) + " dei conducenti"],
        ["Carburante evitato", f"{eur(carb_evitato)} l'anno ({num(litri)} litri)"],
    ]
    if any(s.get("n_plugin_gia_in_flotta") for s in sedi):
        righe_flotta.append(["Plug-in già in flotta", str(sum(s.get("n_plugin_gia_in_flotta") or 0 for s in sedi))])
    d.tab("Flotta oggetto di assessment", ["Voce", "Valore"], righe_flotta, allinea="ll", larghezze=[2.6, 6.6])

    d.h2("Soluzione raccomandata")
    d.p(f"Per ogni sede Y35 ha simulato la giornata a passi di pochi minuti, con le finestre di arrivo e partenza "
        f"dei veicoli e il sistema di gestione dinamica dei carichi (DLM), e ha scelto il numero minimo di punti che "
        f"serve la flotta nelle settimane simulate con {num(toll)} minuti di tolleranza tra un veicolo e il successivo. "
        + ("Tutte le sedi superano la verifica settimanale." if verificate else
           "Dove la verifica settimanale non è superata in tutti gli scenari, il limite è di potenza o di finestra "
           "di sosta e altre colonnine non lo risolvono (Capitolo 10)."))
    righe = []
    for s in sedi:
        cfg = s["configurazione_raccomandata"]
        righe.append([s["nome"], s["n_phev"] + s["n_bev"], num(s.get("picco_kw")), _n_ac(cfg), _n_dc(cfg) or "—",
                      num(s["energia_sede_kwh_giorno"]), eur(s["capex_hardware_eur"])])
    if multi:
        righe.append(["Totale", n_veicoli, num(sum(float(s.get("picco_kw") or 0) for s in sedi)), ac, dc or "—",
                      num(e_sede), eur(g.get("capex_hardware_eur"))])
    d.tab("Punti di ricarica e potenza per sede (configurazione raccomandata)",
          ["Sede", "Veicoli", "Potenza (kW)", "Punti AC", "Punti DC", "Energia in sede (kWh/g)", "CAPEX colonnine"],
          righe, larghezze=[2.2, 1, 1.2, 1, 1, 1.6, 1.6], totale=multi)
    if esistenti:
        d.p("Dove ci sono già punti installati, il numero indicato è il totale a regime; il CAPEX riguarda solo i punti "
            f"nuovi ({g.get('punti_ac_nuovi', 0)} AC" + (f" e {g.get('punti_dc_nuovi', 0)} DC" if g.get("punti_dc_nuovi") else "") + ").")
    righe_bc = [["CAPEX colonnine in sede", eur(g.get("capex_hardware_eur"))]]
    if g.get("n_wallbox_casa"):
        righe_bc.append([f"Wallbox domestiche ({g['n_wallbox_casa']})", eur(g.get("capex_wallbox_casa_eur"))])
    righe_bc += [["CAPEX hardware totale", eur(capex)],
                 ["Adeguamento della rete", eur(rete) + (" (incluso nel business case)" if rete_incl else " (voce separata)")],
                 ["Risparmio a regime", eur(risparmio) + " l'anno"],
                 ["Rientro", mesi_txt(pb)],
                 [f"VAN a 5 anni (sconto {num(tasso * 100)}%)", eur(van)],
                 ["Con l'adeguamento della rete" if not rete_incl else "Senza l'adeguamento della rete",
                  f"rientro {mesi_txt((con_rete if not rete_incl else senza_rete).get('payback_mesi'))}, "
                  f"VAN {eur((con_rete if not rete_incl else senza_rete).get('van_eur'))}"]]
    d.tab("Sintesi del business case", ["Voce", "Valore"], righe_bc, allinea="lr", larghezze=[4, 5.2])

    d.h2("Condizioni di validità")
    d.p("Il risultato vale con i dati forniti e con le ipotesi standard Y35 usate al posto dei dati mancanti:")
    d.elenco(ipotesi[:12])

    # ── 1. Punto di partenza ──
    d.h1(f"1. Punto di Partenza: la Flotta {nome}")
    d.chiave(f"Messaggio chiave. Il piano riguarda {n_veicoli} veicoli plug-in a regime" +
             (f", distribuiti su {len(sedi)} sedi" if multi else "") +
             f": {n_phev} PHEV e {n_bev} BEV. La sosta in sede è il momento in cui l'auto si ricarica al costo più basso.")
    d.h2("1.1 Composizione del parco")
    righe = [[s["nome"], s["n_phev"], s["n_bev"], s["n_phev"] + s["n_bev"], s.get("n_plugin_gia_in_flotta") or 0] for s in sedi]
    if multi:
        righe.append(["Totale", n_phev, n_bev, n_veicoli, sum(s.get("n_plugin_gia_in_flotta") or 0 for s in sedi)])
    d.tab("Veicoli del piano per sede e alimentazione di destinazione",
          ["Sede", "PHEV", "BEV", "Totale", "Plug-in già in flotta"], righe, totale=multi)
    d.h2("1.2 Sedi e potenza disponibile")
    righe = []
    for s in sedi:
        pol = (s.get("payload_usato") or {}).get("policy") or {}
        righe.append([s["nome"], num(pol.get("p_rete_kw")), s.get("finestra") or "–",
                      "sì" if s.get("notte_in_sede") else "no",
                      f"{(s.get('punti_esistenti') or {}).get('ac', 0)} AC" +
                      (f" + {(s.get('punti_esistenti') or {}).get('dc')} DC" if (s.get('punti_esistenti') or {}).get('dc') else "")])
    d.tab("Sedi: potenza per la ricarica, finestra di sosta e punti esistenti",
          ["Sede", "Potenza (kW)", "Finestra in sede", "Notte in sede", "Punti esistenti"], righe, allinea="lrccr")
    d.h2("1.3 Percorrenze")
    righe = []
    for s in sedi:
        ex = extra_sedi.get(s["nome"], {})
        km_anno = ex.get("km_anno_veicolo") or s["km_giornalieri"] * giorni
        righe.append([s["nome"], num(s["km_giornalieri"]), num(km_anno), eur(ex.get("spesa_carburante_eur_anno")) if ex.get("spesa_carburante_eur_anno") else "non indicata"])
    d.tab("Percorrenze medie per veicolo e spesa carburante dichiarata",
          ["Sede", "Km/giorno", "Km/anno per veicolo", "Spesa carburante annua"], righe)
    d.p(f"I km annui sono calcolati su {giorni} giorni lavorativi quando il dato annuo non è stato fornito.")
    d.h2("1.4 Disponibilità della ricarica domestica")
    righe = [[s["nome"], pct(s["pct_casa"]), s.get("n_wallbox_casa") or 0, eur(s.get("capex_wallbox_casa_eur"))] for s in sedi]
    d.tab("Conducenti con ricarica a casa e wallbox previste", ["Sede", "Conducenti con casa", "Wallbox", "CAPEX wallbox"], righe)
    d.p("La ricarica a casa riduce l'energia da servire in sede, ma non è imposta: il dimensionamento resta "
        "prudente e lo stress test del Capitolo 10 verifica cosa succede se chi ha la wallbox ricarica comunque in sede.")

    # ── 2. Ipotesi ──
    d.h1("2. Ipotesi e Dati di Partenza")
    d.chiave("Messaggio chiave. Ogni ipotesi non confermata dal cliente è dichiarata, tracciata e sottoposta a prova "
             "di robustezza: il report mostra quanto il risultato dipende da ciascuna.")
    d.h2("2.1 Prezzi dell'energia e del carburante")
    righe = []
    for k, lab, fmt in [("prezzo_energia_aziendale_eur_kwh", "Energia in sede", lambda v: f"{num(v, 2)} €/kWh"),
                        ("prezzo_energia_domestica_eur_kwh", "Energia a casa", lambda v: f"{num(v, 2)} €/kWh"),
                        ("prezzo_energia_pubblica_eur_kwh", "Ricarica pubblica", lambda v: f"{num(v, 2)} €/kWh"),
                        ("prezzo_carburante_eur_l", "Carburante", lambda v: f"{num(v, 2)} €/l"),
                        ("consumo_carburante_l100km", "Consumo attuale", lambda v: f"{num(v, 1)} l/100 km")]:
        if econ.get(k) is not None:
            righe.append([lab, fmt(econ[k]), "dato del cliente" if profilo.get(k) is not None else "ipotesi standard Y35"])
    if righe:
        d.tab("Prezzi usati nel calcolo", ["Voce", "Valore", "Origine"], righe, allinea="lrl", larghezze=[3, 2.4, 3.6])
    d.h2("2.2 Uso dei veicoli e ricarica")
    righe = []
    for k, lab, fmt in [("presenza_pct", "Presenza in sede nei giorni lavorativi", lambda v: pct(v)),
                        ("giorni_lavorativi_anno", "Giorni lavorativi all'anno", lambda v: num(v)),
                        ("quota_ricarica_pubblica_pct", "Quota di ricarica pubblica", lambda v: pct(v)),
                        ("quota_elettrica_phev_pct", "PHEV: quota di km in elettrico", lambda v: pct(v)),
                        ("quota_sede_con_wallbox_pct", "Energia in sede di chi ha la wallbox", lambda v: pct(v)),
                        ("costo_wallbox_casa_eur", "Costo della wallbox domestica", lambda v: eur(v))]:
        if econ.get(k) is not None:
            righe.append([lab, fmt(econ[k]), "dato del cliente" if profilo.get(k) is not None else "ipotesi standard Y35"])
    if righe:
        d.tab("Parametri di uso e ricarica", ["Voce", "Valore", "Origine"], righe, allinea="lrl", larghezze=[3.6, 1.8, 3.6])
    d.h2("2.3 Ipotesi standard Y35 usate al posto dei dati mancanti")
    d.elenco(ipotesi)
    d.p("Ogni ipotesi va sostituita con il dato reale in fase esecutiva: Y35 aggiorna il calcolo con gli stessi criteri.")

    # ── 3. Metodologia ──
    d.h1("3. Metodologia Y35")
    d.chiave("Messaggio chiave. La metodologia dimensiona la potenza sull'energia da servire e sulla finestra di sosta, "
             "non sul numero di auto: è questa la leva che riduce il CAPEX senza ridurre il servizio.")
    d.tab("Fasi della metodologia", ["Fase", "Contenuto", "Output"], [
        ["1. Dati e percorrenze", "Dati di flotta, sedi, finestre di sosta, km per veicolo", "Energia per veicolo e per sede"],
        ["2. Ricarica in sede", "Simulazione della giornata con DLM, arrivi e partenze", "Potenza e punti minimi per sede"],
        ["3. Verifica settimanale", f"Settimane simulate, tolleranza {num(toll)} min, 5 scenari", "Configurazione verificata"],
        ["4. Ricarica a casa", "Quota di conducenti con wallbox, stress test", "Wallbox e punti di riserva"],
        ["5. Piano economico", "CAPEX, risparmio, rampa di adozione, VAN a 5 anni", "Rientro e VAN"],
        ["6. Robustezza", "Sensibilità su risparmio, CAPEX e rete", "Intervalli di VAN e rientro"],
    ], allinea="lll", larghezze=[2.4, 4, 3])
    d.h2("3.1 Gestione dinamica del carico (DLM)")
    d.p("Il DLM ripartisce la potenza disponibile tra i veicoli collegati: la potenza della sede dipende dall'energia "
        "da servire e dalla finestra di sosta, non dal numero di punti. Più punti non richiedono più potenza; "
        "cambia il numero di veicoli che si possono collegare, quindi il CAPEX.")
    d.h2("3.2 Verifica su settimane simulate")
    d.p(f"La configurazione proposta dall'ottimizzatore viene verificata su {num((sedi[0].get('verifica_settimanale') or {}).get('giorni_simulati_per_scenario') or 40)} "
        f"giorni simulati per scenario, con {num(toll)} minuti di tolleranza tra un veicolo e il successivo sulla stessa "
        "colonnina, e ridotta al minimo che mantiene il servizio. Gli scenari di prova sono: base, km +50% (giorno di "
        "picco), presenza 100%, potenza −25% e un punto AC guasto.")

    # ── 4. Strategia ──
    d.h1("4. Strategia di Ricarica")
    d.chiave("Messaggio chiave. Si carica dove costa meno e dove l'auto sta ferma: prima la sede, poi, se conviene, "
             "la casa, per ultima la rete pubblica.")
    pa, pd_, pp = econ.get("prezzo_energia_aziendale_eur_kwh"), econ.get("prezzo_energia_domestica_eur_kwh"), econ.get("prezzo_energia_pubblica_eur_kwh")
    d.h2("4.1 Massimizzare la ricarica in azienda")
    d.p(f"La ricarica in sede è la più economica" + (f" (€ {num(pa, 2)}/kWh contro € {num(pp, 2)} in pubblico)" if pa and pp else "") +
        ": la strategia serve in sede l'intera energia dei giorni di presenza, nella finestra di sosta.")
    d.h2("4.2 Ricarica domestica")
    d.p("La wallbox a casa si propone dove il conducente la può installare" + (f" (energia a € {num(pd_, 2)}/kWh)" if pd_ else "") +
        ": sostituisce la ricarica pubblica nei giorni fuori ufficio. È un plus da incentivare, non una condizione del piano.")
    d.h2("4.3 Ricarica pubblica")
    d.p(f"Resta il canale residuo per i viaggi lunghi e i giorni fuori sede" +
        (f" (circa il {pct(econ.get('quota_ricarica_pubblica_pct'))} dell'energia)" if econ.get("quota_ricarica_pubblica_pct") is not None else "") + ".")
    d.h2("4.4 Il ruolo dei PHEV")
    d.p("I PHEV si ricaricano solo in corrente alternata e con potenze di bordo contenute: occupano il punto più a "
        "lungo per energia caricata, ma con la rotazione gestita dal DLM condividono gli stessi punti dei BEV.")

    # ── 5. Parametri ──
    d.h1("5. Parametri e Criteri di Dimensionamento")
    righe = []
    for s in sedi:
        pol = (s.get("payload_usato") or {}).get("policy") or {}
        righe.append([s["nome"], num(pol.get("p_rete_kw")), num(pol.get("p_shaving_kw")), s.get("finestra") or "–",
                      num(pol.get("max_ac_veicoli_per_punto")), pct(pol.get("company_buffer_pct"))])
    d.tab("Parametri di dimensionamento per sede",
          ["Sede", "Potenza rete (kW)", "Limite DLM (kW)", "Finestra", "Max veicoli per punto AC", "Riserva di energia in sede"],
          righe, allinea="lrrcrr", larghezze=[2.2, 1.3, 1.3, 1.5, 1.5, 1.5])
    d.elenco([
        "Criterio di servizio: almeno il 99% dei veicoli pronto a fine giornata nel giorno medio.",
        f"Rotazione: un conducente sposta l'auto a ricarica finita; tolleranza di {num(toll)} minuti tra due veicoli.",
        "Potenza: il DLM non supera mai il limite indicato; le colonnine AC sono installate a 22 kW ed erogano la potenza di bordo del veicolo.",
        "CAPEX: costi unitari del catalogo Y35, da sostituire con preventivi; dorsale e opere civili escluse se non indicate.",
    ])

    # ── 6. Dimensionamento ──
    d.h1("6. Dimensionamento dell'Infrastruttura di Ricarica")
    d.chiave(f"Messaggio chiave. Servono {ac} punti AC" + (f" e {dc} DC" if dc else "") +
             f" per {num(e_sede)} kWh al giorno in sede. Il numero di punti è il minimo che supera la verifica sulle settimane simulate.")
    for i, s in enumerate(sedi, 1):
        cfg = s["configurazione_raccomandata"]
        ver = s.get("verifica_settimanale") or {}
        d.h2(f"6.{i} Sede di {s['nome']}")
        d.p(f"{s['n_phev'] + s['n_bev']} veicoli ({s['n_phev']} PHEV, {s['n_bev']} BEV), {num(s['km_giornalieri'])} km al giorno "
            f"in media, finestra in sede {s.get('finestra') or '–'}. L'ottimizzatore propone {_cfg_txt(s.get('configurazione_ottimizzatore'))}; "
            f"la verifica settimanale porta a {_cfg_txt(cfg)}.")
        righe = [["Configurazione raccomandata", _cfg_txt(cfg)],
                 ["Punti nuovi da installare", _cfg_txt(s.get("punti_nuovi")) if s.get("punti_nuovi") else "nessuno"],
                 ["Energia in sede", f"{num(s['energia_sede_kwh_giorno'])} kWh/giorno"],
                 ["Picco di potenza (DLM)", f"{num(s.get('picco_kw'))} kW"],
                 ["Copertura nel giorno tipo", pct(s.get("copertura_pct"), 1)],
                 ["Verifica settimanale", "superata" if ver.get("superata") else
                  "non superata in: " + ", ".join(ver.get("scenari_non_superati") or [])]]
        d.tab(f"Risultati per la sede di {s['nome']}", ["Voce", "Valore"], righe, allinea="lr", larghezze=[4, 5.2])
        if grafici:
            tl = _profilo_potenza(s)
            if tl:
                pol = (s.get("payload_usato") or {}).get("policy") or {}
                d.img(grafici.profilo_potenza(tl, float(pol.get("p_shaving_kw") or pol.get("p_rete_kw") or 0), s["nome"]),
                      f"Potenza di ricarica in sede nella giornata tipo — {s['nome']}")
        if ver.get("scenari"):
            righe = []
            for sc in ver["scenari"]:
                ok = sc.get("c5_robustezza_ok")
                righe.append([sc["scenario"], _cfg_txt(sc.get("configurazione")), pct(sc.get("copertura_media_pct"), 1),
                              pct(sc.get("copertura_giorni_peggiori_pct"), 1), sc.get("veicoli_non_serviti_max", "–"),
                              "sì" if ok else ("no" if ok is False else "–")])
            d.tab(f"Verifica settimanale per scenario — {s['nome']}",
                  ["Scenario", "Punti", "Copertura media", "Giorni peggiori", "Veicoli non serviti (max)", "Superato"],
                  righe, allinea="lcrrrc", larghezze=[2.4, 1.3, 1.4, 1.4, 1.6, 1])

    # ── 7. Piano economico ──
    d.h1("7. Piano Economico")
    d.chiave(f"Messaggio chiave. Con {eur(capex)} di hardware il piano risparmia {eur(risparmio)} l'anno a regime: "
             f"rientro in {mesi_txt(pb)} e VAN a 5 anni di {eur(van)}.")
    d.h2("7.1 Investimento in hardware")
    righe = [[s["nome"], eur(s["capex_hardware_eur"]), eur(s.get("capex_wallbox_casa_eur")), eur(s["capex_eur"]), eur(s.get("adeguamento_rete_eur"))] for s in sedi]
    if multi:
        righe.append(["Totale", eur(g.get("capex_hardware_eur")), eur(g.get("capex_wallbox_casa_eur")), eur(capex), eur(rete)])
    d.tab("CAPEX per sede", ["Sede", "Colonnine in sede", "Wallbox domestiche", "CAPEX hardware", "Adeguamento rete"],
          righe, totale=multi)
    d.p("I costi unitari sono quelli del catalogo Y35 e vanno confermati con preventivi dopo il sopralluogo. "
        "L'adeguamento della rete è " + ("incluso" if rete_incl else "esposto come voce separata e non incluso") +
        " nel rientro e nel VAN principali.")
    d.h2("7.2 Risparmio annuo")
    righe = []
    for s in sedi:
        e = s["economia"]
        righe.append([s["nome"], num(e.get("kwh_anno")), num(e.get("litri_evitati_anno")), eur(e.get("carburante_evitato_eur_anno")),
                      eur(e.get("risparmio_energia_eur_anno")), eur(e.get("risparmio_manutenzione_eur_anno")), eur(e.get("risparmio_a_regime_eur"))])
    if multi:
        righe.append(["Totale", num(kwh_anno), num(litri), eur(carb_evitato),
                      eur(sum(s["economia"].get("risparmio_energia_eur_anno") or 0 for s in sedi)),
                      eur(sum(s["economia"].get("risparmio_manutenzione_eur_anno") or 0 for s in sedi)), eur(risparmio)])
    d.tab("Risparmio a regime per sede", ["Sede", "kWh/anno", "Litri evitati", "Carburante evitato", "Risparmio energia",
                                          "Manutenzione", "Risparmio totale"], righe, totale=multi,
          larghezze=[2, 1.2, 1.2, 1.5, 1.5, 1.3, 1.5])
    d.h2("7.3 Flusso di cassa e rientro")
    flussi = bc.get("cashflow_annuo_eur") or []
    cumul = bc.get("cashflow_cumulativo_eur") or []
    rampa = bc.get("rampa_adozione") or []
    capex_anni = bc.get("capex_per_anno_eur") or []
    righe = []
    for a in range(len(flussi)):
        righe.append([f"Anno {a + 1}", pct((rampa[a] if a < len(rampa) else 1.0) * 100),
                      eur(capex_anni[a] if a < len(capex_anni) else 0), eur(flussi[a]), eur(cumul[a] if a < len(cumul) else None)])
    d.tab("Flusso di cassa del piano (flussi a fine anno)", ["Anno", "Risparmio realizzato", "Investimento", "Flusso netto", "Cumulato"], righe)
    if grafici and flussi:
        d.img(grafici.flusso_cassa(flussi, cumul), "Flusso di cassa annuo e cumulato", larghezza=0.8)
    d.p(("Il calendario segue le scadenze dei contratti: investimento e risparmio crescono con i veicoli convertiti. "
         if bc.get("da_calendario_nlt") else
         f"Rampa di adozione standard Y35: {', '.join(pct(r * 100) for r in rampa)} del risparmio a regime nei primi anni. ") +
        f"VAN calcolato al {num(tasso * 100)}% sui 5 anni.")
    d.h2("7.4 Adeguamento della rete")
    d.tab("Rientro e VAN con e senza l'adeguamento della rete", ["Caso", "Rientro", "VAN a 5 anni"], [
        ["Senza adeguamento della rete", mesi_txt(senza_rete.get("payback_mesi")), eur(senza_rete.get("van_eur"))],
        [f"Con adeguamento della rete ({eur(rete)})", mesi_txt(con_rete.get("payback_mesi")), eur(con_rete.get("van_eur"))],
    ], larghezze=[4.4, 2, 2.4])

    # ── 8. Implementazione ──
    d.h1("8. Piano di Implementazione")
    d.chiave("Messaggio chiave. Si predispongono subito dorsale e quadro per la potenza a regime e si installano i punti "
             "seguendo l'arrivo dei veicoli plug-in.")
    d.h2("8.1 Calendario degli investimenti")
    if len(capex_anni) > 1:
        d.tab("Investimento per anno", ["Anno", "Investimento", "Quota del CAPEX"],
              [[f"Anno {i + 1}", eur(c), pct(100 * c / capex if capex else 0)] for i, c in enumerate(capex_anni)])
    else:
        d.p("L'investimento in hardware si concentra nel primo anno; il risparmio cresce con la rampa di adozione.")
    d.h2("8.2 Gate decisionali")
    d.tab("Percorso a gate", ["Gate", "Decisione", "Dato che la sblocca"], [
        ["G0 – Dati", "Confermare i dati segnati come ipotesi (Cap. 2)", "Prezzi, km, ricarica a casa, potenza disponibile"],
        ["G1 – Fase 1", "Predisporre dorsale e quadro; installare i primi punti con DLM", "Sopralluogo, preventivi, potenza al POD"],
        ["G2 – Mese 12", "Estendere i punti con i veicoli convertiti", "KPI di servizio e utilizzo dei primi 12 mesi"],
        ["G3 – Regime", "Completare i punti per la flotta a regime", "Calendario dei contratti, km reali"],
    ], allinea="lll", larghezze=[1.8, 4, 3.4])
    d.h2("8.3 KPI di governo")
    d.tab("KPI di governo (perimetro controllabile)", ["KPI", "Misura", "Soglia / obiettivo"], [
        ["Servizio in sede", "Auto pronte a fine giornata (%)", "≥ 99% nel giorno medio, ≥ 95% nel giorno di picco"],
        ["Utilizzo dei punti", "Ore-punto usate / disponibili", "Sotto l'80% nel giorno medio; oltre il 90% richiede l'ampliamento"],
        ["Disponibilità del sistema", "Uptime di punti e sistema di gestione", "≥ 98%"],
        ["Quota di energia in sede", "kWh in sede / kWh dei veicoli plug-in", "≥ 80%"],
        ["Rispetto del cronoprogramma", "Punti installati / punti previsti", "100% alla scadenza dei contratti della fase"],
    ], allinea="lll", larghezze=[2.6, 3.2, 3.4])

    # ── 9. ESG ──
    d.h1("9. Impatto ESG")
    carb = _alimentazione_attuale(profilo)
    ef = EF_BENZINA_KG_L if carb == "benzina" else EF_GASOLIO_KG_L
    t_prima = litri * ef / 1000.0
    t_dopo = kwh_anno * EF_RETE_KG_KWH / 1000.0
    rid = (1 - t_dopo / t_prima) * 100 if t_prima > 0 else None
    d.chiave(f"Messaggio chiave. Il piano riduce le emissioni del perimetro convertito di circa {num(t_prima - t_dopo)} tCO₂ "
             f"l'anno" + (f" (−{num(rid)}%)" if rid is not None else "") +
             "; il residuo dipende dal mix elettrico e si azzera con energia rinnovabile certificata.")
    d.h2("9.1 Riduzione delle emissioni (Scope 1 e 2)")
    d.tab("Emissioni del perimetro convertito", ["Voce", "Quantità annua", "Fattore", "tCO₂/anno"], [
        [f"Carburante evitato ({carb})", f"{num(litri)} l", f"{num(ef, 2)} kgCO₂/l", num(t_prima, 1)],
        ["Energia elettrica di ricarica", f"{num(kwh_anno)} kWh", f"{num(EF_RETE_KG_KWH, 4)} kgCO₂/kWh", num(t_dopo, 1)],
        ["Riduzione netta", "", "", num(t_prima - t_dopo, 1)],
    ], allinea="lrrr", larghezze=[3.4, 2, 2, 1.6], totale=True)
    d.p("Fattori: carburante dalla tabella dei parametri standard nazionali MASE (media 2022–2024); mix elettrico "
        "ISPRA 2023 per i consumi elettrici (234,7 gCO₂/kWh). Lo Scope 1 si riduce per il carburante evitato; "
        "l'energia di ricarica è un'emissione indiretta (Scope 2), che le garanzie di origine possono azzerare. "
        "Metodologia allineata alla ISO 14064-2, verificabile da terza parte.")

    # ── 10. Robustezza ──
    d.h1("10. Prove di Robustezza")
    d.chiave("Messaggio chiave. Il piano è stato messo alla prova su potenza, presenza, percorrenze, guasti e variabili "
             "economiche: le tabelle mostrano dove il risultato tiene e dove serve un margine.")
    d.h2("10.1 Sensibilità economica")
    varianti = [("Caso base", 1.0, 1.0), ("Risparmio −20%", 1.0, 0.8), ("Risparmio −10%", 1.0, 0.9),
                ("Risparmio +10%", 1.0, 1.1), ("CAPEX +25%", 1.25, 1.0), ("CAPEX −25%", 0.75, 1.0),
                ("CAPEX +25% e risparmio −20%", 1.25, 0.8)]
    righe = []
    for lab, kc, kr in varianti:
        v = _variante_bc(bc, capex, rete, risparmio, tasso, kc, kr)
        righe.append([lab, eur(capex * kc), eur(risparmio * kr), mesi_txt(v["payback_mesi"]), eur(v["van_eur"])])
    d.tab("Rientro e VAN a 5 anni al variare di risparmio e CAPEX", ["Prova", "CAPEX", "Risparmio a regime", "Rientro", "VAN a 5 anni"],
          righe, larghezze=[3.2, 1.5, 1.7, 1.4, 1.5])
    if grafici:
        d.img(grafici.sensibilita([r[0] for r in righe], [_variante_bc(bc, capex, rete, risparmio, tasso, kc, kr)["van_eur"]
                                                          for _, kc, kr in varianti]),
              "VAN a 5 anni nelle prove di sensibilità", larghezza=0.8)
    d.h2("10.2 Prove tecniche")
    righe = []
    for s in sedi:
        for sc in (s.get("verifica_settimanale") or {}).get("scenari") or []:
            if sc["scenario"] != "Base":
                righe.append([s["nome"], sc["scenario"], pct(sc.get("copertura_media_pct"), 1),
                              "sì" if sc.get("c5_robustezza_ok") else "no"])
    if righe:
        d.tab("Copertura negli scenari di stress tecnico", ["Sede", "Scenario", "Copertura media", "Superato"], righe, allinea="llrc")
    if stress:
        d.h2("10.3 Stress test della ricarica domestica")
        d.p(f"Se il {pct(stress.get('quota_wallbox_non_usata_pct'))} di chi ha la wallbox a casa ricaricasse comunque in sede, "
            f"con la configurazione raccomandata il servizio scenderebbe fino al {pct(stress.get('servizio_min_pct'), 1)}. "
            f"Per coprire anche questo caso servirebbero {stress.get('punti_ac_in_piu')} punti AC in più "
            f"({stress.get('punti_ac_necessari')} in totale): conviene predisporre dorsale e quadro per questa eventualità "
            "e installare i punti solo se i KPI di utilizzo lo richiedono.")

    # ── 11. TCO ──
    if tco:
        d.h1("11. Confronto tra Powertrain")
        d.p("Costo mensile per veicolo (canone, energia o carburante) con le percorrenze medie della flotta.")
        d.tab("TCO mensile per modello", ["Modello", "Endotermico", "PHEV", "BEV", "Indicazione"],
              [[t.get("modello"), eur(t.get("ice_mese_eur")), eur(t.get("phev_mese_eur")), eur(t.get("bev_mese_eur")),
                t.get("raccomandazione") or ""] for t in tco], allinea="lrrrl", larghezze=[2.2, 1.3, 1.3, 1.3, 3])

    # ── 12. Conclusioni ──
    n_cap = 12 if tco else 11
    d.h1(f"{n_cap}. Conclusioni e Raccomandazioni")
    d.chiave("Messaggio chiave. Si può partire subito con la parte comune a tutti gli scenari; le scelte che dipendono "
             "dai dati da confermare si prendono ai gate successivi.")
    d.h2(f"{n_cap}.1 Cosa dicono i dati")
    d.elenco([
        f"{n_veicoli} veicoli plug-in a regime" + (f" su {len(sedi)} sedi" if multi else "") +
        f" richiedono {num(e_sede)} kWh al giorno in sede, serviti da {ac} punti AC" + (f" e {dc} DC" if dc else "") + " con DLM.",
        f"L'investimento in hardware è di {eur(capex)}; il risparmio a regime è di {eur(risparmio)} l'anno.",
        f"Rientro in {mesi_txt(pb)} e VAN a 5 anni di {eur(van)}" +
        (f"; con l'adeguamento della rete ({eur(rete)}) rientro in {mesi_txt(con_rete.get('payback_mesi'))}." if rete and not rete_incl else "."),
        f"Le emissioni del perimetro scendono di circa {num(t_prima - t_dopo)} tCO₂ l'anno.",
        "La verifica settimanale è superata in tutte le sedi." if verificate else
        "La verifica settimanale segnala scenari al limite: il vincolo è la potenza o la finestra di sosta (Cap. 10).",
    ])
    d.h2(f"{n_cap}.2 Come procedere")
    d.p("Proponiamo di avviare la Fase 1, comune a tutti gli scenari: sopralluogo, predisposizione di dorsale e quadro "
        "per la potenza a regime e installazione dei primi punti con il sistema di gestione dei carichi. "
        "In parallelo si completano i dati segnati come ipotesi, così da aggiornare il piano al gate successivo.")
    d.h2(f"{n_cap}.3 Condizioni e prossimi passi")
    d.p("I costi unitari sono parametri standard e vanno sostituiti con preventivi; dorsale, opere civili e adeguamento "
        "di rete sono stimati se non indicati. Dopo la conferma dei dati, Y35 aggiorna il piano per fase e il sistema di "
        "gestione dei carichi.")
    note = (cliente.get("note_team") or "").strip()
    if note:
        d.h2(f"{n_cap}.4 Note del team Y35")
        for par in [x.strip() for x in note.split("\n") if x.strip()]:
            d.p(par)

    # ── Allegato ──
    d.h1("Allegato A – Fonti e Riferimenti")
    d.tab("Fonti dei parametri esterni", ["Parametro", "Valore", "Fonte"], [
        ["Fattore del mix elettrico", "234,7 gCO₂/kWh (2023)", "ISPRA, Rapporti 413/2025, Tab. 1.3"],
        ["Fattore del gasolio", "2,63 kgCO₂/l", "MASE, parametri standard nazionali 2022–2024"],
        ["Fattore della benzina", "2,348 kgCO₂/l", "MASE, parametri standard nazionali 2022–2024"],
        ["Fasce orarie F1/F2/F3", "Calendario ARERA", "ARERA"],
        ["Requisiti di ricarica negli edifici", "Allegato 1, Tab. 4 e 5", "DM 28 ottobre 2025"],
        ["Impianti di ricarica", "Sezione 722", "CEI 64-8; DM 37/2008"],
        ["Metodologia di quantificazione CO₂", "Allineata alla ISO 14064-2", "Y35"],
    ], allinea="lll", larghezze=[3, 2.6, 3.6])
    d.p(f"Documento emesso dal team Y35 · Rif. {rif} · {meta['data']}" +
        (f" · Emesso da {meta['emesso_da']}" if meta["emesso_da"] else "") + ".")
    return d

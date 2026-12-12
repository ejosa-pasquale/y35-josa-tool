"""Documenti carbon per il cliente, nello stile dei report Y35 (Montserrat, blu/verde, logo):

- Piano di progetto GHG (ex-ante), con le sezioni della descrizione di progetto
  richieste dalla metodologia;
- Relazione tecnica asseverata dell'ex-post, da firmare e timbrare dal tecnico.

Il contenuto e' costruito a blocchi (app.report_cliente.Doc) e reso in PDF o Word
dagli stessi generatori del report cliente. Le uniche formule ammesse sulla
metodologia sono DICITURA_METODOLOGIA e DICITURA_ASSEVERAZIONE.
"""

from __future__ import annotations

import datetime as _dt
import re

from app.report_cliente import MESI, Doc, num, slug
from josa_core import carbon
from josa_core.carbon.evidence import build_evidence_pack
from josa_core.carbon.quantify import AVVISO_SOSTITUTO

ANNI_CONSERVAZIONE = 5

_NOMI_FONTI = {
    "contatore_mid": "contatore MID", "export_cpms": "export sessioni CPMS (OCPP)",
    "rimborsi_casa_stimati": "rimborsi della ricarica domestica (stima)", "wallbox_con_misura": "wallbox con misura",
    "fatture_cpo": "fatture dei CPO", "telematica": "telematica", "odometro": "odometro", "fuel_card": "fuel card",
    "km_dichiarati": "km dichiarati (ex-ante)", "simulazione": "simulazione del giorno tipo",
    "parametro": "parametro dichiarato (km/L)", "sostituto_wltp": "WLTP del sostituto a combustione",
    "storico_fuel_card": "storico fuel card (12 mesi)",
    "gasolio_combustione": "fattore gasolio", "benzina_combustione": "fattore benzina",
    "elettricita_location": "fattore elettrico (location-based)", "elettricita_market": "fattore elettrico (market-based)",
}
_TITOLARITA = {"azienda": "dell'azienda", "dipendente": "del dipendente", "esclusa": "esclusa dal progetto"}


_APOSTROFO = re.compile(r"\b(\w*?)([aeiou])'(?=[\s.,;:)]|$)")
_ACCENTO = {"a": "à", "e": "è", "i": "ì", "o": "ò", "u": "ù"}


def _accenti_testo(t):
    """Nel codice i testi usano l'apostrofo al posto dell'accento (piu', e', qualita'):
    nei documenti per il cliente si scrivono con l'accento."""
    if not isinstance(t, str):
        return t
    return _APOSTROFO.sub(lambda m: m.group(1) + _ACCENTO[m.group(2)], t)


def _accenti(d: Doc) -> Doc:
    for b in d.blocchi:
        for k in ("testo", "didascalia"):
            if k in b:
                b[k] = _accenti_testo(b[k])
        if "voci" in b:
            b["voci"] = [_accenti_testo(v) for v in b["voci"]]
        if "righe" in b:
            b["righe"] = [[_accenti_testo(c) for c in r] for r in b["righe"]]
    return d


def _t(v, dec=2) -> str:
    return num(v, dec)


def _si_no(v) -> str:
    return "sì" if v is True else ("no" if v is False else "non dichiarato")


def _meta(titolo: str, cliente: str, sottotitolo: str, progetto, nota: str) -> dict:
    data = _dt.date.today()
    rif = (progetto.riferimento or "").strip() or f"Y35-GHG-{slug(cliente)}-{data.year}"
    return {
        "titolo": titolo, "cliente": cliente, "sottotitolo": sottotitolo,
        "preparato_da": "Preparato da EV Field Service Srl (brand Y35), in qualità di consulente",
        "referente": "", "data": f"{MESI[data.month - 1]} {data.year}", "data_iso": data.isoformat(),
        "riferimento": rif, "emesso_da": (progetto.emesso_da or "").strip(), "nota_copertina": nota,
        "intestazione": f"{titolo} · {cliente}", "piede": "EV Field Service Srl · Y35 · Pag. ",
    }


def _tab_confine(d: Doc, confine: list):
    d.tab("Confine di progetto: sorgenti, assorbitori e serbatoi (SSR)",
          ["SSR", "Scenario", "Inclusa", "Gas", "Motivazione"],
          [[r["ssr"], r["scenario"], "sì" if r["incluso"] else "no", ", ".join(r["gas"]) or "–", r["motivazione"]]
           for r in confine], allinea="lllll", larghezze=[3.0, 1.3, 1.0, 1.0, 5.5])


def _sez_alternative(d: Doc, res: dict):
    ba = res["baseline_alternative"]
    d.p(ba["motivazione"])
    righe = []
    for alt in ba["alternative_considerate"]:
        disp = alt.get("disponibile", True)
        righe.append([alt["alternativa"].replace("_", " "), alt["descrizione"],
                      _t(alt["tco2e"], 3) if disp else "non indicato per: " + ", ".join(alt.get("gruppi_senza_sostituto", []))])
    righe.append(["Scelta (" + ba["metodo"].replace("_", " ") + ")", "Alternativa applicata gruppo per gruppo", _t(ba["tco2e_scelta"], 3)])
    d.tab("Alternative di baseline considerate (tCO2e nel periodo)", ["Alternativa", "Descrizione", "tCO2e"], righe,
          allinea="llr", larghezze=[2.2, 5, 1.2], totale=True)
    righe = []
    for g in ba["per_gruppo"]:
        alt = {x["alternativa"]: x for x in g["alternative"]}
        att = alt.get("veicolo_attuale", {})
        sos = alt.get("sostituto_combustione")
        righe.append([g["gruppo"], f"{_t(att.get('km_l'), 1)} ({_NOMI_FONTI.get(att.get('fonte_km_l'), att.get('fonte_km_l'))})",
                      _t(sos["km_l"], 1) if sos else "non indicato", g["scelta"].replace("_", " "), g["motivazione"]])
    d.tab("Baseline per gruppo", ["Gruppo", "Veicolo attuale km/L", "Sostituto km/L", "Scelta", "Motivazione"], righe,
          allinea="lllll", larghezze=[1.5, 2, 1.3, 1.5, 4.5])
    if any(not x.get("disponibile", True) for x in ba["alternative_considerate"]):
        d.nota("Avvertenza: " + AVVISO_SOSTITUTO[0].upper() + AVVISO_SOSTITUTO[1:] + ".")


def _sez_incertezza(d: Doc, inc: dict):
    d.p(f"Metodo: {inc['riferimento']}. Le incertezze relative sono semi-ampiezze dell'intervallo di confidenza al "
        f"{inc['livello_confidenza']}, combinate in quadratura sulle emissioni di baseline (BE) e di progetto (PE); "
        "l'incertezza della riduzione combina le due (scelta conservativa: BE e PE trattate come indipendenti).")
    d.tab("Bilancio di incertezza per fonte",
          ["Scenario", "Voce", "Fonte", "u (%)", "Su tCO2e", "u tCO2e"],
          [[c["scenario"], c["voce"], _NOMI_FONTI.get(c["fonte"], c["fonte"]), _t(c["incertezza_pct"], 1),
            _t(c["su_tco2e"], 3), _t(c["incertezza_tco2e"], 3)] for c in inc["per_fonte"]],
          allinea="lllrrr", larghezze=[1.3, 3.2, 2.6, 0.9, 1.3, 1.3])
    d.tab("Incertezza combinata", ["Grandezza", "Valore"], [
        ["Incertezza baseline", f"{_t(inc['baseline_tco2e'], 3)} tCO2e ({_t(inc['baseline_pct'], 1)}%)"],
        ["Incertezza progetto", f"{_t(inc['progetto_tco2e'], 3)} tCO2e ({_t(inc['progetto_pct'], 1)}%)"],
        ["Incertezza della riduzione", f"{_t(inc['riduzione_tco2e'], 3)} tCO2e ({_t(inc['riduzione_pct_calcolata'], 1)}%)"],
        ["Intervallo al 95% della riduzione lorda", f"{_t(inc['intervallo_95_tco2e'][0], 2)} – {_t(inc['intervallo_95_tco2e'][1], 2)} tCO2e"],
        ["Sconto conservativo applicato", f"{_t(inc['sconto_applicato_pct'], 1)}% ({inc['metodo']})"],
    ], allinea="lr", larghezze=[3, 3])
    d.nota("Le motivazioni di ogni incertezza sono nella libreria dei fattori (sezione 'incertezze') e nel pacchetto evidenze.")


def _tab_fattori(d: Doc, fattori: list):
    d.tab("Fattori di emissione e parametri usati",
          ["ID", "Valore", "Unità", "Anno", "Stato", "Fonte"],
          [[f["id"], "da compilare" if f.get("valore") is None else str(f["valore"]), f.get("unita", ""),
            str(f.get("anno", "")), f.get("stato", ""), f.get("fonte", "")] for f in fattori],
          allinea="lrllll", larghezze=[2.2, 1, 1.2, 0.7, 1.2, 5])


def _sez_proponente(d: Doc, prop: dict):
    d.tab("Proponente e ruoli", ["Voce", "Valore"], [
        ["Proponente (titolare delle riduzioni)", prop.get("ragione_sociale") or "–"],
        ["Partita IVA", prop.get("partita_iva") or "–"],
        ["Referente del proponente", prop.get("referente") or "–"],
        ["Ruolo di EV Field Service Srl (Y35)", prop.get("ruolo_y35", "consulente") + ": predispone il calcolo e i documenti, "
                                                 "non e' titolare delle riduzioni"],
        ["Dichiarazione: nessun credito venduto per queste riduzioni", _si_no(prop.get("nessun_credito_venduto"))],
        ["Dichiarazione: riduzioni non registrate in altri programmi GHG", _si_no(prop.get("nessun_altro_programma"))],
        ["Titolarità della ricarica domestica", _TITOLARITA.get(prop.get("titolarita_ricarica_domestica"), "non dichiarata")],
    ], allinea="ll", larghezze=[3.5, 4])


def _sez_doppio(d: Doc, res: dict):
    dc = res.get("doppio_conteggio")
    if not dc:
        d.p("Nessun rischio di doppio conteggio rilevato dalle dichiarazioni del proponente.")
        return
    if dc.get("quota_esclusa_pct"):
        d.p(f"La ricarica domestica e' {_TITOLARITA.get(dc['titolarita_ricarica_domestica'], '')}: "
            f"sono esclusi dalla riduzione il {_t(dc['quota_esclusa_pct'], 1)}% dei km ({_t(dc['km_esclusi'], 0)} km) "
            "e i relativi kWh.")
    for r in dc.get("rischi", []):
        d.p("Rischio: " + r)


def piano_di_progetto(req, tool_version: str) -> Doc:
    from app import engine

    ex = req.ex_ante.model_copy(update={"proponente": req.proponente})
    res = engine.run_carbon_quantify(ex)
    payload = ex.model_dump(mode="json")
    ev = build_evidence_pack(payload, res, tool_version)
    prop = req.proponente.model_dump()
    pg = req.progetto
    cliente = prop.get("ragione_sociale") or "Proponente"
    d = Doc(_meta("Piano di progetto GHG", cliente,
                  f"{pg.titolo}. Quantificazione ex-ante della riduzione delle emissioni GHG e piano di monitoraggio.",
                  pg, carbon.DICITURA_METODOLOGIA + ". Documento predisposto da EV Field Service Srl (Y35) in qualità "
                  "di consulente del proponente; la stima ex-ante non e' un dato misurato."))

    d.cap("descrizione", "Descrizione del progetto")
    d.chiave(f"Messaggio chiave. Riduzione stimata {_t(res['riduzione_netta_tco2e_anno'], 1)} tCO2e/anno "
             f"({_t(res['riduzione_pct'], 1)}% della baseline), al netto di uno sconto di incertezza del "
             f"{_t(res['incertezza']['sconto_applicato_pct'], 1)}%. {carbon.DICITURA_METODOLOGIA}.")
    d.p(pg.descrizione or "Il progetto sostituisce veicoli a combustione della flotta aziendale con veicoli elettrici "
        "o ibridi plug-in, ricaricati in sede, a casa dei dipendenti o su colonnine pubbliche. Il servizio resta lo stesso: "
        "gli stessi km percorsi dagli stessi gruppi flotta.")
    d.tab("Dati del progetto", ["Voce", "Valore"], [
        ["Titolo", pg.titolo], ["Sedi", pg.sedi or "–"],
        ["Data di inizio", pg.data_inizio.isoformat() if pg.data_inizio else "da definire"],
        ["Orizzonte di quantificazione", f"{res['ipotesi']['orizzonte_anni']} anni"],
        ["Unità funzionale", "km percorsi dalla flotta nel periodo"],
    ], allinea="ll", larghezze=[2.5, 5])
    d.tab("Flotta per gruppo (ex-ante, base annua)", ["Gruppo", "Veicoli", "km/anno", "Baseline tCO2e"],
          [[g["gruppo"], str(g["n_veicoli"]), _t(g["km_periodo"], 0), _t(g["baseline_tco2e"], 2)] for g in res["per_gruppo"]],
          allinea="lrrr", larghezze=[3, 1, 1.5, 1.5])

    d.cap("proponente", "Proponente e ruoli")
    _sez_proponente(d, prop)
    _sez_doppio(d, res)

    d.cap("confine", "Confine di progetto (SSR)")
    _tab_confine(d, res["confine"])

    d.cap("baseline", "Scenario di baseline e alternative")
    _sez_alternative(d, res)

    d.cap("quantificazione", "Metodo di quantificazione")
    d.p("Riduzione: ER_lorda = BE − PE − LE; ER_netta = ER_lorda × (1 − sconto di incertezza).")
    d.p("Baseline: BE = Σ gruppi km / (km/L di baseline) × fattore del carburante × (1 − quota biogenica).")
    d.p("Progetto: PE = kWh deposito × fattore + kWh domestica × fattore + kWh pubblica × fattore + litri benzina PHEV "
        "× fattore benzina. L'energia non servita in sede e' attribuita alla ricarica pubblica (scelta conservativa).")
    d.tab("Risultato ex-ante (base annua)", ["Grandezza", "tCO2e/anno"], [
        ["Baseline (BE)", _t(res["baseline_tco2e"], 3)], ["Progetto (PE)", _t(res["progetto_tco2e"], 3)],
        ["Leakage (LE)", _t(res["leakage_tco2e"], 3)], ["Riduzione lorda", _t(res["riduzione_lorda_tco2e"], 3)],
        ["Riduzione netta", _t(res["riduzione_netta_tco2e_anno"], 3)],
    ], allinea="lr", larghezze=[4, 2], totale=True)
    _tab_fattori(d, res["fattori_usati"])
    d.p(f"Gas del fattore elettrico: {res['elettricita_gas'].upper()}. Quota biogenica del carburante di baseline: "
        + ", ".join(f"{k} {_t(v, 1)}% ({res['quota_biocarburante_fonte'][k]})" for k, v in res["quota_biocarburante_usata_pct"].items()) + ".")

    d.cap("monitoraggio", "Piano di monitoraggio")
    d.tab("Parametri monitorati", ["Parametro", "Unità", "Fonte dati", "Frequenza", "Controlli QA/QC"], [
        ["kWh deposito", "kWh", "contatore MID o export sessioni CPMS (OCPP)", "mensile", "sessioni duplicate, negative o anomale scartate"],
        ["kWh ricarica domestica", "kWh", "wallbox con misura, contatore MID o rimborsi", "mensile", "coerenza kWh/km"],
        ["kWh ricarica pubblica", "kWh", "fatture dei CPO", "mensile", "coerenza kWh/km"],
        ["km per gruppo", "km", "telematica o odometro", "mensile", "gruppi mancanti o sconosciuti"],
        ["Litri benzina PHEV", "L", "fuel card", "mensile", "–"],
        ["km/L storici di baseline", "km/L", "export fuel card dei 12 mesi prima del progetto", "una tantum",
         "litri negativi, km/L fuori 5–30, buchi > 45 giorni, targhe non assegnate"],
    ], allinea="lllll", larghezze=[2, 0.8, 3, 1, 3])

    d.cap("qualita", "Gestione della qualità dei dati e conservazione dei registri")
    d.elenco([
        "Ogni periodo di monitoraggio indica la fonte di ogni grandezza; i controlli automatici segnalano periodi "
        "sovrapposti o con buchi, consumi fuori 0,10–0,60 kWh/km, gruppi mancanti e fonti non indicate.",
        "Il pacchetto evidenze contiene input, ipotesi, fattori con fonte, risultato passo-passo e hash SHA-256 di input "
        "e risultato: lo stesso input produce sempre lo stesso risultato.",
        f"Il proponente conserva i registri (export CPMS, letture dei contatori, fatture, dati telematici, fuel card, "
        f"pacchetti evidenze) per almeno {ANNI_CONSERVAZIONE} anni dopo la fine dell'ultimo periodo di quantificazione.",
        "Ogni modifica di metodologia o fattori incrementa la versione ed e' registrata nel registro delle modifiche.",
    ])
    d.p("Qualità dei dati della stima: " + res["qualita_dati"] + (
        " (" + "; ".join(res["qualita_dati_motivi"]) + ")." if res["qualita_dati_motivi"] else "."))
    for a in res["avvertenze"]:
        d.nota("Avvertenza: " + a)

    d.cap("incertezza", "Incertezza")
    _sez_incertezza(d, res["incertezza"])

    d.cap("versioni", "Versione della metodologia e dei fattori")
    d.tab("Tracciabilità", ["Voce", "Valore"], [
        ["Metodologia", f"versione {carbon.METODOLOGIA_VERSIONE}"], ["Libreria fattori", res["versione_fattori"]],
        ["Versione del tool", tool_version], ["Hash SHA-256 dell'input", ev["hash_input_sha256"]],
        ["Hash SHA-256 del risultato", ev["hash_risultato_sha256"]],
    ], allinea="ll", larghezze=[2.2, 5.5])
    d.p(carbon.DICITURA_METODOLOGIA + ".")
    d.risolvi_riferimenti()
    return _accenti(d)


def relazione_asseverata(req, tool_version: str) -> Doc:
    from app import engine

    ep = req.ex_post
    res = engine.run_carbon_ex_post(ep)
    payload = ep.model_dump(mode="json")
    ev = build_evidence_pack(payload, res, tool_version)
    tot = res["totale"]
    tec = req.tecnico
    prop = ep.proponente.model_dump() if ep.proponente is not None else {}
    pg = req.progetto
    cliente = prop.get("ragione_sociale") or "Proponente"
    periodo = f"dal {tot['periodo_da']} al {tot['periodo_a']}"
    d = Doc(_meta("Relazione tecnica asseverata", cliente,
                  f"{pg.titolo}. Riduzione delle emissioni GHG misurata {periodo}.", pg,
                  carbon.DICITURA_ASSEVERAZIONE + ". Calcolo predisposto con il tool Y35 di EV Field Service Srl."))
    d.meta["preparato_da"] = f"Tecnico asseverante: {tec.nome}, Ordine degli Ingegneri di {tec.ordine_ingegneri_di} n. {tec.numero_iscrizione}"

    d.cap("tecnico", "Tecnico asseverante")
    d.tab("Dati del tecnico", ["Voce", "Valore"], [
        ["Nome e cognome", tec.nome], ["Ordine degli Ingegneri di", tec.ordine_ingegneri_di],
        ["Numero di iscrizione", tec.numero_iscrizione],
        ["Polizza RC professionale", f"{tec.polizza_rc_compagnia}, n. {tec.polizza_rc_numero}"],
        ["Ruolo del tecnico rispetto al progetto", tec.ruolo_rispetto_al_progetto],
    ], allinea="ll", larghezze=[2.6, 5])
    d.p("Il tecnico dichiara il proprio ruolo rispetto al progetto come sopra indicato.")

    d.cap("perimetro", "Oggetto, perimetro e periodo")
    d.p(pg.descrizione or "Riduzione delle emissioni GHG ottenuta sostituendo veicoli a combustione della flotta "
        "aziendale con veicoli elettrici o ibridi plug-in, a parità di km percorsi.")
    _sez_proponente(d, prop)
    d.tab("Gruppi flotta nel perimetro", ["Gruppo", "Veicoli", "km nel periodo", "km/L baseline", "Fonte km/L"],
          [[g["gruppo"], str(g["n_veicoli"]), _t(g["km_periodo"], 0), _t(g["baseline_km_l"], 2),
            _NOMI_FONTI.get(g["fonte_km_l"], g["fonte_km_l"])] for g in tot["per_gruppo"]],
          allinea="lrrrl", larghezze=[2.2, 1, 1.5, 1.3, 2.5])
    d.p(f"Periodo di quantificazione: {periodo} ({_t(tot['giorni_periodo'], 0)} giorni coperti da {len(res['periodi'])} periodi).")
    _tab_confine(d, tot["confine"])
    _sez_doppio(d, tot)

    d.cap("fonti", "Fonti dati")
    d.tab("Fonti dati per periodo", ["Periodo", "km", "kWh deposito", "kWh domestica", "kWh pubblica", "Note"],
          [[f"{p['periodo_da']} – {p['periodo_a']}", _NOMI_FONTI.get(p["fonti_dati"]["km"]),
            _NOMI_FONTI.get(p["fonti_dati"]["kwh_deposito"]), _NOMI_FONTI.get(p["fonti_dati"]["kwh_domestica"]),
            _NOMI_FONTI.get(p["fonti_dati"]["kwh_pubblica"]), p.get("fonte_dati") or "–"] for p in res["periodi"]],
          allinea="llllll", larghezze=[2, 1.3, 1.6, 1.6, 1.4, 1.5])
    bs = res.get("baseline_storica") or {}
    if bs:
        d.tab("Baseline storica da fuel card", ["Gruppo", "km/L", "Rifornimenti", "Periodo coperto"],
              [[k, _t(v.get("km_l"), 2), str(v.get("n_rifornimenti", "")), f"{v.get('periodo_da', '')} – {v.get('periodo_a', '')}"]
               for k, v in bs.items()], allinea="lrrl", larghezze=[2, 1, 1, 3])
    _tab_fattori(d, tot["fattori_usati"])

    d.cap("risultati", "Risultati")
    righe = [[f"{p['periodo_da']} – {p['periodo_a']}", _t(p["baseline_tco2e"], 3), _t(p["progetto_tco2e"], 3),
              _t(p["riduzione_lorda_tco2e"], 3), _t(p["riduzione_netta_tco2e"], 3)] for p in res["periodi"]]
    righe.append(["Totale", _t(tot["baseline_tco2e"], 3), _t(tot["progetto_tco2e"], 3),
                  _t(tot["riduzione_lorda_tco2e"], 3), _t(tot["riduzione_netta_tco2e"], 3)])
    d.tab("Emissioni e riduzione per periodo (tCO2e)", ["Periodo", "Baseline", "Progetto", "Riduzione lorda", "Riduzione netta"],
          righe, allinea="lrrrr", larghezze=[2.4, 1.2, 1.2, 1.4, 1.4], totale=True)
    d.chiave(f"Messaggio chiave. Riduzione netta {periodo}: {_t(tot['riduzione_netta_tco2e'], 2)} tCO2e "
             f"(su base annua {_t(tot['riduzione_netta_tco2e_anno'], 1)} tCO2e/anno), dopo uno sconto di incertezza del "
             f"{_t(tot['incertezza']['sconto_applicato_pct'], 1)}%.")
    d.sez("Baseline e alternative")
    _sez_alternative(d, tot)

    d.cap("incertezza", "Incertezza")
    _sez_incertezza(d, tot["incertezza"])

    d.cap("qualita", "Qualità dei dati")
    d.p("Esito: " + tot["qualita_dati"] + (" (" + "; ".join(tot["qualita_dati_motivi"]) + ")." if tot["qualita_dati_motivi"] else "."))
    cq = res.get("controlli_qualita") or []
    if cq:
        d.tab("Controlli QA/QC sui periodi", ["Livello", "Periodo", "Messaggio"],
              [[c["livello"], c["periodo"], c["messaggio"]] for c in cq], allinea="lll", larghezze=[1, 2, 5])
    else:
        d.p("Nessuna anomalia dai controlli automatici sui periodi.")
    for a in tot["avvertenze"]:
        d.nota("Avvertenza: " + a)

    d.cap("tracciabilita", "Tracciabilità")
    d.tab("Versioni e hash del pacchetto evidenze", ["Voce", "Valore"], [
        ["Metodologia", f"versione {carbon.METODOLOGIA_VERSIONE}"], ["Libreria fattori", tot["versione_fattori"]],
        ["Versione del tool", tool_version], ["Hash SHA-256 dell'input", ev["hash_input_sha256"]],
        ["Hash SHA-256 del risultato", ev["hash_risultato_sha256"]],
    ], allinea="ll", larghezze=[2.2, 5.5])
    d.p("Il pacchetto evidenze (POST /api/v1/carbon/evidence-pack con lo stesso input) riproduce gli hash sopra indicati.")

    d.cap("asseverazione", "Asseverazione")
    d.p(f"Il sottoscritto {tec.nome}, iscritto all'Ordine degli Ingegneri di {tec.ordine_ingegneri_di} al n. "
        f"{tec.numero_iscrizione}, coperto da polizza di responsabilità civile professionale {tec.polizza_rc_compagnia} "
        f"n. {tec.polizza_rc_numero}, in qualità di {tec.ruolo_rispetto_al_progetto}, esaminati i dati, le fonti e il "
        f"calcolo sopra riportati, assevera la riduzione netta di {_t(tot['riduzione_netta_tco2e'], 2)} tCO2e {periodo} "
        f"per il proponente {cliente}.")
    d.chiave("Messaggio chiave. " + carbon.DICITURA_ASSEVERAZIONE + ".")
    d.sez("Firma e timbro")
    vuoto = "\u00a0"
    for riga in ("Luogo e data: ________________________________________", vuoto, vuoto,
                 "Firma del tecnico: ____________________________________", vuoto, vuoto,
                 "Timbro professionale:", vuoto, vuoto, vuoto, vuoto, vuoto):
        d.p(riga)
    d.risolvi_riferimenti()
    return _accenti(d)

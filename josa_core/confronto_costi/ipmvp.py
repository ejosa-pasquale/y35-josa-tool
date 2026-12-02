"""Misura e verifica del risparmio secondo il protocollo IPMVP, opzione B
(isolamento dell'intervento, misura di tutti i parametri chiave).

Flusso:
1. piano_mv: piano di misura e verifica generato dai dati del contratto.
2. base_di_partenza: l/100 km ed EUR/km dai 12 mesi di partenza (fuel card + km),
   restituita come file firmato (SHA-256 + firma HMAC del server). Il file si allega
   al contratto: qualunque modifica di un numero fa fallire la verifica.
3. verifica_risparmio: periodo di misura (kWh da contatori MID / export sessioni del
   gestore delle colonnine, km da telematica o caricati), aggiustamenti di routine e
   straordinari, risparmio verificato ed eventuale success fee.

Risparmio verificato = costo di partenza riportato alle condizioni del periodo di misura
                       + aggiustamenti straordinari - costo misurato.
Aggiustamento di routine: costo di partenza = l/100 km di partenza x km del periodo di
misura x prezzo netto del gasolio di partenza x (indice del periodo / indice di partenza),
con l'indice pubblico scelto nel contratto (es. media mensile MIMIT del gasolio self).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import date, datetime, timezone
from typing import Optional

from .calcolo import CANALI, DICITURA_IPMVP, _prezzo, costo_netto, eur, num

VERSIONE_METODO = "Y35-IPMVP-B-1.0"
TIPO_BASE = "y35.ipmvp.base_di_partenza"


# ----------------------------------------------------------------------------- utilita'
def _d(x):
    if hasattr(x, "model_dump"):
        return x.model_dump(mode="json")
    return x


def _data(v) -> date:
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _mesi(da: date, a: date) -> float:
    return ((a - da).days + 1) / 30.4375


def _canonico(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _sha256(obj) -> str:
    return hashlib.sha256(_canonico(obj).encode("utf-8")).hexdigest()


def _chiave_firma() -> Optional[str]:
    """Chiave della firma: IPMVP_FIRMA_SECRET, altrimenti ACCESS_TOKEN_SECRET. Mai nel codice."""
    return os.environ.get("IPMVP_FIRMA_SECRET") or os.environ.get("ACCESS_TOKEN_SECRET") or None


def _firma(digest: str) -> Optional[str]:
    k = _chiave_firma()
    if not k:
        return None
    return hmac.new(k.encode(), digest.encode(), hashlib.sha256).hexdigest()


def _iva(fisc) -> dict:
    fisc = dict(_d(fisc) or {})
    fisc.setdefault("iva_pct", 22.0)
    fisc.setdefault("detraibile_carburante_pct", 100.0)
    fisc.setdefault("detraibile_energia_pct", 100.0)
    return fisc


# ----------------------------------------------------------------------------- 1. piano M&V
def piano_mv(dati: dict) -> dict:
    """Piano di misura e verifica (IPMVP opzione B) dai dati del contratto."""
    dati = dict(_d(dati) or {})
    veicoli = [_d(v) for v in dati.get("veicoli") or []]
    colonnine = [_d(c) for c in dati.get("colonnine") or []]
    pb = _d(dati.get("periodo_base")) or {}
    pm = _d(dati.get("periodo_misura")) or {}
    indice = _d(dati.get("indice_prezzo")) or {}
    resp = _d(dati.get("responsabili")) or {}
    avvertenze = []
    if pb.get("da") and pb.get("a"):
        m = _mesi(_data(pb["da"]), _data(pb["a"]))
        if abs(m - 12.0) > 0.5:
            avvertenze.append(f"Il periodo di partenza copre {num(m, 1)} mesi: il protocollo concordato ne prevede 12.")
    if pb.get("a") and pm.get("da") and _data(pm["da"]) <= _data(pb["a"]):
        avvertenze.append("Il periodo di misura deve iniziare dopo la fine del periodo di partenza.")
    if not veicoli:
        avvertenze.append("Elencare i veicoli inclusi nel confine (targa o identificativo).")
    if not colonnine:
        avvertenze.append("Elencare le colonnine incluse nel confine e i relativi contatori MID.")
    if not indice.get("nome"):
        avvertenze.append("Scegliere nel contratto l'indice pubblico del prezzo del gasolio (es. media mensile MIMIT self).")

    return {
        "titolo": "Piano di misura e verifica del risparmio – IPMVP opzione B",
        "dicitura": DICITURA_IPMVP,
        "versione_metodo": VERSIONE_METODO,
        "cliente": dati.get("cliente") or "",
        "sito": dati.get("sito") or "",
        "opzione": {
            "codice": "B",
            "descrizione": "Isolamento dell'intervento: si misurano tutti i parametri che determinano il costo "
                           "energetico dei veicoli inclusi (litri e km nel periodo di partenza, kWh e km nel periodo di misura).",
        },
        "confine": {
            "descrizione": "Veicoli elencati e loro approvvigionamento energetico (carburante nel periodo di partenza, "
                           "energia di ricarica per canale nel periodo di misura). Esclusi canoni, assicurazioni, pedaggi.",
            "veicoli": veicoli,
            "colonnine": colonnine,
        },
        "periodo_base": {"da": pb.get("da"), "a": pb.get("a"), "durata_mesi": 12,
                         "dati": "Fuel card (litri ed euro per rifornimento) e km da telematica o odometro per ogni veicolo."},
        "periodo_misura": {"da": pm.get("da"), "a": pm.get("a"),
                           "frequenza_report": dati.get("frequenza_report") or "trimestrale"},
        "variabili_indipendenti": [
            {"nome": "km percorsi", "fonte": "telematica di bordo o dati caricati (odometro)", "uso": "normalizzazione a parità di km"},
            {"nome": "prezzo del gasolio", "fonte": indice.get("fonte") or indice.get("nome") or "indice pubblico scelto nel contratto",
             "uso": "costo di partenza riportato ai prezzi del periodo di misura"},
        ],
        "fattori_statici": [
            "Composizione della flotta (veicoli inclusi nel confine)",
            "Uso dei veicoli (tipo di missioni, turni)",
            "Regime IVA e quota detraibile del cliente",
        ],
        "fonti_dati": [
            {"grandezza": "litri ed euro di gasolio (partenza)", "fonte": "export fuel card"},
            {"grandezza": "km per veicolo", "fonte": "telematica o letture odometro caricate"},
            {"grandezza": "kWh ricarica in azienda", "fonte": "contatori MID delle colonnine e export sessioni del gestore delle colonnine (CSV)"},
            {"grandezza": "kWh ricarica a casa", "fonte": "wallbox con contatore MID o rimborsi documentati"},
            {"grandezza": "kWh ed euro ricarica pubblica AC/DC", "fonte": "fatture o export dell'app/carta di ricarica"},
            {"grandezza": "prezzo indice del gasolio", "fonte": indice.get("fonte") or "indice pubblico scelto nel contratto"},
        ],
        "formule": [
            "l/100 km di partenza = litri / km x 100 (per veicolo); EUR/km di partenza = spesa netta / km",
            "Costo di partenza riportato = l/100 km di partenza / 100 x km del periodo di misura x prezzo netto di partenza "
            "x (indice del periodo di misura / indice del periodo di partenza)",
            "Costo misurato = somma per canale di kWh x prezzo netto (o spesa netta fatturata)",
            "Risparmio verificato = costo di partenza riportato + aggiustamenti straordinari - costo misurato",
            "Success fee (se prevista) = percentuale x risparmio verificato positivo, entro il tetto massimo",
        ],
        "aggiustamenti": {
            "routine": "Normalizzazione a parità di km e prezzi indicizzati all'indice pubblico scelto nel contratto.",
            "straordinari": "Veicoli aggiunti o tolti e altre variazioni dei fattori statici: registrati con data, "
                            "importo e motivazione; i veicoli aggiunti usano i l/100 km medi della flotta di partenza.",
        },
        "responsabilita": {
            "cliente": resp.get("cliente") or "Fornisce export fuel card, km per veicolo e fatture di ricarica pubblica.",
            "y35": resp.get("y35") or "Calcola base di partenza, aggiustamenti e risparmio; redige il report.",
            "gestore_colonnine": resp.get("gestore_colonnine") or "Fornisce l'export delle sessioni e le letture dei contatori MID.",
            "verificatore": resp.get("verificatore") or "Facoltativo: parte terza indipendente che riesamina il report.",
        },
        "base_di_partenza": "Salvata come file firmato (impronta SHA-256 e firma del server) da allegare al contratto; "
                            "non modificabile senza che la verifica lo rilevi.",
        "avvertenze": avvertenze,
    }


# ----------------------------------------------------------------------------- 2. base di partenza
def base_di_partenza(dati: dict) -> dict:
    """Calcola e firma la base di partenza (periodo di 12 mesi, fuel card + km)."""
    dati = dict(_d(dati) or {})
    per = _d(dati.get("periodo")) or {}
    if not per.get("da") or not per.get("a"):
        raise ValueError("Periodo di partenza: indicare data di inizio e di fine.")
    da, a = _data(per["da"]), _data(per["a"])
    if a <= da:
        raise ValueError("Periodo di partenza: la data di fine deve seguire quella di inizio.")
    fisc = _iva(dati.get("fiscale"))
    spesa_ivata = bool(dati.get("spesa_iva_inclusa", True))
    veicoli_in = [_d(v) for v in dati.get("veicoli") or []]
    if not veicoli_in:
        raise ValueError("Base di partenza: inserire almeno un veicolo con km, litri e spesa.")
    avvertenze = []
    mesi = _mesi(da, a)
    if abs(mesi - 12.0) > 0.5:
        avvertenze.append(f"Il periodo di partenza copre {num(mesi, 1)} mesi invece di 12.")

    veicoli, km_t, l_t, s_t, mn_t, mn_km = [], 0.0, 0.0, 0.0, 0.0, 0.0
    visti = set()
    for v in veicoli_in:
        vid = str(v.get("id") or "").strip()
        if not vid:
            raise ValueError("Ogni veicolo della base deve avere un identificativo (targa).")
        if vid in visti:
            raise ValueError(f"Veicolo '{vid}' ripetuto nella base di partenza.")
        visti.add(vid)
        km, litri, spesa = float(v.get("km") or 0), float(v.get("litri") or 0), float(v.get("spesa_eur") or 0)
        if km <= 0 or litri <= 0 or spesa <= 0:
            raise ValueError(f"Veicolo '{vid}': km, litri e spesa devono essere maggiori di zero.")
        spesa_netta = costo_netto(spesa, spesa_ivata, fisc["iva_pct"], fisc["detraibile_carburante_pct"])
        l100 = litri / km * 100.0
        if not 2.0 <= l100 <= 20.0:
            avvertenze.append(f"Veicolo '{vid}': consumo {num(l100, 2)} l/100 km fuori dall'intervallo plausibile 2-20: verificare km e litri.")
        mn = v.get("manutenzione_eur")
        voce = {"id": vid, "gruppo": v.get("gruppo") or "", "km": km, "litri": litri, "spesa_eur": spesa,
                "spesa_netta_eur": spesa_netta, "l100km": l100, "prezzo_medio_netto_eur_l": spesa_netta / litri,
                "eur_km": spesa_netta / km}
        if mn is not None:
            voce["manutenzione_eur"] = float(mn)
            voce["manutenzione_eur_km"] = float(mn) / km
            mn_t += float(mn)
            mn_km += km
        veicoli.append(voce)
        km_t += km
        l_t += litri
        s_t += spesa_netta

    indice = _d(dati.get("indice_prezzo")) or {}
    ind_val = indice.get("valore_medio_periodo")
    if ind_val is None:
        avvertenze.append("Indice pubblico del gasolio non indicato: la normalizzazione dei prezzi userà il valore "
                          "assoluto dell'indice nel periodo di misura al posto del rapporto con la partenza.")
    contenuto = {
        "tipo": TIPO_BASE,
        "versione_metodo": VERSIONE_METODO,
        "cliente": dati.get("cliente") or "",
        "contratto": dati.get("contratto") or "",
        "periodo": {"da": da.isoformat(), "a": a.isoformat(), "mesi": round(mesi, 2)},
        "fiscale": fisc,
        "spesa_iva_inclusa": spesa_ivata,
        "veicoli": veicoli,
        "totali": {
            "veicoli": len(veicoli), "km": km_t, "litri": l_t, "spesa_netta_eur": s_t,
            "l100km": l_t / km_t * 100.0, "eur_km": s_t / km_t, "prezzo_medio_netto_eur_l": s_t / l_t,
            "manutenzione_eur_km": (mn_t / mn_km) if mn_km > 0 else None,
        },
        "indice_prezzo": {
            "nome": indice.get("nome") or "", "fonte": indice.get("fonte") or "", "url": indice.get("url") or "",
            "valore_medio_periodo": float(ind_val) if ind_val is not None else None,
            "iva_inclusa": bool(indice.get("iva_inclusa", True)),
        },
        "fonti_dati": dati.get("fonti_dati") or "Export fuel card e km da telematica/odometro",
        "note": dati.get("note") or "",
    }
    digest = _sha256(contenuto)
    firma = _firma(digest)
    if firma is None:
        avvertenze.append("Firma del server non disponibile (manca IPMVP_FIRMA_SECRET o ACCESS_TOKEN_SECRET): "
                          "il file ha solo l'impronta SHA-256.")
    return {
        "base": {
            "contenuto": contenuto,
            "sha256": digest,
            "firma_hmac_sha256": firma,
            "bloccata_il": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        "riepilogo": {
            "l100km": contenuto["totali"]["l100km"], "eur_km": contenuto["totali"]["eur_km"],
            "eur_100km": contenuto["totali"]["eur_km"] * 100.0, "km": km_t, "veicoli": len(veicoli),
            "testo": f"Base bloccata: {num(contenuto['totali']['l100km'], 2)} l/100 km, "
                     f"{eur(contenuto['totali']['eur_km'] * 100.0)} ogni 100 km su {num(km_t, 0)} km.",
        },
        "avvertenze": avvertenze,
    }


def controlla_base(base: dict) -> dict:
    """Verifica impronta e firma di una base di partenza. Solleva ValueError se alterata."""
    base = _d(base) or {}
    contenuto = base.get("contenuto")
    if not isinstance(contenuto, dict) or contenuto.get("tipo") != TIPO_BASE:
        raise ValueError("Il file non è una base di partenza Y35.")
    digest = _sha256(contenuto)
    if digest != base.get("sha256"):
        raise ValueError("Base di partenza alterata: l'impronta SHA-256 non corrisponde al contenuto.")
    firma = base.get("firma_hmac_sha256")
    esito = {"impronta": "valida", "firma": "assente"}
    if firma:
        attesa = _firma(digest)
        if attesa is None:
            esito["firma"] = "non verificabile su questo server (chiave non configurata)"
        elif not hmac.compare_digest(attesa, firma):
            raise ValueError("Base di partenza non riconosciuta: la firma non corrisponde (file modificato o firmato da un altro server).")
        else:
            esito["firma"] = "valida"
    return esito


# ----------------------------------------------------------------------------- 3. verifica
def verifica_risparmio(base: dict, misura: dict) -> dict:
    """Risparmio verificato del periodo di misura rispetto alla base firmata."""
    base = _d(base)
    esito_base = controlla_base(base)
    b = base["contenuto"]
    m = dict(_d(misura) or {})
    fisc = b["fiscale"]
    per = _d(m.get("periodo")) or {}
    if not per.get("da") or not per.get("a"):
        raise ValueError("Periodo di misura: indicare data di inizio e di fine.")
    da, a = _data(per["da"]), _data(per["a"])
    if a < da:
        raise ValueError("Periodo di misura: la data di fine precede quella di inizio.")
    if da <= _data(b["periodo"]["a"]):
        raise ValueError("Il periodo di misura deve iniziare dopo la fine del periodo di partenza.")
    avvertenze = []

    # -- prezzo del gasolio riportato al periodo di misura (aggiustamento di routine)
    ind = _d(m.get("indice_prezzo_periodo")) or {}
    if ind.get("valore") is None:
        raise ValueError("Indicare il valore dell'indice pubblico del gasolio nel periodo di misura (es. media MIMIT).")
    ind_b = b["indice_prezzo"]
    p_base = b["totali"]["prezzo_medio_netto_eur_l"]
    if ind_b.get("valore_medio_periodo"):
        fattore = float(ind["valore"]) / float(ind_b["valore_medio_periodo"])
        prezzo_riportato = p_base * fattore
        metodo_prezzo = "rapporto tra indice del periodo di misura e indice del periodo di partenza"
    else:
        fattore = None
        prezzo_riportato = costo_netto(float(ind["valore"]), bool(ind.get("iva_inclusa", True)),
                                       fisc["iva_pct"], fisc["detraibile_carburante_pct"])
        metodo_prezzo = "valore assoluto dell'indice nel periodo di misura (indice di partenza non indicato)"

    # -- km del periodo e costo di partenza riportato, veicolo per veicolo
    base_v = {v["id"]: v for v in b["veicoli"]}
    l100_medio = b["totali"]["l100km"]
    mn_base = b["totali"].get("manutenzione_eur_km")
    righe, nuovi, km_tot, costo_rip = [], [], 0.0, 0.0
    for v in [_d(x) for x in m.get("veicoli") or []]:
        vid = str(v.get("id") or "").strip()
        km = float(v.get("km") or 0)
        if not vid or km < 0:
            raise ValueError("Ogni veicolo del periodo di misura deve avere identificativo e km non negativi.")
        if vid in base_v:
            l100 = base_v[vid]["l100km"]
        else:
            l100 = l100_medio
            nuovi.append(vid)
        c = l100 / 100.0 * km * prezzo_riportato
        righe.append({"id": vid, "km": km, "l100km_partenza": l100, "nuovo": vid not in base_v, "costo_partenza_riportato_eur": c})
        km_tot += km
        costo_rip += c
    if km_tot <= 0:
        raise ValueError("Nessun km nel periodo di misura.")
    tolti = sorted(set(base_v) - {r["id"] for r in righe})

    # -- aggiustamenti straordinari
    straord = []
    if nuovi:
        mot = (m.get("motivazione_veicoli_aggiunti") or "").strip()
        if not mot:
            raise ValueError(f"Veicoli aggiunti rispetto alla partenza ({', '.join(nuovi)}): indicare la motivazione "
                             "dell'aggiustamento straordinario.")
        straord.append({"tipo": "veicoli aggiunti", "veicoli": nuovi, "motivazione": mot, "importo_eur": 0.0,
                        "descrizione": f"Inclusi con i l/100 km medi della flotta di partenza ({num(l100_medio, 2)} l/100 km)."})
    if tolti:
        mot = (m.get("motivazione_veicoli_tolti") or "").strip()
        if not mot:
            raise ValueError(f"Veicoli della partenza assenti nel periodo di misura ({', '.join(tolti)}): indicare la motivazione.")
        straord.append({"tipo": "veicoli tolti", "veicoli": tolti, "motivazione": mot, "importo_eur": 0.0,
                        "descrizione": "Esclusi dal confine per il periodo di misura (nessun km)."})
    imp_straord = 0.0
    for s in [_d(x) for x in m.get("aggiustamenti_straordinari") or []]:
        if not (s.get("motivazione") or "").strip():
            raise ValueError(f"Aggiustamento straordinario '{s.get('descrizione') or ''}': la motivazione è obbligatoria.")
        imp = float(s.get("importo_eur") or 0.0)
        imp_straord += imp
        straord.append({"tipo": "manuale", "descrizione": s.get("descrizione") or "", "motivazione": s["motivazione"],
                        "importo_eur": imp, "data": s.get("data") or ""})

    # -- costo misurato per canale
    en = _d(m.get("energia")) or {}
    canali, costo_mis, kwh_tot = [], 0.0, 0.0
    for c, nome in CANALI.items():
        e = _d(en.get(c)) or {}
        kwh = float(e.get("kwh") or 0.0)
        if kwh <= 0 and not e.get("spesa_eur"):
            continue
        if e.get("spesa_eur") is not None:
            costo = costo_netto(float(e["spesa_eur"]), bool(e.get("spesa_iva_inclusa", True)),
                                fisc["iva_pct"], fisc["detraibile_energia_pct"])
            base_costo = "spesa fatturata"
        else:
            p = _prezzo(e.get("prezzo"))
            if p is None:
                raise ValueError(f"{nome}: {num(kwh, 1)} kWh senza prezzo né spesa: canale non calcolabile.")
            costo = kwh * costo_netto(p["valore"], p["iva_inclusa"], fisc["iva_pct"], fisc["detraibile_energia_pct"])
            base_costo = f"kWh x prezzo ({p['fonte']}{', ' + p['data'] if p['data'] else ''})"
        canali.append({"canale": c, "nome": nome, "kwh": kwh, "costo_netto_eur": costo, "base_costo": base_costo,
                       "fonte_dati": e.get("fonte") or ""})
        costo_mis += costo
        kwh_tot += kwh
    if not canali:
        raise ValueError("Periodo di misura: nessuna energia di ricarica inserita.")
    r_kwh_km = kwh_tot / km_tot
    if not 0.10 <= r_kwh_km <= 0.60:
        avvertenze.append(f"Consumo medio misurato {num(r_kwh_km, 3)} kWh/km fuori dall'intervallo plausibile 0,10-0,60: verificare km e kWh.")

    # -- manutenzione (solo se presente sia in partenza sia nel periodo)
    mn_mis = m.get("manutenzione_eur")
    manut = None
    if mn_base is not None and mn_mis is not None:
        manut = {"partenza_riportata_eur": mn_base * km_tot, "misurata_eur": float(mn_mis)}
        costo_rip += manut["partenza_riportata_eur"]
        costo_mis += manut["misurata_eur"]
    elif mn_base is not None or mn_mis is not None:
        avvertenze.append("Manutenzione presente solo in uno dei due periodi: non considerata.")

    risparmio = costo_rip + imp_straord - costo_mis

    # -- success fee
    sf = _d(m.get("success_fee")) or {}
    fee = None
    if sf.get("percentuale_pct") is not None:
        pct = float(sf["percentuale_pct"])
        if not 0 <= pct <= 100:
            raise ValueError("Success fee: la percentuale deve essere tra 0 e 100.")
        lorda = max(0.0, risparmio) * pct / 100.0
        tetto = sf.get("tetto_eur")
        netta = min(lorda, float(tetto)) if tetto is not None else lorda
        fee = {"percentuale_pct": pct, "tetto_eur": float(tetto) if tetto is not None else None,
               "importo_eur": netta, "tetto_applicato": tetto is not None and lorda > float(tetto),
               "nota": "Calcolata solo su risparmio verificato positivo."}

    giorni = (a - da).days + 1
    return {
        "dicitura": DICITURA_IPMVP,
        "versione_metodo": VERSIONE_METODO,
        "controllo_base": esito_base,
        "base_sha256": base["sha256"],
        "periodo": {"da": da.isoformat(), "a": a.isoformat(), "giorni": giorni},
        "km": km_tot,
        "kwh": kwh_tot,
        "kwh_km": r_kwh_km,
        "prezzo_gasolio": {"partenza_netto_eur_l": p_base, "riportato_netto_eur_l": prezzo_riportato,
                           "fattore_indice": fattore, "metodo": metodo_prezzo, "indice": ind},
        "veicoli": righe,
        "costo_partenza_riportato_eur": costo_rip,
        "aggiustamenti_straordinari": straord,
        "aggiustamenti_straordinari_eur": imp_straord,
        "costo_misurato_eur": costo_mis,
        "canali": canali,
        "manutenzione": manut,
        "risparmio_verificato_eur": risparmio,
        "risparmio_pct": risparmio / (costo_rip + imp_straord) * 100.0 if (costo_rip + imp_straord) > 0 else None,
        "success_fee": fee,
        "avvertenze": avvertenze,
        "testo": f"Nel periodo {da.strftime('%d/%m/%Y')}–{a.strftime('%d/%m/%Y')} il {DICITURA_IPMVP} è "
                 f"{eur(risparmio)} su {num(km_tot, 0)} km.",
    }

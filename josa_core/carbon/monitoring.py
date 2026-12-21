"""Ex-post: quantificazione da dati misurati e import delle sessioni di ricarica.

Il piano di monitoraggio prevede per ogni periodo:
- kWh per fonte (deposito da contatore o CPMS, domestica da wallbox o rimborsi,
  pubblica da fatture/app dei CPO);
- km per gruppo (telematica o odometri);
- litri di benzina dei PHEV (fuel card).
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from typing import Optional

from .factors import load_default_library
from .quantify import (QUALITA_NON_IDONEA, CarbonAssumptions, EnergyActivity, GroupActivity, _as_date,
                       quantify)
from .uncertainty import fonte_da_testo

# Fonti dati ammesse per ogni grandezza monitorata (chiavi della sezione 'incertezze.fonti_dati').
FONTI_AMMESSE = {
    "km": ("telematica", "odometro", "odometro_foto"),
    "kwh_deposito": ("contatore_mid", "export_cpms"),
    "kwh_domestica": ("contatore_mid", "wallbox_con_misura", "rimborsi_casa_stimati", "ricevute_conducente"),
    "kwh_pubblica": ("fatture_cpo", "export_cpms", "ricevute_conducente"),
    "litri_phev": ("fuel_card",),
}
FONTI_DEFAULT = {"km": "odometro", "kwh_deposito": "export_cpms", "kwh_domestica": "rimborsi_casa_stimati",
                 "kwh_pubblica": "fatture_cpo", "litri_phev": "fuel_card"}
AVVISO_PARAMETRO = ("Baseline da parametro (km/L dichiarato) per i gruppi: {g}. Per la verifica serve la baseline "
                    "storica misurata (export fuel card dei 12 mesi prima del progetto, /api/v1/carbon/baseline/import).")


def fonti_periodo(p: dict) -> dict:
    """Fonte dati di ogni grandezza del periodo: campo esplicito (fonte_km, fonte_kwh_deposito, ...)
    oppure riconosciuta dal testo libero 'fonte_dati', altrimenti il default prudente."""
    out = {}
    for k, ammesse in FONTI_AMMESSE.items():
        v = p.get(f"fonte_{k}")
        if v:
            if v not in ammesse:
                raise ValueError(f"fonte_{k} deve essere una di: {', '.join(ammesse)}")
            out[k] = v
        else:
            out[k] = fonte_da_testo(p.get("fonte_dati"), FONTI_DEFAULT[k], ammesse)
    return out

# Intervallo plausibile di consumo flotta (kWh/km) per i controlli di qualita'.
_KWH_KM_MIN, _KWH_KM_MAX = 0.10, 0.60


def quality_checks(periodi: list[dict], gruppi_attesi: list[str]) -> list[dict]:
    """Controlli QA/QC sui dati di monitoraggio. Ogni esito: livello, periodo, messaggio."""
    out = []
    ordinati = sorted(periodi, key=lambda p: p["periodo_da"])
    for i, p in enumerate(ordinati):
        tag = f"{p['periodo_da']}→{p['periodo_a']}"
        if p["periodo_a"] < p["periodo_da"]:
            out.append({"livello": "errore", "periodo": tag, "messaggio": "Data di fine precedente alla data di inizio."})
        km = sum(float(v) for v in p.get("km_per_gruppo", {}).values())
        kwh = float(p.get("kwh_deposito", 0)) + float(p.get("kwh_domestica", 0)) + float(p.get("kwh_pubblica", 0))
        if km <= 0:
            out.append({"livello": "errore", "periodo": tag, "messaggio": "Nessun km registrato nel periodo."})
        elif kwh > 0:
            r = kwh / km
            if not (_KWH_KM_MIN <= r <= _KWH_KM_MAX):
                out.append({"livello": "avviso", "periodo": tag,
                            "messaggio": f"Consumo medio {r:.3f} kWh/km fuori dall'intervallo plausibile "
                                         f"{_KWH_KM_MIN}-{_KWH_KM_MAX}: verificare km o kWh."})
        mancanti = [g for g in gruppi_attesi if g not in p.get("km_per_gruppo", {})]
        if mancanti:
            out.append({"livello": "avviso", "periodo": tag, "messaggio": f"Km mancanti per i gruppi: {', '.join(mancanti)}."})
        sconosciuti = [g for g in p.get("km_per_gruppo", {}) if g not in gruppi_attesi]
        if sconosciuti:
            out.append({"livello": "errore", "periodo": tag, "messaggio": f"Gruppi non presenti nella flotta: {', '.join(sconosciuti)}."})
        if i > 0:
            prev = ordinati[i - 1]
            if p["periodo_da"] <= prev["periodo_a"]:
                out.append({"livello": "errore", "periodo": tag, "messaggio": "Periodo sovrapposto al precedente."})
            elif (p["periodo_da"] - prev["periodo_a"]).days > 1:
                out.append({"livello": "avviso", "periodo": tag, "messaggio": "Buco temporale rispetto al periodo precedente."})
        if not str(p.get("fonte_dati", "")).strip():
            out.append({"livello": "avviso", "periodo": tag, "messaggio": "Fonte dei dati non indicata."})
    return out


def quantify_ex_post(gruppi, diesel_km_l: float, periodi: list[dict], assumptions: CarbonAssumptions,
                     baseline_storica: Optional[dict] = None, proponente: Optional[dict] = None) -> dict:
    """Quantifica ogni periodo monitorato e il totale.

    baseline_storica: {gruppo: {km_l, n_rifornimenti, periodo_da, periodo_a, ...}} dall'import
    fuel card; se presente per un gruppo sostituisce il parametro diesel_km_l / baseline_km_l.
    """
    if not periodi:
        raise ValueError("Serve almeno un periodo di monitoraggio")
    storico = {k: v for k, v in (baseline_storica or {}).items() if v and float(v.get("km_l") or 0) > 0}
    by_name = {}
    for g in gruppi:
        name = g["gruppo"] if isinstance(g, dict) else g.gruppo
        by_name[name] = g

    def _ga(p: dict) -> list[GroupActivity]:
        acts = []
        litri_phev = float(p.get("litri_benzina_phev", 0) or 0)
        km_phev_tot = 0.0
        phev_names = set()
        for name, km in p.get("km_per_gruppo", {}).items():
            g = by_name[name]
            get = (lambda k: g.get(k)) if isinstance(g, dict) else (lambda k: getattr(g, k, None))
            if get("autonomia_elettrica_km") is not None:
                phev_names.add(name)
                km_phev_tot += float(km)
        for name, km in p.get("km_per_gruppo", {}).items():
            g = by_name[name]
            get = (lambda k: g.get(k)) if isinstance(g, dict) else (lambda k: getattr(g, k, None))
            # I litri PHEV misurati sono per periodo: ripartiti sui gruppi PHEV in proporzione ai km
            litri = None
            if name in phev_names:
                litri = litri_phev * (float(km) / km_phev_tot) if km_phev_tot > 0 else 0.0
            sost = get("baseline_sostituto_km_l")
            if name in storico:
                kml, fonte = float(storico[name]["km_l"]), "storico_fuel_card"
            else:
                kml, fonte = float(get("baseline_km_l") or diesel_km_l), "parametro"
            acts.append(GroupActivity(
                gruppo=name, n_veicoli=int(get("n_veicoli") or 0), km=float(km),
                baseline_km_l=kml, fonte_baseline=fonte,
                baseline_combustibile=get("baseline_combustibile"),
                litri_benzina_misurati=litri,
                baseline_sostituto_km_l=float(sost) if sost else None,
                data_fine_contratto=_as_date(get("data_fine_contratto")),
            ))
        return acts

    def _period(p: dict) -> dict:
        giorni = (p["periodo_a"] - p["periodo_da"]).days + 1
        energy = EnergyActivity(
            kwh_deposito=float(p.get("kwh_deposito", 0) or 0),
            kwh_domestica=float(p.get("kwh_domestica", 0) or 0),
            kwh_pubblica=float(p.get("kwh_pubblica", 0) or 0),
        )
        acts = _ga(p)
        res = quantify(acts, energy, assumptions, tipo="ex_post", giorni_periodo=giorni,
                       periodo_da=p["periodo_da"], periodo_a=p["periodo_a"],
                       fonti=p.get("_fonti") or fonti_periodo(p), proponente=proponente)
        param = [g.gruppo for g in acts if g.fonte_baseline == "parametro"]
        if param:
            res["avvertenze"].append(AVVISO_PARAMETRO.format(g=", ".join(param)))
            res["qualita_dati_motivi"].append("baseline da parametro per i gruppi: " + ", ".join(param))
            res["qualita_dati"] = QUALITA_NON_IDONEA
        res["fonti_dati"] = p.get("_fonti") or fonti_periodo(p)
        res["periodo_da"] = p["periodo_da"].isoformat()
        res["periodo_a"] = p["periodo_a"].isoformat()
        res["fonte_dati"] = p.get("fonte_dati", "")
        return res

    risultati = [_period(p) for p in sorted(periodi, key=lambda p: p["periodo_da"])]

    # Totale: un'unica quantificazione sulla somma dei periodi (stessi fattori)
    tot = {
        "periodo_da": min(p["periodo_da"] for p in periodi),
        "periodo_a": max(p["periodo_a"] for p in periodi),
        "kwh_deposito": sum(float(p.get("kwh_deposito", 0) or 0) for p in periodi),
        "kwh_domestica": sum(float(p.get("kwh_domestica", 0) or 0) for p in periodi),
        "kwh_pubblica": sum(float(p.get("kwh_pubblica", 0) or 0) for p in periodi),
        "litri_benzina_phev": sum(float(p.get("litri_benzina_phev", 0) or 0) for p in periodi),
        "km_per_gruppo": {},
        "fonte_dati": "; ".join(sorted({str(p.get("fonte_dati", "")) for p in periodi if p.get("fonte_dati")})),
    }
    for p in periodi:
        for k, v in p.get("km_per_gruppo", {}).items():
            tot["km_per_gruppo"][k] = tot["km_per_gruppo"].get(k, 0.0) + float(v)
    # Fonte del totale: per ogni grandezza la piu' incerta tra i periodi (scelta conservativa)
    tab = load_default_library().with_overrides(assumptions.fattori_override).incertezze().get("fonti_dati", {})
    fonti_tot = {}
    for k in FONTI_AMMESSE:
        cands = [fonti_periodo(p)[k] for p in periodi]
        fonti_tot[k] = max(cands, key=lambda c: float((tab.get(c) or {}).get("valore_pct", 0)))
    tot["_fonti"] = fonti_tot
    totale = _period(tot)
    giorni_coperti = sum((p["periodo_a"] - p["periodo_da"]).days + 1 for p in periodi)
    totale["giorni_periodo"] = float(giorni_coperti)
    return {
        "periodi": risultati,
        "totale": totale,
        "baseline_storica": {k: storico[k] for k in sorted(storico)},
        "controlli_qualita": quality_checks(periodi, list(by_name.keys())),
    }


# ---------------- Import sessioni CPMS (OCPP) ----------------

# Alias di colonna accettati (minuscolo, senza spazi). Coprono l'export transazioni
# tipico dei CPMS basati su OCPP 1.6/2.0.1 e un formato semplice "energia_kwh".
_ALIASES = {
    "start": ["starttimestamp", "start_time", "starttime", "start", "inizio", "data_inizio", "timestampstart"],
    "stop": ["stoptimestamp", "stop_time", "stoptime", "stop", "end", "fine", "data_fine", "timestampstop"],
    "meter_start": ["meterstart", "meter_start", "meterstartwh", "contatore_inizio_wh"],
    "meter_stop": ["meterstop", "meter_stop", "meterstopwh", "contatore_fine_wh"],
    "energy_kwh": ["energy_kwh", "energia_kwh", "kwh", "energy", "energiakwh", "consumedkwh"],
    "energy_wh": ["energy_wh", "energia_wh", "wh", "consumedwh"],
    "charge_point": ["chargeboxid", "charge_point_id", "chargepointid", "colonnina", "evse", "evseid", "stazione"],
    "id_tag": ["idtag", "id_tag", "tag", "vehicle", "veicolo", "vehicle_id", "rfid"],
    "tx_id": ["transactionid", "transaction_id", "tx_id", "id_sessione", "session_id", "id"],
}


def _norm(h: str) -> str:
    return "".join(ch for ch in h.strip().lower() if ch.isalnum() or ch == "_")


def _parse_ts(s: str) -> datetime:
    s = s.strip().replace("Z", "+00:00")
    for fmt in (None, "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.fromisoformat(s) if fmt is None else datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"Data/ora non riconosciuta: '{s}'")


def _num(s: str) -> float:
    s = s.strip()
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    elif "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    return float(s)


def leggi_sessioni_csv(text: str, periodo_da: Optional[date] = None, periodo_a: Optional[date] = None):
    """Sessioni valide di un export CPMS: (sessioni, scartate, righe, colonne).
    Ogni sessione: data, inizio (ISO), kwh, colonnina, id_tag, tx_id."""
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = list(reader)
    if not rows:
        raise ValueError("File vuoto")
    header = [_norm(h) for h in rows[0]]
    col = {}
    for key, names in _ALIASES.items():
        for i, h in enumerate(header):
            if h in names:
                col[key] = i
                break
    if "start" not in col:
        raise ValueError("Colonna di inizio sessione non trovata (es. startTimestamp, inizio)")
    has_energy = "energy_kwh" in col or "energy_wh" in col
    has_meter = "meter_start" in col and "meter_stop" in col
    if not (has_energy or has_meter):
        raise ValueError("Serve una colonna energia (energy_kwh / energy_wh) oppure meterStart e meterStop in Wh")

    sessioni = []
    scartate = []
    visti = set()
    for n, r in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in r):
            continue
        try:
            start = _parse_ts(r[col["start"]])
            if "energy_kwh" in col and r[col["energy_kwh"]].strip():
                kwh = _num(r[col["energy_kwh"]])
            elif "energy_wh" in col and r[col["energy_wh"]].strip():
                kwh = _num(r[col["energy_wh"]]) / 1000.0
            else:
                kwh = (_num(r[col["meter_stop"]]) - _num(r[col["meter_start"]])) / 1000.0
        except (ValueError, IndexError) as e:
            scartate.append({"riga": n, "motivo": str(e)})
            continue
        if kwh < 0:
            scartate.append({"riga": n, "motivo": "Energia negativa"})
            continue
        if kwh > 500:
            scartate.append({"riga": n, "motivo": f"Energia anomala ({kwh:.1f} kWh in una sessione)"})
            continue
        tx = r[col["tx_id"]].strip() if "tx_id" in col and col["tx_id"] < len(r) else ""
        if tx:
            if tx in visti:
                scartate.append({"riga": n, "motivo": f"Sessione duplicata ({tx})"})
                continue
            visti.add(tx)
        d = start.date()
        if (periodo_da and d < periodo_da) or (periodo_a and d > periodo_a):
            continue
        fine = None
        if "stop" in col and col["stop"] < len(r) and r[col["stop"]].strip():
            try:
                fine = _parse_ts(r[col["stop"]]).isoformat()
            except ValueError:
                fine = None
        sessioni.append({
            "data": d, "inizio": start.isoformat(), "fine": fine, "kwh": kwh, "tx_id": tx,
            "colonnina": r[col["charge_point"]].strip() if "charge_point" in col and col["charge_point"] < len(r) else "",
            "id_tag": r[col["id_tag"]].strip() if "id_tag" in col and col["id_tag"] < len(r) else "",
        })

    return sessioni, scartate, rows, col


def import_sessions_csv(text: str, periodo_da: Optional[date] = None, periodo_a: Optional[date] = None) -> dict:
    """Legge l'export sessioni di un CPMS e restituisce i kWh di deposito aggregati.

    Energia per sessione: colonna energia (kWh o Wh) se presente, altrimenti
    meterStop - meterStart in Wh (convenzione OCPP). Le sessioni sono attribuite
    al giorno di inizio. Sessioni duplicate (stesso transactionId) contate una volta.
    """
    sessioni, scartate, rows, col = leggi_sessioni_csv(text, periodo_da, periodo_a)
    per_mese = {}
    per_colonnina = {}
    for s in sessioni:
        m = s["data"].strftime("%Y-%m")
        per_mese[m] = per_mese.get(m, 0.0) + s["kwh"]
        per_colonnina[s["colonnina"] or "n/d"] = per_colonnina.get(s["colonnina"] or "n/d", 0.0) + s["kwh"]
    return {
        "sessioni_valide": len(sessioni),
        "sessioni_scartate": scartate,
        "kwh_deposito_totale": round(sum(s["kwh"] for s in sessioni), 3),
        "periodo_da": min((s["data"] for s in sessioni), default=None),
        "periodo_a": max((s["data"] for s in sessioni), default=None),
        "kwh_per_mese": {k: round(v, 3) for k, v in sorted(per_mese.items())},
        "kwh_per_colonnina": {k: round(v, 3) for k, v in sorted(per_colonnina.items())},
        "colonne_riconosciute": {k: rows[0][i] for k, i in col.items()},
    }


# ---------------- Baseline ex-post da export fuel card ----------------

_ALIASES_FUEL = {
    "targa": ["targa", "plate", "licenseplate", "license_plate", "veicolo", "vehicle", "mezzo"],
    "gruppo": ["gruppo", "group", "categoria", "gruppo_flotta"],
    "data": ["data", "date", "data_rifornimento", "datarifornimento", "timestamp", "data_ora"],
    "litri": ["litri", "liters", "litres", "quantita", "quantita_litri", "volume", "lt"],
    "km": ["km", "km_percorsi", "kmpercorsi", "distanza", "distance"],
    "odometro": ["odometro", "odometer", "km_odometro", "chilometraggio", "contachilometri", "mileage"],
}
KML_MIN, KML_MAX = 5.0, 30.0
BUCO_MAX_GIORNI = 45


def _parse_date(s: str) -> date:
    return _parse_ts(s).date() if any(c in s for c in (":", "T")) else _parse_day(s)


def _parse_day(s: str) -> date:
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Data non riconosciuta: '{s}'")


def import_fuel_card_csv(text: str, assegnazione_targhe: Optional[dict] = None,
                         data_inizio_progetto: Optional[date] = None) -> dict:
    """Baseline storica misurata dall'export fuel card (12 mesi prima del progetto).

    Colonne: targa o gruppo, data, litri, km (percorsi dal rifornimento precedente)
    oppure odometro. Con l'odometro si usa il metodo pieno-pieno per targa: km =
    ultima lettura - prima lettura, litri = somma dei rifornimenti esclusi il primo.
    Restituisce per gruppo km/L, rifornimenti, periodo coperto e i controlli QA/QC.
    """
    assegnazione = {str(k).strip().upper().replace(" ", ""): str(v) for k, v in (assegnazione_targhe or {}).items()}
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if not rows:
        raise ValueError("File vuoto")
    header = [_norm(h) for h in rows[0]]
    col = {}
    for key, names in _ALIASES_FUEL.items():
        for i, h in enumerate(header):
            if h in names:
                col[key] = i
                break
    for req in ("data", "litri"):
        if req not in col:
            raise ValueError(f"Colonna '{req}' non trovata nell'export fuel card")
    if "targa" not in col and "gruppo" not in col:
        raise ValueError("Serve una colonna 'targa' o 'gruppo'")
    if "km" not in col and "odometro" not in col:
        raise ValueError("Serve una colonna 'km' (percorsi) oppure 'odometro'")

    da_lim = a_lim = None
    if data_inizio_progetto:
        a_lim = data_inizio_progetto - timedelta(days=1)
        da_lim = data_inizio_progetto - timedelta(days=365)

    controlli = []
    righe = []
    non_assegnate = set()
    for n, r in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in r):
            continue
        cell = lambda k: r[col[k]].strip() if k in col and col[k] < len(r) else ""
        try:
            d = _parse_date(cell("data"))
            litri = _num(cell("litri"))
            km = _num(cell("km")) if cell("km") else None
            odo = _num(cell("odometro")) if cell("odometro") else None
        except (ValueError, IndexError) as e:
            controlli.append({"livello": "errore", "riga": n, "messaggio": f"Riga scartata: {e}"})
            continue
        if litri < 0:
            controlli.append({"livello": "errore", "riga": n, "messaggio": f"Litri negativi ({litri}): riga scartata."})
            continue
        if da_lim and not (da_lim <= d <= a_lim):
            continue
        targa = cell("targa").upper().replace(" ", "")
        gruppo = cell("gruppo") or assegnazione.get(targa, "")
        if not gruppo:
            non_assegnate.add(targa or f"riga {n}")
            continue
        righe.append({"riga": n, "data": d, "litri": litri, "km": km, "odometro": odo,
                      "targa": targa or f"{gruppo}#", "gruppo": gruppo})
    if non_assegnate:
        controlli.append({"livello": "errore", "riga": None,
                          "messaggio": f"Targhe non assegnate a gruppi (escluse dal calcolo): {', '.join(sorted(non_assegnate))}."})

    per_targa: dict[str, list] = {}
    for x in righe:
        per_targa.setdefault((x["gruppo"], x["targa"]), []).append(x)
    agg: dict[str, dict] = {}
    for (gruppo, targa), lst in sorted(per_targa.items()):
        lst.sort(key=lambda x: x["data"])
        for prev, cur in zip(lst, lst[1:]):
            gap = (cur["data"] - prev["data"]).days
            if gap > BUCO_MAX_GIORNI:
                controlli.append({"livello": "avviso", "riga": cur["riga"],
                                  "messaggio": f"{targa}: nessun rifornimento per {gap} giorni "
                                               f"({prev['data'].isoformat()} -> {cur['data'].isoformat()})."})
        if all(x["odometro"] is not None for x in lst) and any(x["km"] is None for x in lst):
            if len(lst) < 2:
                controlli.append({"livello": "avviso", "riga": lst[0]["riga"],
                                  "messaggio": f"{targa}: un solo rifornimento, km non calcolabili dall'odometro."})
                continue
            for prev, cur in zip(lst, lst[1:]):
                if cur["odometro"] < prev["odometro"]:
                    controlli.append({"livello": "errore", "riga": cur["riga"],
                                      "messaggio": f"{targa}: odometro in diminuzione ({prev['odometro']} -> {cur['odometro']})."})
            km = lst[-1]["odometro"] - lst[0]["odometro"]
            litri = sum(x["litri"] for x in lst[1:])   # pieno-pieno: il primo rifornimento apre il periodo
        else:
            km = sum(float(x["km"] or 0) for x in lst)
            litri = sum(x["litri"] for x in lst)
        if litri > 0 and km > 0:
            kml_t = km / litri
            if not (KML_MIN <= kml_t <= KML_MAX):
                controlli.append({"livello": "avviso", "riga": None,
                                  "messaggio": f"{targa}: {kml_t:.1f} km/L fuori dall'intervallo plausibile {KML_MIN:.0f}-{KML_MAX:.0f}."})
        a = agg.setdefault(gruppo, {"km": 0.0, "litri": 0.0, "n_rifornimenti": 0, "targhe": set(), "date": []})
        a["km"] += km
        a["litri"] += litri
        a["n_rifornimenti"] += len(lst)
        a["targhe"].add(targa)
        a["date"] += [x["data"] for x in lst]

    per_gruppo = {}
    for gruppo, a in sorted(agg.items()):
        kml = a["km"] / a["litri"] if a["litri"] > 0 else 0.0
        da, al = min(a["date"]), max(a["date"])
        giorni = (al - da).days + 1
        if not (KML_MIN <= kml <= KML_MAX):
            controlli.append({"livello": "errore", "riga": None,
                              "messaggio": f"Gruppo {gruppo}: {kml:.1f} km/L fuori dall'intervallo plausibile "
                                           f"{KML_MIN:.0f}-{KML_MAX:.0f}: baseline non utilizzabile."})
        if giorni < 330:
            controlli.append({"livello": "avviso", "riga": None,
                              "messaggio": f"Gruppo {gruppo}: periodo coperto di {giorni} giorni, inferiore ai 12 mesi richiesti."})
        per_gruppo[gruppo] = {
            "km_l": round(kml, 3) if KML_MIN <= kml <= KML_MAX else None,
            "km_l_misurato": round(kml, 3),
            "km": round(a["km"], 1), "litri": round(a["litri"], 2),
            "n_rifornimenti": a["n_rifornimenti"], "n_veicoli": len(a["targhe"]),
            "periodo_da": da.isoformat(), "periodo_a": al.isoformat(), "giorni_coperti": giorni,
            "fonte": "storico_fuel_card",
        }
    return {
        "per_gruppo": per_gruppo,
        "righe_valide": len(righe),
        "controlli_qualita": controlli,
        "esito_qa": "errori" if any(c["livello"] == "errore" for c in controlli) else
                    ("avvisi" if controlli else "ok"),
        "finestra": {"da": da_lim.isoformat(), "a": a_lim.isoformat()} if da_lim else None,
        "colonne_riconosciute": {k: rows[0][i] for k, i in col.items()},
    }

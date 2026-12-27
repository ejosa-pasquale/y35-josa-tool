"""Confronto del costo energetico Gasolio vs Elettrico, per canale di ricarica.

Formule (tutte a precisione piena; l'arrotondamento a due decimali si fa solo a video):
- prezzo netto = imponibile x (1 + IVA x (1 - quota detraibile)); imponibile = prezzo/(1+IVA)
  se il prezzo e' inserito IVA inclusa. Con IVA detraibile al 100% il costo e' l'imponibile.
- costo diesel EUR/100 km = consumo (l/100 km) x prezzo netto del gasolio
- costo elettrico EUR/100 km = consumo (kWh/100 km) x (1 + perdite) x prezzo medio pesato dal mix
- prezzo di pareggio EUR/kWh = costo diesel / (consumo elettrico x (1 + perdite))
- risparmio annuo = (costo diesel - costo elettrico) / 100 x km annui
  (+ differenza di manutenzione EUR/km x km annui, se inserita per entrambi)

Un canale con quota nel mix ma senza prezzo blocca il calcolo con un errore che chiede il
prezzo; un canale a 0% senza prezzo non si calcola e viene segnalato.
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Optional

QUI = Path(__file__).parent

CANALI = {
    "azienda": "Ricarica in azienda",
    "casa": "Ricarica a casa",
    "pubblico_ac": "Ricarica pubblica AC",
    "pubblico_dc": "Ricarica pubblica DC",
}

DICITURA_IPMVP = "risparmio misurato e verificato secondo il protocollo IPMVP (opzione B)"

VARIAZIONI_GASOLIO_DEFAULT = (-20.0, -10.0, 0.0, 10.0, 20.0)
TOLLERANZA_MIX_PCT = 0.01


# ----------------------------------------------------------------------------- formattazione
def num(v: Optional[float], dec: int = 2) -> str:
    """Numero con separatori italiani: 1771.2295 -> '1.771,23'."""
    if v is None:
        return "—"
    s = f"{float(v):,.{dec}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def eur(v: Optional[float], dec: int = 2) -> str:
    return "—" if v is None else f"{num(v, dec)} €"


# ----------------------------------------------------------------------------- prezzi
def carica_prezzi_riferimento() -> dict:
    """Prezzi di riferimento (fonte e data per ogni valore) dal file dati."""
    with open(QUI / "prezzi_riferimento.json", encoding="utf-8") as f:
        rif = json.load(f)
    # energia in azienda: lo stesso standard Y35 di tutto il tool, aggiornato ogni 3 mesi
    try:
        from josa_core import ipotesi
        v = next(r for r in ipotesi.tabella() if r["voce"] == "prezzo_energia_aziendale_eur_kwh")
        rif["prezzi"]["energia_azienda"].update(valore=v["valore"], iva_inclusa=False, fonte="Standard Y35: " + v["fonte"],
                                                data=v["data"], url=v["url"])
    except (StopIteration, KeyError, ImportError):
        pass
    return rif


def costo_netto(valore: float, iva_inclusa: bool, iva_pct: float, detraibile_pct: float) -> float:
    """Costo effettivo per l'azienda: imponibile + quota di IVA non detraibile."""
    iva = float(iva_pct) / 100.0
    det = max(0.0, min(100.0, float(detraibile_pct))) / 100.0
    imponibile = float(valore) / (1.0 + iva) if iva_inclusa else float(valore)
    return imponibile * (1.0 + iva * (1.0 - det))


def _prezzo(p) -> Optional[dict]:
    """Normalizza un prezzo in ingresso: None o valore mancante -> None."""
    if p is None:
        return None
    if hasattr(p, "model_dump"):
        p = p.model_dump()
    if p.get("valore") is None:
        return None
    return {
        "valore": float(p["valore"]),
        "iva_inclusa": bool(p.get("iva_inclusa", False)),
        "fonte": p.get("fonte") or "inserito dall'utente",
        "data": p.get("data") or "",
    }


def _valida_mix(mix: dict) -> dict:
    m = {c: float(mix.get(c, 0.0) or 0.0) for c in CANALI}
    for c, v in m.items():
        if v < 0 or v > 100:
            raise ValueError(f"Mix di ricarica: la quota '{CANALI[c]}' deve essere tra 0 e 100% (ricevuto {num(v, 1)}%).")
    tot = sum(m.values())
    if abs(tot - 100.0) > TOLLERANZA_MIX_PCT:
        raise ValueError(
            f"Il mix di ricarica somma a {num(tot, 1)}%: azienda {num(m['azienda'], 1)}% + casa {num(m['casa'], 1)}% + "
            f"pubblico AC {num(m['pubblico_ac'], 1)}% + pubblico DC {num(m['pubblico_dc'], 1)}% deve fare 100%.")
    return m


def _prezzi_canale(dati: dict, fisc: dict) -> tuple[dict, list]:
    """Prezzo netto per canale (None se manca) e note sui prezzi usati."""
    prezzi = dati.get("prezzi") or {}
    out, usati = {}, []
    fv = dati.get("fotovoltaico")
    if hasattr(fv, "model_dump"):
        fv = fv.model_dump()
    for c, nome in CANALI.items():
        p = _prezzo(prezzi.get(c))
        netto = None
        if p is not None:
            netto = costo_netto(p["valore"], p["iva_inclusa"], fisc["iva_pct"], fisc["detraibile_energia_pct"])
        voce = {"canale": c, "nome": nome, "prezzo": p, "costo_netto_eur_kwh": netto}
        if c == "azienda" and fv and float(fv.get("quota_pct") or 0) > 0:
            q = float(fv["quota_pct"]) / 100.0
            if q > 1:
                raise ValueError("La quota di autoconsumo fotovoltaico deve essere tra 0 e 100%.")
            if fv.get("costo_eur_kwh") is None:
                raise ValueError("Autoconsumo fotovoltaico: inserire il costo €/kWh dell'energia FV (anche 0).")
            fv_netto = costo_netto(float(fv["costo_eur_kwh"]), bool(fv.get("iva_inclusa", False)),
                                   fisc["iva_pct"], fisc["detraibile_energia_pct"])
            voce["fotovoltaico"] = {"quota_pct": q * 100.0, "costo_netto_eur_kwh": fv_netto,
                                    "fonte": fv.get("fonte") or "inserito dall'utente", "data": fv.get("data") or ""}
            if netto is not None:
                netto = (1.0 - q) * netto + q * fv_netto
            elif q >= 1.0:
                netto = fv_netto
            voce["costo_netto_eur_kwh"] = netto
        out[c] = netto
        usati.append(voce)
    return out, usati


def _prezzo_medio(mix: dict, netti: dict) -> tuple[Optional[float], float]:
    """Prezzo medio pesato sui canali con prezzo e quota del mix effettivamente calcolata."""
    quota = sum(mix[c] for c in CANALI if mix[c] > 0 and netti[c] is not None)
    if quota <= 0:
        return None, 0.0
    return sum(mix[c] * netti[c] for c in CANALI if mix[c] > 0 and netti[c] is not None) / quota, quota


def _gruppo(g) -> dict:
    if hasattr(g, "model_dump"):
        g = g.model_dump()
    g = dict(g)
    g.setdefault("nome", "Flotta")
    g.setdefault("n_veicoli", 1)
    g.setdefault("consumo_diesel_l100km", 5.5)
    g.setdefault("consumo_el_kwh100km", 17.0)
    g.setdefault("perdite_pct", 6.0)
    if g.get("km_anno") is None or float(g["km_anno"]) < 0:
        raise ValueError(f"Gruppo '{g['nome']}': km annui mancanti o negativi.")
    return g


def _fiscale(f) -> dict:
    if hasattr(f, "model_dump"):
        f = f.model_dump()
    f = dict(f or {})
    f.setdefault("iva_pct", carica_prezzi_riferimento().get("iva_pct_default", 22.0))
    f.setdefault("detraibile_carburante_pct", 100.0)
    f.setdefault("detraibile_energia_pct", 100.0)
    return f


# ----------------------------------------------------------------------------- calcolo
def _risparmio_flotta(gruppi: list, p_gas: float, p_el: Optional[float]) -> Optional[float]:
    if p_el is None:
        return None
    tot = 0.0
    for g in gruppi:
        k = float(g["consumo_el_kwh100km"]) * (1.0 + float(g["perdite_pct"]) / 100.0)
        d100 = float(g["consumo_diesel_l100km"]) * p_gas
        tot += (d100 - k * p_el) / 100.0 * float(g["km_anno"]) * int(g["n_veicoli"])
        if g.get("manut_diesel_eur_km") is not None and g.get("manut_el_eur_km") is not None:
            tot += (float(g["manut_diesel_eur_km"]) - float(g["manut_el_eur_km"])) * float(g["km_anno"]) * int(g["n_veicoli"])
    return tot


def calcola_confronto(dati: dict) -> dict:
    """dati: gruppi, prezzi (gasolio + 4 canali), fotovoltaico, mix, fiscale, variazioni_gasolio_pct."""
    if hasattr(dati, "model_dump"):
        dati = dati.model_dump()
    dati = deepcopy(dati)
    rif = carica_prezzi_riferimento()
    fisc = _fiscale(dati.get("fiscale"))
    mix = _valida_mix(dati.get("mix") or {})
    gruppi = [_gruppo(g) for g in (dati.get("gruppi") or [])]
    if not gruppi:
        raise ValueError("Inserire almeno un veicolo o un gruppo di veicoli.")

    prezzi = dati.get("prezzi") or {}
    if _prezzo(prezzi.get("azienda")) is None and "energia_azienda" in rif["prezzi"]:
        r = rif["prezzi"]["energia_azienda"]
        prezzi["azienda"] = {"valore": r["valore"], "iva_inclusa": r["iva_inclusa"], "fonte": r["fonte"], "data": r["data"]}
        dati["prezzi"] = prezzi
    gas = _prezzo(prezzi.get("gasolio"))
    if gas is None:
        r = rif["prezzi"]["gasolio"]
        gas = {"valore": r["valore"], "iva_inclusa": r["iva_inclusa"], "fonte": r["fonte"], "data": r["data"]}
    p_gas = costo_netto(gas["valore"], gas["iva_inclusa"], fisc["iva_pct"], fisc["detraibile_carburante_pct"])

    netti, prezzi_usati = _prezzi_canale(dati, fisc)
    p_el, quota_calc = _prezzo_medio(mix, netti)

    # Un canale con quota nel mix ma senza prezzo blocca il calcolo (decisione 2026-12-02):
    # riproporzionare sugli altri canali darebbe un risparmio che il mix reale non ha.
    mancanti = [c for c in CANALI if mix[c] > 0 and netti[c] is None]
    if mancanti:
        elenco = ", ".join(f"{CANALI[c][0].lower() + CANALI[c][1:]} ({num(mix[c], 1)}%)" for c in mancanti)
        raise ValueError(f"Manca il prezzo per {elenco}: inserisci il prezzo €/kWh con fonte e data, "
                         f"oppure porta a 0% la quota di quel canale nel mix.")
    # I canali a 0% senza prezzo non entrano nel calcolo: restano fuori da grafico e sensitivita'.
    senza_prezzo = [c for c in CANALI if netti[c] is None]
    segnalazioni = [{"canale": c, "messaggio": f"{CANALI[c]}: prezzo non inserito, canale non calcolato."}
                    for c in senza_prezzo]
    if senza_prezzo:
        avviso_canali = ("Canali senza prezzo, non calcolati e fuori da grafico e sensitività: "
                         + ", ".join(CANALI[c].replace("Ricarica ", "") for c in senza_prezzo) + ".")
    else:
        avviso_canali = None

    avvertenze = [avviso_canali] if avviso_canali else []
    out_gruppi = []
    fl = {"veicoli": 0, "km_anno": 0.0, "litri_anno": 0.0, "kwh_anno": 0.0, "costo_diesel_anno": 0.0,
          "costo_elettrico_anno": 0.0 if p_el is not None else None, "risparmio_energia_anno": 0.0 if p_el is not None else None,
          "risparmio_manutenzione_anno": None, "kwh_anno_per_canale": {c: 0.0 for c in CANALI}}
    for g in gruppi:
        n = int(g["n_veicoli"])
        km = float(g["km_anno"])
        k100 = float(g["consumo_el_kwh100km"]) * (1.0 + float(g["perdite_pct"]) / 100.0)
        d100 = float(g["consumo_diesel_l100km"]) * p_gas
        e100 = k100 * p_el if p_el is not None else None
        r_en = (d100 - e100) / 100.0 * km if e100 is not None else None
        md, me = g.get("manut_diesel_eur_km"), g.get("manut_el_eur_km")
        r_mn = None
        if md is not None and me is not None:
            r_mn = (float(md) - float(me)) * km
        elif md is not None or me is not None:
            avvertenze.append(f"Gruppo '{g['nome']}': manutenzione inserita solo per un'alimentazione, non considerata.")
        r_tot = None if r_en is None else r_en + (r_mn or 0.0)
        kwh_veic = k100 / 100.0 * km
        per_canale = []
        for c in CANALI:
            if netti[c] is None:
                continue
            e100c = k100 * netti[c]
            per_canale.append({"canale": c, "elettrico_eur_100km": e100c,
                               "risparmio_veicolo_anno_se_100pct": (d100 - e100c) / 100.0 * km + (r_mn or 0.0)})
        out_gruppi.append({
            "nome": g["nome"], "n_veicoli": n, "km_anno": km,
            "consumo_diesel_l100km": float(g["consumo_diesel_l100km"]),
            "consumo_el_kwh100km": float(g["consumo_el_kwh100km"]), "perdite_pct": float(g["perdite_pct"]),
            "manut_diesel_eur_km": md, "manut_el_eur_km": me,
            "kwh_100km_con_perdite": k100,
            "diesel_eur_100km": d100, "elettrico_eur_100km": e100,
            "pareggio_eur_kwh": d100 / k100 if k100 > 0 else None,
            "risparmio_energia_veicolo_anno": r_en, "risparmio_manutenzione_veicolo_anno": r_mn,
            "risparmio_veicolo_anno": r_tot, "risparmio_gruppo_anno": None if r_tot is None else r_tot * n,
            "kwh_veicolo_anno": kwh_veic, "per_canale": per_canale,
        })
        fl["veicoli"] += n
        fl["km_anno"] += km * n
        fl["litri_anno"] += float(g["consumo_diesel_l100km"]) / 100.0 * km * n
        fl["kwh_anno"] += kwh_veic * n
        fl["costo_diesel_anno"] += d100 / 100.0 * km * n
        for c in CANALI:
            fl["kwh_anno_per_canale"][c] += kwh_veic * n * mix[c] / 100.0
        if p_el is not None:
            fl["costo_elettrico_anno"] += e100 / 100.0 * km * n
            fl["risparmio_energia_anno"] += r_en * n
        if r_mn is not None:
            fl["risparmio_manutenzione_anno"] = (fl["risparmio_manutenzione_anno"] or 0.0) + r_mn * n

    fl["risparmio_anno"] = None if fl["risparmio_energia_anno"] is None else \
        fl["risparmio_energia_anno"] + (fl["risparmio_manutenzione_anno"] or 0.0)
    km_f = fl["km_anno"]
    fl["diesel_eur_100km"] = fl["costo_diesel_anno"] / km_f * 100.0 if km_f > 0 else None
    fl["elettrico_eur_100km"] = fl["costo_elettrico_anno"] / km_f * 100.0 if (km_f > 0 and p_el is not None) else None
    fl["pareggio_eur_kwh"] = fl["costo_diesel_anno"] / fl["kwh_anno"] if fl["kwh_anno"] > 0 else None
    fl["risparmio_veicolo_medio_anno"] = fl["risparmio_anno"] / fl["veicoli"] if (fl["risparmio_anno"] is not None and fl["veicoli"]) else None
    # Grafico per canale: costo per 100 km se si ricaricasse tutto su quel canale, e quota effettiva del mix
    fl["per_canale"] = []
    for c in CANALI:
        voce = {"canale": c, "nome": CANALI[c], "mix_pct": mix[c], "calcolato": netti[c] is not None,
                "costo_netto_eur_kwh": netti[c], "kwh_anno": fl["kwh_anno_per_canale"][c]}
        if netti[c] is not None and km_f > 0:
            costo_100 = fl["kwh_anno"] * netti[c] / km_f * 100.0
            voce["elettrico_eur_100km"] = costo_100
            voce["risparmio_flotta_anno_se_100pct"] = _risparmio_flotta(gruppi, p_gas, netti[c])
            voce["costo_anno_nel_mix"] = fl["kwh_anno"] * mix[c] / quota_calc * netti[c] if quota_calc else 0.0
        fl["per_canale"].append(voce)

    # Sensitivita': risparmio annuo di flotta al variare del gasolio e del mix
    variazioni = list(dati.get("variazioni_gasolio_pct") or VARIAZIONI_GASOLIO_DEFAULT)
    scenari = [{"nome": "Mix inserito", "mix": mix, "prezzo_el": p_el}]
    for c in CANALI:
        if netti[c] is not None and mix[c] < 100.0:
            scenari.append({"nome": f"100% {CANALI[c].lower()}", "mix": {k: (100.0 if k == c else 0.0) for k in CANALI},
                            "prezzo_el": netti[c]})
    righe = []
    for s in scenari:
        righe.append({"scenario": s["nome"], "mix": s["mix"],
                      "risparmio_flotta_anno": [_risparmio_flotta(gruppi, p_gas * (1.0 + v / 100.0), s["prezzo_el"]) for v in variazioni]})
    sens = {"variazioni_gasolio_pct": variazioni,
            "prezzi_gasolio_netti": [p_gas * (1.0 + v / 100.0) for v in variazioni], "righe": righe}

    return {
        "prezzi": {
            "gasolio": {**gas, "costo_netto_eur_l": p_gas},
            "canali": prezzi_usati,
            "riferimento": {"versione": rif["versione"], "data_caricamento": rif["data_caricamento"]},
        },
        "fiscale": fisc,
        "mix": mix,
        "mix_completo": abs(quota_calc - 100.0) <= TOLLERANZA_MIX_PCT,
        "quota_mix_calcolata_pct": quota_calc,
        "prezzo_elettrico_medio_eur_kwh": p_el,
        "gruppi": out_gruppi,
        "flotta": fl,
        "sensitivita": sens,
        "segnalazioni": segnalazioni,
        "avvertenze": avvertenze,
        "note_calcolo": [
            "Calcolo a precisione piena; importi arrotondati a due decimali solo nella visualizzazione.",
            "Prezzo netto = imponibile + quota di IVA non detraibile.",
            "Il consumo elettrico include le perdite di ricarica (energia prelevata dalla rete).",
        ],
    }


# ----------------------------------------------------------------------------- CO2
def co2_evitata(risultato: dict, carbon_assumptions=None) -> dict:
    """CO2 evitata con il modulo carbon esistente (ex-ante, base annua).

    Baseline: litri di gasolio dei km annui; progetto: kWh per canale (perdite incluse),
    azienda = deposito (con l'eventuale quota FV), casa = domestica, AC+DC = pubblica.
    """
    from .. import carbon

    a = carbon_assumptions or carbon.CarbonAssumptions()
    giorni = float(a.giorni_operativi_anno)
    groups = []
    for g in risultato["gruppi"]:
        groups.append(carbon.GroupActivity(
            gruppo=g["nome"], n_veicoli=g["n_veicoli"], km=g["km_anno"] * g["n_veicoli"] / giorni,
            baseline_km_l=100.0 / g["consumo_diesel_l100km"] if g["consumo_diesel_l100km"] > 0 else 0.0,
            baseline_combustibile="diesel"))
    k = risultato["flotta"]["kwh_anno_per_canale"]
    fv_quota = 0.0
    for v in risultato["prezzi"]["canali"]:
        if v["canale"] == "azienda" and v.get("fotovoltaico"):
            fv_quota = v["fotovoltaico"]["quota_pct"] / 100.0
    if fv_quota > 0:
        a.fv_autoconsumo_kwh_anno = k["azienda"] * fv_quota
    energy = carbon.EnergyActivity(kwh_deposito=k["azienda"] / giorni, kwh_domestica=k["casa"] / giorni,
                                   kwh_pubblica=(k["pubblico_ac"] + k["pubblico_dc"]) / giorni)
    res = carbon.quantify(groups, energy, a, tipo="ex_ante")
    return {
        "riduzione_netta_tco2e_anno": res["riduzione_netta_tco2e_anno"],
        "baseline_tco2e_anno": res["baseline_tco2e"],
        "progetto_tco2e_anno": res["progetto_tco2e"],
        "riduzione_pct": res["riduzione_pct"],
        "dicitura": res.get("dicitura") or carbon.DICITURA_METODOLOGIA,
        "fattori_usati": res.get("fattori_usati", []),
        "nota": "Calcolata con il modulo di carbon accounting Y35 (stessi fattori e stessa metodologia).",
    }

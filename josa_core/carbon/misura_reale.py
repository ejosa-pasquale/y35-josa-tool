"""Misura reale della CO2 risparmiata dai veicoli su strada (ex-post).

Due fonti, unite per auto e per mese:

1. Sessioni delle colonnine aziendali (export CPMS/OCPP): kWh di ogni ricarica,
   attribuiti all'auto tramite il badge RFID (idTag). Dato misurato.
2. App del conducente: foto mensile del contachilometri (letta in automatico e
   confermata dal conducente) e ricevute delle ricariche pubbliche e di casa.
   Dato dichiarato, con la foto o la ricevuta come evidenza.

Regole di coerenza (scelte conservative):
- i km di un'auto si contano solo tra due letture del contachilometri e si
  ripartiscono in modo uniforme sui giorni tra le due letture;
- l'energia (sessioni e ricevute) di un'auto conta solo nei giorni coperti dalle
  sue letture, cosi' km e kWh si riferiscono allo stesso intervallo;
- se l'energia documentata e' inferiore a km x consumo di riferimento, la
  differenza si aggiunge come energia stimata (ricarica non documentata) con
  l'incertezza dei kWh stimati: la CO2 del progetto non viene mai sottostimata;
- le sessioni con badge non associati a un'auto della flotta restano fuori dal
  perimetro e sono segnalate.

Il risultato e' una lista di periodi mensili nel formato di
monitoring.quantify_ex_post, piu' il dettaglio per auto e i controlli.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

CONSUMO_RIFERIMENTO_KWH_KM = 0.20   # alla presa, se ne' l'auto ne' il gruppo lo indicano
KM_GIORNO_MAX = 1000.0              # oltre: lettura sospetta
SALTO_LETTURE_GIORNI = 45           # oltre: avviso (foto mensile mancante)

FONTE_KM = "odometro_foto"
FONTE_RICEVUTE = "ricevute_conducente"
FONTE_STIMA = "rimborsi_casa_stimati"


def _n(x: float, d: int = 1) -> str:
    """Numero all'italiana: 1.234,5."""
    return f"{x:,.{d}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def norm_targa(t: str) -> str:
    return "".join(ch for ch in str(t or "").upper() if ch.isalnum())


def norm_badge(b: str) -> str:
    return str(b or "").strip().upper()


def _d(x) -> date:
    if isinstance(x, date):
        return x
    return date.fromisoformat(str(x)[:10])


def _mese(d: date) -> str:
    return d.strftime("%Y-%m")


def giorni_coperti(letture: list[dict]) -> tuple[dict[date, float], list[dict]]:
    """Km per giorno di un'auto dalle sue letture (gia' della stessa targa).

    Ogni coppia di letture consecutive (a, b) copre i giorni da a+1 a b compresi:
    i km b-a sono ripartiti in parti uguali. Restituisce {giorno: km} e i controlli."""
    controlli = []
    ordinate = sorted(letture, key=lambda x: (_d(x["data"]), float(x["km"])))
    per_giorno: dict[date, float] = {}
    for a, b in zip(ordinate, ordinate[1:]):
        da, db = _d(a["data"]), _d(b["data"])
        if db == da:
            continue
        delta = float(b["km"]) - float(a["km"])
        if delta < 0:
            controlli.append({"livello": "errore", "targa": b.get("targa", ""),
                              "messaggio": f"Contachilometri in diminuzione ({_n(float(a['km']), 0)} il {da.isoformat()} -> "
                                           f"{_n(float(b['km']), 0)} il {db.isoformat()}): intervallo escluso."})
            continue
        giorni = (db - da).days
        if delta / giorni > KM_GIORNO_MAX:
            controlli.append({"livello": "errore", "targa": b.get("targa", ""),
                              "messaggio": f"{delta / giorni:.0f} km al giorno tra {da.isoformat()} e {db.isoformat()}: "
                                           "lettura da ricontrollare, intervallo escluso."})
            continue
        if giorni > SALTO_LETTURE_GIORNI:
            controlli.append({"livello": "avviso", "targa": b.get("targa", ""),
                              "messaggio": f"Nessuna foto del contachilometri per {giorni} giorni "
                                           f"({da.isoformat()} -> {db.isoformat()}): km ripartiti in modo uniforme."})
        quota = delta / giorni
        for i in range(1, giorni + 1):
            g = da + timedelta(days=i)
            per_giorno[g] = per_giorno.get(g, 0.0) + quota
    return per_giorno, controlli


def aggrega(flotta: dict, letture: list[dict], ricevute: list[dict], sessioni: list[dict],
            mese_da: Optional[str] = None, mese_a: Optional[str] = None) -> dict:
    """Periodi mensili per quantify_ex_post, dettaglio per auto e controlli.

    flotta: {"veicoli": [{targa, gruppo, badge: [..], conducente, consumo_kwh_km}],
             "gruppi": {nome: {baseline_km_l, baseline_combustibile, consumo_kwh_km}},
             "colonnine_mid": bool}
    letture: [{targa, data, km, corretto_a_mano?}]
    ricevute: [{targa, data, kwh, tipo_ricarica (o tipo): 'pubblica'|'casa'}]
    sessioni: [{data, kwh, id_tag, colonnina, tx_id}]
    """
    veicoli = {norm_targa(v["targa"]): v for v in flotta.get("veicoli", []) if norm_targa(v.get("targa"))}
    gruppi = flotta.get("gruppi", {}) or {}
    badge_targa = {}
    controlli: list[dict] = []
    for t, v in veicoli.items():
        for b in v.get("badge") or []:
            nb = norm_badge(b)
            if not nb:
                continue
            if nb in badge_targa and badge_targa[nb] != t:
                controlli.append({"livello": "errore", "targa": t,
                                  "messaggio": f"Badge {nb} associato a due auto ({badge_targa[nb]} e {t})."})
            badge_targa[nb] = t

    def consumo(t: str) -> float:
        v = veicoli[t]
        c = v.get("consumo_kwh_km") or (gruppi.get(v.get("gruppo"), {}) or {}).get("consumo_kwh_km")
        return float(c) if c else CONSUMO_RIFERIMENTO_KWH_KM

    # --- km per auto e per giorno ---
    km_giorno: dict[str, dict[date, float]] = {}
    for t in veicoli:
        lst = [x for x in letture if norm_targa(x.get("targa")) == t]
        kg, c = giorni_coperti(lst)
        km_giorno[t] = kg
        controlli += c
        if len(lst) < 2:
            controlli.append({"livello": "avviso", "targa": t,
                              "messaggio": "Servono almeno due foto del contachilometri per calcolare i km."})
        if any(x.get("corretto_a_mano") for x in lst):
            n = sum(1 for x in lst if x.get("corretto_a_mano"))
            controlli.append({"livello": "avviso", "targa": t,
                              "messaggio": f"{n} lettur{'a' if n == 1 else 'e'} corrett{'a' if n == 1 else 'e'} a mano dal "
                                           "conducente rispetto alla lettura automatica della foto: verificare la foto."})
    sconosciute = sorted({norm_targa(x.get("targa")) for x in letture + ricevute} - set(veicoli) - {""})
    if sconosciute:
        controlli.append({"livello": "avviso", "targa": "",
                          "messaggio": f"Letture o ricevute di targhe non in flotta (escluse): {', '.join(sconosciute)}."})

    # --- energia per auto e per giorno ---
    dep: dict[str, dict[date, float]] = {t: {} for t in veicoli}
    pub: dict[str, dict[date, float]] = {t: {} for t in veicoli}
    casa: dict[str, dict[date, float]] = {t: {} for t in veicoli}
    fuori = {"sessioni": 0, "kwh": 0.0}
    non_attribuite = {"sessioni": 0, "kwh": 0.0, "badge": set()}
    for s in sessioni:
        t = badge_targa.get(norm_badge(s.get("id_tag")))
        if not t:
            non_attribuite["sessioni"] += 1
            non_attribuite["kwh"] += float(s["kwh"])
            non_attribuite["badge"].add(norm_badge(s.get("id_tag")) or "senza badge")
            continue
        g = _d(s["data"])
        if g not in km_giorno[t]:
            fuori["sessioni"] += 1
            fuori["kwh"] += float(s["kwh"])
            continue
        dep[t][g] = dep[t].get(g, 0.0) + float(s["kwh"])
    ric_fuori = 0
    for r in ricevute:
        t = norm_targa(r.get("targa"))
        if t not in veicoli:
            continue
        g = _d(r["data"])
        if g not in km_giorno[t]:
            ric_fuori += 1
            continue
        dest = casa if (r.get("tipo_ricarica") or r.get("tipo")) == "casa" else pub
        dest[t][g] = dest[t].get(g, 0.0) + float(r["kwh"])
    if non_attribuite["sessioni"]:
        controlli.append({"livello": "avviso", "targa": "",
                          "messaggio": f"{non_attribuite['sessioni']} sessioni ({_n(non_attribuite['kwh'])} kWh) con badge non "
                                       f"associati a un'auto della flotta, escluse: {', '.join(sorted(non_attribuite['badge'])[:12])}."})
    if fuori["sessioni"] or ric_fuori:
        controlli.append({"livello": "info", "targa": "",
                          "messaggio": f"{fuori['sessioni']} sessioni ({_n(fuori['kwh'])} kWh) e {ric_fuori} ricevute cadono in giorni "
                                       "non ancora coperti da due foto del contachilometri: entreranno nel calcolo con la prossima foto."})

    # --- aggregazione mensile ---
    mesi = sorted({_mese(g) for t in veicoli for g in km_giorno[t]})
    if mese_da:
        mesi = [m for m in mesi if m >= mese_da]
    if mese_a:
        mesi = [m for m in mesi if m <= mese_a]
    periodi, dettaglio = [], []
    colonnine_mid = bool(flotta.get("colonnine_mid"))
    for m in mesi:
        km_g: dict[str, float] = {}
        tot = {"dep": 0.0, "pub": 0.0, "casa": 0.0, "stima": 0.0}
        giorni_mese = []
        ha_ricevute = {"pub": False, "casa": False}
        for t, v in sorted(veicoli.items()):
            gg = [g for g in km_giorno[t] if _mese(g) == m]
            if not gg:
                continue
            giorni_mese += gg
            km = sum(km_giorno[t][g] for g in gg)
            e_dep = sum(dep[t].get(g, 0.0) for g in gg)
            e_pub = sum(pub[t].get(g, 0.0) for g in gg)
            e_casa = sum(casa[t].get(g, 0.0) for g in gg)
            attesa = km * consumo(t)
            stima = max(0.0, attesa - (e_dep + e_pub + e_casa))
            gr = v.get("gruppo") or "Flotta"
            km_g[gr] = km_g.get(gr, 0.0) + km
            tot["dep"] += e_dep
            tot["pub"] += e_pub
            tot["casa"] += e_casa
            tot["stima"] += stima
            ha_ricevute["pub"] |= e_pub > 0
            ha_ricevute["casa"] |= e_casa > 0
            dettaglio.append({
                "mese": m, "targa": t, "gruppo": gr, "conducente": v.get("conducente", ""),
                "giorni_coperti": len(gg), "km": round(km, 1),
                "kwh_colonnine": round(e_dep, 2), "kwh_pubblica": round(e_pub, 2), "kwh_casa": round(e_casa, 2),
                "kwh_stimati": round(stima, 2), "kwh_attesi": round(attesa, 2),
                "kwh_km_documentati": round((e_dep + e_pub + e_casa) / km, 3) if km > 0 else None,
                "quota_documentata_pct": round(min(100.0, (e_dep + e_pub + e_casa) / attesa * 100.0), 1) if attesa > 0 else None,
            })
        if not km_g:
            continue
        fonte_casa = FONTE_STIMA if tot["stima"] > 0 else FONTE_RICEVUTE
        fonti_txt = ["foto contachilometri"]
        if tot["dep"] > 0:
            fonti_txt.append("sessioni colonnine " + ("con contatore MID" if colonnine_mid else "CPMS/OCPP"))
        if ha_ricevute["pub"] or ha_ricevute["casa"]:
            fonti_txt.append("ricevute del conducente")
        if tot["stima"] > 0:
            fonti_txt.append("stima della ricarica non documentata")
        periodi.append({
            "periodo_da": min(giorni_mese), "periodo_a": max(giorni_mese),
            "kwh_deposito": round(tot["dep"], 3),
            "kwh_domestica": round(tot["casa"] + tot["stima"], 3),
            "kwh_pubblica": round(tot["pub"], 3),
            "km_per_gruppo": {k: round(x, 1) for k, x in sorted(km_g.items())},
            "litri_benzina_phev": 0.0,
            "fonte_dati": ", ".join(fonti_txt),
            "fonte_km": FONTE_KM,
            "fonte_kwh_deposito": "contatore_mid" if colonnine_mid else "export_cpms",
            "fonte_kwh_domestica": fonte_casa,
            "fonte_kwh_pubblica": FONTE_RICEVUTE,
            "kwh_stimati_non_documentati": round(tot["stima"], 3),
            "kwh_casa_ricevute": round(tot["casa"], 3),
        })
    return {
        "periodi": periodi,
        "dettaglio_auto": dettaglio,
        "controlli": controlli,
        "sessioni_non_attribuite": {"sessioni": non_attribuite["sessioni"], "kwh": round(non_attribuite["kwh"], 3),
                                    "badge": sorted(non_attribuite["badge"])},
    }


def gruppi_per_quantificazione(flotta: dict, diesel_km_l: float = 10.0) -> list[dict]:
    """Gruppi nel formato letto da quantify_ex_post (dict con gruppo, n_veicoli, baseline)."""
    gruppi = flotta.get("gruppi", {}) or {}
    conteggio: dict[str, int] = {}
    for v in flotta.get("veicoli", []):
        g = v.get("gruppo") or "Flotta"
        conteggio[g] = conteggio.get(g, 0) + 1
    out = []
    for g, n in sorted(conteggio.items()):
        cfg = gruppi.get(g, {}) or {}
        out.append({
            "gruppo": g, "n_veicoli": n,
            "baseline_km_l": float(cfg.get("baseline_km_l") or diesel_km_l),
            "baseline_combustibile": cfg.get("baseline_combustibile") or None,
            "baseline_sostituto_km_l": cfg.get("baseline_sostituto_km_l") or None,
            "data_fine_contratto": cfg.get("data_fine_contratto") or None,
            "autonomia_elettrica_km": None,
        })
    return out


def mese_corrente_mancanti(flotta: dict, letture: list[dict], oggi: date) -> list[str]:
    """Targhe senza foto del contachilometri nel mese di 'oggi' (per il promemoria)."""
    fatte = {norm_targa(x.get("targa")) for x in letture if _mese(_d(x["data"])) == _mese(oggi)}
    return sorted(norm_targa(v["targa"]) for v in flotta.get("veicoli", []) if norm_targa(v["targa"]) not in fatte)


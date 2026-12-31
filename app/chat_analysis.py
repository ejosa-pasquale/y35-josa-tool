"""
Analisi lanciata dal chatbot: stesso calcolo calibrato del percorso completo.

Per ogni sede del profilo conversazionale:
  1. ottimizzatore (CAPEX minimo, AC-first) sugli stessi gruppi PHEV/BEV del percorso completo;
  2. verifica settimanale con tolleranza tra veicoli: si aggiungono o tolgono punti AC
     finche' la configurazione supera i criteri C1/C5 con il minimo numero di punti;
  3. business case dell'infrastruttura (rampa di adozione, VAN al tasso Y35) e, se ci
     sono i canoni, TCO mensile per modello.
Poi il totale di gruppo su tutte le sedi.

Non modifica il motore: usa solo run_optimize, run_simulate, run_weekly_check e
josa_core.tco_powertrain.
"""
from __future__ import annotations

import dataclasses
import math
from typing import Optional

from app import schemas, engine
from josa_core import ipotesi as ipotesi_y35
from josa_core import uso_auto
from josa_core.chat_engine import profile_to_analysis_payload
from josa_core.tco_powertrain import (ModelloVeicolo, business_case_infrastruttura,
                                      prezzo_energia_da_readiness, tco_mensile_modello)

MAX_PUNTI_AC_AGGIUNTI = 20


def _energia(economia: dict) -> schemas.EnergyCosts:
    return schemas.EnergyCosts(
        prezzo_privato_eur_kwh=economia["prezzo_energia_aziendale_eur_kwh"],
        prezzo_pubblico_eur_kwh=economia["prezzo_energia_pubblica_eur_kwh"],
        prezzo_domestico_eur_kwh=economia["prezzo_energia_domestica_eur_kwh"],
        prezzi_fasce=(schemas.PrezziFasceIn(prezzo_f1_eur_kwh=f["F1"], prezzo_f2_eur_kwh=f["F2"], prezzo_f3_eur_kwh=f["F3"])
                      if (f := economia.get("prezzi_fasce")) else None),
    )


def _flessibilita_su_giorni(flex: dict, giorni: int) -> dict:
    """Il simulatore annualizza su 365 giorni; il percorso chat usa i giorni lavorativi."""
    if not flex:
        return {}
    k = giorni / 365.0
    out = dict(flex)
    for c in ("costo_energia_sede_eur_anno", "costo_energia_sede_prezzo_unico_eur_anno",
              "impatto_fasce_eur_anno", "risparmio_potenziale_spostamento_eur_anno"):
        out[c] = round(flex[c] * k)
    return out


def _flessibilita_gruppo(sedi_out: list) -> dict:
    """Somma delle sedi: kWh per fascia, costo con fasce vs prezzo unico, risparmio da spostamento."""
    fl = [s["flessibilita"] for s in sedi_out if s.get("flessibilita")]
    if not fl:
        return {}
    kwh = {f: round(sum(x["kwh_giorno_per_fascia"][f] for x in fl), 1) for f in ("F1", "F2", "F3")}
    tot = sum(kwh.values())
    somma = lambda k: round(sum(x[k] for x in fl))
    return {
        "attiva": any(x["attiva"] for x in fl),
        "prezzi_eur_kwh": fl[0]["prezzi_eur_kwh"],
        "kwh_giorno_per_fascia": kwh,
        "quota_pct_per_fascia": {f: (round(100.0 * v / tot, 1) if tot > 0 else 0.0) for f, v in kwh.items()},
        "costo_energia_sede_eur_anno": somma("costo_energia_sede_eur_anno"),
        "costo_energia_sede_prezzo_unico_eur_anno": somma("costo_energia_sede_prezzo_unico_eur_anno"),
        "impatto_fasce_eur_anno": somma("impatto_fasce_eur_anno"),
        "kwh_giorno_spostabili": round(sum(x["kwh_giorno_spostabili"] for x in fl), 1),
        "risparmio_potenziale_spostamento_eur_anno": somma("risparmio_potenziale_spostamento_eur_anno"),
        "nota": fl[0]["nota"],
    }


def _nome_ac(catalogo: list) -> str:
    return next(h["nome"] for h in catalogo if "DC" not in h["nome"].upper())


def _settimane(gruppi) -> int:
    """Settimane simulate nella verifica: 8 fino a 100 veicoli; con flotte grandi ogni settimana ha gia'
    molti piu' giorni-auto (150 auto x 5 giorni), quindi bastano meno settimane e il calcolo resta
    nei tempi (con 8 settimane 150-400 auto richiedevano oltre 15 minuti)."""
    n = sum(int(g.n_veicoli or 0) for g in gruppi)
    return 8 if n <= 100 else 4 if n <= 200 else 2


def _verifica(gruppi, catalogo, policy, energia, config: dict, tolleranza: float) -> dict:
    return engine.run_weekly_check(schemas.WeeklyCheckRequest(
        gruppi=gruppi, catalogo_hardware=catalogo, policy=policy, energia=energia,
        configurazione=schemas.HardwareConfig(quantita=config), tolleranza_min=tolleranza, settimane=_settimane(gruppi)))


# Scenari che dipendono dal numero di punti. "Km +50%" e "Potenza -25%" dipendono
# soprattutto da kW e finestra: se falliscono, altre colonnine di solito non bastano.
SCENARI_DI_SERVIZIO = ("Base", "Presenza 100%", "1 punto AC guasto")


def _ok(sc: dict) -> bool:
    return sc["c1_servizio_ok"] is not False and sc["c5_robustezza_ok"]


def _peggiore(ver: dict, solo_servizio: bool = False) -> float:
    """Copertura nel 5% di giorni peggiori, sullo scenario piu' sfavorevole."""
    return min(sc["copertura_giorni_peggiori_pct"] for sc in ver["scenari"]
               if not solo_servizio or sc["scenario"] in SCENARI_DI_SERVIZIO)


def _servizio_ok(ver: dict) -> bool:
    return all(_ok(sc) for sc in ver["scenari"] if sc["scenario"] in SCENARI_DI_SERVIZIO)


def _config_minima_verificata(gruppi, catalogo, policy, energia, config, tolleranza, budget):
    """Minimo numero di punti AC (a parita' di DC) che supera la verifica settimanale.

    Se nessun numero di punti la supera in tutti gli scenari (tipicamente km di picco o
    potenza ridotta: un limite di kW o di finestra che altre colonnine non risolvono),
    si tiene la configurazione piu' piccola che supera gli scenari di servizio (base,
    presenza piena, un punto guasto); in mancanza, il criterio C5 dei report Y35 (si ferma
    dove altri 4 punti migliorano il servizio di meno di 0,5 punti: oltre il limite di kW
    o di finestra altre colonnine non servono altri veicoli)."""
    ac = _nome_ac([h.model_dump() for h in catalogo])
    cfg = {k: int(v) for k, v in config.items() if int(v) > 0}
    cfg.setdefault(ac, 0)
    ver = _verifica(gruppi, catalogo, policy, energia, cfg, tolleranza)
    provate = [(cfg, ver)]
    if ver["superata"]:
        # il minimo numero di punti AC che supera la verifica: prima si prova un punto in meno (il caso
        # piu' comune), poi si cerca per bisezione (con 100-400 auto un punto alla volta richiede
        # decine di verifiche settimanali e il calcolo non finisce in tempi utili)
        lo, hi = 0, cfg[ac]
        if hi > 1:
            prova = dict(cfg, **{ac: hi - 1})
            v = _verifica(gruppi, catalogo, policy, energia, prova, tolleranza)
            if v["superata"]:
                hi, cfg, ver = hi - 1, prova, v
            else:
                lo = hi - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if mid < 1:
                break
            prova = dict(cfg, **{ac: mid})
            v = _verifica(gruppi, catalogo, policy, energia, prova, tolleranza)
            if v["superata"]:
                hi, cfg, ver = mid, prova, v
            else:
                lo = mid
    else:
        # Prima verso il basso: oltre il limite di kW o di finestra meno punti servono
        # lo stesso (es. 50 kW per 30 auto: 8 punti valgono quanto 18).
        giu, v_giu = cfg, ver
        while giu[ac] > 1:
            # con flotte grandi si scende a passi del 10% dei punti (un punto alla volta cambia il
            # servizio meno della soglia e la discesa richiedeva decine di verifiche)
            prova = dict(giu, **{ac: max(1, giu[ac] - max(1, sum(int(x) for x in giu.values()) // 10))})
            v = _verifica(gruppi, catalogo, policy, energia, prova, tolleranza)
            # ci si ferma quando togliere un punto peggiora il servizio: nei giorni peggiori o in media
            # (con soste brevi i giorni peggiori possono essere a 0 per ogni numero di punti)
            if not _servizio_ok(v) and (_peggiore(v, True) < max(_peggiore(x, True) for _, x in provate) - 2.0
                                         or _servizio_base(v) < max(_servizio_base(x) for _, x in provate) - 2.0):
                break
            giu, v_giu = prova, v
            provate.append((giu, v_giu))
        fermo_tutti = fermo_servizio = 0
        aggiunti = 0
        while aggiunti < MAX_PUNTI_AC_AGGIUNTI * max(1, sum(int(x) for x in cfg.values()) // 10):
            # con flotte grandi si sale a passi del 10% dei punti, poi si torna giu' per bisezione
            passo = max(1, sum(int(x) for x in cfg.values()) // 10)
            aggiunti += passo
            prova = dict(cfg, **{ac: cfg[ac] + passo})
            if _capex_hw(prova, catalogo) > budget:
                break
            v = _verifica(gruppi, catalogo, policy, energia, prova, tolleranza)
            meglio_media = _servizio_base(v) >= _servizio_base(ver) + 0.3
            fermo_tutti = fermo_tutti + 1 if _peggiore(v) < _peggiore(ver) + 0.3 and not meglio_media else 0
            fermo_servizio = fermo_servizio + 1 if _peggiore(v, True) < _peggiore(ver, True) + 0.3 and not meglio_media else 0
            cfg, ver = prova, v
            provate.append((cfg, ver))
            if ver["superata"] or fermo_tutti >= 3 and (_servizio_ok(ver) or fermo_servizio >= 3):
                break
        if ver["superata"]:
            cfg, ver = _bisezione(gruppi, catalogo, policy, energia, tolleranza, ac, provate, cfg, ver,
                                  lambda v: v["superata"])
        if not ver["superata"]:
            servizio = [(c, v) for c, v in provate if _servizio_ok(v)]
            if servizio:
                cfg, ver = min(servizio, key=lambda cv: cv[0][ac])
                cfg, ver = _bisezione(gruppi, catalogo, policy, energia, tolleranza, ac, provate, cfg, ver, _servizio_ok)
            else:
                cfg, ver = _arresto_c5(gruppi, catalogo, policy, energia, provate, ac, tolleranza, budget)
    ver = dict(ver, scenari_non_superati=[sc["scenario"] for sc in ver["scenari"] if not _ok(sc)])
    return {k: v for k, v in cfg.items() if v > 0}, ver


def _bisezione(gruppi, catalogo, policy, energia, tolleranza, ac, provate, cfg, ver, ok):
    """Il minimo numero di punti AC che soddisfa ok(), tra il piu' grande provato che non lo soddisfa
    (sotto cfg) e cfg; serve quando si e' saliti a passi di piu' punti."""
    sotto = [c[ac] for c, v in provate if c[ac] < cfg[ac] and not ok(v)]
    lo, hi = (max(sotto) if sotto else cfg[ac] - 1), cfg[ac]
    while hi - lo > 1:
        mid = (lo + hi) // 2
        prova = dict(cfg, **{ac: mid})
        v = _verifica(gruppi, catalogo, policy, energia, prova, tolleranza)
        provate.append((prova, v))
        if ok(v):
            hi, cfg, ver = mid, prova, v
        else:
            lo = mid
    return cfg, ver


PASSO_C5_PUNTI = 4        # criterio C5 dei report Y35: quattro punti in piu'...
SOGLIA_C5_PCT = 0.5       # ...che migliorano il servizio di meno di 0,5 punti percentuali


def _servizio_base(ver: dict) -> float:
    return next(sc["copertura_media_pct"] for sc in ver["scenari"] if sc["scenario"] == "Base")


def _arresto_c5(gruppi, catalogo, policy, energia, provate, ac, tolleranza, budget):
    """Configurazione quando nessun numero di punti supera la verifica (limite di potenza o
    di finestra): il minimo numero di punti AC oltre il quale altri PASSO_C5_PUNTI punti
    migliorano il servizio medio di meno di SOGLIA_C5_PCT punti (criterio C5 dei report Y35).
    Oltre la saturazione della potenza altre colonnine non servono altri veicoli."""
    curva = {c[ac]: (c, v) for c, v in provate}
    modello = dict(provate[0][0])

    def punto(n):
        if n not in curva:
            prova = dict(modello, **{ac: n})
            if n < 1 or _capex_hw(prova, catalogo) > budget:
                return None
            curva[n] = (prova, _verifica(gruppi, catalogo, policy, energia, prova, tolleranza))
        return curva[n]

    def ferma(n):
        base = _servizio_base(punto(n)[1])
        oltre = [punto(m) for m in range(n + 1, n + PASSO_C5_PUNTI + 1)]
        oltre = [_servizio_base(x[1]) for x in oltre if x is not None]
        return not oltre or max(oltre) - base < SOGLIA_C5_PCT

    n = min(curva)
    if ferma(n):
        while n > 1 and punto(n - 1) is not None and ferma(n - 1):
            n -= 1
    else:
        while n < min(curva) + MAX_PUNTI_AC_AGGIUNTI and punto(n + 1) is not None:
            n += 1
            if ferma(n):
                break
    return punto(n)


def _verifica_base(gruppi, catalogo, policy, energia, config: dict, tolleranza: float) -> dict:
    """Solo gli scenari di servizio della verifica settimanale (piu' veloce, per lo stress test)."""
    scenari = [sc for sc in schemas.WeeklyCheckRequest.model_fields["scenari"].default_factory()
               if sc.nome in SCENARI_DI_SERVIZIO]
    v = engine.run_weekly_check(schemas.WeeklyCheckRequest(
        gruppi=gruppi, catalogo_hardware=catalogo, policy=policy, energia=energia,
        configurazione=schemas.HardwareConfig(quantita=config), tolleranza_min=tolleranza,
        settimane=_settimane(gruppi), scenari=scenari))
    base = v["scenari"][0]
    # stessi scenari di servizio del dimensionamento: media nel giorno normale (C1),
    # robustezza (C5) anche con presenza piena e con un punto AC guasto
    return dict(base, c5_robustezza_ok=all(sc["c5_robustezza_ok"] for sc in v["scenari"]))


def _stress_wallbox_non_usata(gruppi, catalogo, policy, energia, cfg, tolleranza, budget,
                              pct_casa: float, quota_non_usata_pct: float) -> Optional[dict]:
    """Stress test del caso peggiore (metodo del report del caso B): una quota di chi ha la
    wallbox ricarica comunque in sede. Non cambia il dimensionamento (giorno normale): dice il
    servizio della configurazione scelta in quel caso e i punti AC che servirebbero (minimo
    numero che supera C1 e C5 negli scenari di servizio (base, presenza piena, un punto
    guasto), o dove altri 4 punti migliorano di meno
    di 0,5 punti se la potenza non basta)."""
    if pct_casa <= 0 or quota_non_usata_pct <= 0:
        return None
    fattore = max(0.0, 1.0 - quota_non_usata_pct / 100.0)
    gruppi_wc = [g.model_copy(update={"pct_veicoli_con_casa": (g.pct_veicoli_con_casa or 0.0) * fattore})
                 for g in gruppi]
    ac = _nome_ac([h.model_dump() for h in catalogo])
    cache = {}

    def prova(n):
        if n not in cache:
            c = dict(cfg, **{ac: n})
            cache[n] = None if n < 1 or _capex_hw(c, catalogo) > budget else \
                _verifica_base(gruppi_wc, catalogo, policy, energia, c, tolleranza)
        return cache[n]

    def ok(n):
        v = prova(n)
        return v is not None and v["c1_servizio_ok"] is not False and v["c5_robustezza_ok"]

    n0 = cfg.get(ac, 0)
    attuale = prova(n0)
    # partenza: i punti scalati con i veicoli che caricano in sede (solo per velocita')
    quota_base = max(0.05, 1.0 - pct_casa / 100.0)
    n = max(n0, int(n0 * (1.0 - pct_casa * fattore / 100.0) / quota_base) - 2)
    if ok(n):
        while n > n0 and ok(n - 1):
            n -= 1
    else:
        while n < n0 + 3 * MAX_PUNTI_AC_AGGIUNTI and prova(n + 1) is not None:
            n += 1
            if ok(n):
                break
            if n >= n0 + 4 and prova(n)["copertura_media_pct"] - prova(n - 4)["copertura_media_pct"] < SOGLIA_C5_PCT:
                n -= 4      # potenza esaurita: altri punti non servono altri veicoli
                break
    return {
        "quota_wallbox_non_usata_pct": quota_non_usata_pct,
        "pct_casa_effettiva": round(pct_casa * fattore, 1),
        "servizio_con_configurazione_pct": attuale["copertura_media_pct"],
        "servizio_giorni_peggiori_pct": attuale["copertura_giorni_peggiori_pct"],
        "configurazione_necessaria": dict(cfg, **{ac: n}),
        "verifica_superata": ok(n),
        "punti_ac_in_piu": max(0, n - n0),
    }


def _punti_nuovi(cfg: dict, p: dict) -> dict:
    """Punti da installare: totale necessario meno i punti gia' presenti in sede (per tipo AC/DC).
    I DC esistenti si tolgono dalla taglia DC piu' piccola della configurazione."""
    out = dict(cfg)
    for tipo_dc, esistenti in ((False, p.get("punti_ac_esistenti", 0)), (True, p.get("punti_dc_esistenti", 0))):
        for k in sorted(out):
            if esistenti <= 0:
                break
            if ("DC" in k.upper()) == tipo_dc:
                tolti = min(esistenti, out[k])
                out[k] -= tolti
                esistenti -= tolti
    return {k: v for k, v in out.items() if v > 0}


def _capex_hw(config: dict, catalogo) -> float:
    prezzi = {h.nome: h.costo_acquisto_eur + h.costo_installazione_eur for h in catalogo}
    return float(sum(prezzi.get(k, 0.0) * int(v) for k, v in config.items()))


def _soluzione(sim: dict, config: dict) -> dict:
    """Simulazione nel formato di una soluzione dell'ottimizzatore (per il frontend)."""
    tl = sim.get("timeline_p_kw") or []
    k = sim.get("kpi", {})
    n_col = max(1, sum(int(q) for q in config.values()))
    sess = int(k.get("sessions_ac", 0) or 0) + int(k.get("sessions_dc", 0) or 0)
    return {
        "config": config, "kpi": k, "carbon": k.get("carbon"),
        "capex_eur": float(sim.get("capex_eur", 0.0)),
        "copertura_pct": float(sim.get("copertura_pct", 0.0)),
        "ammissibile": float(sim.get("copertura_pct", 0.0)) >= 99.0,
        "gap_kwh_da_coprire": None, "timeline_p_kw": tl,
        "capacity": {"sessions_total": sess, "sessions_ac": int(k.get("sessions_ac", 0) or 0),
                     "sessions_dc": int(k.get("sessions_dc", 0) or 0)},
        "picco_kw": round(max(tl), 1) if tl else 0.0,
        "utilizzo_colonnine": round(sess / n_col, 2),
        "verificata_settimanale": True,
    }


def _prezzo_energia(pct_casa: float, economia: dict) -> float:
    """Prezzo medio dell'energia: casa + sede secondo la readiness, piu' la quota pubblica."""
    base = prezzo_energia_da_readiness(pct_casa, economia["prezzo_energia_domestica_eur_kwh"],
                                       economia["prezzo_energia_aziendale_eur_kwh"],
                                       economia["prezzo_energia_pubblica_eur_kwh"], 100.0)
    q = economia["quota_ricarica_pubblica_pct"] / 100.0
    return (1.0 - q) * base + q * economia["prezzo_energia_pubblica_eur_kwh"]


# Una sosta di ricarica per strada: 20 minuti di ricarica (test ADAC) + 10 di deviazione e pagamento (stima Y35)
ORE_PER_SOSTA = 0.5


# Un'auto per un anno, giorno per giorno: stessa regola in chat, Excel e percorso guidato
_anno_auto = uso_auto.anno_auto


def _gt_gruppo(p: dict, tipo: str, giorni: int) -> list:
    """Giorni dell'anno di un'auto del gruppo (uso dell'auto, giorno tipo, km annui reali)."""
    if p["km_per_gruppo"]:
        km_g, reale = (p["km_giornalieri_bev"] if tipo == "BEV" else p["km_giornalieri_phev"]), None
    else:
        km_g, reale = p["km_giornalieri"], p.get("km_anno_reale")
    if p.get("km_totali_da_spesa"):
        # la spesa reale di carburante comprende gia' tutti i km dell'anno: i km del giorno tipo,
        # o di piu' se la spesa e' troppo alta per quei km (fattore dalla spesa, chat_engine.km_dalla_spesa)
        f = float(p.get("fattore_km_spesa") or 1.0)
        reale = km_g * giorni * f
        if f > 1.0:
            return uso_auto.giorni_tipo(p.get("uso_auto") or "casa_lavoro", km_g, giorni, reale)
        return uso_auto.giorni_tipo("casa_lavoro", km_g, giorni, reale)
    return uso_auto.giorni_tipo(p.get("uso_auto") or "casa_lavoro", km_g, giorni, reale)


def _economia_con_energia_non_servita(economia: dict) -> dict:
    """La parte dell'energia di sede che la sede non riesce a dare (quota_non_servita_sede) si carica
    alla colonnina pubblica: si somma alla quota pubblica, come nel confronto AC/DC."""
    u = float(economia.get("quota_non_servita_sede") or 0.0)
    if u <= 0:
        return economia
    q = float(economia["quota_ricarica_pubblica_pct"]) / 100.0
    return dict(economia, quota_ricarica_pubblica_pct=100.0 * (q + (1.0 - q) * u))


def _fasce_gruppo(p: dict, tipo: str, g: dict, giorni: int, piatto: bool = False) -> list:
    """Fasce di auto del gruppo per l'economia: [(quota di auto, giorni dell'anno, gruppo della fascia)].

    piatto=True: il solo giorno tipo in sede ogni giorno lavorativo (come la simulazione), per
    scalare l'energia simulata sui kWh dell'anno."""
    fasce = (p.get("fasce_km") or {}).get(tipo) or []
    n = sum(int(fa["n"]) for fa in fasce)
    if not fasce or n <= 0:
        gt = _gt_gruppo(p, tipo, giorni)
        if piatto:
            gt = [(next((k for k, _, t in gt if t == "lavoro"), 0.0), giorni, "lavoro")]
        return [(1.0, gt, g)]
    aut_g = g.get("autonomia_elettrica_km")
    # autonomia del gruppo nel caso base: negli scenari p["gruppi"] ha gia' l'autonomia dello
    # scenario, quindi la base arriva in "_autonomia_phev_base" (senza, il rapporto era sempre 1)
    aut_0 = p.get("_autonomia_phev_base") or next((float(x["autonomia_elettrica_km"]) for x in p["gruppi"]
                                                   if x["gruppo"] == tipo and x.get("autonomia_elettrica_km")), None)
    out = []
    for fa in fasce:
        gt = [(float(fa["km_giorno"]), giorni, "lavoro")] if piatto else [tuple(x) for x in fa["gt"]]
        gf = g
        if tipo == "PHEV" and fa.get("autonomia_km") and aut_g and aut_0:
            # autonomia della fascia (modelli reali), scalata come quella del gruppo negli scenari
            gf = dict(g, autonomia_elettrica_km=float(fa["autonomia_km"]) * float(aut_g) / aut_0)
        out.append((int(fa["n"]) / n, gt, gf))
    return out


def _risparmio_annuo(p: dict, economia: dict, piatto: bool = False) -> dict:
    """Risparmio a regime della sede: carburante evitato - energia elettrica (+ manutenzione, se indicata).

    Solo i veicoli da convertire: i plug-in gia' in flotta (n_*_esistenti) restano nel
    dimensionamento ma non nel risparmio. Tutti i km dell'anno secondo l'uso dell'auto
    (josa_core.uso_auto): giorni in sede, weekend e ferie, trasferte, auto per auto con e senza
    wallbox. BEV: tutti i km in elettrico. PHEV: la quota indicata dall'utente; altrimenti ogni
    giorno i km consentiti dalla batteria, il resto a carburante.
    Carburante evitato: dalla spesa reale (spesa_carburante_eur_anno) se indicata, altrimenti
    dai km con il consumo attuale. Prezzo dell'energia nei giorni in sede: medio da readiness
    domestica (casa + sede) con la quota pubblica; weekend a casa o, senza wallbox, in sede il
    lunedi'; oltre i km senza sosta alla colonnina veloce."""
    giorni = economia["giorni_lavorativi_anno"]
    bev = next((g for g in p["gruppi"] if g["gruppo"] == "BEV"), None)
    phev = next((g for g in p["gruppi"] if g["gruppo"] == "PHEV"), None)
    n_bev = p["n_bev"] - p["n_bev_esistenti"]
    n_phev = p["n_phev"] - p["n_phev_esistenti"]
    quota_ind = (economia["quota_elettrica_phev_pct"] / 100.0
                 if economia.get("quota_elettrica_phev_indicata") else None)
    p_en = _prezzo_energia(p["pct_casa"], economia)
    econ_bev = _economia_con_energia_non_servita(economia)
    w = max(0.0, min(1.0, p["pct_casa"] / 100.0))
    tot = {t: dict(km=0.0, km_el=0.0, km_carb=0.0, kwh=0.0, eur_kwh=0.0, kwh_veloce=0.0, soste=0.0, km_wk=0.0)
           for t in ("BEV", "PHEV")}
    per_auto = {}
    for tipo, g, n in (("PHEV", phev, n_phev), ("BEV", bev, n_bev)):
        if not g:
            continue
        fasce = _fasce_gruppo(p, tipo, g, giorni, piatto)
        media = dict.fromkeys(tot[tipo], 0.0)
        righe_fasce = []
        for peso, gt, gf in fasce:
            mf = dict.fromkeys(tot[tipo], 0.0)
            for con_wb, quota in ((True, w), (False, 1.0 - w)):
                if quota <= 0:
                    continue
                if tipo == "BEV":
                    a = _anno_auto(tipo, gt, gf, con_wb, quota_ind, _prezzo_energia(p["pct_casa"], econ_bev), econ_bev)
                else:
                    a = _anno_auto(tipo, gt, gf, con_wb, quota_ind, p_en, economia)
                for k_ in mf:
                    mf[k_] += quota * a[k_]
            for k_ in media:
                media[k_] += peso * mf[k_]
            righe_fasce.append({"quota_auto": round(peso, 4), "auto": round(peso * (p["n_bev"] if tipo == "BEV" else p["n_phev"]), 1),
                                "km_giorno": round(next((k for k, _, t in gt if t == "lavoro"), 0.0), 1),
                                "km_anno": round(mf["km"]), "km_elettrici_anno": round(mf["km_el"]),
                                "quota_elettrica_pct": round(100 * mf["km_el"] / mf["km"], 1) if mf["km"] else None,
                                "kwh_anno": round(mf["kwh"]), "kwh_ricarica_veloce_anno": round(mf["kwh_veloce"]),
                                "soste_ricarica_anno": round(mf["soste"], 1),
                                "autonomia_km": round(float(gf["autonomia_elettrica_km"]), 1) if tipo == "PHEV" and gf.get("autonomia_elettrica_km") else None})
        for k_ in media:
            tot[tipo][k_] += n * media[k_]
        gt0 = fasce[len(fasce) // 2][1] if len(fasce) > 1 else fasce[0][1]
        per_auto[tipo] = {"km_anno": round(media["km"]), "km_elettrici_anno": round(media["km_el"]),
                          "km_carburante_anno": round(media["km_carb"]), "km_weekend_anno": round(media["km_wk"]),
                          "kwh_anno": round(media["kwh"]), "soste_ricarica_anno": round(media["soste"], 1),
                          "giorni": [{"km": round(k, 1), "giorni": nn, "tipo": t} for k, nn, t in gt0],
                          "fasce": righe_fasce,
                          "origine_fasce": ((p.get("fasce_km") or {}).get(tipo) or [{}])[0].get("origine")}
    km_conv = tot["BEV"]["km"] + tot["PHEV"]["km"]
    kwh = tot["BEV"]["kwh"] + tot["PHEV"]["kwh"]
    eur_kwh = tot["BEV"]["eur_kwh"] + tot["PHEV"]["eur_kwh"]
    km_phev = tot["PHEV"]["km"]
    # Energia che la sede non riesce a dare (potenza, finestra, punti): le BEV la caricano su strada al
    # prezzo pubblico (gia' nel prezzo, vedi _economia_con_energia_non_servita), le PHEV senza wallbox
    # fanno quei km a carburante.
    u = float(economia.get("quota_non_servita_sede") or 0.0)
    if u > 0 and tot["PHEV"]["km_el"] > 0:
        corr = u * (1.0 - w) * tot["PHEV"]["km_el"]
        cons_p = float(phev["consumo_kwh_km"]) if phev else 0.17
        prezzo_p = tot["PHEV"]["eur_kwh"] / tot["PHEV"]["kwh"] if tot["PHEV"]["kwh"] else p_en
        tot["PHEV"]["km_el"] -= corr
        tot["PHEV"]["km_carb"] += corr
        tot["PHEV"]["kwh"] -= corr * cons_p
        tot["PHEV"]["eur_kwh"] -= corr * cons_p * prezzo_p
        kwh -= corr * cons_p
        eur_kwh -= corr * cons_p * prezzo_p
    quota = tot["PHEV"]["km_el"] / km_phev if km_phev else (
        (quota_ind if quota_ind is not None else 1.0))
    # litri evitati dal PHEV: il suo consumo a carburante (dichiarato o standard OBFCM)
    l100_phev = float(phev.get("consumo_benzina_l100km") or 7.4) if phev else 7.4
    p_carb = economia["prezzo_carburante_eur_l"]
    # carburante delle PHEV a batteria scarica: benzina, o gasolio per le PHEV diesel
    p_benz = p_carb if p.get("alimentazione_phev") == "diesel" else float(
        (p.get("oggi") or {}).get("prezzo_benzina_eur_l") or economia.get("prezzo_benzina_eur_l") or p_carb)
    spesa = p.get("spesa_carburante_eur_anno")
    if spesa and economia.get("carburante_iva_scorporata"):
        spesa = float(spesa) / 1.22        # spesa del cliente IVA inclusa: confronto senza IVA (vedi ipotesi)
    # Oggi: tutti i km dei veicoli da convertire con l'auto di oggi (gasolio, benzina o ibride plug-in
    # che caricano poco; spesa reale, se indicata)
    oggi = p.get("oggi") or {"tipo": "diesel", "l100km": economia["consumo_carburante_l100km"], "prezzo_eur_l": p_carb,
                             "quota_elettrica": 0.0, "consumo_kwh_km": 0.17, "prezzo_energia_eur_kwh": 0.0}
    q_oggi = float(oggi["quota_elettrica"])
    kwh_oggi = km_conv * q_oggi * float(oggi["consumo_kwh_km"])
    energia_oggi = kwh_oggi * float(oggi["prezzo_energia_eur_kwh"])
    if spesa and km_conv > 0:
        carburante_oggi = float(spesa)
        litri_oggi = carburante_oggi / float(oggi["prezzo_eur_l"])
    else:
        litri_oggi = km_conv * (1.0 - q_oggi) * float(oggi["l100km"]) / 100.0
        carburante_oggi = litri_oggi * float(oggi["prezzo_eur_l"])
    # Dopo: le PHEV fanno prima i km in batteria, il resto a benzina al loro consumo reale
    km_phev_carb = tot["PHEV"]["km_carb"]
    litri_phev = km_phev_carb * l100_phev / 100.0
    benzina_phev = litri_phev * p_benz
    litri_evitati = litri_oggi - litri_phev
    # IVA non detraibile su carburante ed energia (uso promiscuo: 60% dell'IVA) e' un costo vero
    k_iva = float(economia.get("k_iva_non_detraibile") or 1.0)
    carburante_oggi *= k_iva
    benzina_phev *= k_iva
    energia_oggi *= k_iva
    carburante_evitato = carburante_oggi - benzina_phev
    risparmio = carburante_evitato - (eur_kwh - energia_oggi / k_iva) * k_iva
    soste = tot["BEV"]["soste"]
    return {"kwh_anno": round(kwh), "litri_evitati_anno": round(litri_evitati),
            "carburante_evitato_eur_anno": round(carburante_evitato),
            "carburante_oggi_eur_anno": round(carburante_oggi), "benzina_phev_eur_anno": round(benzina_phev),
            "km_phev_a_carburante_anno": round(km_phev_carb),
            "km_convertiti_anno": round(km_conv), "km_elettrici_anno": round(tot["BEV"]["km_el"] + tot["PHEV"]["km_el"]),
            "litri_oggi_anno": round(litri_oggi), "litri_phev_anno": round(litri_phev),
            "flotta_oggi": oggi.get("tipo", "diesel"), "quota_elettrica_oggi_pct": round(q_oggi * 100, 1),
            "kwh_oggi_anno": round(kwh_oggi), "energia_oggi_eur_anno": round(energia_oggi),
            "combustibile_oggi": oggi.get("combustibile", "diesel"),
            "quota_non_servita_sede_pct": round(u * 100, 1),
            "quota_elettrica_phev_pct": round(quota * 100, 1),
            "veicoli_nel_risparmio": n_bev + n_phev,
            "base_carburante": "spesa reale" if spesa else "km x consumo",
            "prezzo_energia_medio_eur_kwh": round(eur_kwh / kwh, 4) if kwh else round(p_en, 4),
            "risparmio_energia_eur_anno": round(risparmio),
            # uso dell'auto: km fuori sede e ricarica per strada (le ore di sosta servono solo a
            # giustificare una DC in sede, non entrano nel risparmio: Pasquale, 27/12/2026)
            "uso_auto": p.get("uso_auto") or "casa_lavoro",
            "km_weekend_anno": round(tot["BEV"]["km_wk"] + tot["PHEV"]["km_wk"]),
            "kwh_ricarica_veloce_anno": round(tot["BEV"]["kwh_veloce"]),
            "soste_ricarica_strada_anno": round(soste),
            "ore_sosta_ricarica_anno": round(soste * ORE_PER_SOSTA, 1),
            "per_auto": per_auto}


def _flotta_sintesi(fm) -> dict | None:
    """Elenco flotta valutato per la sede: righe per modello e medie passate al motore."""
    if not fm:
        return None
    campi = ("testo", "n", "modello", "alimentazione", "carburante", "autonomia_wltp_km", "autonomia_reale_km",
             "km_giorno", "quota_elettrica_pct", "kwh_giorno", "litri_giorno", "fonte", "origine", "nota")
    return {"righe": [{k: r.get(k) for k in campi} for r in fm["righe"]],
            "medie": fm["sedi"][0]["campi_sede"] if fm.get("sedi") else {},
            "auto_totali": fm["auto_totali"], "auto_riconosciute": fm["auto_riconosciute"],
            "regola_phev": fm["regola_phev"], "catalogo_versione": fm["catalogo_versione"]}


def _n_wallbox(p: dict) -> int:
    """Wallbox domestiche: la quota pct_casa di ogni gruppo, arrotondata per gruppo (x,5 per eccesso)."""
    return int(sum(math.floor(g["n_veicoli"] * p["pct_casa"] / 100.0 + 0.5) for g in p["gruppi"])) if p["pct_casa"] > 0 else 0


def _mesi_conversione(p: dict) -> list:
    """Mese di conversione di ogni veicolo da convertire, dal calendario NLT; [] se non indicato.
    scadenze_nlt_mesi: un mese per veicolo. conversioni_per_anno: veicoli convertiti in ogni
    anno, distribuiti in modo uniforme nell'anno."""
    if p.get("scadenze_nlt_mesi"):
        return sorted(p["scadenze_nlt_mesi"])
    mesi = []
    for anno, k in enumerate(p.get("conversioni_per_anno") or []):
        k = int(round(k))
        mesi += [12 * anno + (j + 0.5) * 12.0 / k for j in range(k)] if k > 0 else []
    return mesi


ANTICIPO_INSTALLAZIONE_MESI = 3   # ogni scaglione si installa prima delle scadenze che lo richiedono


def _piano_temporale(mesi: list, n_esistenti: int, n_totale: int, capex: float, anni: int = 5):
    """(rampa del risparmio per anno, CAPEX per anno) dal calendario delle conversioni.

    Rampa: mesi-veicolo convertiti in ogni anno / (veicoli x 12). CAPEX: cresce con i plug-in
    in sede (gia' in flotta + convertiti entro fine anno + ANTICIPO mesi)."""
    n = len(mesi)
    rampa = [sum(min(12.0, max(0.0, 12 * (a + 1) - m)) for m in mesi) / (12.0 * n) for a in range(anni)]
    cum = [min(1.0, (n_esistenti + sum(1 for m in mesi if m < 12 * (a + 1) + ANTICIPO_INSTALLAZIONE_MESI))
               / max(1, n_totale)) for a in range(anni)]
    cum[-1] = 1.0
    quote = [cum[0]] + [max(0.0, cum[a] - cum[a - 1]) for a in range(1, anni)]
    capex_anni = [round(capex * q) for q in quote]
    while len(capex_anni) > 1 and capex_anni[-1] == 0:
        capex_anni.pop()
    return tuple(round(r, 4) for r in rampa), capex_anni


ANNI_PIANO = 5


def _flussi_mensili(mesi: list, n_veicoli: int, risparmio: float, capex_anni: list, anni: int = ANNI_PIANO) -> list:
    """Flusso netto mese per mese: ogni veicolo risparmia dal mese della sua scadenza (risparmio a
    regime / veicoli / 12); l'investimento di ogni anno si paga all'inizio dell'anno, prima delle
    scadenze che lo richiedono. Coerente con la rampa annuale (stessi mesi-veicolo)."""
    n = max(1, n_veicoli)
    out = []
    for t in range(12 * anni):
        quota = sum(min(1.0, max(0.0, t + 1 - m)) for m in mesi) / n
        inv = capex_anni[t // 12] if t % 12 == 0 and t // 12 < len(capex_anni) else 0.0
        out.append(risparmio / 12.0 * quota - inv)
    return out


def _flussi_mensili_da_rampa(rampa, risparmio: float, capex_anni: list, anni: int = ANNI_PIANO) -> list:
    """Come _flussi_mensili per una sede senza calendario: risparmio dell'anno spalmato sui 12 mesi."""
    out = []
    for t in range(12 * anni):
        a = t // 12
        r = rampa[a] if a < len(rampa) else 1.0
        inv = capex_anni[a] if t % 12 == 0 and a < len(capex_anni) else 0.0
        out.append(risparmio * r / 12.0 - inv)
    return out


def _payback_da_mensili(flussi: list, rete: float = 0.0) -> Optional[int]:
    """Primo mese in cui il cumulato (con l'eventuale adeguamento della rete al mese 0) torna >= 0."""
    cum = -rete
    negativo = cum < 0
    for t, f in enumerate(flussi):
        cum += f
        negativo = negativo or cum < 0
        # si rientra solo da un cumulato negativo: senza investimento e con risparmio negativo (es. auto
        # che caricano solo alla colonnina pubblica) il cumulato non e' mai >= 0 "da recuperare"
        if cum >= 0 and t > 0 and negativo:
            return t + 1
    if not negativo and sum(flussi) > 0:
        return 1   # nessun investimento da recuperare e risparmio positivo
    return None


def _business_case(capex: float, rete: float, risparmio: float, tasso: float, piano=None,
                   rete_inclusa: bool = True) -> dict:
    """Business case con e senza l'adeguamento della rete, sempre entrambi.
    Il risultato principale (payback_mesi, van_eur) include la rete se rete_inclusa
    (convenzione prudente, come nei report dei casi A e B), altrimenti no (caso C).
    Convenzione dei report Y35: flussi a fine anno (anche il CAPEX del primo anno)."""
    if piano:
        rampa, capex_anni = piano[0], piano[1]
        con_rete = [capex_anni[0] + rete] + capex_anni[1:]
        base = business_case_infrastruttura(capex_anni, risparmio, rampa_adozione=rampa, tasso_sconto=tasso, capex_a_t0=False)
        rete_bc = business_case_infrastruttura(con_rete, risparmio, rampa_adozione=rampa, tasso_sconto=tasso, capex_a_t0=False)
        extra = {"rampa_adozione": list(rampa), "capex_per_anno_eur": capex_anni, "da_calendario_nlt": True}
        if len(piano) > 2:
            # Calendario NLT: il rientro si conta mese per mese sulle scadenze (come i report);
            # cash flow, investimento e veicoli convertiti restano esposti anno per anno.
            flussi = piano[2] if isinstance(piano[2], list) and len(piano) == 4 and piano[3] == "flussi" else \
                _flussi_mensili(piano[2], piano[3], risparmio, capex_anni)
            base.payback_mesi = _payback_da_mensili(flussi)
            rete_bc.payback_mesi = _payback_da_mensili(flussi, rete)
            extra.update(payback_metodo="mensile", flussi_mensili_eur=[round(f, 2) for f in flussi])
            if not (len(piano) == 4 and piano[3] == "flussi"):
                extra["veicoli_convertiti_per_anno"] = [sum(1 for m in piano[2] if 12 * a <= m < 12 * (a + 1))
                                                        for a in range(ANNI_PIANO)]
    else:
        base = business_case_infrastruttura([capex], risparmio, tasso_sconto=tasso, capex_a_t0=False)
        rete_bc = business_case_infrastruttura([capex + rete], risparmio, tasso_sconto=tasso, capex_a_t0=False)
        extra = {"rampa_adozione": [0.30, 0.90, 1.00], "capex_per_anno_eur": [capex], "da_calendario_nlt": False}
    principale = rete_bc if rete_inclusa else base
    return dict(dataclasses.asdict(principale), **extra, adeguamento_rete_incluso=rete_inclusa,
                con_adeguamento_rete={"payback_mesi": rete_bc.payback_mesi, "van_eur": rete_bc.van_eur},
                senza_adeguamento_rete={"payback_mesi": base.payback_mesi, "van_eur": base.van_eur})


def _business_case_gruppo(sedi_out: list, profile: dict, capex_tot: float, risp_tot: float, tasso: float) -> dict:
    """Business case di gruppo. Con il calendario NLT per sede: somma dei CAPEX per anno e
    rampa pesata sul risparmio di ogni sede. Con il calendario solo a livello di flotta
    (campi generali conversioni_per_anno / scadenze_nlt_mesi): piano sul totale. Altrimenti
    rampa standard 30/90/100."""
    rete = sum(s["adeguamento_rete_eur"] for s in sedi_out)
    incl = all(s["business_case"]["adeguamento_rete_incluso"] for s in sedi_out)
    if any(s["business_case"]["da_calendario_nlt"] for s in sedi_out):
        anni = 5
        capex_anni = [0.0] * anni
        risp_anni = [0.0] * anni
        for s in sedi_out:
            bc, r = s["business_case"], s["economia"]["risparmio_a_regime_eur"]
            for i, c in enumerate(bc["capex_per_anno_eur"][:anni]):
                capex_anni[i] += c
            for i in range(anni):
                ramp = bc["rampa_adozione"]
                risp_anni[i] += r * (ramp[i] if i < len(ramp) else 1.0)
        rampa = tuple(x / risp_tot if risp_tot else 1.0 for x in risp_anni)
        flussi = [0.0] * (12 * anni)
        conv = [0] * anni
        for s in sedi_out:
            bc, r = s["business_case"], s["economia"]["risparmio_a_regime_eur"]
            f = bc.get("flussi_mensili_eur") or _flussi_mensili_da_rampa(bc["rampa_adozione"], r, bc["capex_per_anno_eur"], anni)
            flussi = [a + b for a, b in zip(flussi, f)]
            conv = [a + b for a, b in zip(conv, bc.get("veicoli_convertiti_per_anno") or [0] * anni)]
        while len(capex_anni) > 1 and capex_anni[-1] == 0:
            capex_anni.pop()
        out = _business_case(capex_tot, rete, risp_tot, tasso, (rampa, [round(c) for c in capex_anni], flussi, "flussi"), incl)
        out["veicoli_convertiti_per_anno"] = conv
        return out
    if len(sedi_out) > 1:
        flotta = dict(scadenze_nlt_mesi=_lista(profile.get("scadenze_nlt_mesi")),
                      conversioni_per_anno=_lista(profile.get("conversioni_per_anno")))
        mesi = _mesi_conversione(flotta)
        if mesi:
            n_es = sum(s["n_plugin_gia_in_flotta"] for s in sedi_out)
            n_tot = sum(s["n_phev"] + s["n_bev"] for s in sedi_out)
            rampa, capex_anni = _piano_temporale(mesi, n_es, n_tot, capex_tot)
            return _business_case(capex_tot, rete, risp_tot, tasso, (rampa, capex_anni, mesi, len(mesi)), incl)
    return _business_case(capex_tot, rete, risp_tot, tasso, rete_inclusa=incl)


VITA_UTILE_ANNI = 10          # vita utile di riferimento delle colonnine per il VAN di lungo periodo
ORIZZONTE_RIENTRO_ANNI = 15   # oltre i 5 anni del piano il rientro si cerca fino a qui


def _lungo_periodo(bc: dict, capex: float, rete: float, risparmio: float, tasso: float) -> dict:
    """VAN a 10 anni e rientro cercato fino a 15 anni, con la stessa rampa e lo stesso calendario
    dell'investimento del business case (come il report cliente)."""
    capex_anni = list(bc.get("capex_per_anno_eur") or [capex])
    if bc.get("adeguamento_rete_incluso"):
        capex_anni = [capex_anni[0] + rete] + capex_anni[1:]
    rampa = tuple(bc.get("rampa_adozione") or (0.3, 0.9, 1.0))
    r10 = business_case_infrastruttura(capex_anni, risparmio, anni=VITA_UTILE_ANNI, rampa_adozione=rampa,
                                       tasso_sconto=tasso, capex_a_t0=False)
    r15 = business_case_infrastruttura(capex_anni, risparmio, anni=ORIZZONTE_RIENTRO_ANNI, rampa_adozione=rampa,
                                       tasso_sconto=tasso, capex_a_t0=False)
    pb = bc.get("payback_mesi")
    return {"van_10_anni_eur": r10.van_eur,
            "payback_esteso_mesi": pb if pb is not None else r15.payback_mesi}


def _sedi_su_calendario_di_flotta(sedi_out: list, profile: dict, tasso: float) -> Optional[str]:
    """Calendario delle conversioni indicato solo per tutta la flotta (conversioni_per_anno o
    scadenze_nlt_mesi generali) e non per sede: il totale di gruppo segue quel calendario, quindi
    anche ogni sede lo segue, cosi' i risultati delle sedi sommano al totale.
    Regola: ogni sede converte la stessa quota dei suoi veicoli negli stessi mesi della flotta e
    paga il suo CAPEX con le stesse quote annue del gruppo. Restituisce la regola usata (testo) o None."""
    if len(sedi_out) < 2 or any(s["business_case"]["da_calendario_nlt"] for s in sedi_out):
        return None
    flotta = dict(scadenze_nlt_mesi=_lista(profile.get("scadenze_nlt_mesi")),
                  conversioni_per_anno=_lista(profile.get("conversioni_per_anno")))
    mesi = _mesi_conversione(flotta)
    if not mesi:
        return None
    n_es = sum(s["n_plugin_gia_in_flotta"] for s in sedi_out)
    n_tot = sum(s["n_phev"] + s["n_bev"] for s in sedi_out)
    rampa, quote = _piano_temporale(mesi, n_es, n_tot, 1.0e6)
    quote = [q / 1.0e6 for q in quote]

    def piano(capex):
        anni = [round(capex * q) for q in quote]
        anni[-1] = round(capex - sum(anni[:-1]))
        return (rampa, anni, mesi, len(mesi))

    for s in sedi_out:
        bc0 = s["business_case"]
        incl, rete = bc0["adeguamento_rete_incluso"], s["adeguamento_rete_eur"]
        pi = piano(s["capex_eur"])
        s["business_case"] = _business_case(s["capex_eur"], rete, s["economia"]["risparmio_a_regime_eur"],
                                            tasso, pi, incl)
        s["business_case"]["calendario_di_flotta"] = True
        for sc in s["scenari"].values():
            b = _business_case(s["capex_eur"], rete, sc["risparmio_a_regime_eur"], tasso, pi, incl)
            sc["payback_mesi"], sc["van_eur"] = b.get("payback_mesi"), b.get("van_eur")
    return ("calendario delle conversioni indicato per tutta la flotta: ogni sede converte la stessa quota "
            "dei suoi veicoli negli stessi mesi e paga il suo investimento con le stesse quote annue del gruppo")


def _riepilogo_sede(s: dict) -> dict:
    """Numeri chiave della sede, da soli (non cumulati con le altre sedi)."""
    bc = s["business_case"]
    return {"capex_eur": round(s["capex_eur"]), "risparmio_a_regime_eur": s["economia"]["risparmio_a_regime_eur"],
            "payback_mesi": bc.get("payback_mesi"), "payback_esteso_mesi": bc.get("payback_esteso_mesi"),
            "van_eur": bc.get("van_eur"), "van_10_anni_eur": bc.get("van_10_anni_eur"),
            "co2_netta_t_anno": s["scenari"]["base"]["co2_netta_t_anno"],
            "litri_evitati_anno": s["economia"].get("litri_evitati_anno"),
            "kwh_anno": s["economia"].get("kwh_anno")}


def _stress_gruppo(sedi_out: list) -> Optional[dict]:
    st = [(s, s["stress_wallbox_non_usata"]) for s in sedi_out if s.get("stress_wallbox_non_usata")]
    if not st:
        return None
    conta = lambda cfg, dc: sum(v for k, v in cfg.items() if ("DC" in k.upper()) == dc)
    return {
        "quota_wallbox_non_usata_pct": st[0][1]["quota_wallbox_non_usata_pct"],
        "punti_ac_necessari": sum(conta(x["configurazione_necessaria"], False) for _, x in st)
                              + sum(conta(s["configurazione_raccomandata"], False) for s in sedi_out if not s.get("stress_wallbox_non_usata")),
        "punti_ac_in_piu": sum(x["punti_ac_in_piu"] for _, x in st),
        "servizio_min_pct": min(x["servizio_con_configurazione_pct"] for _, x in st),
    }


def _infrastruttura(cfg: dict, nuovi: dict, p: dict) -> dict:
    """Costo della linea della sede per i punti nuovi. Con un preventivo indicato vale quello
    (tutto in quota fissa); con punti gia' installati si assume una linea nuova dedicata ai punti nuovi."""
    from josa_core.costo_infrastruttura import costo_infrastruttura_da_config, tipo_scavo_norm
    if p.get("costo_infrastruttura_eur") is not None:
        v = float(p["costo_infrastruttura_eur"])
        return {"totale_eur": v, "quota_fissa_eur": v, "quota_variabile_eur": 0.0, "min_eur": v, "max_eur": v,
                "voci": [], "categorie": {}, "da_preventivo": True, "ipotesi": None,
                "metodo": "Costo della linea indicato dal cliente (preventivo)."}
    if not any(v for v in nuovi.values()):
        return {"totale_eur": 0.0, "quota_fissa_eur": 0.0, "quota_variabile_eur": 0.0, "min_eur": 0.0, "max_eur": 0.0,
                "voci": [], "categorie": {}, "da_preventivo": False, "ipotesi": None, "metodo": "Nessun punto nuovo."}
    n_punti = int(sum(int(v) for v in cfg.values()))
    n_nuovi = int(sum(int(v) for v in nuovi.values()))
    soglia = int(ipotesi_y35.valore("soglia_punti_linea_forfait", 5))
    pieno = max(soglia, int(ipotesi_y35.valore("punti_linea_voce_per_voce", 8)))
    eur_punto = float(ipotesi_y35.valore("linea_forfait_eur_punto", 1500))
    scavo = tipo_scavo_norm(p.get("tipo_scavo"))
    quadro = p.get("quadro_capiente")
    quadro = None if quadro is None else bool(quadro)
    # distanza oltre quella coperta dalla quota (10 m dal contatore) o tipo di scavo indicati dal
    # cliente: computo voce per voce a qualunque taglia
    d_max = float(ipotesi_y35.valore("linea_forfait_distanza_max_m", 10))
    dati_cantiere = float(p.get("lunghezza_dorsale_m") or 0) > d_max or scavo is not None
    risposte = _risposte_cantiere(p.get("lunghezza_dorsale_m"), scavo, quadro)
    if n_punti < soglia and not dati_cantiere:
        v = round(eur_punto * n_nuovi, 2)
        return {"totale_eur": v, "quota_fissa_eur": 0.0, "quota_variabile_eur": v, "min_eur": v, "max_eur": v,
                "voci": [], "categorie": {}, "da_preventivo": False, "forfait_sede_piccola": True,
                "eur_per_punto": eur_punto, "punti_nuovi": n_nuovi, "metodo_linea": "quota budgettaria",
                "risposte_cantiere": risposte,
                "metodo": f"Sede con {n_punti} punti in totale (meno di {soglia}): linea elettrica come quota "
                          f"budgettaria di {_e(eur_punto)} € per punto nuovo, entro {d_max:g} m dal contatore.",
                "ipotesi": f"sede con meno di {soglia} colonnine ({n_punti}): il costo della linea è una quota budgettaria di "
                           f"{_e(eur_punto)} € a colonnina senza IVA ({_e(round(eur_punto * 1.22))} € con IVA), {_e(v)} €, per colonnine entro "
                           f"{d_max:g} m dal contatore, da confermare con il sopralluogo (un preventivo, una distanza "
                           f"oltre {d_max:g} m o il tipo di scavo indicati dal cliente prevalgono)"}
    calcola = lambda piccola: costo_infrastruttura_da_config(  # noqa: E731
        cfg, p["catalogo_hardware"], p["policy"], p.get("lunghezza_dorsale_m"), punti=nuovi,
        tipo_scavo=scavo, quadro_capiente=quadro, sede_piccola=piccola)
    try:
        out = calcola(n_punti < soglia)
        piccola = calcola(True) if soglia <= n_punti < pieno and dati_cantiere else None
    except ValueError as e:
        return {"totale_eur": 0.0, "quota_fissa_eur": 0.0, "quota_variabile_eur": 0.0, "min_eur": 0.0, "max_eur": 0.0,
                "voci": [], "categorie": {}, "da_preventivo": False, "metodo": str(e),
                "ipotesi": f"linea elettrica non stimata ({e}): esclusa dal CAPEX, da quotare"}
    out["da_preventivo"] = False
    out["risposte_cantiere"] = risposte
    out["metodo_linea"] = "voce per voce, sede piccola" if out.get("sede_piccola") else "voce per voce"
    L = out["dorsale"]["lunghezza_m"]
    if soglia <= n_punti < pieno:
        # passaggio graduale: da soglia a 'pieno' punti il peso del computo completo cresce in modo
        # lineare; il resto e' il valore da sede piccola (quota budgettaria se il cliente non ha dato
        # distanza o scavo, altrimenti computo da sede piccola)
        w = (n_punti - soglia + 1) / (pieno - soglia + 1)
        voce = out["totale_eur"]
        base_piccola = piccola["totale_eur"] if piccola else eur_punto * n_nuovi
        tot = round((1 - w) * base_piccola + w * voce, 2)
        k = tot / voce if voce else 0.0
        for x in out["voci"]:
            x["importo_eur"] = round(x["importo_eur"] * k, 2)
        out["categorie"] = {c: round(v * k, 2) for c, v in out["categorie"].items()}
        for c in ("ingegneria_eur", "oneri_sicurezza_eur", "sottototale_eur", "quota_fissa_eur", "quota_variabile_eur"):
            out[c] = round(out[c] * k, 2)
        out.update(totale_eur=tot, min_eur=round(tot * 0.75, 2), max_eur=round(tot * 1.25, 2),
                   metodo_linea="graduale", peso_voce_per_voce=round(w, 3), voce_per_voce_eur=voce,
                   quota_budgettaria_eur=round(eur_punto * n_nuovi, 2), eur_per_punto=eur_punto,
                   sede_piccola_eur=round(base_piccola, 2))
        rif = (f"il computo da sede piccola ({_e(base_piccola)} €)" if piccola else
               f"la quota budgettaria di {_e(eur_punto)} € a colonnina")
        out["ipotesi"] = (f"sede con {n_punti} colonnine (da {soglia} a {pieno - 1}): linea come media tra {rif} "
                          f"e il computo completo ({_e(voce)} €), con peso {w * 100:.0f}% al computo completo: "
                          f"{_e(tot)} € (±25%), da confermare con il sopralluogo; " + _testo_risposte(risposte))
        return out
    piccola_txt = (" (sede piccola: un quadretto, terra e segnaletica esistenti, protezioni e basamenti già "
                   "nell'installazione delle colonnine)") if out.get("sede_piccola") else ""
    out["ipotesi"] = (f"linea elettrica stimata voce per voce{piccola_txt}, {_e(out['totale_eur'])} € (±25%, colonnine escluse); "
                      + _testo_risposte(risposte) +
                      f"; punti in fila lungo il parcheggio ogni {out.get('passo_stalli_m', 2.5):g} m".replace(".", ","))
    return out


def _e(v: float) -> str:
    """Euro interi con il punto delle migliaia."""
    return f"{float(v):,.0f}".replace(",", ".")


def _risposte_cantiere(lunghezza, scavo, quadro) -> dict:
    """Le tre domande sul cantiere della sede: risposta del cliente o None (non lo sa)."""
    return {"lunghezza_dorsale_m": float(lunghezza) if lunghezza else None, "tipo_scavo": scavo,
            "quadro_capiente": quadro}


def _testo_risposte(r: dict) -> str:
    from josa_core.costo_infrastruttura import LUNGHEZZA_DORSALE_STANDARD_M, SCAVO
    parti = [f"distanza dal quadro {r['lunghezza_dorsale_m']:g} m (cliente)" if r["lunghezza_dorsale_m"] else
             f"distanza dal quadro non indicata: {LUNGHEZZA_DORSALE_STANDARD_M:g} m",
             f"{SCAVO[r['tipo_scavo']]['testo']} (cliente)" if r["tipo_scavo"] else
             "tipo di scavo non indicato: asfalto",
             ("quadro esistente con spazio e potenza liberi (cliente)" if r["quadro_capiente"] else
              "quadro esistente senza spazio o potenza liberi (cliente): quadro generale nuovo; potenza da verificare col distributore")
             if r["quadro_capiente"] is not None else "spazio nel quadro non indicato: quadro generale nuovo"]
    return ", ".join(parti)


def _normativa(p: dict, cfg: dict, cat: list) -> Optional[dict]:
    """Verifica DM 28/10/2025 della sede se i posti auto sono noti; None = da fare (mai 'verificato' senza dati)."""
    if p.get("n_posti_auto") is None:
        return None
    req = schemas.ComplianceDM2025Request(
        posti_auto=int(p["n_posti_auto"]), tipo_intervento=p.get("tipo_intervento") or "esistente",
        accesso_pubblico=bool(p.get("accesso_pubblico")),
        configurazione_da_verificare=schemas.HardwareConfig(quantita=cfg), catalogo_hardware=cat)
    out = engine.run_compliance_check(req)
    out["posti_auto"] = int(p["n_posti_auto"])
    out["tipo_intervento"] = req.tipo_intervento
    return out


def _lista(x) -> list:
    return [float(v) for v in x] if isinstance(x, (list, tuple)) else []


def _scenari_km(aut_base: Optional[float]) -> dict:
    """km in elettrico delle PHEV negli scenari prudente/base/ottimo (tabella ipotesi). Se il
    cliente ha indicato un'autonomia diversa dallo standard, gli scenari la scalano."""
    sc = dict(ipotesi_y35.valore("phev_autonomia_scenari_km", {"prudente": 80, "base": 105, "ottimo": 120}))
    if aut_base and sc.get("base") and abs(float(aut_base) - float(sc["base"])) > 0.05:
        k = float(aut_base) / float(sc["base"])
        sc = {n: round(float(v) * k, 1) for n, v in sc.items()}
    return {n: float(sc[n]) for n in ("prudente", "base", "ottimo")}


def _co2_da_economia(p, econ_par, e, sim, gruppi_co2, fuel_co2, carbon_co2) -> float:
    """CO2 con gli stessi km dell'economia: tutti i km dell'anno secondo l'uso dell'auto (weekend,
    trasferte) e i km in elettrico delle PHEV giorno per giorno (o la quota indicata). L'energia
    della simulazione (giorno tipo, ricarica piena ogni giorno) si scala sul rapporto tra i kWh
    dell'anno e quelli del solo giorno tipo; i km per gruppo sono le medie per giorno lavorativo."""
    giorni = float(econ_par["giorni_lavorativi_anno"])
    piatto = _risparmio_annuo(dict(p, uso_auto="casa_lavoro"), dict(econ_par, quota_elettrica_phev_indicata=False),
                              piatto=True)
    r = float(e["kwh_anno"]) / float(piatto["kwh_anno"]) if piatto["kwh_anno"] else 1.0
    per_auto = e.get("per_auto") or {}
    # Baseline = i veicoli di oggi da sostituire: stessi litri del risparmio (spesa reale o km x consumo),
    # gasolio o benzina; le plug-in gia' in flotta restano fuori (come nel risparmio).
    km_conv = float(e.get("km_convertiti_anno") or 0.0)
    litri = float(e.get("litri_oggi_anno") or 0.0)
    km_l_oggi = km_conv / litri if litri > 0 and km_conv > 0 else None
    comb = e.get("combustibile_oggi") or "diesel"
    esist = {"PHEV": int(p.get("n_phev_esistenti") or 0), "BEV": int(p.get("n_bev_esistenti") or 0)}
    gco2, kwh_tutti, kwh_conv = [], 0.0, 0.0
    for g in gruppi_co2:
        a = per_auto.get("PHEV" if g.gruppo == "PHEV" else "BEV" if g.gruppo == "BEV" else "")
        kwh_g = float(g.n_veicoli) * float(g.km_per_giro or 0) * float(g.consumo_kwh_km or 0)
        kwh_tutti += kwh_g
        if not a:
            gco2.append(g)
            kwh_conv += kwh_g
            continue
        n_conv = max(0, int(g.n_veicoli) - esist.get(g.gruppo, 0))
        kwh_conv += kwh_g * n_conv / max(1, int(g.n_veicoli))
        if n_conv <= 0:
            continue
        upd = {"km_per_giro": a["km_anno"] / giorni, "n_veicoli": n_conv, "baseline_combustibile": comb}
        if km_l_oggi:
            upd["baseline_km_l"] = km_l_oggi
        if g.gruppo == "PHEV":
            upd["autonomia_elettrica_km"] = a["km_elettrici_anno"] / giorni
        gco2.append(g.model_copy(update=upd))
    if not gco2:
        return 0.0
    quota_conv = kwh_conv / kwh_tutti if kwh_tutti > 0 else 1.0
    kpi = dict(sim["kpi"])
    for k_ in ("e_int", "e_home_private", "e_ext", "e_unserved"):
        if kpi.get(k_) is not None:
            kpi[k_] = float(kpi[k_]) * r * quota_conv
    res = engine._carbon_from_kpi(kpi, gco2, fuel_co2, carbon_co2, sim.get("timeline_p_kw"))
    netta = float(res["riduzione_netta_tco2e_anno"])
    # ibride plug-in di oggi: l'energia che caricano gia' oggi e' emessa anche nella baseline
    kwh_oggi = float(e.get("kwh_oggi_anno") or 0.0)
    if kwh_oggi > 0:
        en = res.get("energia_kwh") or {}
        pf = res.get("progetto_per_fonte_tco2e") or {}
        kwh_el = sum(float(en.get(x, 0.0)) for x in ("deposito_rete", "deposito_go", "deposito_fv", "domestica", "pubblica"))
        t_el = sum(float(pf.get(x, 0.0)) for x in ("deposito", "domestica", "pubblica"))
        fe = t_el / kwh_el if kwh_el > 0 else 0.0
        sconto = float((res.get("incertezza") or {}).get("sconto_applicato_pct") or 0.0)
        netta -= kwh_oggi * fe * (1.0 - sconto / 100.0)
    return netta


def _autonomia_phev_effettiva(p: dict) -> Optional[float]:
    """Km in elettrico al giorno che il piano usa davvero per le PHEV: la media delle fasce di auto
    con l'autonomia dall'elenco (modello o dato del cliente), altrimenti quella del gruppo."""
    phev = next((g for g in p["gruppi"] if g["gruppo"] == "PHEV"), None)
    if not phev:
        return None
    ff = (p.get("fasce_km") or {}).get("PHEV") or []
    n = sum(int(fa["n"]) for fa in ff if fa.get("autonomia_km"))
    if ff and n == sum(int(fa["n"]) for fa in ff) and n > 0:
        return round(sum(int(fa["n"]) * float(fa["autonomia_km"]) for fa in ff) / n, 1)
    return float(phev["autonomia_elettrica_km"]) if phev.get("autonomia_elettrica_km") else None


def _scenari_sede(p, econ_par, econ, bc, manut, capex, tasso, piano, economia, cfg, sim,
                  gruppi_co2, fuel_co2, carbon_co2) -> dict:
    """Prudente / base / ottimo: stesse colonnine e stesso CAPEX (si dimensiona sul base),
    cambiano i km in elettrico delle PHEV, quindi risparmio, payback e CO2."""
    phev = next((g for g in p["gruppi"] if g["gruppo"] == "PHEV"), None)
    aut_base = float(phev["autonomia_elettrica_km"]) if phev else None
    # km in elettrico mostrati: con l'autonomia di ogni auto dall'elenco, il piano usa la media delle
    # auto (non lo standard del gruppo); gli scenari la scalano nello stesso rapporto
    k_vis = (_autonomia_phev_effettiva(p) or aut_base) / aut_base if aut_base else 1.0
    punti = int(sum(int(v) for v in cfg.values()))
    out = {}
    # CO2 sempre con gli stessi km e litri dell'economia (veicoli di oggi, spesa reale, plug-in gia' in flotta esclusi)
    nuovo_calcolo = True
    for nome, km in _scenari_km(aut_base).items():
        if nome == "base" or not phev:
            e, b = econ, bc
            co2 = float(sim["kpi"].get("co2", 0.0))
            if nuovo_calcolo:
                co2 = _co2_da_economia(p, econ_par, e, sim, gruppi_co2, fuel_co2, carbon_co2)
        else:
            gr = [dict(g, autonomia_elettrica_km=km) if g["gruppo"] == "PHEV" else g for g in p["gruppi"]]
            p_sc = dict(p, gruppi=gr, _autonomia_phev_base=aut_base)
            e = _risparmio_annuo(p_sc, econ_par)
            b = _business_case(capex, p["adeguamento_rete_eur"], e["risparmio_energia_eur_anno"] + manut, tasso,
                               piano, economia["rete_nel_business_case"])
            if nuovo_calcolo:
                co2 = _co2_da_economia(p_sc, econ_par, e, sim, gruppi_co2, fuel_co2, carbon_co2)
            else:
                gco2 = [g.model_copy(update={"autonomia_elettrica_km": km}) if g.gruppo == "PHEV" else g for g in gruppi_co2]
                res = engine._carbon_from_kpi(dict(sim["kpi"]), gco2, fuel_co2, carbon_co2, sim.get("timeline_p_kw"))
                co2 = float(res["riduzione_netta_tco2e_anno"])
        out[nome] = {
            "autonomia_phev_km": round(km * k_vis, 1) if phev else None,
            "quota_elettrica_phev_pct": e["quota_elettrica_phev_pct"] if phev else None,
            "risparmio_a_regime_eur": round(e["risparmio_energia_eur_anno"] + manut),
            "litri_evitati_anno": e["litri_evitati_anno"],
            "payback_mesi": b.get("payback_mesi"), "van_eur": b.get("van_eur"),
            "co2_netta_t_anno": round(co2, 2),
            "capex_eur": capex, "punti": punti,
            "_business_case": b,
        }
    return out


def _costo_per_auto(p: dict, econ_par: dict, econ: Optional[dict] = None) -> list:
    """Costo dell'energia per un'auto media del gruppo, al giorno e all'anno, se ricarica sempre a
    casa, in azienda o alla colonnina pubblica, contro l'auto di oggi. Stessi km dell'anno del
    risparmio (uso dell'auto, fasce di km): PHEV prima la batteria, poi il carburante; BEV oltre i
    km senza sosta alla colonnina veloce (non cambia con il canale)."""
    giorni = econ_par["giorni_lavorativi_anno"]
    l100_oggi = econ_par["consumo_carburante_l100km"]
    p_carb = econ_par["prezzo_carburante_eur_l"]
    p_benz = p_carb if p.get("alimentazione_phev") == "diesel" else float(econ_par.get("prezzo_benzina_eur_l") or p_carb)
    p_veloce = float(ipotesi_y35.valore("prezzo_ricarica_veloce_eur_kwh", 0.656))
    canali = {"casa": econ_par["prezzo_energia_domestica_eur_kwh"],
              "azienda": econ_par["prezzo_energia_aziendale_eur_kwh"],
              "pubblica": econ_par["prezzo_energia_pubblica_eur_kwh"]}
    econ = econ or _risparmio_annuo(p, econ_par)
    out = []
    for g in p["gruppi"]:
        tipo = g["gruppo"]
        a = (econ.get("per_auto") or {}).get(tipo)
        if not a:
            continue
        km_anno, km_el = float(a["km_anno"]), float(a["km_elettrici_anno"])
        kwh = float(a["kwh_anno"])
        kwh_v = sum(float(f.get("kwh_ricarica_veloce_anno") or 0) * float(f["quota_auto"]) for f in a.get("fasce") or [])
        carb = (km_anno - km_el) * float(g.get("consumo_benzina_l100km") or 7.4) / 100.0 * p_benz if tipo == "PHEV" else 0.0
        oggi = km_anno * l100_oggi / 100.0 * p_carb
        riga = {"tipo": tipo, "km_giorno": round(km_anno / giorni, 1), "km_anno": round(km_anno),
                "km_elettrici_giorno": round(km_el / giorni, 1), "kwh_giorno": round(kwh / giorni, 2),
                "carburante_dopo_eur_giorno": round(carb / giorni, 2),
                "oggi_eur_giorno": round(oggi / giorni, 2), "oggi_eur_anno": round(oggi),
                "nota": "km dell'anno secondo l'uso dell'auto, divisi sui giorni lavorativi"}
        for c, prezzo in canali.items():
            ea = (kwh - kwh_v) * prezzo + kwh_v * p_veloce + carb
            riga[c] = {"prezzo_eur_kwh": prezzo, "eur_giorno": round(ea / giorni, 2), "eur_anno": round(ea),
                       "risparmio_eur_anno": round(oggi - ea)}
        out.append(riga)
    return out


KM_GIORNO_FASCIA = (30, 50, 80, 110, 150, 200, 250, 300)


def _gruppi_plugin_elettrica(p: dict) -> tuple:
    """Gruppi PHEV e BEV della sede (o i valori standard Y35 se la sede non li ha)."""
    phev = next((g for g in p["gruppi"] if g["gruppo"] == "PHEV"), None)
    if phev:
        # autonomia che il piano usa davvero (media delle auto dell'elenco), non lo standard del gruppo
        eff = _autonomia_phev_effettiva(p)
        if eff and abs(eff - float(phev.get("autonomia_elettrica_km") or 0)) > 0.05:
            phev = dict(phev, autonomia_elettrica_km=eff)
    phev = phev or {
        "gruppo": "PHEV", "consumo_kwh_km": chat_engine_PHEV("consumo_kwh_km"),
        "autonomia_elettrica_km": chat_engine_PHEV("autonomia_elettrica_km"),
        "consumo_benzina_l100km": chat_engine_PHEV("consumo_l100km")}
    bev = next((g for g in p["gruppi"] if g["gruppo"] == "BEV"), None) or {
        "gruppo": "BEV", "consumo_kwh_km": float(ipotesi_y35.valore("bev_consumo_kwh_km", 0.18))}
    return phev, bev


def _costo_anno_plugin_elettrica(p: dict, econ_par: dict, km_giorno: float, km_anno_reale: Optional[float] = None,
                                 quota_ind: Optional[float] = None) -> dict:
    """Carburante + energia dell'anno (IVA non detraibile compresa) di UNA auto della sede come
    plug-in e come elettrica, con l'uso dell'auto, i prezzi e le wallbox della sede. Stesse regole
    del risparmio: PHEV prima la batteria (o la quota_ind dei km in elettrico), poi il carburante."""
    giorni = econ_par["giorni_lavorativi_anno"]
    uso = p.get("uso_auto") or "casa_lavoro"
    phev, bev = _gruppi_plugin_elettrica(p)
    k_iva = float(econ_par.get("k_iva_non_detraibile") or 1.0)
    p_carb = econ_par["prezzo_carburante_eur_l"]
    p_benz = p_carb if p.get("alimentazione_phev") == "diesel" else float(econ_par.get("prezzo_benzina_eur_l") or p_carb)
    p_en = _prezzo_energia(p["pct_casa"], econ_par)
    w = max(0.0, min(1.0, p["pct_casa"] / 100.0))
    gt = uso_auto.giorni_tipo(uso, float(km_giorno), giorni, km_anno_reale)
    km = uso_auto.km_anno(gt)
    c = {"PHEV": 0.0, "BEV": 0.0}
    q_el = 0.0
    for con_wb, quota in ((True, w), (False, 1.0 - w)):
        if quota <= 0:
            continue
        a = _anno_auto("PHEV", gt, phev, con_wb, quota_ind, p_en, econ_par)
        c["PHEV"] += quota * (a["eur_kwh"] + a["km_carb"] * float(phev.get("consumo_benzina_l100km") or 7.4) / 100.0 * p_benz)
        q_el += quota * (a["km_el"] / a["km"] if a["km"] else 0.0)
        b = _anno_auto("BEV", gt, bev, con_wb, None, p_en, econ_par)
        c["BEV"] += quota * b["eur_kwh"]
    return {"km_anno": km, "plugin_eur_anno": c["PHEV"] * k_iva, "elettrica_eur_anno": c["BEV"] * k_iva,
            "quota_elettrica_plugin": q_el}


def _fascia_elettrica_plugin(p: dict, econ_par: dict) -> dict:
    """Quale auto conviene secondo i km: costo dell'anno (carburante + energia, IVA non detraibile
    compresa) di un'auto di oggi, plug-in ed elettrica per km del giorno in sede, con l'uso
    dell'auto, i prezzi e le wallbox della sede. Solo energia: il canone delle auto non c'e', per
    questo si dice oltre quanti km l'elettrica ripaga ogni 50 EUR/mese di canone in piu'."""
    uso = p.get("uso_auto") or "casa_lavoro"
    phev, _ = _gruppi_plugin_elettrica(p)
    k_iva = float(econ_par.get("k_iva_non_detraibile") or 1.0)
    p_carb = econ_par["prezzo_carburante_eur_l"]
    l100_oggi = econ_par["consumo_carburante_l100km"]
    righe = []
    for d in KM_GIORNO_FASCIA:
        c = _costo_anno_plugin_elettrica(p, econ_par, d)
        km = c["km_anno"]
        oggi = km * l100_oggi / 100.0 * p_carb
        righe.append({"km_giorno": d, "km_anno": round(km), "oggi_eur_anno": round(oggi * k_iva),
                      "plugin_eur_anno": round(c["plugin_eur_anno"]), "elettrica_eur_anno": round(c["elettrica_eur_anno"]),
                      "quota_elettrica_plugin_pct": round(100 * c["quota_elettrica_plugin"], 1),
                      "elettrica_meno_plugin_eur_anno": round(c["plugin_eur_anno"] - c["elettrica_eur_anno"])})
    soglie = {}
    for canone in (50, 100):
        soglia = None
        for r0, r1 in zip(righe, righe[1:]):
            v0, v1 = r0["elettrica_meno_plugin_eur_anno"], r1["elettrica_meno_plugin_eur_anno"]
            if v0 >= 12 * canone:
                soglia = r0["km_giorno"]
                break
            if v0 < 12 * canone <= v1:
                soglia = round(r0["km_giorno"] + (12 * canone - v0) / (v1 - v0) * (r1["km_giorno"] - r0["km_giorno"]))
                break
        soglie[str(canone)] = soglia
    return {"uso_auto": uso, "righe": righe, "km_giorno_soglia_per_canone_eur_mese": soglie,
            "autonomia_plugin_km": round(float(phev.get("autonomia_elettrica_km") or 0), 1),
            "nota": ("Solo carburante ed energia (IVA non detraibile compresa), con l'uso dell'auto, i prezzi e le "
                     "wallbox della sede; il canone delle auto non c'e'. La soglia e' il km al giorno oltre cui "
                     "l'elettrica risparmia sull'energia piu' della differenza di canone indicata.")}


def _righe_canoni(profile: dict, sede_in: dict, nome: str, nomi_sedi: list) -> list:
    """Offerte di noleggio del cliente per la sede: righe del foglio Auto (flotta_modelli) e modelli
    della chat con canone plug-in e canone elettrica. Una riga senza sede va alla sede se e' l'unica
    o se nessun'altra sede ha quel nome; le auto gia' in flotta non si confrontano."""
    righe, viste = [], set()
    fonti = list(sede_in.get("flotta_modelli") or []) + list(profile.get("flotta_modelli") or []) + \
        list(profile.get("modelli") or []) + list(sede_in.get("modelli") or [])
    norm = lambda x: str(x or "").strip().lower()  # noqa: E731
    for r in fonti:
        if not isinstance(r, dict) or r.get("gia_in_flotta"):
            continue
        cp, cb = r.get("canone_phev_mese_eur"), r.get("canone_bev_mese_eur")
        try:
            cp, cb = float(cp), float(cb)
        except (TypeError, ValueError):
            continue
        if cp <= 0 or cb <= 0:
            continue
        sede = norm(r.get("sede"))
        if sede and sede != norm(nome) and sede in {norm(x) for x in nomi_sedi}:
            continue
        if not sede and len(nomi_sedi) > 1 and norm(nome) != norm(nomi_sedi[0]):
            continue    # righe senza sede con piu' sedi: alla prima sede
        chiave = (r.get("riga"), r.get("testo") or r.get("nome"), cp, cb, r.get("km_anno"), sede)
        if chiave in viste:
            continue
        viste.add(chiave)
        righe.append(r)
    return righe


def _canoni_auto(p: dict, econ_par: dict, righe: list, quota_reale: float) -> list:
    """Per ogni offerta: canone in piu' dell'elettrica e quanto l'elettrica risparmia al mese su
    carburante ed energia rispetto alla plug-in, ai km di quell'auto. Due ipotesi per la plug-in:
    caricata ogni giorno (come nel piano) e caricata come le auto aziendali reali (quota_reale).
    Le colonnine in piu' non sono qui: le aggiunge il report con il confronto tutte elettriche."""
    giorni = econ_par["giorni_lavorativi_anno"]
    uso = p.get("uso_auto") or "casa_lavoro"
    quota_piano = (econ_par["quota_elettrica_phev_pct"] / 100.0
                   if econ_par.get("quota_elettrica_phev_indicata") else None)
    out = []
    for r in righe:
        km_anno = float(r.get("km_anno") or 0) or None
        if km_anno:
            km_g = uso_auto.km_giorno_da_anno(uso, km_anno, giorni)
        else:
            km_g = float(r.get("km_giorno") or r.get("km_giornalieri") or p["km_giornalieri"])
        piano = _costo_anno_plugin_elettrica(p, econ_par, km_g, km_anno, quota_piano)
        reale = _costo_anno_plugin_elettrica(p, econ_par, km_g, km_anno, quota_reale)
        cp, cb = float(r["canone_phev_mese_eur"]), float(r["canone_bev_mese_eur"])
        out.append({
            "auto": str(r.get("testo") or r.get("nome") or "Auto"), "n": int(r.get("n") or 1),
            "km_anno": round(piano["km_anno"]), "km_indicati": bool(km_anno or r.get("km_giorno")),
            "canone_plugin_eur_mese": cp, "canone_elettrica_eur_mese": cb,
            "canone_in_piu_eur_mese": round(cb - cp, 2),
            "elettrica_risparmia_eur_mese": round((piano["plugin_eur_anno"] - piano["elettrica_eur_anno"]) / 12.0, 2),
            "elettrica_risparmia_reale_eur_mese": round((reale["plugin_eur_anno"] - reale["elettrica_eur_anno"]) / 12.0, 2),
            "quota_elettrica_plugin_pct": round(100 * piano["quota_elettrica_plugin"], 1),
        })
    return out


def chat_engine_PHEV(k: str) -> float:
    from josa_core.chat_engine import PHEV_STD
    return float(PHEV_STD[k])


def _scenari_gruppo(sedi_out: list, profile: dict, tasso: float) -> dict:
    out = {}
    for nome in ("prudente", "base", "ottimo"):
        sedi_s = [dict(s, economia=dict(s["economia"], risparmio_a_regime_eur=s["scenari"][nome]["risparmio_a_regime_eur"]),
                       business_case=s["scenari"][nome]["_business_case"]) for s in sedi_out]
        capex = sum(s["capex_eur"] for s in sedi_out)
        risp = sum(s["scenari"][nome]["risparmio_a_regime_eur"] for s in sedi_out)
        b = _business_case_gruppo(sedi_s, profile, capex, risp, tasso)
        aut = [s["scenari"][nome]["autonomia_phev_km"] for s in sedi_out if s["scenari"][nome]["autonomia_phev_km"]]
        out[nome] = {"autonomia_phev_km": aut[0] if aut else None,
                     "risparmio_a_regime_eur": risp,
                     "litri_evitati_anno": sum(s["scenari"][nome]["litri_evitati_anno"] for s in sedi_out),
                     "payback_mesi": b.get("payback_mesi"), "van_eur": b.get("van_eur"),
                     "co2_netta_t_anno": round(sum(s["scenari"][nome]["co2_netta_t_anno"] for s in sedi_out), 2),
                     "capex_eur": capex, "punti": sum(s["scenari"][nome]["punti"] for s in sedi_out)}
    return out


# campo del profilo (chat) -> voce della tabella delle ipotesi
_VOCI_CLIENTE = {
    "prezzo_carburante_eur_l": "prezzo_gasolio_eur_l", "prezzo_benzina_eur_l": "prezzo_benzina_eur_l",
    "consumo_carburante_l100km": "auto_diesel_l100km", "presenza_pct": "presenza_pct",
    "prezzo_energia_aziendale_eur_kwh": "prezzo_energia_aziendale_eur_kwh",
    "prezzo_energia_domestica_eur_kwh": "prezzo_energia_domestica_eur_kwh",
    "prezzo_energia_pubblica_eur_kwh": "prezzo_energia_pubblica_eur_kwh",
    "costo_wallbox_casa_eur": "costo_wallbox_casa_eur",
    "autonomia_elettrica_km_phev": "phev_autonomia_elettrica_km",
    "consumo_carburante_phev_l100km": "phev_consumo_benzina_l100km",
    "consumo_kwh_km_phev": "phev_consumo_kwh_km", "consumo_kwh_km_bev": "bev_consumo_kwh_km",
}


def _tabella_ipotesi(profile: dict) -> list:
    """Tabella delle ipotesi dello studio: valore usato, fonte e data; origine 'cliente' se indicato."""
    usate = {}
    for campo, voce in _VOCI_CLIENTE.items():
        try:
            v = profile.get(campo)
            if v is not None and str(v).strip() != "":
                usate[voce] = float(v)
        except (TypeError, ValueError):
            pass
    # km in elettrico delle PHEV dall'elenco auto per auto (modello o dato del cliente): e' il valore del piano
    righe = [r for r in (profile.get("flotta_modelli") or []) if isinstance(r, dict)
             and str(r.get("alimentazione") or "").upper() == "PHEV" and r.get("autonomia_reale_km")]
    if righe and "phev_autonomia_elettrica_km" not in usate:
        n = sum(int(r.get("n") or 1) for r in righe)
        usate["phev_autonomia_elettrica_km"] = round(sum(int(r.get("n") or 1) * float(r["autonomia_reale_km"]) for r in righe) / n, 1)
    tab = ipotesi_y35.tabella(usate)
    aut = usate.get("phev_autonomia_elettrica_km")
    if aut:
        # gli scenari prudente / base / ottimo si scalano sul valore del cliente (come in _scenari_km)
        sc = _scenari_km(aut)
        for r in tab:
            if r["voce"] == "phev_autonomia_scenari_km" and isinstance(r.get("valore"), dict):
                std = "/".join(f"{float(v):g}" for v in r["valore"].values())
                r.update(valore={k: round(v) for k, v in sc.items()}, origine="cliente",
                         fonte=f"Standard Y35 ({std} km) scalato sul valore del cliente ({aut:g} km)")
    return tab


def _ipotesi_co2(economia: dict):
    """Consumo dell'auto sostituita e giorni d'uso per la CO2: gli stessi dell'economia."""
    l100 = float(economia.get("consumo_carburante_l100km") or 6.9)
    fuel = schemas.FuelCostsIn(diesel_km_l=round(100.0 / l100, 2),
                               diesel_eur_l=float(economia["prezzo_carburante_eur_l"]))
    carbon_in = schemas.CarbonAssumptionsIn(giorni_operativi_anno=int(economia["giorni_lavorativi_anno"]))
    return fuel, carbon_in


def _cfg_breve(cfg: dict) -> str:
    ac = sum(int(v) for k, v in cfg.items() if "DC" not in k.upper())
    dc = sum(int(v) for k, v in cfg.items() if "DC" in k.upper())
    return f"{ac} AC" + (f" + {dc} DC" if dc else "")


def _copertura_base(ver: dict) -> float:
    c = next((sc.get("copertura_media_pct") for sc in ver["scenari"] if sc["scenario"] == "Base"), None)
    return 100.0 if c is None else float(c)


def _parametri_costo_orario(economia: dict) -> tuple:
    """(costo centrale, [estremi]): il costo del cliente se indicato, altrimenti 43 EUR/h (punto medio
    Y35) con l'intervallo 35-51 EUR/h."""
    voce = ipotesi_y35._voci().get("costo_orario_lavoro_eur_h") or {}
    cli = economia.get("costo_orario_personale_eur")
    if cli:
        return float(cli), []
    return float(voce.get("valore", 43)), [float(voce[k]) for k in ("min", "max") if voce.get(k) is not None]


def _fuori_sede(k: dict) -> float:
    """Energia del giorno che la sede non da' (su strada o non caricata), senza contarla due volte:
    senza ricarica a casa e_ext comprende gia' la parte non servita, con la ricarica a casa no."""
    e_ext = float(k.get("e_ext", 0.0) or 0.0)
    rec = float(k.get("e_ext_recorded", e_ext) or 0.0)
    return max(e_ext, rec + float(k.get("e_unserved", 0.0) or 0.0))


def _costo_5_anni(cand: dict, p: dict, economia: dict, catalogo, domanda_kwh: float, tasso: float,
                  costi_orari: list) -> dict:
    """Costo totale a 5 anni (valore attuale) di una configurazione: colonnine nuove e linea,
    manutenzione, e l'energia che la sede non riesce a dare nelle settimane simulate, che si carica
    su strada al prezzo pubblico con il tempo di lavoro perso a ogni sosta. Nei giorni oltre 250 km
    una DC evita la sosta a chi riparte dalla sede dopo una sosta breve (quota indicata dal cliente)."""
    cfg, ver = cand["cfg"], cand["ver"]
    giorni = float(economia["giorni_lavorativi_anno"])
    k_iva = float(economia.get("k_iva_non_detraibile") or 1.0)
    p_sede = float(economia["prezzo_energia_aziendale_eur_kwh"])
    p_pub = float(economia["prezzo_energia_pubblica_eur_kwh"])
    minuti = float(ipotesi_y35.valore("minuti_persi_sosta_pubblica", 30))
    kwh_sosta = float(ipotesi_y35.valore("kwh_sosta_pubblica", 32))
    nuovi = _punti_nuovi(cfg, p)
    hw = _capex_hw(nuovi, catalogo)
    linea = _infrastruttura(cfg, nuovi, p)["totale_eur"]
    manut_x = {h.nome: float(h.costo_manutenzione_eur_anno or 0) for h in catalogo}
    manut = sum(manut_x.get(k, 0.0) * int(v) for k, v in cfg.items())
    # energia che la sede non da' (giorno tipo simulato per questa configurazione: caricata fuori
    # sede o non caricata), mai meno di quella che manca nelle settimane della verifica
    k_sim = cand.get("kpi") or {}
    fuori_giorno = _fuori_sede(k_sim)
    kwh_strada = max((1 - _copertura_base(ver) / 100.0) * domanda_kwh, fuori_giorno) * giorni
    soste = kwh_strada / kwh_sosta
    # giorni oltre 250 km: sosta evitata solo con almeno una DC
    km_g = float(p.get("km_giornalieri") or 0)
    g_lunghi = (float(ipotesi_y35.valore("giorni_oltre_250km_auto_anno", 25))
                if km_g > float(ipotesi_y35.valore("km_medi_soglia_giorni_oltre_250km", 91)) else 0.0)
    quota = economia.get("quota_partenze_brevi_pct")
    n_senza_wb = int(p.get("n_bev") or 0) * (1 - float(p.get("pct_casa") or 0) / 100.0)
    ha_dc = any("DC" in k.upper() and v for k, v in cfg.items())
    soste_lunghe = 0.0 if ha_dc or quota is None else n_senza_wb * g_lunghi * float(quota) / 100.0
    fa = sum(1 / (1 + tasso) ** t for t in range(1, 6))

    def tot(eur_h):
        sosta = kwh_sosta * (p_pub - p_sede) * k_iva + minuti / 60.0 * eur_h
        anno = manut + (kwh_strada / kwh_sosta + soste_lunghe) * sosta
        return hw + linea + anno * fa
    return {"configurazione": cfg, "servizio_ok": _servizio_ok(ver), "verifica_superata": bool(ver["superata"]),
            "scenari_non_superati": [sc["scenario"] for sc in ver["scenari"] if not _ok(sc)],
            "copertura_base_pct": round(_copertura_base(ver), 1), "colonnine_eur": round(hw), "linea_eur": round(linea),
            "manutenzione_eur_anno": round(manut), "kwh_su_strada_anno": round(kwh_strada),
            "soste_su_strada_anno": round(soste + soste_lunghe, 1), "ore_perse_anno": round((soste + soste_lunghe) * minuti / 60.0, 1),
            "totale_5_anni_eur": round(tot(costi_orari[0])),
            "totale_5_anni_per_costo_orario": {f"{x:g}": round(tot(x)) for x in costi_orari},
            "kwh_in_sede_giorno": round(float(k_sim.get("e_int", 0.0) or 0.0), 1),
            "ha_dc": ha_dc, "giorni_lunghi_contati": quota is not None and g_lunghi > 0,
            "giorni_lunghi_senza_dato": quota is None and g_lunghi > 0 and n_senza_wb > 0}


def _scegli_mix_ac_dc(gruppi, catalogo, policy, energia, cfg_opt: dict, cfg: dict, ver: dict,
                      tolleranza: float, budget: float, p: dict, economia: dict, tasso: float):
    """Mix AC/DC della sede scelto confrontando i costi, non per ordine di arrivo.

    Prima (ottimizzatore + verifica settimanale) una DC entrava come "un punto in piu'" quando
    migliorava il servizio di un giorno simulato, e la verifica toglieva o aggiungeva solo AC: la DC
    non veniva mai messa a confronto con le AC che avrebbe sostituito. Qui per ogni sede si
    costruiscono le configurazioni ammissibili: solo AC, e 1 o 2 DC delle due taglie piu' piccole
    (entro la potenza della sede) con le AC ridotte di nuovo al minimo che supera la stessa verifica.
    Vince il costo totale piu' basso a 5 anni (colonnine, linea, manutenzione, energia caricata su
    strada, ore di lavoro perse), tra quelle che servono la flotta negli scenari di servizio."""
    ac = _nome_ac([h.model_dump() for h in catalogo])
    dc_es = int(p.get("punti_dc_esistenti") or 0)
    dcs = sorted((h for h in catalogo if "DC" in h.nome.upper() and h.potenza_kw <= policy.p_rete_kw),
                 key=lambda h: h.potenza_kw)
    if not any(g.accetta_ricarica_dc for g in gruppi) or not dcs:
        return cfg, ver, None
    n_dc_cfg = sum(int(v) for k, v in cfg.items() if "DC" in k.upper())
    n_ac_cfg = int(cfg.get(ac, 0))
    # punti DC gia' installati: restano in tutte le configurazioni (sulla taglia piu' piccola)
    base_dc = {dcs[0].nome: dc_es} if dc_es else {}
    candidati = {}

    presenti = sum(int(g.n_veicoli or 0) * float(g.probabilita_utilizzo_pct or 100) / 100.0 for g in gruppi)
    n_tot = sum(int(g.n_veicoli or 0) for g in gruppi)

    def fino_al_servizio(c: dict, v: dict):
        """Se la ricerca del minimo si e' fermata senza servire la flotta (il servizio migliora di poco a
        ogni punto in piu', es. presenza al 100%), si aggiungono AC fino a superare gli scenari di
        servizio, poi si torna al minimo per bisezione: ogni numero di DC (0, 1, 2) si confronta con
        la sua migliore soluzione che serve davvero la flotta, non con una ricerca interrotta."""
        if _servizio_ok(v):
            return c, v
        provate = [(c, v)]
        while c[ac] < n_tot:
            prova_c = dict(c, **{ac: min(n_tot, c[ac] + max(2, math.ceil(c[ac] / 4)))})
            if _capex_hw(prova_c, catalogo) > budget:
                break
            c, v = prova_c, _verifica(gruppi, catalogo, policy, energia, prova_c, tolleranza)
            provate.append((c, v))
            if _servizio_ok(v):
                return _bisezione(gruppi, catalogo, policy, energia, tolleranza, ac, provate, c, v, _servizio_ok)
        return provate[0]

    def prova(start: dict):
        start = {k: v for k, v in start.items() if v > 0}
        c, v = _config_minima_verificata(gruppi, catalogo, policy, energia, dict(start, **{ac: max(1, start.get(ac, 1))}),
                                         tolleranza, budget)
        c = dict(c); c.setdefault(ac, 0)
        c, v = fino_al_servizio(c, v)
        c = {k: x for k, x in c.items() if x > 0}
        candidati[tuple(sorted(c.items()))] = {"cfg": c, "ver": v}
        return c
    # solo AC (oltre ai DC esistenti)
    # punto di partenza delle sole AC: le DC sostituite una per una, ma non meno di un punto ogni
    # max_ac_veicoli_per_punto auto presenti (l'ottimizzatore con flotte grandi propone molte DC)
    n_ac_min = math.ceil(presenti / max(1, int(policy.max_ac_veicoli_per_punto or 4)))
    if n_dc_cfg > dc_es:
        candidati[tuple(sorted(cfg.items()))] = {"cfg": cfg, "ver": ver}
        c_ac = prova(dict(base_dc, **{ac: max(n_ac_cfg + max(0, n_dc_cfg - dc_es), n_ac_min)}))
    else:
        # configurazione attuale = solo AC: se non serve la flotta, si sale fino al servizio
        c0, v0 = fino_al_servizio(dict(cfg, **{ac: int(cfg.get(ac, 0))}), ver)
        c_ac = {k: x for k, x in c0.items() if x > 0}
        candidati[tuple(sorted(c_ac.items()))] = {"cfg": c_ac, "ver": v0}
    n_ac_rif = int(c_ac.get(ac, 0))
    # 1 o 2 DC nuove delle due taglie piu' piccole, con le AC ridotte di nuovo
    for h in dcs[:2]:
        for n in (1, 2):
            start = dict(base_dc)
            start[h.nome] = start.get(h.nome, 0) + n
            # dal piu' basso tra le AC dell'ottimizzatore e quelle delle sole AC: la ricerca sale fino al
            # minimo che serve la flotta (partendo dall'alto si puo' fermare su un numero piu' grande)
            start[ac] = max(1, min(n_ac_rif, n_ac_cfg or n_ac_rif) - 3 * n)
            if tuple(sorted({k: v for k, v in start.items() if v > 0}.items())) in candidati:
                continue
            prova(start)
    # domanda di energia in sede (giorno tipo): dalla configurazione attuale
    sim = engine.run_simulate(schemas.SimulateRequest(gruppi=gruppi, catalogo_hardware=catalogo, policy=policy,
                                                      energia=energia, configurazione=schemas.HardwareConfig(quantita=c_ac)))
    k = sim["kpi"]
    domanda = float(k.get("e_int", 0.0)) + float(k.get("e_ext", 0.0))
    eur_h, estremi = _parametri_costo_orario(economia)
    costi_orari = [eur_h] + estremi
    for c in candidati.values():
        c["kpi"] = engine.run_simulate(schemas.SimulateRequest(
            gruppi=gruppi, catalogo_hardware=catalogo, policy=policy, energia=energia,
            configurazione=schemas.HardwareConfig(quantita=c["cfg"])))["kpi"]
    valutati = [_costo_5_anni(c, p, economia, catalogo, domanda, tasso, costi_orari) for c in candidati.values()]
    servono = [x for x in valutati if x["servizio_ok"]]
    # La verifica settimanale conta come servita anche l'energia caricata fuori sede: un furgone
    # che tra un giro e l'altro non fa in tempo a caricare in AC e va alla colonnina pubblica la
    # "supera". Per non scartare la soluzione che carica di piu' in sede, sono ammesse anche le
    # configurazioni che danno in sede piu' energia della migliore che supera la verifica;
    # l'energia caricata fuori sede di ciascuna e' un costo nel confronto.
    if servono:
        e_max = max(x["kwh_in_sede_giorno"] for x in servono)
        servono += [x for x in valutati if not x["servizio_ok"] and x["kwh_in_sede_giorno"] > e_max + 1.0]
    else:
        servono = valutati

    def migliore(lista, chiave=f"{eur_h:g}"):
        return min(lista, key=lambda x: (x["totale_5_anni_per_costo_orario"][chiave], sum(x["configurazione"].values())), default=None)
    scelta = migliore(servono)
    def dc_nuove(x):
        return sum(int(v) for k, v in x["configurazione"].items() if "DC" in k.upper()) - dc_es
    solo_ac = migliore([x for x in servono if dc_nuove(x) <= 0])
    con_dc = migliore([x for x in servono if dc_nuove(x) > 0])
    vince_per_costo = {f"{x:g}": ("con DC" if dc_nuove(migliore(servono, f"{x:g}")) > 0 else "solo AC") for x in costi_orari}
    diff = (con_dc["totale_5_anni_eur"] - solo_ac["totale_5_anni_eur"]) if (con_dc and solo_ac) else None
    # cosa dovrebbe cambiare perche' vinca l'altra: soste su strada evitate in piu' all'anno
    fa = sum(1 / (1 + tasso) ** t for t in range(1, 6))
    sosta = float(ipotesi_y35.valore("kwh_sosta_pubblica", 32)) * (float(economia["prezzo_energia_pubblica_eur_kwh"])
            - float(economia["prezzo_energia_aziendale_eur_kwh"])) * float(economia.get("k_iva_non_detraibile") or 1.0) \
        + float(ipotesi_y35.valore("minuti_persi_sosta_pubblica", 30)) / 60.0 * eur_h
    soste_pareggio = round(abs(diff) / fa / sosta) if diff else None
    # la migliore soluzione con 0, 1 e 2 DC nuove, una accanto all'altra (anche quando vincono le sole AC)
    per_dc = {}
    for n in (0, 1, 2):
        tutte = [x for x in valutati if max(0, dc_nuove(x)) == n]
        per_dc[str(n)] = migliore([x for x in tutte if x in servono]) or migliore(tutte)
    mix = {"candidati": sorted(valutati, key=lambda x: x["totale_5_anni_eur"]), "scelta": scelta["configurazione"],
           "per_numero_dc": per_dc,
           "migliore_solo_ac": solo_ac, "migliore_con_dc": con_dc, "differenza_dc_meno_ac_eur": diff,
           "vince": "con DC" if dc_nuove(scelta) > 0 else "solo AC", "vince_per_costo_orario": vince_per_costo,
           "costo_orario_eur": eur_h, "costo_orario_del_cliente": not estremi, "valore_sosta_eur": round(sosta, 2),
           "soste_anno_per_cambiare_esito": soste_pareggio, "configurazione_precedente": cfg,
           "domanda_sede_kwh_giorno": round(domanda, 1), "p_rete_kw": float(policy.p_rete_kw),
           "ore_finestra": round(max((g.tempo_disponibile_min or 0) for g in gruppi) / 60.0, 1),
           "erogabile_finestra_kwh": round(float(policy.p_rete_kw) * max((g.tempo_disponibile_min or 0) for g in gruppi) / 60.0)}
    c_sel = scelta["configurazione"]
    return c_sel, candidati[tuple(sorted(c_sel.items()))]["ver"], mix


def _con_dc_esistenti(cfg: dict, catalogo, gruppi, p: dict) -> dict:
    """I punti DC gia' installati restano nella configurazione (sulla taglia DC piu' piccola), cosi' la
    verifica e il confronto AC/DC li contano e servono meno AC nuove."""
    dc_es = int(p.get("punti_dc_esistenti") or 0)
    dcs = sorted((h for h in catalogo if "DC" in h.nome.upper()), key=lambda h: h.potenza_kw)
    if not dc_es or not dcs or not any(g.accetta_ricarica_dc for g in gruppi):
        return cfg
    n_dc = sum(int(v) for k, v in cfg.items() if "DC" in k.upper())
    if n_dc >= dc_es:
        return cfg
    out = dict(cfg)
    out[dcs[0].nome] = int(out.get(dcs[0].nome, 0)) + dc_es - n_dc
    return out


# La sede e' fattibile se supera gli scenari di servizio della verifica settimanale e da' almeno
# questa quota dell'energia richiesta in sede (il resto va su strada o a carburante).
SOGLIA_NON_SERVITA = 0.05
MARGINE_POTENZA = 0.75     # energia richiesta oltre il 75% di potenza x ore: la potenza e' il limite


def _fattibilita_fuori_sede(p: dict) -> dict:
    """Auto che non vengono in sede: non usano le colonnine della sede. Con la wallbox caricano a casa,
    senza caricano alla colonnina pubblica (regola di Pasquale, 28/12/2026; prezzo in _economia_fuori_sede)."""
    motivi = [] if p["fuori_sede"] == "con_wallbox" else [
        "Auto che non vengono in sede e senza wallbox a casa: caricano alla colonnina pubblica, al prezzo pubblico. "
        "Una wallbox a casa le farebbe risparmiare di più."]
    return {"fattibile": True, "quota_non_servita": 0.0, "copertura_pct": 100.0,
            "servizio_ok": True, "potenza_necessaria_kw": None, "motivi": motivi, "fuori_sede": p["fuori_sede"]}


def _economia_fuori_sede(p: dict, economia: dict) -> dict:
    """Prezzi per le auto che non vengono in sede: senza wallbox la ricarica 'di tutti i giorni' e' quella
    pubblica (elettriche e plug-in); con la wallbox e' quella di casa (pct_casa = 100)."""
    if p.get("fuori_sede") == "senza_wallbox":
        pub = economia["prezzo_energia_pubblica_eur_kwh"]
        return dict(economia, prezzo_energia_aziendale_eur_kwh=pub, prezzo_energia_domestica_eur_kwh=pub)
    return economia


def _adeguamento_fornitura(p: dict, fatt: dict, raccomandata: dict, policy) -> dict:
    """Aumento di potenza con il distributore indicato dal cliente: si conta solo se serve.
    Con il DLM la potenza della ricarica resta entro quella disponibile; l'aumento serve solo se la sede
    non riesce a dare l'energia per mancanza di potenza (picco al limite e copertura sotto il 99%, o
    stima di potenza insufficiente). Altrimenti l'importo resta in evidenza ma fuori da CAPEX e rientro."""
    rete = float(p.get("adeguamento_rete_eur") or 0)
    if p.get("fuori_sede") or rete <= 0 or p.get("adeguamento_rete_ipotesi"):
        return {}
    p_kw = float(policy.p_rete_kw or 0)
    picco = float(raccomandata.get("picco_kw") or 0)
    al_limite = p_kw > 0 and picco >= 0.95 * p_kw and float(fatt.get("copertura_pct") or 100) < 99.0
    serve = bool(fatt.get("potenza_necessaria_kw")) or al_limite
    info = {"indicato_eur": rete, "necessario": serve, "picco_dlm_kw": round(picco, 1), "potenza_kw": p_kw,
            "potenza_necessaria_kw": fatt.get("potenza_necessaria_kw")}
    if serve:
        return {"adeguamento_fornitura": info}
    return {"adeguamento_rete_eur": 0.0, "adeguamento_fornitura": info}


def _fattibilita(p: dict, ver: dict, sim: dict, policy, gruppi) -> dict:
    """Se il progetto serve davvero le auto, e se no perche': potenza, sosta troppo breve, km oltre
    l'autonomia di un'auto elettrica. Nessun costo inventato per la potenza in piu': solo i kW che
    servirebbero."""
    k = sim["kpi"]
    e_int = float(k.get("e_int", 0.0) or 0.0)
    fuori = _fuori_sede(k)
    dom = e_int + fuori
    cop = _copertura_base(ver)
    u = max(0.0, 1.0 - cop / 100.0, fuori / dom if dom > 0 else 0.0)
    if u < 0.01:
        u = 0.0
    servizio = _servizio_ok(ver)
    motivi, kw_serve = [], None
    ore = max((g.tempo_disponibile_min or 0) for g in gruppi) / 60.0
    if not p.get("notte_in_sede") and ore > 0:
        if dom > MARGINE_POTENZA * float(policy.p_rete_kw) * ore:
            kw_serve = math.ceil(dom / (MARGINE_POTENZA * ore) / 5.0) * 5
            motivi.append(f"Potenza insufficiente: servono {dom:,.0f} kWh al giorno in {ore:g} ore, con {policy.p_rete_kw:g} kW "
                          f"disponibili; servirebbero circa {kw_serve:g} kW (stima con margine per i cambi auto).".replace(",", "."))
    for g in gruppi:
        if g.gruppo == "BEV" and g.batteria_kwh and g.consumo_kwh_km:
            aut = float(g.batteria_kwh) * 0.7 / float(g.consumo_kwh_km)
            if float(g.km_per_giro or 0) * float(g.giri_per_veicolo_giorno or 1) > aut:
                motivi.append(f"Km oltre l'autonomia: {g.km_per_giro:g} km al giorno con una batteria di {g.batteria_kwh:g} kWh "
                              f"(circa {aut:,.0f} km utili): serve una ricarica in viaggio.".replace(",", "."))
        if g.gruppo in ("BEV", "PHEV") and not p.get("notte_in_sede"):
            kwh_auto = float(g.km_per_giro or 0) * float(g.consumo_kwh_km or 0)
            p_ac = float(g.potenza_max_ricarica_ac_kw or 7.4)
            if kwh_auto > 0 and (g.tempo_disponibile_min or 0) / 60.0 < kwh_auto / p_ac:
                motivi.append(f"Sosta troppo breve: {((g.tempo_disponibile_min or 0) / 60.0):g} ore in sede, a {p_ac:g} kW in AC "
                              f"servono {kwh_auto / p_ac:.1f} ore per {kwh_auto:.0f} kWh.")
    fattibile = servizio and u <= SOGLIA_NON_SERVITA
    if not fattibile:
        motivi.insert(0, f"La sede da' il {100 * (1 - u):.0f}% dell'energia richiesta"
                      + ("" if servizio else " e la verifica settimanale non e' superata")
                      + ": il resto e' caricato su strada al prezzo pubblico (le ibride plug-in lo fanno a carburante), "
                        "ed e' gia' tolto dal risparmio.")
    return {"fattibile": fattibile, "quota_non_servita": round(u, 4), "copertura_pct": round(100 * (1 - u), 1),
            "servizio_ok": servizio, "potenza_necessaria_kw": kw_serve, "motivi": motivi}


def scelta_colonnine_come_chat(req: "schemas.OptimizeRequest", opt: dict) -> dict:
    """Percorso guidato: le colonnine si scelgono con la stessa procedura della chat. Dalla migliore
    configurazione dell'ottimizzatore: minimo numero di AC che supera la verifica settimanale
    (_config_minima_verificata), poi confronto a 5 anni tra solo AC e 1-2 DC (_scegli_mix_ac_dc).
    La configurazione scelta diventa la prima soluzione; le altre restano come alternative.
    Restano gli ingressi del percorso guidato (policy, prezzi, catalogo): se sono diversi da quelli
    della chat, anche il numero di colonnine puo' esserlo."""
    from josa_core.chat_engine import STANDARD_Y35
    gruppi, policy = engine.applica_uso_auto(req.gruppi, req.policy)
    cat = req.catalogo_hardware
    cat_d = [h.model_dump() for h in cat]
    sol = opt.get("soluzioni") or []
    cfg0 = dict(sol[0]["config"]) if sol else {_nome_ac(cat_d): 1}
    tolleranza = float(STANDARD_Y35["tolleranza_tra_veicoli_min"])
    budget = float(req.budget_max_eur)
    det = float(getattr(req.fuel, "iva_detraibile_pct", 40.0))
    economia = {"giorni_lavorativi_anno": float(engine.simulation_mod.GIORNI_ANNO),
                "prezzo_energia_aziendale_eur_kwh": float(req.energia.prezzo_privato_eur_kwh),
                "prezzo_energia_pubblica_eur_kwh": float(req.energia.prezzo_pubblico_eur_kwh),
                "k_iva_non_detraibile": 1.0 + 0.22 * (1.0 - det / 100.0),
                "quota_partenze_brevi_pct": None, "costo_orario_personale_eur": None}
    n_bev = sum(int(g.n_veicoli) for g in gruppi if g.autonomia_elettrica_km is None)
    n_tot = max(1, sum(int(g.n_veicoli) for g in gruppi))
    casa = sum(int(g.n_veicoli) * float(g.pct_veicoli_con_casa or 0) / 100.0 for g in gruppi if g.ricarica_domestica)
    km = sum(float(g.km_per_giro) * float(g.giri_per_veicolo_giorno or 1) * int(g.n_veicoli) for g in gruppi) / n_tot
    p = {"catalogo_hardware": cat_d, "policy": policy.model_dump(), "km_giornalieri": km, "n_bev": n_bev,
         "pct_casa": 100.0 * casa / n_tot}
    tasso = float(STANDARD_Y35["tasso_sconto_pct"]) / 100.0
    cfg, ver = _config_minima_verificata(gruppi, cat, policy, req.energia, cfg0, tolleranza, budget)
    cfg, ver, mix = _scegli_mix_ac_dc(gruppi, cat, policy, req.energia, cfg0, cfg, ver, tolleranza, budget, p, economia, tasso)
    cfg = {k: int(v) for k, v in cfg.items() if int(v) > 0}
    sim = engine.run_simulate(schemas.SimulateRequest(
        gruppi=req.gruppi, catalogo_hardware=cat, policy=req.policy, fuel=req.fuel, energia=req.energia,
        carbon=req.carbon, configurazione=schemas.HardwareConfig(quantita=cfg)))
    k = sim["kpi"]
    tl = sim.get("timeline_p_kw") or []
    prima = {"config": cfg, "kpi": k, "carbon": sim.get("carbon"), "capex_eur": float(sim["capex_eur"]),
             "copertura_pct": float(sim["copertura_pct"]), "ammissibile": True, "gap_kwh_da_coprire": None,
             "timeline_p_kw": tl, "picco_kw": round(float(max(tl)), 1) if tl else 0.0}
    altre = [s for s in sol if {a: int(b) for a, b in s["config"].items() if int(b) > 0} != cfg]
    out = dict(opt)
    out["soluzioni"] = [prima] + altre
    out["scelta_colonnine"] = {
        "come_chat": True, "configurazione_ottimizzatore": cfg0, "configurazione_consigliata": cfg,
        "verifica_superata": bool(ver.get("superata")),
        "scenari_non_superati": [sc["scenario"] for sc in ver.get("scenari", []) if not _ok(sc)],
        "mix_ac_dc": None if mix is None else {x: mix.get(x) for x in (
            "vince", "differenza_dc_meno_ac_eur", "soste_anno_per_cambiare_esito", "costo_orario_eur")},
        "nota": ("Colonnine scelte come nella chat: minimo che supera la verifica settimanale, poi confronto "
                 "a 5 anni tra solo AC e con DC. Con gli stessi dati la chat da' lo stesso numero; se i dati "
                 "del percorso guidato sono diversi (presenza, auto per punto, prezzi) il numero e' indicativo."),
    }
    return out


def run_chat_analysis(profile: dict, catalogo: Optional[list] = None) -> dict:
    payload = profile_to_analysis_payload(profile, catalogo)
    economia, ipotesi = payload["economia"], list(payload["ipotesi"])
    tolleranza = economia["tolleranza_tra_veicoli_min"]
    tasso = economia["tasso_sconto_pct"] / 100.0

    fuel_co2, carbon_co2 = _ipotesi_co2(economia)

    sedi_out = []
    for p in payload["sedi"]:
        gruppi = [schemas.FleetGroup(**g) for g in p["gruppi"]]
        cat = [schemas.HardwareSpec(**h) for h in p["catalogo_hardware"]]
        policy = schemas.EnginePolicy(**p["policy"])
        energia = _energia(economia)
        if p.get("fuori_sede"):
            # auto che non vengono in sede: nessun punto, nessuna ottimizzazione ne' verifica di servizio
            opt = {"soluzioni": []}
            cfg = cfg0 = {_nome_ac(p["catalogo_hardware"]): 0}
            ver = _verifica(gruppi, cat, policy, energia, cfg, tolleranza)
            ver = dict(ver, superata=None, scenari_non_superati=[], non_applicabile=True)
            mix_ac_dc, stress_wb = None, None
        else:
            opt = engine.run_optimize(schemas.OptimizeRequest(
                gruppi=gruppi, catalogo_hardware=cat, policy=policy, energia=energia,
                budget_max_eur=p["budget_max_eur"], tipi_hardware_da_esplorare=p["tipi_hardware_da_esplorare"],
                beam_size=p["beam_size"], patience=p["patience"], max_steps=p["max_steps"]))
            top = (opt.get("soluzioni") or [None])[0]
            cfg0 = top["config"] if top else {_nome_ac(p["catalogo_hardware"]): 1}
            cfg0 = _con_dc_esistenti(cfg0, cat, gruppi, p)
            cfg, ver = _config_minima_verificata(gruppi, cat, policy, energia, cfg0,
                                                 tolleranza, p["budget_max_eur"])
            cfg, ver, mix_ac_dc = _scegli_mix_ac_dc(gruppi, cat, policy, energia, cfg0, cfg, ver, tolleranza,
                                                    p["budget_max_eur"], p, economia, tasso)
        sim = engine.run_simulate(schemas.SimulateRequest(
            gruppi=gruppi, catalogo_hardware=cat, policy=policy, energia=energia,
            configurazione=schemas.HardwareConfig(quantita=cfg)))
        if not p.get("fuori_sede"):
            stress_wb = _stress_wallbox_non_usata(gruppi, cat, policy, energia, cfg, tolleranza,
                                                  p["budget_max_eur"], p["pct_casa"],
                                                  economia["quota_wallbox_non_usata_pct"])
        # CO2 con le stesse ipotesi dell'economia dello studio (consumo dell'auto sostituita,
        # giorni lavorativi), non con i default del motore (10 km/l, 365 giorni), e su tutti i
        # km dell'anno: la presenza in sede vale solo per il dimensionamento delle colonnine
        gruppi_co2 = [g.model_copy(update={"probabilita_utilizzo_pct": None}) for g in gruppi]
        for kpi_x, tl_x in [(sim["kpi"], sim.get("timeline_p_kw"))] + [
                (x.get("kpi") or {}, x.get("timeline_p_kw")) for x in opt.get("soluzioni", [])]:
            if kpi_x:
                if kpi_x.get("co2_lorda_scarico") is not None:   # gasolio allo scarico, stesse ipotesi
                    kpi_x["co2_lorda_scarico"] = float(kpi_x["co2_lorda_scarico"]) * (
                        schemas.FuelCostsIn().diesel_km_l / fuel_co2.diesel_km_l) * (
                        carbon_co2.giorni_operativi_anno / float(ipotesi_y35.giorni_anno()))
                engine._attach_carbon(kpi_x, gruppi_co2, fuel_co2, carbon_co2, tl_x, policy.p_rete_kw)
        raccomandata = _soluzione(sim, cfg)
        altre = [s for s in opt.get("soluzioni", []) if s["config"] != cfg][:4]

        nuovi = _punti_nuovi(cfg, p)
        capex_hw = _capex_hw(nuovi, cat)
        n_wallbox = _n_wallbox(p)
        # wallbox domestiche nel CAPEX solo se le paga l'azienda
        capex_wallbox = n_wallbox * economia["costo_wallbox_casa_eur"] if economia["wallbox_a_carico_azienda"] else 0.0
        # Infrastruttura elettrica di sede (dorsale, quadri, linee, scavi; colonnine escluse) per i
        # punti nuovi, con il computo del report Muno; da preventivo se l'utente lo ha indicato.
        infra = _infrastruttura(cfg, nuovi, p)
        # L'adeguamento standard "rete interna" dei report (quadro, distribuzione ai punti, DLM) e' la
        # stessa opera che la linea elettrica calcola voce per voce: quando la linea e' stimata (o non
        # servono punti nuovi) non si somma. Resta solo l'adeguamento della fornitura col distributore,
        # se l'utente lo indica.
        if p["adeguamento_rete_ipotesi"] and (infra["totale_eur"] > 0 or not any(v for v in nuovi.values())
):
            p = dict(p, adeguamento_rete_eur=0.0, adeguamento_rete_ipotesi=False, adeguamento_nella_linea=True)
        # CAPEX = punti di sede + infrastruttura elettrica + wallbox domestiche; l'adeguamento della rete e' a parte
        capex = capex_hw + infra["totale_eur"] + capex_wallbox
        flex = _flessibilita_su_giorni(sim["kpi"].get("flessibilita") or {}, economia["giorni_lavorativi_anno"])
        # Con prezzi per fascia, l'energia in sede costa il prezzo medio pesato sulla curva
        # simulata di questa sede; senza fasce resta il prezzo in azienda (invariato).
        econ_par = (dict(economia, prezzo_energia_aziendale_eur_kwh=flex["prezzo_medio_sede_eur_kwh"])
                    if flex.get("attiva") else economia)
        # Energia che la sede non riesce a dare: nel risparmio si carica su strada (o a carburante per le
        # PHEV), come nel confronto AC/DC; la sede si segnala come non fattibile con il motivo.
        fatt = _fattibilita_fuori_sede(p) if p.get("fuori_sede") else _fattibilita(p, ver, sim, policy, gruppi)
        econ_par = _economia_fuori_sede(p, econ_par)
        # Adeguamento della fornitura (aumento di potenza col distributore): con il DLM serve solo se la
        # potenza disponibile non basta. Se il picco gestito dal DLM resta sotto la potenza e l'energia e'
        # servita, l'importo indicato non si conta (regola di Pasquale, 31/12/2026).
        p = dict(p, **_adeguamento_fornitura(p, fatt, raccomandata, policy))
        if fatt["quota_non_servita"] > 0:
            econ_par = dict(econ_par, quota_non_servita_sede=fatt["quota_non_servita"])
        econ = _risparmio_annuo(p, econ_par)
        manut = economia["risparmio_manutenzione_eur_anno"] * (p["n_phev"] + p["n_bev"]) / max(
            1, sum(s["n_phev"] + s["n_bev"] for s in payload["sedi"]))
        # manutenzione dei punti nuovi (catalogo): un costo di ogni anno, come nel percorso guidato
        manut_x = {h.nome: float(h.costo_manutenzione_eur_anno or 0) for h in cat}
        manut_col = sum(int(v) * manut_x.get(k, 0.0) for k, v in _punti_nuovi(cfg, p).items())
        risparmio = econ["risparmio_energia_eur_anno"] + manut - manut_col
        mesi = _mesi_conversione(p)
        n_es = p["n_bev_esistenti"] + p["n_phev_esistenti"]
        piano = None
        if mesi:
            # la quota fissa della linea (dorsale, quadri, opere comuni) si sostiene nel primo anno;
            # punti, quota variabile della linea e wallbox seguono le conversioni
            rampa, capex_anni = _piano_temporale(mesi, n_es, p["n_phev"] + p["n_bev"], capex - infra["quota_fissa_eur"])
            capex_anni[0] += round(infra["quota_fissa_eur"])
            piano = (rampa, capex_anni, mesi, len(mesi))
        bc = _business_case(capex, p["adeguamento_rete_eur"], risparmio, tasso, piano, economia["rete_nel_business_case"])
        scenari = _scenari_sede(p, econ_par, econ, bc, manut - manut_col, capex, tasso, piano, economia, cfg,
                                sim, gruppi_co2, fuel_co2, carbon_co2)
        costo_auto = _costo_per_auto(p, econ_par, econ)
        fascia_km = _fascia_elettrica_plugin(p, econ_par)
        sede_in = next((x for x in (profile.get("sedi") or []) if isinstance(x, dict)
                        and str(x.get("nome") or "") == str(p["nome"])), {})
        canoni = _canoni_auto(p, econ_par, _righe_canoni(profile, sede_in, p["nome"], [x["nome"] for x in payload["sedi"]]),
                              float(ipotesi_y35.valore("phev_quota_elettrica_aziendale_reale_pct", 15)) / 100.0)
        sedi_out.append({
            "nome": p["nome"], "n_phev": p["n_phev"], "n_bev": p["n_bev"], "pct_casa": p["pct_casa"],
            "fuori_sede": p.get("fuori_sede"), "sede_di": p.get("sede_di"), "auto_fuori_sede": p.get("auto_fuori_sede") or 0,
            "km_giornalieri": p["km_giornalieri"], "mix_dichiarato": p["mix_dichiarato"],
            "finestra": p["finestra"], "notte_in_sede": p["notte_in_sede"],
            "configurazione_ottimizzatore": cfg0, "configurazione_raccomandata": cfg,
            "mix_ac_dc": mix_ac_dc,
            "punti_esistenti": {"ac": p["punti_ac_esistenti"], "dc": p["punti_dc_esistenti"]},
            "punti_nuovi": nuovi,
            "energia_sede_kwh_giorno": round(float(sim["kpi"].get("e_int", 0.0)), 1),
            "copertura_pct": round(raccomandata["copertura_pct"], 1),
            "picco_kw": raccomandata["picco_kw"],
            "verifica_settimanale": ver,
            "fattibilita": fatt,
            "stress_wallbox_non_usata": stress_wb,
            "flessibilita": flex,
            "capex_hardware_eur": capex_hw, "n_wallbox_casa": n_wallbox, "capex_wallbox_casa_eur": capex_wallbox,
            "infrastruttura_eur": infra["totale_eur"], "infrastruttura": infra,
            "normativa": _normativa(p, cfg, cat),
            "adeguamento_rete_eur": p["adeguamento_rete_eur"],
            "adeguamento_rete_ipotesi": p["adeguamento_rete_ipotesi"], "capex_eur": capex,
            "adeguamento_fornitura": p.get("adeguamento_fornitura"),
            "economia": dict(econ, risparmio_manutenzione_eur_anno=round(manut), manutenzione_colonnine_eur_anno=round(manut_col),
                             risparmio_a_regime_eur=round(risparmio)),
            "business_case": bc, "n_plugin_gia_in_flotta": n_es,
            "scenari": scenari, "costo_per_auto": costo_auto, "fascia_elettrica_plugin": fascia_km, "canoni_auto": canoni,
            "flotta_modelli": _flotta_sintesi(p.get("flotta_modelli")),
            "budget_indicato": p["budget_indicato"],
            "soluzioni": [raccomandata] + altre,
            "payload_usato": {"gruppi": p["gruppi"], "catalogo_hardware": p["catalogo_hardware"],
                              "policy": p["policy"], "budget_max_eur": p["budget_max_eur"],
                              "fuel": fuel_co2.model_dump(),
                              "carbon": {"giorni_operativi_anno": carbon_co2.giorni_operativi_anno}},
        })
        af = p.get("adeguamento_fornitura")
        if af and not af["necessario"]:
            ipotesi.append(f"{p['nome']}: aumento di potenza col distributore ({af['indicato_eur']:,.0f} € indicati) non necessario: "
                           f"con il DLM il picco della ricarica e' {af['picco_dlm_kw']:,.0f} kW su {af['potenza_kw']:,.0f} kW disponibili; "
                           "escluso da CAPEX e rientro".replace(",", "."))
        elif af:
            ipotesi.append(f"{p['nome']}: aumento di potenza col distributore ({af['indicato_eur']:,.0f} €) necessario: "
                           f"con {af['potenza_kw']:,.0f} kW la sede non da' tutta l'energia anche con il DLM".replace(",", "."))
        if p["adeguamento_rete_ipotesi"]:
            ipotesi.append(f"{p['nome']}: adeguamento rete {p['adeguamento_rete_eur']:,.0f} € (ipotesi standard Y35, linea elettrica non stimata)".replace(",", "."))
        elif p.get("adeguamento_nella_linea"):
            ipotesi.append(f"{p['nome']}: impianto interno (quadri, dorsale, distribuzione, DLM) nella linea elettrica; "
                           "adeguamento della fornitura con il distributore non indicato: escluso, da verificare con il sopralluogo")
        if infra.get("ipotesi"):
            ipotesi.append(f"{p['nome']}: {infra['ipotesi']}")
        if mix_ac_dc and mix_ac_dc["migliore_con_dc"] and mix_ac_dc["migliore_solo_ac"]:
            a_, d_ = mix_ac_dc["migliore_solo_ac"], mix_ac_dc["migliore_con_dc"]
            ipotesi.append(f"{p['nome']}: mix AC/DC scelto sul costo totale a 5 anni: solo AC {_cfg_breve(a_['configurazione'])} "
                           f"{a_['totale_5_anni_eur']:,.0f} €, con DC {_cfg_breve(d_['configurazione'])} {d_['totale_5_anni_eur']:,.0f} € "
                           f"(ore perse a {mix_ac_dc['costo_orario_eur']:.0f} €/h)".replace(",", "."))
        if mix_ac_dc and any(x["giorni_lunghi_senza_dato"] for x in mix_ac_dc["candidati"]):
            ipotesi.append(f"{p['nome']}: quota di partenze dalla sede dopo una sosta breve nei giorni oltre 250 km non indicata: "
                           "nel confronto AC/DC i giorni lunghi non sono contati")
        if not fatt["fattibile"]:
            ipotesi.insert(0, f"ATTENZIONE {p['nome']}: progetto non fattibile cosi' com'e'. " + " ".join(fatt["motivi"]))
        elif fatt["motivi"]:
            ipotesi.append(f"{p['nome']}: " + " ".join(fatt["motivi"]))
        if p.get("spesa_km") and p["spesa_km"]["esito"] != "coerente":
            sk = p["spesa_km"]
            ipotesi.append(f"{p['nome']}: la spesa di carburante ({sk['spesa_senza_iva_eur']:,.0f} € senza IVA, {sk['litri_anno']:,.0f} litri) ".replace(",", ".")
                           + (f"corrisponde a {sk['l100km_implicito']:.1f} l/100 km sui km del giorno tipo, troppo per un'auto: comprende altri km "
                              f"(weekend, trasferte). Km dell'anno ricavati dai litri al consumo di {sk['l100km_riferimento']:g} l/100 km: "
                              f"{sk['km_anno']:,.0f} invece di {sk['km_giorno_tipo_anno']:,.0f}".replace(",", ".")
                              if sk["esito"] == "piu_km" else
                              f"corrisponde a soli {sk['l100km_implicito']:.1f} l/100 km sui km indicati: da verificare spesa o km"))
        if p.get("consumo_phev_adattato"):
            c_ = p["consumo_phev_adattato"]
            ipotesi.append((f"{p['nome']}: le auto di oggi consumano {c_['l100km_oggi_reale']:.1f} l/100 km "
                           + ("(dalla spesa di carburante e dai km)" if c_["origine"] == "spesa" else "(indicato dal cliente)")
                           + f" contro la media di {c_['l100km_oggi_standard']:g}: le ibride plug-in, sugli stessi percorsi, "
                           f"a batteria scarica sono contate a {c_['l100km_adattato']:.1f} l/100 km invece della media di "
                           f"{c_['l100km_standard']:g} (stesso rapporto)").replace(".", ","))
        if p.get("oggi") and p["oggi"]["tipo"] != "diesel":
            o = p["oggi"]
            ipotesi.append(f"{p['nome']}: auto di oggi " + (
                f"ibride plug-in che oggi fanno il {o['quota_elettrica'] * 100:g}% dei km in elettrico"
                + (" (indicato dal cliente)" if o["quota_elettrica_indicata"] else " (auto aziendali, ICCT e Fraunhofer ISI 2022)")
                + f", il resto a benzina a {o['l100km']:g} l/100 km: il risparmio e' solo quello in piu' rispetto a oggi"
                if o["tipo"] == "phev" else f"a benzina, {o['l100km']:g} l/100 km" + (" (cliente)" if o["l100km_cliente"] else " (OBFCM)")))
        elif p.get("oggi") and not p["oggi"]["indicato"]:
            ipotesi.append(f"{p['nome']}: auto di oggi non indicate: considerate a gasolio")
        if p.get("n_posti_auto") is None:
            ipotesi.append(f"{p['nome']}: posti auto non indicati, verifica del DM 28/10/2025 da fare")
        if p["notte_in_sede_ipotesi"]:
            ipotesi.append(f"{p['nome']}: " + (
                "di notte le auto restano in sede (non indicato)" if p["notte_in_sede"] else
                f"le auto lasciano la sede a fine finestra ({p['finestra'].split('-')[1]}): la ricarica in sede finisce entro quell'ora (non indicato)"))
        if p.get("flotta_modelli"):
            fm = p["flotta_modelli"]
            ipotesi.append(f"{p['nome']}: consumi e autonomie dai modelli reali dell'elenco flotta "
                           f"({fm['auto_riconosciute']} auto su {fm['auto_totali']} riconosciute nel catalogo Y35 "
                           f"del {fm['catalogo_versione']}; le altre con i valori standard)")
        if not p["mix_dichiarato"]:
            ipotesi.append(f"{p['nome']}: mix PHEV/BEV non indicato, tutti i veicoli trattati come "
                           f"{'PHEV' if p['n_phev'] else 'BEV'}")

    if any(s["n_wallbox_casa"] for s in sedi_out):
        ipotesi.append("wallbox domestiche a carico dell'azienda: nel CAPEX" if economia["wallbox_a_carico_indicato"] and economia["wallbox_a_carico_azienda"] else
                       "wallbox domestiche a carico dei dipendenti (o rimborso dei soli kWh): fuori dal CAPEX" if economia["wallbox_a_carico_indicato"] else
                       "chi paga le wallbox domestiche non indicato: incluse nel CAPEX (prudente)")

    capex_tot = sum(s["capex_eur"] for s in sedi_out)
    risp_tot = sum(s["economia"]["risparmio_a_regime_eur"] for s in sedi_out)
    gruppo = {
        "n_sedi": len(sedi_out),
        "n_veicoli": sum(s["n_phev"] + s["n_bev"] for s in sedi_out),
        "punti_ac": sum(v for s in sedi_out for k, v in s["configurazione_raccomandata"].items() if "DC" not in k.upper()),
        "punti_dc": sum(v for s in sedi_out for k, v in s["configurazione_raccomandata"].items() if "DC" in k.upper()),
        "punti_ac_nuovi": sum(v for s in sedi_out for k, v in s["punti_nuovi"].items() if "DC" not in k.upper()),
        "punti_dc_nuovi": sum(v for s in sedi_out for k, v in s["punti_nuovi"].items() if "DC" in k.upper()),
        "energia_sede_kwh_giorno": round(sum(s["energia_sede_kwh_giorno"] for s in sedi_out), 1),
        "capex_hardware_eur": sum(s["capex_hardware_eur"] for s in sedi_out),
        "n_wallbox_casa": sum(s["n_wallbox_casa"] for s in sedi_out),
        "capex_wallbox_casa_eur": sum(s["capex_wallbox_casa_eur"] for s in sedi_out),
        "infrastruttura_eur": round(sum(s["infrastruttura_eur"] for s in sedi_out), 2),
        "infrastruttura_min_eur": round(sum(s["infrastruttura"]["min_eur"] for s in sedi_out), 2),
        "infrastruttura_max_eur": round(sum(s["infrastruttura"]["max_eur"] for s in sedi_out), 2),
        "adeguamento_rete_eur": sum(s["adeguamento_rete_eur"] for s in sedi_out),
        "adeguamento_fornitura_non_necessario": [
            dict(s["adeguamento_fornitura"], nome=s["nome"]) for s in sedi_out
            if s.get("adeguamento_fornitura") and not s["adeguamento_fornitura"]["necessario"]],
        "capex_eur": capex_tot,
        "risparmio_a_regime_eur": risp_tot,
        "business_case": _business_case_gruppo(sedi_out, profile, capex_tot, risp_tot, tasso),
        "tutte_verificate": all(s["verifica_settimanale"]["superata"] for s in sedi_out if not s.get("fuori_sede")),
        "tutte_fattibili": all(s["fattibilita"]["fattibile"] for s in sedi_out),
        "sedi_non_fattibili": [{"nome": s["nome"], "motivi": s["fattibilita"]["motivi"]} for s in sedi_out if not s["fattibilita"]["fattibile"]],
        "stress_wallbox_non_usata": _stress_gruppo(sedi_out),
        "flessibilita": _flessibilita_gruppo(sedi_out),
        "scenari": _scenari_gruppo(sedi_out, profile, tasso),
    }
    for s_ in sedi_out:          # il business case di ogni scenario serve solo al totale di gruppo
        for sc_ in s_["scenari"].values():
            sc_.pop("_business_case", None)
    # Risultati per sede, non cumulati: ogni sede ha il suo rientro, VAN a 5 e 10 anni e CO2
    regola = _sedi_su_calendario_di_flotta(sedi_out, profile, tasso)
    if regola:
        ipotesi.append(f"Risultati per sede: {regola}")
    for s_ in sedi_out:
        s_["business_case"].update(_lungo_periodo(s_["business_case"], s_["capex_eur"], s_["adeguamento_rete_eur"],
                                                  s_["economia"]["risparmio_a_regime_eur"], tasso))
        s_["co2_netta_t_anno"] = s_["scenari"]["base"]["co2_netta_t_anno"]
        s_["riepilogo"] = _riepilogo_sede(s_)
    gruppo["business_case"].update(_lungo_periodo(gruppo["business_case"], capex_tot, gruppo["adeguamento_rete_eur"],
                                                  risp_tot, tasso))
    gruppo["co2_netta_t_anno"] = round(sum(s_["co2_netta_t_anno"] for s_ in sedi_out), 2)
    gruppo["per_sede"] = [dict(_riepilogo_sede(s_), nome=s_["nome"]) for s_ in sedi_out]

    tco = []
    modelli = [m for m in (profile.get("modelli") or []) if isinstance(m, dict) and m.get("nome")]
    if modelli:
        n_tot = max(1, gruppo["n_veicoli"])
        km_medio = sum(s["km_giornalieri"] * (s["n_phev"] + s["n_bev"]) for s in sedi_out) / n_tot \
            * economia["giorni_lavorativi_anno"]
        readiness = sum(s["pct_casa"] * (s["n_phev"] + s["n_bev"]) for s in sedi_out) / n_tot
        econ_tco = economia
        if gruppo["flessibilita"].get("attiva"):
            e_sedi = [(s["flessibilita"]["prezzo_medio_sede_eur_kwh"], s["energia_sede_kwh_giorno"]) for s in sedi_out]
            e_tot = sum(e for _, e in e_sedi)
            if e_tot > 0:
                econ_tco = dict(economia, prezzo_energia_aziendale_eur_kwh=sum(pz * e for pz, e in e_sedi) / e_tot)
        prezzo = _prezzo_energia(readiness, econ_tco)
        campi = {f.name for f in dataclasses.fields(ModelloVeicolo)}
        for m in modelli:
            mv = ModelloVeicolo(**{k: v for k, v in m.items() if k in campi})
            tco.append(dataclasses.asdict(tco_mensile_modello(
                mv, km_medio, economia["prezzo_carburante_eur_l"], prezzo,
                economia["quota_elettrica_phev_pct"] / 100.0)))

    prima = sedi_out[0]
    if all(x["economia"].get("base_carburante") == "spesa reale" for x in sedi_out):
        # con la spesa reale di ogni sede il consumo standard dell'auto di oggi non entra nel risparmio:
        # non si presenta come ipotesi del risultato
        ipotesi = [x for x in ipotesi if not x.startswith("consumo carburante attuale")]
    if any(x["economia"].get("manutenzione_colonnine_eur_anno") for x in sedi_out):
        ipotesi.append("Manutenzione dei punti di ricarica nuovi (catalogo, euro l'anno per punto) tolta dal risparmio "
                       "di ogni anno, come nel percorso guidato.")
    return {
        # Formato compatibile con il frontend (prima sede = vista di dettaglio)
        "soluzioni": prima["soluzioni"],
        "payload_usato": prima["payload_usato"],
        "profilo_conversazionale": profile,
        "ipotesi_tabella": _tabella_ipotesi(profile),
        "sedi": sedi_out,
        "gruppo": gruppo,
        "tco_modelli": tco,
        "ipotesi": ipotesi,
        "metodo": {
            "tolleranza_tra_veicoli_min": tolleranza,
            "tasso_sconto_pct": economia["tasso_sconto_pct"],
            "rampa_adozione": gruppo["business_case"]["rampa_adozione"],
            "quota_ricarica_pubblica_pct": economia["quota_ricarica_pubblica_pct"],
            "convenzione_flussi": "fine anno (come i report Y35)",
            "presenza_pct": economia["presenza_pct"],
            # ipotesi della CO2 (uguali all'economia dello studio)
            "co2_km_l_auto_sostituita": fuel_co2.diesel_km_l,
            "co2_giorni_anno": carbon_co2.giorni_operativi_anno,
        },
    }

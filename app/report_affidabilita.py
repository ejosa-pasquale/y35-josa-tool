"""Quanto e' sicuro ogni numero del report cliente.

Per ogni numero importante (investimento, risparmio, rientro, VAN, CO2, punti) il report dice su
cosa si basa (dato del cliente, preventivo, stima Y35) e in che intervallo puo' cadere. Poi indica
i dati da confermare che possono cambiare la decisione, ordinati per effetto sul VAN a 5 anni.

Gli intervalli usano solo le regole gia' presenti nel tool, dichiarate nel report:
- linea elettrica: valore centrale +-25% (computo voce per voce);
- colonnine e wallbox da listino Y35: +-25%, come la prova CAPEX +-25% della sensibilita';
  da preventivo o dato del cliente: nessun intervallo;
- ibride plug-in: km in elettrico degli scenari prudente / ottimo;
- prezzo dell'energia in sede: -20% / +20%, come la tabella di sensibilita' al prezzo;
- prezzo del carburante: -10% / +10% (prova di sensibilita' Y35, non una previsione).
Una variabile alla volta per i dati da confermare; tutte insieme per l'intervallo complessivo.
"""
from __future__ import annotations

from typing import Callable, Optional

K_LISTINO = 0.25       # colonnine e wallbox da listino: stessa ampiezza della prova CAPEX +-25%
K_ENERGIA = 0.20       # prezzo dell'energia in sede: come la tabella di sensibilita'
K_CARBURANTE = 0.10    # prezzo del carburante: prova di sensibilita'


def _catalogo_da_listino(sedi: list) -> bool:
    """True se i costi delle colonnine sono quelli del listino Y35 (non un preventivo del cliente)."""
    try:
        from josa_core.chat_engine import CATALOGO_SEDE_STD
    except Exception:  # pragma: no cover
        return True
    std = {h["nome"]: h["costo_acquisto_eur"] + h["costo_installazione_eur"] for h in CATALOGO_SEDE_STD}
    for s in sedi:
        for h in (s.get("payload_usato") or {}).get("catalogo_hardware") or []:
            prezzo = float(h.get("costo_acquisto_eur") or 0) + float(h.get("costo_installazione_eur") or 0)
            if h.get("nome") in std and abs(prezzo - std[h["nome"]]) > 1.0:
                return False
    return True


def _origine(profilo: dict, chiave: str) -> str:
    return "dato del cliente" if profilo.get(chiave) not in (None, "") else "stima Y35"


def calcola(analisi: dict, profilo: dict, econ: dict, capex: float, risparmio: float, van: Optional[float],
            payback: Optional[int], variante: Callable, kwh_sede_anno: float, carb_evitato: float,
            co2: Optional[dict] = None, casa: Optional[list] = None) -> dict:
    """variante(k_capex, k_risp) -> {"payback_mesi", "van_eur", "payback_esteso_mesi"} con la stessa
    rampa e lo stesso calendario del piano."""
    g = analisi.get("gruppo") or {}
    sedi = analisi.get("sedi") or []
    fis = [s for s in sedi if not s.get("fuori_sede")]
    scen = g.get("scenari") or {}
    linea = float(g.get("infrastruttura_eur") or 0)
    linea_prev = [s["nome"] for s in fis if (s.get("infrastruttura") or {}).get("da_preventivo")]
    hw = float(g.get("capex_hardware_eur") or 0)
    wb = float(g.get("capex_wallbox_casa_eur") or 0)
    listino = _catalogo_da_listino(fis)
    wb_cliente = profilo.get("costo_wallbox_casa_eur") not in (None, "")
    p_sede = float(econ.get("prezzo_energia_aziendale_eur_kwh") or 0)
    spesa_cliente = any(s.get("spesa_carburante_eur_anno") for s in (profilo.get("sedi") or []) if isinstance(s, dict)) \
        or profilo.get("spesa_carburante_eur_anno")
    elenco = [r for r in (profilo.get("flotta_modelli") or []) if isinstance(r, dict)]
    km_elenco = bool(elenco) and all(r.get("km_anno") for r in elenco)

    # voci incerte: (nome, valore usato, origine, delta capex (basso, alto), delta risparmio (basso, alto),
    #               van (sfavorevole, favorevole) se gia' calcolato, come confermarlo, dato confermabile?)
    voci = []
    stimate = [s for s in fis if float(s.get("infrastruttura_eur") or 0) > 0 and not (s.get("infrastruttura") or {}).get("da_preventivo")]
    linea_st = sum(float(s["infrastruttura_eur"]) for s in stimate)
    if linea_st > 0:
        lo = sum(float((s.get("infrastruttura") or {}).get("min_eur") or s["infrastruttura_eur"]) for s in stimate)
        hi = sum(float((s.get("infrastruttura") or {}).get("max_eur") or s["infrastruttura_eur"]) for s in stimate)
        linea = linea_st
        if True:
            voci.append(dict(nome="Costo della linea elettrica (dorsale, quadri, scavi)"
                             + (f" a {', '.join(s['nome'] for s in stimate)}" if len(stimate) < len(fis) else ""),
                             usato=f"{linea:,.0f} €".replace(",", "."),
                             origine="stima Y35 voce per voce, ±25%", d_capex=(lo - linea, hi - linea), d_risp=(0, 0),
                             conferma="preventivo dopo il sopralluogo (distanza dal quadro, tipo di scavo, spazio nel quadro)",
                             confermabile=True))
    if hw > 0 and listino:
        voci.append(dict(nome="Costo delle colonnine installate", usato=f"{hw:,.0f} €".replace(",", "."), origine="listino Y35, ±25%",
                         d_capex=(-K_LISTINO * hw, K_LISTINO * hw), d_risp=(0, 0),
                         conferma="preventivo dell'installatore", confermabile=True))
    if wb > 0 and not wb_cliente:
        voci.append(dict(nome="Costo delle wallbox domestiche", usato=f"{wb:,.0f} €".replace(",", "."), origine="listino Y35, ±25%",
                         d_capex=(-K_LISTINO * wb, K_LISTINO * wb), d_risp=(0, 0),
                         conferma="preventivo per tipo di abitazione (box, posto auto condominiale)", confermabile=True))
    pr, ot, ba = scen.get("prudente"), scen.get("ottimo"), scen.get("base")
    if pr and ot and ba and ba.get("autonomia_phev_km") and pr.get("risparmio_a_regime_eur") != ba.get("risparmio_a_regime_eur"):
        aut_elenco = any(str(r.get("alimentazione") or "").upper() == "PHEV" and r.get("autonomia_reale_km") for r in elenco)
        voci.append(dict(nome="Km in elettrico al giorno delle ibride plug-in (ricarica ogni giorno)",
                         usato=f"{ba['autonomia_phev_km']:.0f} km",
                         origine=("dato del cliente, da misurare" if aut_elenco or profilo.get("autonomia_elettrica_km_phev")
                                  else "stima Y35 (standard)"),
                         d_capex=(0, 0),
                         d_risp=(float(pr["risparmio_a_regime_eur"]) - risparmio, float(ot["risparmio_a_regime_eur"]) - risparmio),
                         van=(pr.get("van_eur"), ot.get("van_eur")),
                         conferma=f"dati delle colonnine dei primi 3 mesi: ricariche al giorno per auto "
                                  f"(scenari {pr['autonomia_phev_km']:.0f} e {ot['autonomia_phev_km']:.0f} km)",
                         confermabile=True))
    if kwh_sede_anno > 0 and p_sede > 0:
        d = K_ENERGIA * p_sede * kwh_sede_anno
        voci.append(dict(nome="Prezzo dell'energia in sede", usato=f"{p_sede:.3f} €/kWh".replace(".", ","),
                         origine=_origine(profilo, "prezzo_energia_aziendale_eur_kwh") + ", ±20%",
                         d_capex=(0, 0), d_risp=(-d, d),
                         conferma="contratto di fornitura (prezzo per fascia F1/F2/F3)",
                         confermabile=profilo.get("prezzo_energia_aziendale_eur_kwh") in (None, "")))
    if carb_evitato > 0:
        d = K_CARBURANTE * carb_evitato
        voci.append(dict(nome="Prezzo del carburante", usato=f"{carb_evitato:,.0f} € l'anno evitati".replace(",", "."),
                         origine=("spesa reale del cliente" if spesa_cliente else _origine(profilo, "prezzo_carburante_eur_l"))
                         + ", prova ±10%", d_capex=(0, 0), d_risp=(-d, d),
                         conferma="andamento del mercato: si aggiorna al gate di ogni fase", confermabile=False))
    if casa:
        piano = next((x for x in casa if x.get("attuale")), None)
        altre = [x for x in casa if not x.get("attuale") and x.get("van_eur") is not None]
        if piano and altre and profilo.get("pct_casa") in (None, "") and not any(
                isinstance(s, dict) and s.get("pct_casa") not in (None, "") for s in (profilo.get("sedi") or [])):
            peg = min(altre, key=lambda x: x["van_eur"])
            meg = max(altre, key=lambda x: x["van_eur"])
            voci.append(dict(nome="Conducenti che ricaricano a casa", usato=f"{piano['quota']:.0f}%",
                             origine="stima Y35", d_capex=(peg["capex"] - capex, meg["capex"] - capex),
                             d_risp=(peg["risparmio"] - risparmio, meg["risparmio"] - risparmio),
                             van=(peg["van_eur"], meg["van_eur"]),
                             conferma="sondaggio ai conducenti: box o posto auto con presa", confermabile=True))
    if not spesa_cliente and profilo.get("consumo_carburante_l100km") in (None, ""):
        voci.append(dict(nome="Consumo reale delle auto di oggi", usato="standard OBFCM", origine="stima Y35",
                         d_capex=(0, 0), d_risp=(-0.1 * carb_evitato, 0.1 * carb_evitato),
                         conferma="fatture carburante o fuel card degli ultimi 12 mesi", confermabile=True))

    def van_di(dc: float, dr: float) -> dict:
        kc = (capex + dc) / capex if capex else 1.0
        kr = (risparmio + dr) / risparmio if risparmio else 1.0
        return variante(kc, kr)

    for v in voci:
        # ogni intervallo comprende il valore del piano
        v["d_capex"] = (min(0.0, *v["d_capex"]), max(0.0, *v["d_capex"]))
        v["d_risp"] = (min(0.0, *v["d_risp"]), max(0.0, *v["d_risp"]))
        if v.get("van") is not None and van is not None and None not in v["van"]:
            v["van"] = (min(van, *v["van"]), max(van, *v["van"]))
        if v.get("van") is None or None in v["van"]:
            sf = van_di(max(v["d_capex"]), min(v["d_risp"]))["van_eur"]
            fa = van_di(min(v["d_capex"]), max(v["d_risp"]))["van_eur"]
            v["van"] = (sf, fa)
        v["impatto"] = abs((van or 0) - (v["van"][0] or 0)) + abs((v["van"][1] or 0) - (van or 0))
        v["cambia_decisione"] = van is not None and v["van"][0] is not None and (van >= 0) != (v["van"][0] >= 0)

    # intervallo complessivo: tutte le incertezze sfavorevoli insieme, poi tutte favorevoli
    dc_hi = sum(max(v["d_capex"]) for v in voci)
    dc_lo = sum(min(v["d_capex"]) for v in voci)
    dr_lo = sum(min(v["d_risp"]) for v in voci)
    dr_hi = sum(max(v["d_risp"]) for v in voci)
    peggio, meglio = van_di(dc_hi, dr_lo), van_di(dc_lo, dr_hi)

    def pb(x):
        return x["payback_mesi"] if x["payback_mesi"] is not None else x.get("payback_esteso_mesi")

    co2_rng = None
    if pr and ot and pr.get("co2_netta_t_anno") is not None:
        co2_rng = (float(pr["co2_netta_t_anno"]), float(ot["co2_netta_t_anno"]))
    da_conf = sorted([v for v in voci if v["confermabile"]], key=lambda v: -v["impatto"])[:3]
    return {
        "capex": (capex + dc_lo, capex + dc_hi), "risparmio": (risparmio + dr_lo, risparmio + dr_hi),
        "payback": (pb(meglio), pb(peggio)), "van": (peggio["van_eur"], meglio["van_eur"]),
        "co2_scenari": co2_rng, "co2_base_t": (float(ba["co2_netta_t_anno"]) if ba and ba.get("co2_netta_t_anno") is not None else None),
        "voci": voci, "da_confermare": da_conf,
        "linea_preventivo": linea_prev, "colonnine_listino": listino, "spesa_cliente": bool(spesa_cliente),
        "km_elenco": km_elenco,
    }

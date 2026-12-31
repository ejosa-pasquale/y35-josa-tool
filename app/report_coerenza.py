"""Controllo automatico di coerenza prima di emettere il report cliente.

Se due parti del report dicono cose diverse sullo stesso numero, il report non esce: il team Y35
riceve l'elenco delle contraddizioni da correggere. I controlli confrontano i numeri che il report
mette nelle varie tabelle (piano, sedi, scenari, ricarica a casa, prove) con quelli del piano.
"""
from __future__ import annotations

from typing import Optional

TOLL_EUR = 2.0        # arrotondamenti
TOLL_PCT = 0.5
SOGLIA_NON_SERVITA = 0.05   # come app.chat_analysis: oltre il 5% di energia non servita la sede non e' fattibile


class ReportIncoerente(ValueError):
    """Il report contiene numeri che si contraddicono: non si emette."""

    def __init__(self, problemi: list):
        self.problemi = problemi
        super().__init__("Report non emesso: il controllo di coerenza ha trovato " + str(len(problemi)) +
                         (" contraddizione" if len(problemi) == 1 else " contraddizioni") + ". " +
                         " ".join(f"({i + 1}) {p}" for i, p in enumerate(problemi)))


def _eur(v) -> str:
    return "–" if v is None else f"{float(v):,.0f} €".replace(",", ".")


def _diversi(a, b, toll=TOLL_EUR) -> bool:
    if a is None or b is None:
        return (a is None) != (b is None)
    return abs(float(a) - float(b)) > toll


def controlla(analisi: dict, casa: Optional[list] = None, per_sede: Optional[list] = None,
              aff: Optional[dict] = None, co2: Optional[dict] = None) -> list:
    """Elenco delle contraddizioni (vuoto se il report e' coerente)."""
    out = []
    sedi = analisi.get("sedi") or []
    g = analisi.get("gruppo") or {}
    bc = g.get("business_case") or {}
    capex = float(g.get("capex_eur") or 0)
    risp = float(g.get("risparmio_a_regime_eur") or 0)
    van, pb = bc.get("van_eur"), bc.get("payback_mesi")

    # 1. il totale di gruppo e' la somma delle sedi
    if _diversi(sum(float(s.get("capex_eur") or 0) for s in sedi), capex):
        out.append(f"CAPEX di gruppo {_eur(capex)} diverso dalla somma delle sedi "
                   f"{_eur(sum(float(s.get('capex_eur') or 0) for s in sedi))}.")
    somma_r = sum(float((s.get("economia") or {}).get("risparmio_a_regime_eur") or 0) for s in sedi)
    if _diversi(somma_r, risp):
        out.append(f"Risparmio di gruppo {_eur(risp)} diverso dalla somma delle sedi {_eur(somma_r)}.")
    if int(g.get("n_wallbox_casa") or 0) != sum(int(s.get("n_wallbox_casa") or 0) for s in sedi):
        out.append("Numero di wallbox di gruppo diverso dalla somma delle sedi.")

    # 2. rientro e risparmio: senza risparmio non si rientra; VAN positivo a 5 anni = rientro entro 5 anni
    for s in sedi:
        r_s = float((s.get("economia") or {}).get("risparmio_a_regime_eur") or 0)
        pb_s = (s.get("business_case") or {}).get("payback_mesi")
        if r_s <= 0 and pb_s is not None:
            out.append(f"{s['nome']}: rientro in {pb_s} mesi con risparmio negativo ({_eur(r_s)}).")
    if van is not None and van > 0 and (pb is None or pb > 60):
        out.append(f"VAN a 5 anni positivo ({_eur(van)}) ma rientro oltre 5 anni.")

    # 3. scenario base = piano
    base = (g.get("scenari") or {}).get("base")
    if base:
        if _diversi(base.get("risparmio_a_regime_eur"), risp):
            out.append(f"Scenario base: risparmio {_eur(base.get('risparmio_a_regime_eur'))} diverso dal piano {_eur(risp)}.")
        if _diversi(base.get("van_eur"), van):
            out.append(f"Scenario base: VAN {_eur(base.get('van_eur'))} diverso dal piano {_eur(van)}.")
        aut = base.get("autonomia_phev_km")
        tab = {x.get("voce"): x for x in analisi.get("ipotesi_tabella") or [] if isinstance(x, dict)}
        v_ip = (tab.get("phev_autonomia_elettrica_km") or {}).get("valore")
        if aut is not None and v_ip is not None and _diversi(aut, v_ip, 1.0):
            out.append(f"Ibride plug-in: lo scenario base usa {aut:.0f} km in elettrico, la tabella delle ipotesi "
                       f"dice {float(v_ip):.0f} km.")
        for s in sedi:
            fx = s.get("fascia_elettrica_plugin") or {}
            sb = ((s.get("scenari") or {}).get("base") or {}).get("autonomia_phev_km")
            if fx.get("autonomia_plugin_km") and sb and s.get("n_phev") and _diversi(fx["autonomia_plugin_km"], sb, 1.0):
                out.append(f"{s['nome']}: la tabella elettrica / plug-in usa {fx['autonomia_plugin_km']:.0f} km di batteria, "
                           f"il piano {sb:.0f} km.")
        pr, ot = (g.get("scenari") or {}).get("prudente"), (g.get("scenari") or {}).get("ottimo")
        if pr and ot and not (float(pr["risparmio_a_regime_eur"]) <= risp + TOLL_EUR <= float(ot["risparmio_a_regime_eur"]) + 2 * TOLL_EUR):
            out.append("Scenari prudente / base / ottimo non in ordine di risparmio.")

    # 4. ricarica a casa: la riga del piano e' il piano; copertura coerente con la fattibilita'
    if casa:
        quote_sedi = {float(s.get("pct_casa") or 0) for s in sedi if not s.get("fuori_sede")}
        piano = next((x for x in casa if x.get("attuale")), None) or (
            next((x for x in casa if float(x.get("quota") or 0) in quote_sedi), None) if len(quote_sedi) == 1 else None)
        if piano:
            if _diversi(piano.get("capex"), capex) or _diversi(piano.get("risparmio"), risp) or _diversi(piano.get("van_eur"), van):
                out.append(f"Scenari di ricarica a casa: la riga del piano ({_eur(piano.get('capex'))}, "
                           f"{_eur(piano.get('risparmio'))}/anno, VAN {_eur(piano.get('van_eur'))}) non coincide con il piano "
                           f"({_eur(capex)}, {_eur(risp)}/anno, VAN {_eur(van)}).")
            n_ac = int(g.get("punti_ac") or 0)
            if int(piano.get("punti_ac") or 0) != n_ac:
                out.append(f"Scenari di ricarica a casa: {piano.get('punti_ac')} punti AC nella riga del piano, {n_ac} nel piano.")
            if int(piano.get("wallbox") or 0) != int(g.get("n_wallbox_casa") or 0):
                out.append(f"Scenari di ricarica a casa: {piano.get('wallbox')} wallbox nella riga del piano, "
                           f"{g.get('n_wallbox_casa')} nel piano.")
        if g.get("tutte_fattibili"):
            for x in casa:
                if x.get("copertura_min") is not None and float(x["copertura_min"]) < 1.0:
                    out.append(f"Scenari di ricarica a casa: copertura {float(x['copertura_min']):.1f}% con la quota "
                               f"{float(x['quota']):.0f}%, mentre il piano serve tutte le sedi.")
                    break

    # 5. adeguamento della fornitura: si conta solo se serve (picco con DLM al limite della potenza)
    for s in sedi:
        rete = float(s.get("adeguamento_rete_eur") or 0)
        if rete <= 0 or s.get("adeguamento_rete_ipotesi") or s.get("fuori_sede"):
            continue
        af = s.get("adeguamento_fornitura") or {}
        p_kw = float(af.get("potenza_kw") or ((s.get("payload_usato") or {}).get("policy") or {}).get("p_rete_kw") or 0)
        picco = float(af.get("picco_dlm_kw") or s.get("picco_kw") or 0)
        if (af and not af.get("necessario")) or (not af and p_kw > 0 and picco < 0.95 * p_kw
                                                  and (s.get("fattibilita") or {}).get("fattibile", True)):
            out.append(f"{s['nome']}: aumento di potenza di {_eur(rete)} messo nel piano anche se il picco con DLM ({picco:.0f} kW) "
                       f"resta sotto la potenza disponibile ({p_kw:.0f} kW).")

    # 5b. km in elettrico delle ibride: il piano usa quelli dell'elenco auto, se ci sono
    prof = analisi.get("profilo_conversazionale") or {}
    righe = [r for r in prof.get("flotta_modelli") or [] if isinstance(r, dict)
             and str(r.get("alimentazione") or "").upper() == "PHEV" and r.get("autonomia_reale_km")]
    if righe and base and base.get("autonomia_phev_km"):
        n = sum(int(r.get("n") or 1) for r in righe)
        media = sum(int(r.get("n") or 1) * float(r["autonomia_reale_km"]) for r in righe) / n
        if _diversi(media, base["autonomia_phev_km"], 1.0):
            out.append(f"Ibride plug-in: l'elenco auto indica {media:.0f} km in elettrico, il report mostra "
                       f"{float(base['autonomia_phev_km']):.0f} km nello scenario base.")

    # 6. tabella per sede = totale
    if per_sede:
        if _diversi(sum(float(r.get("capex") or 0) for r in per_sede), capex) or \
                _diversi(sum(float(r.get("risparmio") or 0) for r in per_sede), risp):
            out.append("Tabella dei risultati per sede: i totali non sono la somma delle righe.")
        if co2 and per_sede and all(r.get("co2") is not None for r in per_sede) and \
                _diversi(sum(r["co2"] for r in per_sede), co2.get("netta_t"), 0.2):
            out.append("Tabella dei risultati per sede: la CO2 delle sedi non somma al totale.")
        if sum(int(r.get("veicoli") or 0) for r in per_sede) != int(g.get("n_veicoli") or 0):
            out.append("Tabella dei risultati per sede: i veicoli non sommano al totale.")

    # 7. intervalli: il valore del piano sta dentro il suo intervallo
    if aff:
        for nome, val, rng in (("Investimento", capex, aff.get("capex")), ("Risparmio", risp, aff.get("risparmio")),
                               ("VAN a 5 anni", van, aff.get("van"))):
            if rng and val is not None and None not in rng and not (min(rng) - TOLL_EUR <= float(val) <= max(rng) + TOLL_EUR):
                out.append(f"{nome} {_eur(val)} fuori dal suo intervallo ({_eur(min(rng))} – {_eur(max(rng))}).")

    # 8. un piano dichiarato fattibile serve davvero l'energia
    for s in sedi:
        f = s.get("fattibilita") or {}
        if f.get("fattibile") and not s.get("fuori_sede") and float(f.get("copertura_pct") or 100) < 100 * (1 - SOGLIA_NON_SERVITA) - TOLL_PCT:
            out.append(f"{s['nome']}: dichiarata fattibile con solo il {f.get('copertura_pct')}% dell'energia servita.")
    return out

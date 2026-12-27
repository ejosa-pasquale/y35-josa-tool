"""Uso dell'auto: come si distribuiscono i km dell'anno tra giorni in sede, weekend e trasferte.

Tre usi (Pasquale, 27/12/2026; dati europei in ipotesi_y35.json):
- casa_lavoro: gli stessi km tutti i giorni lavorativi (il calcolo di prima);
- promiscuo (standard): casa-lavoro piu' weekend e ferie;
- commerciale: trasferte, il 58% dei km in 65 giorni lunghi.

Regola dei km: i km annui reali del cliente (fuel card, contratto, litri) sono il totale e
non si aggiunge niente sopra; i km del giorno tipo servono a dimensionare le colonnine. Se
manca il totale, il profilo d'uso aggiunge i km fuori sede standard, dichiarati.
"""
from __future__ import annotations

import math
from typing import Optional

from josa_core import ipotesi as _ip

USI = ("casa_lavoro", "promiscuo", "commerciale")
ETICHETTE = {"casa_lavoro": "solo casa-lavoro", "promiscuo": "uso promiscuo (casa-lavoro, weekend e ferie)",
             "commerciale": "uso commerciale (trasferte)"}
# giorni lunghi del commerciale: 40 da 0,75 e 25 da 1,40 volte la media (media 226 km: 170 e 316)
LUNGHI_COMMERCIALE = ((40, 170.0 / 226.0), (25, 316.0 / 226.0))


def normalizza(v) -> Optional[str]:
    """'casa_lavoro' | 'promiscuo' | 'commerciale' dal testo dell'utente; None se non indicato."""
    t = str(v or "").strip().lower().replace("-", " ").replace("_", " ")
    if not t:
        return None
    if "commerc" in t or "trasfert" in t or "vendit" in t or "agent" in t:
        return "commerciale"
    if "promisc" in t or "weekend" in t or "privat" in t:
        return "promiscuo"
    if "casa" in t or "pendol" in t or "lavoro" in t or "tragitto" in t:
        return "casa_lavoro"
    return None


def uso_standard() -> str:
    return normalizza(_ip.valore("uso_auto_standard", "promiscuo")) or "promiscuo"


def _promiscuo() -> dict:
    return dict(_ip.valore("uso_promiscuo_km_extra", {}) or {}) or {
        "giorni_lunghi": 20, "km_giorno_lungo": 163, "giorni_brevi": 80, "km_giorno_breve": 25, "km_anno": 5260}


def _commerciale() -> dict:
    return dict(_ip.valore("uso_commerciale", {}) or {}) or {"km_anno": 25000, "giorni_lunghi": 65,
                                                             "quota_km_giorni_lunghi_pct": 58}


def km_extra_promiscuo() -> float:
    p = _promiscuo()
    return float(p["giorni_lunghi"]) * float(p["km_giorno_lungo"]) + float(p["giorni_brevi"]) * float(p["km_giorno_breve"])


def km_giorno_da_anno(uso: str, km_anno: float, giorni: int) -> float:
    """Km del giorno tipo in sede quando il cliente da' solo i km annui."""
    if uso == "promiscuo":
        extra = min(km_extra_promiscuo(), 0.27 * km_anno)   # 27%: quota dei giorni lunghi delle auto private
        return (km_anno - extra) / giorni
    if uso == "commerciale":
        c = _commerciale()
        quota = float(c["quota_km_giorni_lunghi_pct"]) / 100.0
        return km_anno * (1.0 - quota) / max(1, giorni - int(c["giorni_lunghi"]))
    return km_anno / giorni


def giorni_tipo(uso: str, km_giorno: float, giorni: int, km_anno_reale: Optional[float] = None) -> list:
    """Giorni dell'anno di un'auto: lista di (km, numero di giorni, tipo) con tipo 'lavoro',
    'weekend' (weekend e ferie) o 'lungo' (trasferta). km_giorno = giorno tipo in sede;
    km_anno_reale = totale dell'anno del cliente (se indicato non si aggiunge niente sopra)."""
    km_giorno = max(0.0, float(km_giorno or 0.0))
    if uso == "commerciale":
        c = _commerciale()
        tot = float(km_anno_reale) if km_anno_reale else max(km_giorno * giorni, float(c["km_anno"]))
        n_l = int(c["giorni_lunghi"])
        lunghi = tot * float(c["quota_km_giorni_lunghi_pct"]) / 100.0
        media = lunghi / n_l
        out = [((tot - lunghi) / max(1, giorni - n_l), giorni - n_l, "lavoro")]
        norma = n_l / sum(n * f for n, f in LUNGHI_COMMERCIALE)     # i giorni lunghi sommano esattamente
        return out + [(media * f * norma, n, "lungo") for n, f in LUNGHI_COMMERCIALE]
    if uso == "promiscuo":
        p = _promiscuo()
        std = km_extra_promiscuo()
        extra = std if km_anno_reale is None else max(0.0, float(km_anno_reale) - km_giorno * giorni)
        # weekend e ferie fino allo standard; i km annui oltre sono trasferte nei giorni lavorativi
        # (un weekend da 270 km di media non e' realistico: Beko 24.162 km con 48 km al giorno in sede)
        wk = min(extra, std)
        trasferte = extra - wk
        k = wk / std if std else 0.0
        c = _commerciale()
        n_l = int(c["giorni_lunghi"]) if trasferte > 0 else 0
        out = [(km_giorno, giorni - n_l, "lavoro")]
        if n_l:
            out.append((km_giorno + trasferte / n_l, n_l, "lungo"))
        if k > 0:
            out += [(float(p["km_giorno_lungo"]) * k, int(p["giorni_lunghi"]), "weekend"),
                    (float(p["km_giorno_breve"]) * k, int(p["giorni_brevi"]), "weekend")]
        return out
    km = float(km_anno_reale) / giorni if km_anno_reale else km_giorno
    return [(km, giorni, "lavoro")]


def km_anno(gt: list) -> float:
    return sum(k * n for k, n, _ in gt)


def km_weekend_medio(gt: list) -> float:
    """Km di un weekend medio (due giorni di weekend e ferie)."""
    gg = sum(n for _, n, t in gt if t == "weekend")
    return 2.0 * sum(k * n for k, n, t in gt if t == "weekend") / gg if gg else 0.0


def giorni_speciali(uso: str, gt: list) -> Optional[list]:
    """Per la verifica settimanale (policy.giorni_speciali di un gruppo): cosa ricaricano in sede le
    auto senza wallbox nei giorni diversi dal giorno tipo. Promiscuo: il lunedi' i km del giorno
    piu' quelli del weekend medio (decisione Pasquale, 27/12/2026). Commerciale: ogni giorno la quota
    di auto che rientra da una trasferta, con l'energia dei km fatti senza sosta (oltre si e' gia'
    ricaricata per strada)."""
    lav = next((k for k, _, t in gt if t == "lavoro"), 0.0)
    rientri = _rientri(gt)
    if uso == "promiscuo":
        wk = km_weekend_medio(gt)
        if wk <= 0 and not rientri:
            return None
        lun = [[1.0, round(lav + wk, 1)]] if wk > 0 else (rientri or [])
        return [lun] + [rientri or [] for _ in range(4)]
    return [rientri for _ in range(5)] if rientri else None


def _rientri(gt: list) -> list:
    """Quota delle auto che ogni giorno rientra da una trasferta, con i km da ricaricare in sede
    (al massimo quelli fatti senza sosta: oltre si e' gia' ricaricata per strada)."""
    lunghi = [(k, n) for k, n, t in gt if t == "lungo"]
    n_l = sum(n for _, n in lunghi)
    gg = sum(n for _, n, t in gt if t != "weekend")
    if not n_l or not gg:
        return []
    soglia = float(_ip.valore("bev_km_senza_sosta", 250))
    km_rientro = sum(min(k, soglia) * n for k, n in lunghi) / n_l
    return [[round(n_l / gg, 3), round(km_rientro, 1)]]


# ---------------------------------------------------------------------------
# Km diversi tra le auto di uno stesso gruppo (Pasquale, 27/12/2026, punto 3)
#
# Le fasce variano le AUTO (chi fa 50 km e chi 250), l'uso dell'auto varia i GIORNI di una
# stessa auto (weekend, trasferte): una fascia scala tutto l'anno della sua auto, quindi le due
# cose non si sommano due volte. Il totale dell'anno del gruppo resta lo stesso.
# ---------------------------------------------------------------------------
MAX_FASCE = 5


def cv_km_standard() -> float:
    return float(_ip.valore("km_dispersione_tra_auto_cv", 0.47) or 0.0)


def _conteggi(n: int, k: int) -> list:
    base, resto = divmod(int(n), int(k))
    return [base + (1 if i < resto else 0) for i in range(k)]


def fasce_standard(n: int, cv: Optional[float] = None) -> list:
    """Fasce di auto quando c'e' solo la media: [(auto, fattore sui km medi)], dalla piu' corta.

    Lognormale con media 1 e scarto tipo/media = cv; ogni fascia prende la media della sua parte
    di distribuzione: E[X | X nella fascia] = (Phi(b' - s) - Phi(a' - s)) / (b - a), con a', b'
    i quantili normali dei suoi estremi. Le fasce coprono tutta la distribuzione, quindi la
    media pesata e' esattamente 1 (stesso totale)."""
    import math
    from statistics import NormalDist
    n = int(n)
    cv = cv_km_standard() if cv is None else float(cv)
    if n <= 1 or cv <= 0:
        return [(max(n, 0), 1.0)] if n > 0 else []
    s = math.sqrt(math.log(1.0 + cv * cv))
    N = NormalDist()
    cont = _conteggi(n, min(n, MAX_FASCE))
    out, a = [], 0.0
    for c in cont:
        b = a + c / n
        za = N.inv_cdf(a) if a > 0 else -math.inf
        zb = N.inv_cdf(b) if b < 1 - 1e-12 else math.inf
        pa = N.cdf(za - s) if za != -math.inf else 0.0
        pb = N.cdf(zb - s) if zb != math.inf else 1.0
        out.append((c, (pb - pa) / (b - a)))
        a = b
    media = sum(c * f for c, f in out) / n          # = 1 a meno degli arrotondamenti
    return [(c, f / media) for c, f in out]


def fasce_da_elenco(auto: list) -> list:
    """Fasce dall'elenco auto del cliente: auto = [{'n', 'km_giorno' | 'km_anno', 'autonomia'}].
    Ordina le auto per km e le divide in al massimo 5 fasce di numerosita' simile; ogni fascia ha
    la media dei suoi km (stesso totale) e, per le PHEV, la media delle autonomie."""
    singole = []
    for a in auto:
        for _ in range(int(a.get("n") or 1)):
            singole.append(a)
    if not singole:
        return []
    chiave = lambda a: float(a.get("km_anno") or 0.0) or float(a.get("km_giorno") or 0.0) * 220.0  # noqa: E731
    singole.sort(key=chiave)
    cont = _conteggi(len(singole), min(len(singole), MAX_FASCE))
    out, i = [], 0
    for c in cont:
        parte = singole[i:i + c]
        i += c
        km_a = [float(a["km_anno"]) for a in parte if a.get("km_anno")]
        km_g = [float(a["km_giorno"]) for a in parte if a.get("km_giorno") and not a.get("km_anno")]
        aut = [float(a["autonomia"]) for a in parte if a.get("autonomia")]
        fa = {"n": c,
              "km_anno": sum(km_a) / len(km_a) if len(km_a) == c else None,
              "km_giorno": sum(km_g) / len(km_g) if len(km_g) == c else None,
              "autonomia": sum(aut) / len(aut) if aut else None}
        prec = out[-1] if out else None
        if prec and all(abs((prec[k] or 0) - (fa[k] or 0)) < 0.05 for k in ("km_anno", "km_giorno", "autonomia")):
            prec["n"] += c          # auto uguali: una fascia sola
        else:
            out.append(fa)
    return out


def scala(gt: list, f: float) -> list:
    """L'anno di un'auto di una fascia: i giorni di lavoro (in sede e trasferte) scalati del
    fattore della fascia; weekend e ferie restano quelli dell'uso dell'auto (chi fa piu' km per
    lavoro non fa per forza weekend piu' lunghi). La media dei fattori e' 1: il totale del gruppo
    non cambia."""
    return [(k if t == "weekend" else k * f, n, t) for k, n, t in gt]


def anno_auto(tipo: str, gt: list, g: dict, wallbox: bool, quota_ind: Optional[float], p_en: float,
               economia: dict) -> dict:
    """Un'auto per un anno, giorno per giorno: km in elettrico, km a carburante, kWh per luogo.

    PHEV: prima la batteria (una ricarica al giorno), poi il carburante; nel weekend la
    batteria e' piena solo con la wallbox, senza resta quella del venerdi' in sede.
    BEV: tutto in elettrico; nel weekend ricarica a casa con la wallbox, senza il lunedi' in
    sede; nei giorni lunghi consuma di piu' (autostrada) e oltre i km senza sosta ricarica
    alla colonnina veloce."""
    giorni_lav = sum(n for _, n, t in gt if t != "weekend")
    km_lav = next((k for k, _, t in gt if t == "lavoro"), 0.0)
    km_wk = sum(k * n for k, n, t in gt if t == "weekend")
    out = dict(km=0.0, km_el=0.0, km_carb=0.0, kwh=0.0, eur_kwh=0.0, kwh_veloce=0.0, soste=0.0, km_wk=km_wk)
    cons = float(g["consumo_kwh_km"])
    p_casa = economia["prezzo_energia_domestica_eur_kwh"]
    p_sede = economia["prezzo_energia_aziendale_eur_kwh"]
    q_pub = economia["quota_ricarica_pubblica_pct"] / 100.0
    p_sede_mix = (1.0 - q_pub) * p_sede + q_pub * economia["prezzo_energia_pubblica_eur_kwh"]
    if tipo == "PHEV":
        R = float(g.get("autonomia_elettrica_km") or 0.0)
        for k, n, t in gt:
            out["km"] += k * n
            if quota_ind is not None:
                el = k * quota_ind
            elif t == "weekend" and not wallbox:
                continue
            else:
                el = min(R, k)
            prezzo = p_casa if (t == "weekend" and wallbox) else p_en
            out["km_el"] += el * n
            out["kwh"] += el * n * cons
            out["eur_kwh"] += el * n * cons * prezzo
        if km_wk and not wallbox and quota_ind is None:
            # weekend senza wallbox: la batteria lasciata dal venerdi' (caricata in sede, meno il ritorno a casa)
            n_wk = sum(n for _, n, t in gt if t == "weekend") / 2.0
            el = n_wk * min(max(0.0, R - km_lav / 2.0), km_wk / n_wk) if n_wk else 0.0
            out["km_el"] += el
            out["kwh"] += el * cons
            out["eur_kwh"] += el * cons * p_sede_mix
        out["km_carb"] = out["km"] - out["km_el"]
        return out
    soglia = float(_ip.valore("bev_km_senza_sosta", 250))
    cons_aut = max(cons, float(_ip.valore("bev_consumo_autostrada_kwh_km", 0.21)))
    p_veloce = float(_ip.valore("prezzo_ricarica_veloce_eur_kwh", 0.656))
    for k, n, t in gt:
        out["km"] += k * n
        out["km_el"] += k * n
        if t == "lungo" or (t == "lavoro" and k > soglia):
            base, oltre = min(k, soglia), max(0.0, k - soglia)
            out["kwh"] += (base + oltre) * n * cons_aut
            out["eur_kwh"] += n * cons_aut * (base * p_en + oltre * p_veloce)
            out["kwh_veloce"] += oltre * n * cons_aut
            out["soste"] += n * math.ceil(oltre / soglia) if oltre > 0 else 0.0
        else:
            prezzo = p_en if t == "lavoro" else (p_casa if wallbox else p_sede_mix)
            out["kwh"] += k * n * cons
            out["eur_kwh"] += k * n * cons * prezzo
    return out


def km_in_sede_bev(km: float) -> float:
    """Km che un'auto elettrica ricarica in sede in un giorno: al massimo quelli fatti senza sosta;
    oltre si e' gia' fermata a ricaricare per strada (contati nel risparmio come ricarica veloce)."""
    return min(float(km), float(_ip.valore("bev_km_senza_sosta", 250)))


def speciali_bev(sp: Optional[list]) -> Optional[list]:
    """Giorni speciali di un gruppo di elettriche con i km limitati a quelli senza sosta."""
    if not sp:
        return sp
    return [[[q, round(km_in_sede_bev(k), 1)] for q, k in giorno] for giorno in sp]


def speciali_phev(sp: Optional[list], autonomia: Optional[float]) -> Optional[list]:
    """Giorni speciali di un gruppo di plug-in: in sede ricarica al massimo la batteria, quindi i km
    del giorno speciale si fermano all'autonomia elettrica (stessa energia; i km del weekend non
    sono guida di quella mattina)."""
    if not sp or not autonomia:
        return sp
    return [[[q, round(min(float(k), float(autonomia)), 1)] for q, k in giorno] for giorno in sp]

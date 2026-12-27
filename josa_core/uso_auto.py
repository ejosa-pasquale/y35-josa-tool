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

"""Quantificazione della riduzione di emissioni: ER = BE - PE - LE.

- BE (baseline): la stessa flotta, stessi km, con veicoli a combustione.
- PE (progetto): elettricita' di ricarica per fonte (deposito, casa, pubblica)
  piu' la benzina dei PHEV oltre l'autonomia elettrica.
- LE (leakage): dichiarato dall'utente, default 0.

Tutte le funzioni sono pure: ricevono attivita' gia' aggregate (km, kWh, litri)
e restituiscono un dict con breakdown, fattori usati e confine di progetto.
L'ex-ante passa dai KPI della simulazione (energy_from_kpi), l'ex-post dai dati
misurati (monitoring.py): il calcolo e' lo stesso.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date, timedelta
from typing import Optional

from .factors import FactorLibrary, load_default_library
from .methodology import DICITURA_METODOLOGIA, METODOLOGIA_VERSIONE, project_boundary
from .uncertainty import Bilancio

QUALITA_IDONEA = "idoneo alla verifica"
QUALITA_NON_IDONEA = "non idoneo alla verifica"
AVVISO_SOSTITUTO = ("baseline basata sul solo veicolo attuale: il verificatore può chiedere il confronto "
                    "con un sostituto a combustione")

_UN_GIORNO = timedelta(days=1)
_PENDOLARE = ("pendolare", "pendolare aziendale", "commuter")


@dataclass
class CarbonAssumptions:
    anno_fattori: Optional[int] = None
    baseline_combustibile: str = "diesel"          # diesel | benzina
    metodo_elettricita: str = "location"           # location | market
    quota_rinnovabile_deposito_pct: float = 0.0    # GO/PPA documentate, solo market-based
    fe_residual_mix_kg_kwh: Optional[float] = None # obbligatorio con metodo market
    fv_autoconsumo_kwh_anno: float = 0.0           # FV in sito consumato dalla ricarica
    profilo_orario_kg_kwh: Optional[list] = None   # 24 valori, applicati al prelievo di deposito
    includi_well_to_tank: bool = False
    fe_upstream_elettricita_kg_kwh: Optional[float] = None  # obbligatorio con WTT
    quota_biocarburante_pct: Optional[float] = None  # quota biogenica (energia); None = voce di libreria dell'anno
    leakage_tco2e_anno: float = 0.0
    incertezza_metodo: str = "calcolata"           # calcolata | manuale
    incertezza_pct: float = 0.0                    # usato solo con incertezza_metodo='manuale'
    baseline_metodo: str = "piu_conservativa"      # veicolo_attuale | sostituto_combustione | piu_conservativa
    elettricita_gas: Optional[str] = None          # co2 | co2e; None = co2e se la voce di libreria e' compilata
    doppio_conteggio_domestica: str = "escludi"    # escludi | segnala (ricarica domestica non dell'azienda)
    giorni_operativi_anno: int = 365
    orizzonte_anni: int = 10
    anno_inizio: int = 2026
    prezzo_carbonio_modalita: str = "nessuno"      # nessuno | ombra | ets2 | libero
    prezzo_carbonio_eur_t: float = 0.0
    anno_inizio_ets2: int = 2028
    fattori_override: Optional[dict] = None

    def validate(self) -> None:
        if self.baseline_combustibile not in ("diesel", "benzina"):
            raise ValueError("baseline_combustibile deve essere 'diesel' o 'benzina'")
        if self.metodo_elettricita not in ("location", "market"):
            raise ValueError("metodo_elettricita deve essere 'location' o 'market'")
        if self.metodo_elettricita == "market" and self.fe_residual_mix_kg_kwh is None:
            raise ValueError("Con metodo market-based serve fe_residual_mix_kg_kwh (residual mix AIB dell'anno)")
        if self.includi_well_to_tank and self.fe_upstream_elettricita_kg_kwh is None:
            raise ValueError("Con includi_well_to_tank serve fe_upstream_elettricita_kg_kwh, "
                             "altrimenti la baseline includerebbe l'upstream e il progetto no (non conservativo)")
        if self.profilo_orario_kg_kwh is not None and len(self.profilo_orario_kg_kwh) != 24:
            raise ValueError("profilo_orario_kg_kwh deve avere 24 valori (uno per ora)")
        if self.prezzo_carbonio_modalita not in ("nessuno", "ombra", "ets2", "libero"):
            raise ValueError("prezzo_carbonio_modalita deve essere nessuno, ombra, ets2 o libero")
        if not 0 <= self.incertezza_pct <= 50:
            raise ValueError("incertezza_pct deve essere tra 0 e 50")
        if self.incertezza_metodo not in ("calcolata", "manuale"):
            raise ValueError("incertezza_metodo deve essere 'calcolata' o 'manuale'")
        if self.baseline_metodo not in ("veicolo_attuale", "sostituto_combustione", "piu_conservativa"):
            raise ValueError("baseline_metodo deve essere veicolo_attuale, sostituto_combustione o piu_conservativa")
        if self.elettricita_gas not in (None, "co2", "co2e"):
            raise ValueError("elettricita_gas deve essere 'co2' o 'co2e'")
        if self.doppio_conteggio_domestica not in ("escludi", "segnala"):
            raise ValueError("doppio_conteggio_domestica deve essere 'escludi' o 'segnala'")
        if not 0 <= self.quota_rinnovabile_deposito_pct <= 100:
            raise ValueError("quota_rinnovabile_deposito_pct deve essere tra 0 e 100")
        if self.quota_biocarburante_pct is not None and not 0 <= self.quota_biocarburante_pct <= 100:
            raise ValueError("quota_biocarburante_pct deve essere tra 0 e 100")


@dataclass
class GroupActivity:
    """Attivita' di un gruppo flotta su un periodo (giorno tipo o periodo monitorato)."""
    gruppo: str
    n_veicoli: int
    km: float                       # km totali del gruppo nel periodo
    km_termici_phev: float = 0.0    # quota dei km percorsa a benzina (solo PHEV)
    l100km_benzina_phev: float = 0.0
    baseline_km_l: float = 10.0
    baseline_combustibile: Optional[str] = None  # None = quello delle ipotesi
    litri_benzina_misurati: Optional[float] = None  # ex-post: litri da fuel card
    baseline_sostituto_km_l: Optional[float] = None  # WLTP del sostituto a combustione al rinnovo del noleggio
    data_fine_contratto: Optional[date] = None       # fine contratto del veicolo attuale
    fonte_baseline: str = "parametro"                # parametro | storico_fuel_card


@dataclass
class EnergyActivity:
    """kWh di ricarica per fonte nel periodo."""
    kwh_deposito: float = 0.0
    kwh_domestica: float = 0.0
    kwh_pubblica: float = 0.0
    profilo_deposito_kw: Optional[list] = None  # curva a 15 min (96 o piu' valori) per il profilo orario


def _get(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def activities_from_groups(gruppi, diesel_km_l: float) -> list[GroupActivity]:
    """Km per giorno tipo da gruppi flotta (pydantic FleetGroup o dict).

    Rispetta le stesse regole del generatore eventi (fleet_events):
    - i gruppi pendolari fanno un solo giro al giorno;
    - probabilita_utilizzo_pct riduce i km attesi (pool car);
    - per i PHEV i km oltre autonomia_elettrica_km per giro sono a benzina.
    """
    out = []
    for g in gruppi:
        n = int(_get(g, "n_veicoli", 0) or 0)
        if n <= 0:
            continue
        km_giro = float(_get(g, "km_per_giro", 0) or 0)
        profilo = str(_get(g, "profilo", "") or "").strip().lower()
        giri = 1.0 if profilo in _PENDOLARE else float(_get(g, "giri_per_veicolo_giorno", 0) or 0)
        prob = _get(g, "probabilita_utilizzo_pct", None)
        prob = 1.0 if prob is None else max(0.0, min(1.0, float(prob) / 100.0))
        km = n * km_giro * giri * prob

        aut = _get(g, "autonomia_elettrica_km", None)
        km_term = 0.0
        l100 = 0.0
        if aut is not None:
            km_term = n * max(0.0, km_giro - min(km_giro, float(aut))) * giri * prob
            l100 = _get(g, "consumo_benzina_l100km", None)
            l100 = float(l100) if l100 is not None else 100.0 / float(diesel_km_l)

        base_kml = _get(g, "baseline_km_l", None)
        sost = _get(g, "baseline_sostituto_km_l", None)
        out.append(GroupActivity(
            gruppo=str(_get(g, "gruppo", "")),
            n_veicoli=n,
            km=km,
            km_termici_phev=km_term,
            l100km_benzina_phev=l100,
            baseline_km_l=float(base_kml) if base_kml else float(diesel_km_l),
            baseline_combustibile=_get(g, "baseline_combustibile", None),
            baseline_sostituto_km_l=float(sost) if sost else None,
            data_fine_contratto=_as_date(_get(g, "data_fine_contratto", None)),
        ))
    return out


def _as_date(v) -> Optional[date]:
    if v is None or v == "":
        return None
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v))


def _quota_dopo_contratto(fine: Optional[date], da: date, a: date) -> float:
    """Quota del periodo [da, a] (giorni inclusi) successiva alla fine del contratto."""
    if fine is None:
        return 0.0
    giorni = (a - da).days + 1
    if giorni <= 0:
        return 0.0
    dopo = (a - max(fine, da - _UN_GIORNO)).days
    return max(0.0, min(1.0, dopo / giorni))


def _kml_scelto(metodo: str, attuale: float, sostituto: Optional[float]) -> tuple[float, str]:
    """km/L della baseline prima della fine del contratto, secondo il metodo."""
    if not sostituto:
        return attuale, "veicolo_attuale"
    if metodo == "veicolo_attuale":
        return attuale, "veicolo_attuale"
    if metodo == "sostituto_combustione":
        return sostituto, "sostituto_combustione"
    # piu_conservativa: il consumo piu' efficiente (meno litri, baseline piu' bassa)
    return (sostituto, "sostituto_combustione") if sostituto > attuale else (attuale, "veicolo_attuale")


def energy_from_kpi(kpi: dict, timeline_p_kw: Optional[list] = None) -> EnergyActivity:
    """kWh/giorno per fonte dai KPI della simulazione.

    L'energia non servita (e_unserved) viene attribuita alla ricarica pubblica:
    i km della baseline restano gli stessi, quindi quell'energia va comunque
    prelevata da qualche parte (scelta conservativa).
    """
    return EnergyActivity(
        kwh_deposito=float(kpi.get("e_int", 0.0) or 0.0),
        kwh_domestica=float(kpi.get("e_home_private", 0.0) or 0.0),
        kwh_pubblica=float(kpi.get("e_ext", 0.0) or 0.0) + float(kpi.get("e_unserved", 0.0) or 0.0),
        profilo_deposito_kw=[float(x) for x in timeline_p_kw] if timeline_p_kw is not None and len(timeline_p_kw) > 0 else None,
    )


def _hourly_weighted_factor(profile_kw: list, hourly_kg_kwh: list) -> Optional[float]:
    """Fattore medio pesato sulla curva di prelievo del deposito."""
    if not profile_kw:
        return None
    slots_per_h = max(1, len(profile_kw) // 24) if len(profile_kw) >= 24 else 1
    num = den = 0.0
    for i, p in enumerate(profile_kw):
        h = (i // slots_per_h) % 24
        num += float(p) * float(hourly_kg_kwh[h])
        den += float(p)
    return num / den if den > 0 else None


def quantify(
    groups: list[GroupActivity],
    energy: EnergyActivity,
    assumptions: CarbonAssumptions,
    library: Optional[FactorLibrary] = None,
    tipo: str = "ex_ante",
    giorni_periodo: Optional[float] = None,
    periodo_da: Optional[date] = None,
    periodo_a: Optional[date] = None,
    fonti: Optional[dict] = None,
    proponente: Optional[dict] = None,
) -> dict:
    """Quantifica baseline, progetto e riduzione.

    tipo='ex_ante': groups ed energy sono per giorno tipo, annualizzati con
    giorni_operativi_anno. tipo='ex_post': sono totali del periodo misurato
    (giorni_periodo, opzionalmente con le date periodo_da/periodo_a per la fine
    dei contratti), riportati anche su base annua per confronto.

    fonti: fonte dati di ogni grandezza per la valutazione dell'incertezza
    (chiavi km, kwh_deposito, kwh_domestica, kwh_pubblica, litri_phev).
    proponente: blocco titolarita' (ricarica domestica, dichiarazioni).
    """
    a = assumptions
    a.validate()
    lib = (library or load_default_library()).with_overrides(a.fattori_override)

    if tipo == "ex_ante":
        mult = float(a.giorni_operativi_anno)
        p_da = date(int(a.anno_inizio), 1, 1)
        p_a = date(int(a.anno_inizio), 12, 31)
    else:
        if not giorni_periodo or giorni_periodo <= 0:
            raise ValueError("giorni_periodo obbligatorio per l'ex-post")
        mult = 1.0  # totali del periodo
        p_da = periodo_da
        p_a = periodo_a

    f_def = {"km": "km_dichiarati", "kwh_deposito": "simulazione", "kwh_domestica": "simulazione",
             "kwh_pubblica": "simulazione", "litri_phev": "simulazione"}
    if tipo == "ex_post":
        f_def = {"km": "odometro", "kwh_deposito": "export_cpms", "kwh_domestica": "rimborsi_casa_stimati",
                 "kwh_pubblica": "fatture_cpo", "litri_phev": "fuel_card"}
    fonti = {**f_def, **(fonti or {})}
    bil = Bilancio(lib.incertezze())

    used: dict[str, dict] = {}
    avvertenze = []
    motivi_qualita = []

    def use(f: dict) -> float:
        used[f["id"]] = f
        return float(f["valore"])

    fe_fuel = {
        "diesel": lambda: use(lib.get("gasolio_combustione")),
        "benzina": lambda: use(lib.get("benzina_combustione")),
    }
    fe_wtt = {
        "diesel": lambda: use(lib.get("gasolio_wtt")),
        "benzina": lambda: use(lib.get("benzina_wtt")),
    }

    # ---- Quota biogenica del carburante di baseline ----
    quota_bio = {}
    quota_bio_fonte = {}
    comb_usati = sorted({g.baseline_combustibile or a.baseline_combustibile for g in groups}) or [a.baseline_combustibile]
    for comb in comb_usati:
        if a.quota_biocarburante_pct is not None:
            quota_bio[comb] = float(a.quota_biocarburante_pct)
            quota_bio_fonte[comb] = "utente"
            continue
        voce = lib.quota_bio_gasolio(a.anno_fattori) if comb == "diesel" else None
        if voce is not None and voce.get("valore") is not None:
            quota_bio[comb] = float(voce["valore"])
            quota_bio_fonte[comb] = voce["id"]
            used[voce["id"]] = voce
        else:
            quota_bio[comb] = 0.0
            quota_bio_fonte[comb] = voce["id"] if voce is not None else "assente"
            if voce is not None:
                used[voce["id"]] = voce
            avvertenze.append(
                f"Quota biogenica del {'gasolio' if comb == 'diesel' else 'carburante ' + comb} di baseline non disponibile "
                f"({'voce di libreria ' + voce['id'] + ' da compilare' if voce is not None else 'nessuna voce in libreria'}): "
                "usato 0%, la baseline e' leggermente sovrastimata. Inserire il dato ufficiale nazionale dell'anno "
                "o la quota dichiarata dal fornitore.")
            motivi_qualita.append(f"quota biogenica del carburante di baseline ({comb}) non valorizzata")
    if a.quota_biocarburante_pct == 0:
        avvertenze.append("Quota biogenica del carburante di baseline posta a 0%: se il gasolio contiene biodiesel "
                          "la baseline e' leggermente sovrastimata. Il verificatore puo' richiedere di valorizzarla.")

    # ---- Titolarita' della ricarica domestica (doppio conteggio) ----
    prop = proponente or {}
    titolarita = prop.get("titolarita_ricarica_domestica")
    kwh_tot_in = (energy.kwh_deposito + energy.kwh_domestica + energy.kwh_pubblica) * mult
    quota_esclusa = 0.0
    doppio = None
    rischi = []
    if titolarita in ("dipendente", "esclusa") and energy.kwh_domestica > 0:
        q_home = energy.kwh_domestica * mult / kwh_tot_in if kwh_tot_in > 0 else 0.0
        if a.doppio_conteggio_domestica == "escludi":
            quota_esclusa = q_home
            avvertenze.append(
                f"Ricarica domestica di titolarita' '{titolarita}': esclusi dalla riduzione i km corrispondenti "
                f"({q_home * 100:.1f}% dell'energia di ricarica) e i relativi kWh.")
        else:
            rischi.append(f"Ricarica domestica di titolarita' '{titolarita}' inclusa nel calcolo "
                          f"({q_home * 100:.1f}% dell'energia): rischio di doppio conteggio.")
        doppio = {"titolarita_ricarica_domestica": titolarita, "gestione": a.doppio_conteggio_domestica,
                  "quota_energia_domestica_pct": round(q_home * 100.0, 2),
                  "quota_esclusa_pct": round(quota_esclusa * 100.0, 2)}
    if proponente is not None:
        if prop.get("nessun_credito_venduto") is False:
            rischi.append("Il proponente non dichiara l'assenza di crediti venduti per queste riduzioni: rischio di doppio conteggio.")
        if prop.get("nessun_altro_programma") is False:
            rischi.append("Il proponente non dichiara l'assenza di altri programmi GHG per queste riduzioni: rischio di doppio conteggio.")
    for r_ in rischi:
        avvertenze.append(r_)
    k_scale = 1.0 - quota_esclusa

    breakdown = []
    per_gruppo = []
    be_comb_kg = 0.0
    be_comb_by_fuel = {}
    be_wtt_kg = 0.0
    pe_phev_kg = 0.0
    pe_phev_wtt_kg = 0.0
    km_tot = 0.0
    km_esclusi = 0.0
    alt_gruppi = []
    alt_tot = {"veicolo_attuale": 0.0, "sostituto_combustione": 0.0}
    senza_sostituto = []

    # ---- Baseline ----
    for g in groups:
        comb = g.baseline_combustibile or a.baseline_combustibile
        fossil_share = 1.0 - quota_bio[comb] / 100.0
        km_g = g.km * k_scale
        km_esclusi += g.km * (1.0 - k_scale) * mult
        f_id = "gasolio_combustione" if comb == "diesel" else "benzina_combustione"
        fe = fe_fuel[comb]()
        fe_w = fe_wtt[comb]() if a.includi_well_to_tank else 0.0

        kml_att = g.baseline_km_l
        kml_sost = g.baseline_sostituto_km_l
        kml_pre, scelta_pre = _kml_scelto(a.baseline_metodo, kml_att, kml_sost)
        f_post = _quota_dopo_contratto(g.data_fine_contratto, p_da, p_a) if (kml_sost and p_da and p_a) else 0.0
        kml_post = kml_sost if kml_sost else kml_pre

        def _litri(kml_a: float, kml_b: float, fp: float) -> float:
            if kml_a <= 0 or kml_b <= 0:
                return 0.0
            return km_g * mult * ((1.0 - fp) / kml_a + fp / kml_b)

        litri = _litri(kml_pre, kml_post, f_post)
        kg = litri * fe * fossil_share
        be_comb_kg += kg
        be_comb_by_fuel[comb] = be_comb_by_fuel.get(comb, 0.0) + kg
        km_tot += km_g * mult
        usa_sost = bool(kml_sost) and (scelta_pre == "sostituto_combustione" or f_post >= 0.5)
        fonte_kml = "sostituto_wltp" if usa_sost else g.fonte_baseline
        breakdown.append({
            "scenario": "baseline", "voce": f"Combustione {comb} – {g.gruppo}",
            "quantita": round(litri, 1), "unita": "L", "fattore_id": f_id,
            "tco2e": round(kg / 1000.0, 4), "fonte_km_l": fonte_kml,
        })
        if tipo == "ex_post":
            bil.add("baseline", f"Km {g.gruppo}", "fonti_dati", fonti["km"], kg / 1000.0)
        bil.add("baseline", f"Consumo baseline km/L {g.gruppo}", "fonti_dati", fonte_kml, kg / 1000.0)

        # Alternative di baseline (solo combustione + WTT, stessi km)
        def _em(kml_a, kml_b, fp):
            lt = _litri(kml_a, kml_b, fp)
            return (lt * fe * fossil_share + lt * fe_w) / 1000.0
        em_att = _em(kml_att, kml_post if kml_sost else kml_att, f_post)
        alt = [{"alternativa": "veicolo_attuale", "km_l": round(kml_att, 3), "fonte_km_l": g.fonte_baseline,
                "tco2e": round(em_att, 4)}]
        alt_tot["veicolo_attuale"] += em_att
        if kml_sost:
            em_sost = _em(kml_sost, kml_sost, 0.0)
            alt.append({"alternativa": "sostituto_combustione", "km_l": round(kml_sost, 3), "fonte_km_l": "sostituto_wltp",
                        "tco2e": round(em_sost, 4)})
            alt_tot["sostituto_combustione"] += em_sost
        else:
            alt_tot["sostituto_combustione"] += em_att
            senza_sostituto.append(g.gruppo)
        em_scelta = _em(kml_pre, kml_post, f_post)
        if not kml_sost:
            mot = "Sostituto a combustione non indicato: baseline sul solo veicolo attuale."
        elif a.baseline_metodo == "piu_conservativa":
            mot = ("Scelta l'alternativa con il consumo piu' efficiente (meno litri, baseline piu' bassa): "
                   + ("sostituto a combustione." if scelta_pre == "sostituto_combustione" else "veicolo attuale."))
        elif a.baseline_metodo == "sostituto_combustione":
            mot = "Metodo indicato: sostituto a combustione al rinnovo del noleggio."
        else:
            mot = "Metodo indicato: veicolo attuale."
        if f_post > 0:
            mot += (f" Dopo la fine del contratto ({g.data_fine_contratto.isoformat()}) si usa il sostituto: "
                    f"{f_post * 100:.0f}% del periodo.")
        alt_gruppi.append({"gruppo": g.gruppo, "alternative": alt, "scelta": scelta_pre,
                           "quota_periodo_dopo_contratto_pct": round(f_post * 100.0, 1),
                           "tco2e_scelta": round(em_scelta, 4), "_tco2e_scelta": em_scelta, "motivazione": mot})

        g_wtt = 0.0
        if a.includi_well_to_tank:
            g_wtt = litri * fe_w
            be_wtt_kg += g_wtt
            breakdown.append({
                "scenario": "baseline", "voce": f"Well-to-tank {comb} – {g.gruppo}",
                "quantita": round(litri, 1), "unita": "L",
                "fattore_id": "gasolio_wtt" if comb == "diesel" else "benzina_wtt",
                "tco2e": round(g_wtt / 1000.0, 4),
            })

        # PHEV: benzina oltre l'autonomia elettrica
        g_phev = 0.0
        if g.litri_benzina_misurati is not None or g.km_termici_phev > 0:
            litri_b = (g.litri_benzina_misurati * k_scale if g.litri_benzina_misurati is not None
                       else g.km_termici_phev * k_scale * g.l100km_benzina_phev / 100.0 * mult)
            if litri_b > 0:
                g_phev = litri_b * fe_fuel["benzina"]()
                pe_phev_kg += g_phev
                breakdown.append({
                    "scenario": "progetto", "voce": f"Benzina PHEV oltre autonomia – {g.gruppo}",
                    "quantita": round(litri_b, 1), "unita": "L", "fattore_id": "benzina_combustione",
                    "tco2e": round(g_phev / 1000.0, 4),
                })
                bil.add("progetto", f"Litri benzina PHEV {g.gruppo}", "fonti_dati", fonti["litri_phev"], g_phev / 1000.0)
                if a.includi_well_to_tank:
                    w = litri_b * fe_wtt["benzina"]()
                    pe_phev_wtt_kg += w
                    breakdown.append({
                        "scenario": "progetto", "voce": f"Well-to-tank benzina PHEV – {g.gruppo}",
                        "quantita": round(litri_b, 1), "unita": "L", "fattore_id": "benzina_wtt",
                        "tco2e": round(w / 1000.0, 4),
                    })
        per_gruppo.append({
            "gruppo": g.gruppo, "n_veicoli": g.n_veicoli,
            "km_periodo": round(km_g * mult, 1),
            "baseline_km_l": round(km_g * mult / litri, 3) if litri > 0 else 0.0,
            "fonte_km_l": fonte_kml,
            "baseline_tco2e": round((kg + g_wtt) / 1000.0, 3),
            "phev_benzina_tco2e": round(g_phev / 1000.0, 3),
        })
    for comb, kg in be_comb_by_fuel.items():
        bil.add("baseline", f"Fattore di emissione {comb}", "fattori",
                "gasolio_combustione" if comb == "diesel" else "benzina_combustione", kg / 1000.0)
    if pe_phev_kg > 0:
        bil.add("progetto", "Fattore di emissione benzina (PHEV)", "fattori", "benzina_combustione", pe_phev_kg / 1000.0)
    if senza_sostituto:
        avvertenze.append(AVVISO_SOSTITUTO[0].upper() + AVVISO_SOSTITUTO[1:]
                          + f" (gruppi: {', '.join(senza_sostituto)}).")

    # ---- Progetto: elettricita' ----
    f_loc = lib.electricity_location(a.anno_fattori)
    gas_el = "co2"
    voce_co2e = lib.electricity_location_co2e(int(f_loc["anno"]))
    compilata = voce_co2e is not None and voce_co2e.get("valore") is not None
    if a.elettricita_gas == "co2e" or (a.elettricita_gas is None and compilata):
        if not compilata:
            raise ValueError(
                f"Fattore elettrico in CO2e per il {f_loc['anno']} da compilare in libreria: "
                "usa elettricita_gas='co2' oppure fornisci il valore con fattori_override "
                f"('{voce_co2e['id'] if voce_co2e else 'elettricita_it_consumi_<anno>_co2e'}') indicandone la fonte.")
        f_loc = voce_co2e
        gas_el = "co2e"
    fe_loc = use(f_loc)
    ref_tr = None
    if gas_el == "co2":
        try:
            ref_tr = lib.get("quota_ch4_n2o_termoelettrico_2023")
        except ValueError:
            ref_tr = None

    kwh_dep = energy.kwh_deposito * mult
    kwh_home_tot = energy.kwh_domestica * mult
    kwh_home = kwh_home_tot * (0.0 if quota_esclusa > 0 else 1.0)
    kwh_pub = energy.kwh_pubblica * mult
    fv_periodo = a.fv_autoconsumo_kwh_anno * (mult / 365.0 if tipo == "ex_ante" else giorni_periodo / 365.0)
    kwh_fv = min(kwh_dep, max(0.0, fv_periodo))
    if fv_periodo > kwh_dep + 1e-9:
        avvertenze.append("Il fotovoltaico dichiarato supera l'energia caricata in deposito: conteggiato solo fino al prelievo del deposito.")
    kwh_dep_rete = kwh_dep - kwh_fv

    if a.metodo_elettricita == "market":
        fe_grid_other = float(a.fe_residual_mix_kg_kwh)
        id_grid_other = "residual_mix_utente"
        used[id_grid_other] = {
            "id": id_grid_other, "categoria": "elettricita_market", "valore": fe_grid_other,
            "unita": "kgCO2/kWh", "gas": "CO2", "anno": a.anno_fattori or 0, "stato": "fornito_utente",
            "fonte": "Residual mix fornito dall'utente (AIB European Residual Mix)", "url": "", "note": "",
        }
        kwh_go = kwh_dep_rete * a.quota_rinnovabile_deposito_pct / 100.0
        kwh_dep_grid = kwh_dep_rete - kwh_go
        fe_dep, id_dep = fe_grid_other, id_grid_other
    else:
        kwh_go = 0.0
        if a.quota_rinnovabile_deposito_pct > 0:
            avvertenze.append("La quota rinnovabile (GO/PPA) e' considerata solo con metodo market-based: ignorata nel location-based.")
        kwh_dep_grid = kwh_dep_rete
        fe_grid_other, id_grid_other = fe_loc, f_loc["id"]
        fe_dep, id_dep = fe_loc, f_loc["id"]

    if a.profilo_orario_kg_kwh is not None and a.metodo_elettricita == "location":
        hf = _hourly_weighted_factor(energy.profilo_deposito_kw or [], a.profilo_orario_kg_kwh)
        if hf is not None:
            fe_dep, id_dep = hf, "profilo_orario_utente"
            used[id_dep] = {
                "id": id_dep, "categoria": "elettricita_oraria", "valore": round(hf, 5),
                "unita": "kgCO2/kWh", "gas": "CO2", "anno": a.anno_fattori or 0, "stato": "fornito_utente",
                "fonte": "Profilo orario fornito dall'utente, pesato sulla curva di ricarica del deposito",
                "url": "", "note": "Valore medio pesato risultante.",
            }
        else:
            avvertenze.append("Profilo orario fornito ma curva di ricarica del deposito assente: usato il fattore medio annuo.")

    pe_dep = kwh_dep_grid * fe_dep
    pe_home = kwh_home * fe_grid_other
    pe_pub = kwh_pub * fe_grid_other
    for voce, q, fid, kg in (
        ("Elettricita' deposito (rete)", kwh_dep_grid, id_dep, pe_dep),
        ("Elettricita' deposito con GO/PPA", kwh_go, "go_ppa", 0.0),
        ("Elettricita' deposito da FV in sito", kwh_fv, "fv_sito", 0.0),
        ("Elettricita' ricarica domestica", kwh_home, id_grid_other, pe_home),
        ("Elettricita' ricarica pubblica (incl. energia non servita)", kwh_pub, id_grid_other, pe_pub),
    ):
        if q > 0 or voce.startswith("Elettricita' deposito (rete)"):
            breakdown.append({
                "scenario": "progetto", "voce": voce, "quantita": round(q, 1), "unita": "kWh",
                "fattore_id": fid, "tco2e": round(kg / 1000.0, 4),
            })
    if quota_esclusa > 0:
        breakdown.append({
            "scenario": "progetto", "voce": f"Ricarica domestica esclusa (titolarita' {titolarita})",
            "quantita": round(kwh_home_tot, 1), "unita": "kWh", "fattore_id": "", "tco2e": 0.0,
        })
        breakdown.append({
            "scenario": "baseline", "voce": f"Km esclusi per ricarica domestica (titolarita' {titolarita})",
            "quantita": round(km_esclusi, 1), "unita": "km", "fattore_id": "", "tco2e": 0.0,
        })
    pe_el_kg = pe_dep + pe_home + pe_pub
    bil.add("progetto", "kWh deposito", "fonti_dati", fonti["kwh_deposito"], pe_dep / 1000.0)
    bil.add("progetto", "kWh ricarica domestica", "fonti_dati", fonti["kwh_domestica"], pe_home / 1000.0)
    bil.add("progetto", "kWh ricarica pubblica", "fonti_dati", fonti["kwh_pubblica"], pe_pub / 1000.0)
    bil.add("progetto", "Fattore di emissione elettrico", "fattori",
            "elettricita_market" if a.metodo_elettricita == "market" else "elettricita_location", pe_el_kg / 1000.0)

    pe_el_wtt = 0.0
    if a.includi_well_to_tank:
        kwh_grid_tot = kwh_dep_grid + kwh_go + kwh_home + kwh_pub
        pe_el_wtt = kwh_grid_tot * float(a.fe_upstream_elettricita_kg_kwh)
        used["upstream_elettricita_utente"] = {
            "id": "upstream_elettricita_utente", "categoria": "wtt_elettricita",
            "valore": float(a.fe_upstream_elettricita_kg_kwh), "unita": "kgCO2e/kWh", "gas": "CO2e",
            "anno": a.anno_fattori or 0, "stato": "fornito_utente",
            "fonte": "Fattore upstream elettricita' fornito dall'utente", "url": "", "note": "",
        }
        breakdown.append({
            "scenario": "progetto", "voce": "Well-to-tank elettricita' di rete", "quantita": round(kwh_grid_tot, 1),
            "unita": "kWh", "fattore_id": "upstream_elettricita_utente", "tco2e": round(pe_el_wtt / 1000.0, 4),
        })

    # ---- Totali ----
    be_t = (be_comb_kg + be_wtt_kg) / 1000.0
    pe_t = (pe_el_kg + pe_el_wtt + pe_phev_kg + pe_phev_wtt_kg) / 1000.0
    le_t = a.leakage_tco2e_anno * (1.0 if tipo == "ex_ante" else giorni_periodo / 365.0)
    er_lorda = be_t - pe_t - le_t
    if tipo == "ex_ante":
        bil.add("comune", "Km dichiarati (comuni a baseline e progetto)", "fonti_dati", fonti["km"], max(0.0, er_lorda))
    incertezza = bil.risultato(be_t, pe_t, er_lorda, a.incertezza_metodo, a.incertezza_pct)
    if a.includi_well_to_tank:
        incertezza["componenti_non_quantificate"] = ["fattori well-to-tank"]
    sconto = incertezza["sconto_applicato_pct"]
    er_netta = er_lorda * (1.0 - sconto / 100.0) if er_lorda > 0 else er_lorda
    if er_lorda <= 0:
        avvertenze.append("Le emissioni di progetto non sono inferiori alla baseline: nessuna riduzione.")
    if tipo == "ex_ante":
        avvertenze.insert(0, "Stima ex-ante dalla simulazione del giorno tipo: non e' un dato misurato e non e' verificata.")

    annual_factor = 1.0 if tipo == "ex_ante" else 365.0 / giorni_periodo
    er_anno = er_netta * annual_factor

    # Valore economico (separato dai risparmi di cassa del TCO)
    fossil_avoided_t = (be_comb_kg - pe_phev_kg) / 1000.0 * annual_factor
    valore = _carbon_value(a, er_anno, fossil_avoided_t)

    cumulata = []
    acc = 0.0
    for _ in range(int(a.orizzonte_anni)):
        acc += er_anno
        cumulata.append(round(acc, 2))

    scelta_tot = sum(x.pop("_tco2e_scelta") for x in alt_gruppi)
    baseline_alternative = {
        "metodo": a.baseline_metodo,
        "alternative_considerate": [
            {"alternativa": "veicolo_attuale", "descrizione": "Continuazione del veicolo a combustione in uso (consumo attuale).",
             "tco2e": round(alt_tot["veicolo_attuale"], 3)},
            {"alternativa": "sostituto_combustione", "descrizione": "Sostituto a combustione al rinnovo del noleggio (consumo WLTP).",
             "tco2e": round(alt_tot["sostituto_combustione"], 3),
             "disponibile": not senza_sostituto, "gruppi_senza_sostituto": senza_sostituto},
        ],
        "tco2e_scelta": round(scelta_tot, 3),
        "per_gruppo": alt_gruppi,
        "motivazione": {
            "piu_conservativa": "Per ogni gruppo si usa l'alternativa con il consumo piu' efficiente: la baseline piu' bassa "
                                "e quindi la riduzione piu' prudente. Dopo la fine del contratto si usa il sostituto.",
            "veicolo_attuale": "Baseline sul veicolo attuale; dopo la fine del contratto si usa il sostituto, se indicato.",
            "sostituto_combustione": "Baseline sul sostituto a combustione al rinnovo del noleggio, se indicato.",
        }[a.baseline_metodo],
    }

    return {
        "tipo": tipo,
        "giorni_periodo": float(a.giorni_operativi_anno) if tipo == "ex_ante" else float(giorni_periodo),
        "baseline_tco2e": round(be_t, 3),
        "progetto_tco2e": round(pe_t, 3),
        "leakage_tco2e": round(le_t, 3),
        "riduzione_lorda_tco2e": round(er_lorda, 3),
        "riduzione_netta_tco2e": round(er_netta, 3),
        "riduzione_netta_tco2e_anno": round(er_anno, 3),
        "riduzione_pct": round(er_netta / be_t * 100.0, 1) if be_t > 0 else 0.0,
        "incertezza": incertezza,
        "baseline_alternative": baseline_alternative,
        "quota_biocarburante_usata_pct": {k: round(v, 3) for k, v in quota_bio.items()},
        "quota_biocarburante_fonte": quota_bio_fonte,
        "elettricita_gas": gas_el,
        "doppio_conteggio": {**(doppio or {}), "rischi": rischi,
                             "km_esclusi": round(km_esclusi, 1)} if (doppio or rischi) else None,
        "qualita_dati": QUALITA_NON_IDONEA if motivi_qualita else QUALITA_IDONEA,
        "qualita_dati_motivi": motivi_qualita,
        "progetto_per_fonte_tco2e": {
            "deposito": round(pe_dep / 1000.0, 3),
            "domestica": round(pe_home / 1000.0, 3),
            "pubblica": round(pe_pub / 1000.0, 3),
            "phev_benzina": round(pe_phev_kg / 1000.0, 3),
            "well_to_tank": round((pe_el_wtt + pe_phev_wtt_kg) / 1000.0, 3),
        },
        "energia_kwh": {
            "deposito_rete": round(kwh_dep_grid, 1), "deposito_go": round(kwh_go, 1),
            "deposito_fv": round(kwh_fv, 1), "domestica": round(kwh_home, 1), "pubblica": round(kwh_pub, 1),
        },
        "km_periodo": round(km_tot, 1),
        "intensita_baseline_g_km": round(be_t * 1e6 / km_tot, 1) if km_tot > 0 else 0.0,
        "intensita_progetto_g_km": round(pe_t * 1e6 / km_tot, 1) if km_tot > 0 else 0.0,
        "riduzione_cumulata_tco2e": cumulata,
        "valore_economico": valore,
        "per_gruppo": per_gruppo,
        "breakdown": breakdown,
        "confine": project_boundary(a.includi_well_to_tank, any(g.km_termici_phev > 0 or g.litri_benzina_misurati for g in groups),
                                    a.metodo_elettricita, gas_el, ref_tr, fe_loc),
        "fattori_usati": list(used.values()),
        "ipotesi": asdict(a),
        "versione_metodologia": METODOLOGIA_VERSIONE,
        "versione_fattori": lib.versione,
        "dicitura": DICITURA_METODOLOGIA,
        "avvertenze": avvertenze,
    }


def _carbon_value(a: CarbonAssumptions, er_anno_t: float, fossil_avoided_t_anno: float) -> dict:
    """Valore economico delle riduzioni, tenuto separato dal TCO di cassa.

    - ombra / libero: riduzione netta x prezzo. Valore non monetario (decisionale/ESG).
    - ets2: CO2 fossile da carburante evitata x prezzo, dall'anno di avvio dell'ETS2.
      E' un costo di cassa evitato, ma indiretto: l'ETS2 grava sui fornitori di
      carburante e arriva all'azienda attraverso il prezzo alla pompa.
    """
    m = a.prezzo_carbonio_modalita
    prezzo = float(a.prezzo_carbonio_eur_t)
    anni = [a.anno_inizio + i for i in range(int(a.orizzonte_anni))]
    if m == "nessuno" or prezzo <= 0:
        return {"modalita": "nessuno", "prezzo_eur_t": 0.0, "eur_anno": 0.0, "eur_per_anno": [], "tipo_valore": "", "nota": ""}
    if m == "ets2":
        base = max(0.0, fossil_avoided_t_anno) * prezzo
        serie = [round(base if y >= a.anno_inizio_ets2 else 0.0, 0) for y in anni]
        return {
            "modalita": "ets2", "prezzo_eur_t": prezzo, "eur_anno": round(base, 0),
            "anni": anni, "eur_per_anno": serie,
            "tipo_valore": "cassa, indiretto",
            "nota": f"Costo ETS2 evitato sul carburante fossile non consumato, dal {a.anno_inizio_ets2}. "
                    "L'ETS2 grava sui fornitori di carburante e si riflette sul prezzo alla pompa; "
                    "prezzo e quota ribaltata sono ipotesi.",
        }
    base = max(0.0, er_anno_t) * prezzo
    return {
        "modalita": m, "prezzo_eur_t": prezzo, "eur_anno": round(base, 0),
        "anni": anni, "eur_per_anno": [round(base, 0)] * len(anni),
        "tipo_valore": "non monetario",
        "nota": "Prezzo ombra interno: valore per decisioni e rendicontazione ESG, non un flusso di cassa.",
    }

"""
Report cliente Y35 ("Fleet Electrification Assessment") dall'analisi calibrata della chat.

Costruisce il contenuto del report, con la struttura e lo stile dei report che Y35 emette
ai clienti, come lista di blocchi (titoli, paragrafi, messaggi chiave, tabelle, grafici).
Lo stesso contenuto viene poi impaginato in Word e in PDF da josa_core.report_cliente.

Non ricalcola il dimensionamento: usa i numeri dell'analisi (run_chat_analysis) cosi'
come li ha visti il team. Le uniche elaborazioni aggiuntive sono di presentazione:
- profilo di potenza della giornata tipo (una simulazione della configurazione raccomandata);
- sensibilita' del business case (stessa funzione business_case_infrastruttura, con
  risparmio e CAPEX variati);
- CO2 evitata con i fattori della libreria carbon (ISPRA / MASE).
"""
from __future__ import annotations

import copy
import datetime as _dt
import math
import re
from typing import Optional

from app import schemas, engine, report_affidabilita, report_coerenza
from josa_core.chat_engine import profile_to_analysis_payload
from josa_core.tco_powertrain import business_case_infrastruttura

MESI = ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno", "Luglio", "Agosto",
        "Settembre", "Ottobre", "Novembre", "Dicembre"]

# Fattori di emissione (libreria carbon, factors_it.json)
EF_RETE_KG_KWH = 0.2347      # ISPRA 2023, consumi elettrici
EF_GASOLIO_KG_L = 2.63       # MASE, tabella parametri standard 2022-2024
EF_BENZINA_KG_L = 2.348


# ── formattazione italiana ────────────────────────────────────────────────

def num(v, dec: int = 0) -> str:
    if v is None:
        return "–"
    s = f"{float(v):,.{dec}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def eur(v) -> str:
    return "–" if v is None else ("−\u00a0" if v < 0 else "") + "€\u00a0" + num(abs(v))


def eur2(v) -> str:
    """Euro con i centesimi, per i costi al giorno."""
    return "–" if v is None else ("−\u00a0" if v < 0 else "") + "€\u00a0" + num(abs(v), 2)


def pct(v, dec: int = 0) -> str:
    return "–" if v is None else num(v, dec) + "%"


def mesi_txt(m) -> str:
    return "oltre 5 anni" if m is None else f"{m} mesi"


def _is_dc(nome: str) -> bool:
    return "DC" in str(nome).upper()


def _n_ac(cfg: dict) -> int:
    return int(sum(v for k, v in (cfg or {}).items() if not _is_dc(k)))


def _n_dc(cfg: dict) -> int:
    return int(sum(v for k, v in (cfg or {}).items() if _is_dc(k)))


def _cfg_txt(cfg: dict) -> str:
    ac, dc = _n_ac(cfg), _n_dc(cfg)
    return f"{ac} AC" + (f" + {dc} DC" if dc else "")


def _elenco(nomi: list) -> str:
    nomi = [str(n) for n in nomi]
    return nomi[0] if len(nomi) == 1 else ", ".join(nomi[:-1]) + " e " + nomi[-1]


def slug(testo: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "", (testo or "").split(" ")[0]).upper()
    return s[:12] or "CLIENTE"


# ── documento a blocchi ───────────────────────────────────────────────────

class Doc:
    """Contenuto del report: blocchi neutri rispetto al formato (Word o PDF)."""

    def __init__(self, meta: dict):
        self.meta = meta
        self.blocchi: list[dict] = []
        self._tab = 0
        self._fig = 0

    def h1(self, testo):
        self.blocchi.append({"t": "h1", "testo": testo})

    def h2(self, testo):
        self.blocchi.append({"t": "h2", "testo": testo})

    def cap(self, chiave: str, titolo: str) -> int:
        """Capitolo numerato; i riferimenti {cap:chiave} nel testo si risolvono alla fine."""
        self._cap = getattr(self, "_cap", 0) + 1
        self._sez = 0
        self.capitoli = getattr(self, "capitoli", {})
        self.capitoli[chiave] = self._cap
        self.h1(f"{self._cap}. {titolo}")
        return self._cap

    def sez(self, titolo: str):
        self._sez += 1
        self.h2(f"{self._cap}.{self._sez} {titolo}")

    def risolvi_riferimenti(self):
        caps = getattr(self, "capitoli", {})
        sub = lambda t: re.sub(r"\{cap:(\w+)\}", lambda m: str(caps.get(m.group(1), "?")), t) if isinstance(t, str) else t
        for b in self.blocchi:
            for k in ("testo", "didascalia"):
                if k in b:
                    b[k] = sub(b[k])
            if "voci" in b:
                b["voci"] = [sub(v) for v in b["voci"]]
            if "righe" in b:
                b["righe"] = [[sub(c) for c in r] for r in b["righe"]]
        self.meta = {k: sub(v) for k, v in self.meta.items()}

    def p(self, testo):
        self.blocchi.append({"t": "p", "testo": testo})

    def chiave(self, testo):
        self.blocchi.append({"t": "chiave", "testo": testo})

    def nota(self, testo):
        self.blocchi.append({"t": "nota", "testo": testo})

    def elenco(self, voci):
        voci = [v for v in voci if v]
        if voci:
            self.blocchi.append({"t": "elenco", "voci": voci})

    def tab(self, didascalia, intest, righe, allinea=None, larghezze=None, totale=False):
        self._tab += 1
        n = len(intest)
        self.blocchi.append({"t": "tab", "didascalia": f"Tab. {self._tab} – {didascalia}",
                             "intest": intest, "righe": [[str(c) for c in r] for r in righe],
                             "allinea": allinea or ("l" + "r" * (n - 1)),
                             "larghezze": larghezze or [1] * n, "totale": totale})

    def img(self, png: Optional[bytes], didascalia, larghezza=0.92):
        if not png:
            return
        self._fig += 1
        self.blocchi.append({"t": "img", "png": png, "didascalia": f"Fig. {self._fig} – {didascalia}",
                             "larghezza": larghezza})


# ── elaborazioni di presentazione ─────────────────────────────────────────

def _profilo_potenza(sede: dict) -> list:
    """Potenza in sede nella giornata tipo (10 min), con la configurazione raccomandata."""
    pu = sede.get("payload_usato") or {}
    try:
        r = engine.run_simulate(schemas.SimulateRequest(
            gruppi=[schemas.FleetGroup(**g) for g in pu.get("gruppi", [])],
            catalogo_hardware=[schemas.HardwareSpec(**h) for h in pu.get("catalogo_hardware", [])],
            policy=schemas.EnginePolicy(**(pu.get("policy") or {})),
            configurazione=schemas.HardwareConfig(quantita=sede["configurazione_raccomandata"])))
        return [float(x) for x in r.get("timeline_p_kw") or []]
    except Exception:
        return []


def _fornitura_non_necessaria_txt(g: dict) -> str:
    """Aumento di potenza indicato ma non necessario con il DLM: si spiega perche' non si conta."""
    x = g.get("adeguamento_fornitura_non_necessario") or []
    if not x:
        return ""
    picchi = "; ".join(f"{a['nome']} {num(a['picco_dlm_kw'])} kW su {num(a['potenza_kw'])} kW" for a in x)
    return (f"con il DLM il picco della ricarica resta sotto la potenza disponibile ({picchi}). "
            f"I {eur(sum(a['indicato_eur'] for a in x))} indicati non sono nel CAPEX né nel rientro.")


def _variante_bc(bc: dict, capex_tot: float, rete: float, risparmio: float, tasso: float,
                 k_capex: float = 1.0, k_risp: float = 1.0, anni: int = 5) -> dict:
    """Business case con CAPEX e risparmio variati, stessa rampa e stesso calendario.
    payback_esteso_mesi: rientro cercato fino a 15 anni (oltre l'orizzonte del VAN), per dire
    "in quanto tempo" anche quando il rientro supera i 5 anni."""
    capex_anni = [c * k_capex for c in (bc.get("capex_per_anno_eur") or [capex_tot])]
    if bc.get("adeguamento_rete_incluso"):
        capex_anni = [capex_anni[0] + rete] + capex_anni[1:]
    rampa = tuple(bc.get("rampa_adozione") or (0.3, 0.9, 1.0))
    r = business_case_infrastruttura(capex_anni, risparmio * k_risp, anni=anni, rampa_adozione=rampa,
                                     tasso_sconto=tasso, capex_a_t0=False)
    lungo = business_case_infrastruttura(capex_anni, risparmio * k_risp, anni=ORIZZONTE_RIENTRO_ANNI,
                                         rampa_adozione=rampa, tasso_sconto=tasso, capex_a_t0=False)
    return {"payback_mesi": r.payback_mesi, "van_eur": r.van_eur, "payback_esteso_mesi": lungo.payback_mesi}


ORIZZONTE_RIENTRO_ANNI = 15
VITA_UTILE_ANNI = 10   # vita utile di riferimento delle colonnine per il VAN di lungo periodo


def rientro_txt(m5, esteso=None) -> str:
    """Rientro leggibile: in mesi entro 5 anni, in anni oltre (fino a 15), altrimenti "oltre 15 anni"."""
    if m5 is not None:
        return f"{m5} mesi"
    if esteso is not None:
        return f"{esteso} mesi ({num(esteso / 12, 1)} anni)"
    return f"oltre {ORIZZONTE_RIENTRO_ANNI} anni"


def pareggio(bc: dict, capex: float, rete: float, risparmio: float, tasso: float) -> dict:
    """Punto di pareggio del VAN a 5 anni: il VAN e' lineare in CAPEX e risparmio, quindi bastano
    due punti per trovare il CAPEX massimo (a pari risparmio) e il risparmio minimo (a pari CAPEX)."""
    out = {}
    v1 = _variante_bc(bc, capex, rete, risparmio, tasso)["van_eur"]
    v0c = _variante_bc(bc, capex, rete, risparmio, tasso, k_capex=0.0)["van_eur"]
    if v0c > v1:
        out["k_capex"] = v0c / (v0c - v1)
    v0r = _variante_bc(bc, capex, rete, risparmio, tasso, k_risp=0.0)["van_eur"]
    if v1 > v0r:
        out["k_risp"] = -v0r / (v1 - v0r)
    return out


def _it(testo: str) -> str:
    """Numeri all'italiana nelle ipotesi che arrivano dal motore (0.26 -> 0,26; 90 % -> 90%)."""
    t = re.sub(r"(?<=\d)\.(?=\d{1,2}(?!\d))", ",", str(testo))
    t = re.sub(r"(\d) %", r"\1%", t)
    return t.replace("%. ", "%; ")


USO_AUTO_ETICHETTE = {"casa_lavoro": "casa-lavoro", "promiscuo": "promiscuo", "commerciale": "commerciale"}

def co2_metodologia(sedi: list, econ: dict, carburante: str) -> Optional[dict]:
    """CO2 del piano con la libreria carbon (metodologia allineata alla ISO 14064-2), sugli stessi
    dati del business case: i km elettrici sono quelli che producono i litri evitati del risparmio,
    i kWh sono quelli dell'economia. Include la benzina residua dei PHEV, la quota biogenica e lo
    sconto per incertezza calcolato (IPCC Approach 1), come il modulo Carbon Accounting."""
    from josa_core.carbon.quantify import CarbonAssumptions, EnergyActivity, GroupActivity, quantify
    consumo = float(econ.get("consumo_carburante_l100km") or 6.0)
    q_pub = float(econ.get("quota_ricarica_pubblica_pct") or 0) / 100.0
    gruppi, kwh = [], 0.0
    for s in sedi:
        e = s.get("economia") or {}
        if e.get("km_convertiti_anno"):
            # economia con i km dell'anno espliciti: un gruppo per sede, km a carburante delle PHEV dichiarati
            km_tot = float(e["km_convertiti_anno"])
            l_oggi = float(e.get("litri_oggi_anno") or km_tot * consumo / 100)
            km_term = float(e.get("km_phev_a_carburante_anno") or 0)
            l_phev = float(e.get("litri_phev_anno") or km_term * consumo / 100)
            if km_tot > 0 and l_oggi > 0:
                gruppi.append(GroupActivity(gruppo=s["nome"], n_veicoli=int(s.get("n_bev") or 0) + int(s.get("n_phev") or 0),
                                            km=km_tot, km_termici_phev=km_term,
                                            l100km_benzina_phev=(100 * l_phev / km_term) if km_term else consumo,
                                            baseline_km_l=km_tot / l_oggi,
                                            baseline_combustibile=e.get("combustibile_oggi") or
                                            ("benzina" if carburante == "benzina" else "diesel")))
                # ibride plug-in di oggi: l'energia che caricano gia' oggi non e' una emissione in piu'
                kwh += float(e.get("kwh_anno") or 0) - float(e.get("kwh_oggi_anno") or 0)
            continue
        litri = float(e.get("litri_evitati_anno") or 0)
        qe = float(e.get("quota_elettrica_phev_pct") or 70) / 100.0
        n_b, n_p = int(s.get("n_bev") or 0), int(s.get("n_phev") or 0)
        den = n_b + n_p * qe
        if litri <= 0 or den <= 0:
            continue
        km_v = litri * 100.0 / consumo / den        # km annui per veicolo coerenti con i litri evitati
        if n_b:
            gruppi.append(GroupActivity(gruppo=f"{s['nome']} BEV", n_veicoli=n_b, km=n_b * km_v,
                                        baseline_km_l=100.0 / consumo))
        if n_p:
            gruppi.append(GroupActivity(gruppo=f"{s['nome']} PHEV", n_veicoli=n_p, km=n_p * km_v,
                                        km_termici_phev=n_p * km_v * (1 - qe), l100km_benzina_phev=consumo,
                                        baseline_km_l=100.0 / consumo))
        kwh += float(e.get("kwh_anno") or 0)
    if not gruppi:
        return None
    # valori annui passati come "giorno tipo" con 1 giorno operativo: il risultato e' gia' annuo
    r = quantify(gruppi, EnergyActivity(kwh_deposito=kwh * (1 - q_pub), kwh_pubblica=kwh * q_pub),
                 CarbonAssumptions(giorni_operativi_anno=1,
                                   baseline_combustibile="benzina" if carburante == "benzina" else "diesel"))
    pf = r.get("progetto_per_fonte_tco2e") or {}
    return {"baseline_t": r["baseline_tco2e"], "progetto_t": r["progetto_tco2e"],
            "elettrico_t": pf.get("deposito", 0) + pf.get("pubblica", 0) + pf.get("domestica", 0),
            "phev_benzina_t": pf.get("phev_benzina", 0), "lorda_t": r["riduzione_lorda_tco2e"],
            "netta_t": r["riduzione_netta_tco2e_anno"], "riduzione_pct": r["riduzione_pct"],
            "sconto_pct": (r.get("incertezza") or {}).get("sconto_applicato_pct", 0.0),
            "km": r.get("km_periodo"), "kwh": kwh}


def risultati_per_sede(sedi: list, tasso: float, econ: dict, carburante: str) -> list:
    """Numeri di ogni sede da sola (non cumulati): stessa rampa, stesso calendario e stesse regole
    del totale di gruppo, applicate al CAPEX e al risparmio della sede."""
    out = []
    for s in sedi:
        bc = s.get("business_case") or {}
        capex, risp = float(s.get("capex_eur") or 0), float((s.get("economia") or {}).get("risparmio_a_regime_eur") or 0)
        rete = float(s.get("adeguamento_rete_eur") or 0)
        v5 = _variante_bc(bc, capex, rete, risp, tasso)
        v10 = _variante_bc(bc, capex, rete, risp, tasso, anni=VITA_UTILE_ANNI)
        pb = bc.get("payback_mesi")
        try:
            co2 = co2_metodologia([s], econ, carburante)
        except Exception:  # pragma: no cover
            co2 = None
        lorda = (co2 or {}).get("lorda_t")
        out.append({"nome": s["nome"], "veicoli": int(s.get("n_phev") or 0) + int(s.get("n_bev") or 0),
                    "capex": capex, "risparmio": risp, "payback": pb,
                    "rientro": ("non rientra (risparmio negativo)" if risp <= 0 else
                                rientro_txt(pb, pb if pb is not None else v5["payback_esteso_mesi"])),
                    "van5": bc.get("van_eur") if bc.get("van_eur") is not None else v5["van_eur"],
                    "van10": v10["van_eur"], "co2_lorda": lorda})
    # CO2 netta della sede = sua riduzione lorda x il rapporto netta/lorda del gruppo: lo sconto per
    # incertezza resta quello del piano e le sedi sommano al totale
    try:
        g = co2_metodologia(sedi, econ, carburante)
    except Exception:  # pragma: no cover
        g = None
    k = g["netta_t"] / g["lorda_t"] if g and g.get("lorda_t") else None
    tot_l = sum(r["co2_lorda"] or 0 for r in out)
    for r in out:
        r["co2"] = (g["netta_t"] * (r["co2_lorda"] or 0) / tot_l) if k is not None and tot_l else None
    return out


def _tab_per_sede(d, per_sede: list, capex, risparmio, rientro, van, van10, co2, tasso, didascalia: str):
    righe = [[r["nome"], r["veicoli"], eur(r["capex"]), eur(r["risparmio"]), r["rientro"], eur(r["van5"]), eur(r["van10"]),
              num(r["co2"], 1) if r["co2"] is not None else "—"] for r in per_sede]
    righe.append(["Totale gruppo", sum(r["veicoli"] for r in per_sede), eur(capex), eur(risparmio), rientro, eur(van),
                  eur(van10), num((co2 or {}).get("netta_t"), 1) if co2 else "—"])
    d.tab(didascalia, ["Sede", "Veicoli", "CAPEX", "Risparmio/anno", "Rientro", f"VAN 5 anni ({num(tasso * 100)}%)",
                       f"VAN {VITA_UTILE_ANNI} anni", "CO2 netta (t/anno)"],
          righe, totale=True, larghezze=[2, 0.9, 1.3, 1.3, 1.5, 1.4, 1.4, 1.2])


def _testo_per_sede(per_sede: list) -> str:
    """Una frase che legge le sedi una per una: quali si ripagano in 5 anni, in 10, o no."""
    a5 = [r["nome"] for r in per_sede if (r["van5"] or 0) >= 0]
    a10 = [r["nome"] for r in per_sede if (r["van5"] or 0) < 0 <= (r["van10"] or 0)]
    no = [r["nome"] for r in per_sede if (r["van10"] or 0) < 0]
    parti = []
    if a5:
        parti.append(f"VAN positivo già a 5 anni: {_elenco(a5)}")
    if a10:
        parti.append(f"VAN positivo a {VITA_UTILE_ANNI} anni ma non a 5: {_elenco(a10)}")
    if no:
        parti.append(f"VAN negativo anche a {VITA_UTILE_ANNI} anni: {_elenco(no)}")
    return ("Ogni sede è calcolata da sola, con il suo investimento e il suo risparmio, con le stesse regole del "
            "totale: " + "; ".join(parti) + ". Il totale di gruppo è la somma delle sedi (il rientro di gruppo "
            "non è una somma: è quello del piano complessivo).")


def _alimentazione_attuale(profilo: dict) -> str:
    a = str(profilo.get("alimentazione_attuale") or "").lower()
    return "benzina" if any(x in a for x in ("benz", "phev", "plug", "ibrid", "hybrid")) else "gasolio"


# ── analisi di approfondimento (come nei report su misura) ────────────────
# Tutte usano le funzioni del motore e della chat senza cambiarle: simulazione della giornata
# tipo, risparmio per sede, business case. I punti per scenario e per ondata sono una stima
# sulla giornata tipo, ancorata alla configurazione raccomandata (verificata sulle settimane).

CANONE_RIFERIMENTO_EUR = 588.0   # canone medio NLT autovetture, Dataforce Q4 2025 (IVA esclusa)
LUNGHEZZE_DORSALE_M = (50, 100)
# Diametro esterno indicativo dei cavi unipolari FG16R16 0,6/1 kV (mm) per sezione (mm²)
DIAMETRO_CAVO_MM = {6: 7.5, 10: 8.5, 16: 9.5, 25: 11.5, 35: 12.5, 50: 14.5, 70: 16.5, 95: 18.5, 120: 20.5,
                    150: 22.5, 185: 25.0, 240: 28.0, 300: 31.0}
TUBI_DN = (50, 63, 75, 90, 110, 125, 140, 160, 200)   # cavidotto corrugato doppia parete, diametro esterno


def _cfg_ac(cfg: dict, n_ac: int) -> dict:
    out = {k: v for k, v in cfg.items() if _is_dc(k)}
    nome_ac = next((k for k in cfg if not _is_dc(k)), None)
    if nome_ac:
        out[nome_ac] = n_ac
    return out


def _copertura(gruppi: list, cat: list, policy: dict, cfg: dict) -> tuple:
    r = engine.run_simulate(schemas.SimulateRequest(
        gruppi=[schemas.FleetGroup(**g) for g in gruppi],
        catalogo_hardware=[schemas.HardwareSpec(**h) for h in cat],
        policy=schemas.EnginePolicy(**policy),
        configurazione=schemas.HardwareConfig(quantita={k: v for k, v in cfg.items() if v > 0})))
    k = r.get("kpi", {})
    return float(k.get("copertura_reale_pct", k.get("perc", 0.0))), float(k.get("e_int", 0.0))


def _ac_minimi(gruppi: list, cat: list, policy: dict, cfg: dict, target: float, n_max: int,
               esito: Optional[dict] = None) -> int:
    """Minimo numero di punti AC (DC invariati) con copertura >= target nella giornata tipo."""
    lo, hi = 1, max(1, n_max)
    massima = _copertura(gruppi, cat, policy, _cfg_ac(cfg, hi))[0]
    if massima < target:
        # limite di potenza o di finestra: altri punti non aumentano la copertura, si cerca
        # il minimo che raggiunge (quasi) la copertura massima possibile
        target = massima - 0.5
        if esito is not None:
            esito["limitato"] = True
    while lo < hi:
        mid = (lo + hi) // 2
        if _copertura(gruppi, cat, policy, _cfg_ac(cfg, mid))[0] >= target:
            hi = mid
        else:
            lo = mid + 1
    return lo


class _Stimatore:
    """Punti AC per una variante della sede, in proporzione alla configurazione raccomandata:
    punti = raccomandati x minimo(variante) / minimo(base), con i minimi calcolati sulla giornata tipo."""

    def __init__(self, sede: dict):
        pu = sede.get("payload_usato") or {}
        self.cat = pu.get("catalogo_hardware") or []
        self.policy = pu.get("policy") or {}
        self.cfg = sede["configurazione_raccomandata"]
        self.n_rac = _n_ac(self.cfg)
        self.n_max = max(self.n_rac * 3, sum(int(g["n_veicoli"]) for g in pu.get("gruppi", [])), 2)
        self.target, _ = _copertura(pu.get("gruppi", []), self.cat, self.policy, self.cfg)
        self.target = min(99.0, self.target)
        self.base = _ac_minimi(pu.get("gruppi", []), self.cat, self.policy, self.cfg, self.target, self.n_max)
        self.limitato = False

    def punti(self, gruppi: list, policy: Optional[dict] = None) -> int:
        if not gruppi or not self.n_rac:
            return 0
        esito = {}
        m = _ac_minimi(gruppi, self.cat, policy or self.policy, self.cfg, self.target, self.n_max, esito)
        n_veicoli = sum(int(g["n_veicoli"]) for g in gruppi)
        self.limitato = bool(esito.get("limitato"))
        if self.limitato:
            # limite di potenza: i punti non sono il vincolo, si indica il minimo che satura la potenza
            return max(1, min(n_veicoli, m))
        return max(1, min(n_veicoli, math.ceil(self.n_rac * m / max(1, self.base) - 1e-9)))

    def copertura(self, gruppi: list, policy: Optional[dict] = None, n_ac: Optional[int] = None) -> float:
        cfg = _cfg_ac(self.cfg, n_ac) if n_ac is not None else self.cfg
        return _copertura(gruppi, self.cat, policy or self.policy, cfg)[0] if gruppi else 0.0

    def energia(self, gruppi: list, policy: Optional[dict] = None) -> float:
        return _copertura(gruppi, self.cat, policy or self.policy, self.cfg)[1] if gruppi else 0.0


def _gruppi_scalati(gruppi: list, f: float) -> list:
    out = []
    for g in gruppi:
        n = int(round(g["n_veicoli"] * f))
        if n > 0:
            cm = g.get("contemporanei_max") or g["n_veicoli"]
            out.append(dict(g, n_veicoli=n, contemporanei_max=max(1, min(n, int(round(cm * f))))))
    return out


def _profilo_con_casa(profilo: dict, q: float) -> dict:
    p = copy.deepcopy(profilo)
    p["pct_casa"] = q
    for s in p.get("sedi") or []:
        if isinstance(s, dict):
            s["pct_casa"] = q
    return p


def _payload_quota_chat(profilo: dict, cat0):
    def f(q):
        pay = profile_to_analysis_payload(_profilo_con_casa(profilo, q), cat0)
        return pay["sedi"], pay["economia"]
    return f


def _manut_netta(e: dict) -> float:
    """Manutenzione nel risparmio: auto (solo se indicata dal cliente) meno colonnine nuove."""
    return float(e.get("risparmio_manutenzione_eur_anno") or 0) - float(e.get("manutenzione_colonnine_eur_anno") or 0)


def scenari_casa(analisi: dict, payload_quota, stimatori: dict, quote=(0, 25, 50), piano_con_wallbox: bool = True) -> list:
    """Scenari di ricarica a casa: per ogni quota di conducenti con wallbox, energia in sede,
    punti AC stimati, CAPEX, costo dell'energia, risparmio, rientro e VAN (stessa rampa del piano).

    Coerenza con il piano: la riga della quota del piano riporta esattamente i numeri del piano; le
    altre quote si ottengono dal piano piu' la differenza calcolata sulla giornata tipo. I gruppi di
    auto che non vengono in sede non dipendono dalla quota di ricarica a casa della sede: restano
    come nel piano (con i loro prezzi: casa o colonnina pubblica)."""
    from app.chat_analysis import _capex_hw, _infrastruttura, _n_wallbox, _punti_nuovi, _risparmio_annuo
    sedi = analisi["sedi"]
    g = analisi["gruppo"]
    bc = g["business_case"]
    tasso = float((analisi.get("metodo") or {}).get("tasso_sconto_pct", 10)) / 100.0
    per_nome = {s["nome"]: s for s in sedi}
    fisiche = [s for s in sedi if not s.get("fuori_sede")]
    fuori = [s for s in sedi if s.get("fuori_sede")]
    # manutenzione: auto (se indicata) meno quella delle colonnine nuove, come nell'analisi
    manut = {s["nome"]: _manut_netta(s["economia"]) for s in sedi}
    attuali = sorted({float(s["pct_casa"]) for s in fisiche})
    # quota del piano: la riga che deve riportare il piano (percorso guidato: wallbox fuori dal CAPEX del
    # piano, quindi solo con quota 0)
    quota_piano = attuali[0] if len(attuali) == 1 and (piano_con_wallbox or attuali[0] == 0) else None
    quote = sorted(set(float(q) for q in quote) | ({quota_piano} if quota_piano is not None else set()))

    def grezzo(q):
        """Valori per sede fisica con la quota q, calcolati sulla giornata tipo."""
        sedi_q, ec = payload_quota(q)
        out = {}
        for p in sedi_q:
            st = stimatori.get(p["nome"])
            s0 = per_nome.get(p["nome"])
            if not st or not s0 or s0.get("fuori_sede") or p.get("fuori_sede"):
                continue
            cat = [schemas.HardwareSpec(**h) for h in p["catalogo_hardware"]]
            gs = p.get("gruppi_sim") or p["gruppi"]   # percorso guidato: gruppi completi per la simulazione
            n_ac = st.punti(gs, p["policy"])
            limitato = st.limitato
            cfg = _cfg_ac(st.cfg, n_ac)
            e = _risparmio_annuo(p, ec)
            wb = _n_wallbox(dict(p, gruppi=gs))
            nuovi_q = _punti_nuovi(cfg, p)
            # stessa linea elettrica dell'analisi (dorsale, quadri, scavi) con i punti dello scenario
            capex_q = _capex_hw(nuovi_q, cat) + wb * ec["costo_wallbox_casa_eur"] + _infrastruttura(cfg, nuovi_q, p)["totale_eur"]
            risp = e["risparmio_energia_eur_anno"] + manut.get(p["nome"], 0.0)
            # se la potenza della sede non basta, l'energia non caricata in sede va sulla rete pubblica
            cov = st.copertura(gs, p["policy"], n_ac)
            e_sede = st.energia(gs, p["policy"])
            extra_pub = 0.0
            if 0 < cov < st.target - 1.0:
                kwh_non_serviti = e_sede * (100.0 / cov - 1.0) * ec["giorni_lavorativi_anno"]
                extra_pub = kwh_non_serviti * max(0.0, ec["prezzo_energia_pubblica_eur_kwh"] - ec["prezzo_energia_aziendale_eur_kwh"])
            risp -= extra_pub
            out[p["nome"]] = dict(wallbox=wb, energia_sede=e_sede, punti_ac=n_ac, copertura=cov, capex=capex_q,
                                  carburante=e["carburante_evitato_eur_anno"],
                                  costo_energia=e["carburante_evitato_eur_anno"] - e["risparmio_energia_eur_anno"] + extra_pub,
                                  risparmio=risp, extra_pubblica=extra_pub, limitato=limitato)
        return out

    grezzi = {q: grezzo(q) for q in quote}
    # scarto tra il piano e il calcolo sulla giornata tipo, per sede, alla quota del piano
    scarto = {}
    if quota_piano is not None:
        for nome, x in grezzi[quota_piano].items():
            s0 = per_nome[nome]
            e0 = s0["economia"]
            scarto[nome] = dict(
                capex=float(s0["capex_eur"]) - x["capex"],
                risparmio=float(e0.get("risparmio_a_regime_eur") or 0) - x["risparmio"],
                carburante=float(e0.get("carburante_evitato_eur_anno") or 0) - x["carburante"],
                costo_energia=(float(e0.get("carburante_evitato_eur_anno") or 0) - float(e0.get("risparmio_a_regime_eur") or 0)
                               + _manut_netta(e0)) - x["costo_energia"],
                punti_ac=_n_ac(s0["configurazione_raccomandata"]) - x["punti_ac"],
                wallbox=int(s0.get("n_wallbox_casa") or 0) - x["wallbox"],
                energia_sede=float(s0.get("energia_sede_kwh_giorno") or 0) - x["energia_sede"])
    out = []
    for q in quote:
        tot = dict(quota=q, wallbox=0, wallbox_sede=0, energia_sede=0.0, punti_ac=0, capex=0.0, costo_energia=0.0,
                   carburante=0.0, risparmio=0.0, extra_pubblica=0.0, per_sede=[], limitato=False)
        for nome, x in grezzi[q].items():
            sc = scarto.get(nome, {})
            v = {k: x[k] + sc.get(k, 0) for k in ("capex", "risparmio", "carburante", "costo_energia", "energia_sede")}
            n_ac = max(1 if x["punti_ac"] else 0, int(x["punti_ac"] + sc.get("punti_ac", 0)))
            wb = max(0, int(x["wallbox"] + sc.get("wallbox", 0))) if x["wallbox"] or q == quota_piano else 0
            cov = float(per_nome[nome].get("copertura_pct") or x["copertura"]) if q == quota_piano else x["copertura"]
            tot["limitato"] = tot["limitato"] or x["limitato"]
            tot["extra_pubblica"] += x["extra_pubblica"]
            tot["wallbox"] += wb
            tot["wallbox_sede"] += wb
            tot["energia_sede"] += v["energia_sede"]
            tot["punti_ac"] += n_ac
            tot["copertura_min"] = min(tot.get("copertura_min", 100.0), cov)
            tot["capex"] += v["capex"]
            tot["carburante"] += v["carburante"]
            tot["costo_energia"] += v["costo_energia"]
            tot["risparmio"] += v["risparmio"]
            tot["per_sede"].append({"nome": nome, "punti_ac": n_ac, "wallbox": wb})
        # auto che non vengono in sede: come nel piano, in ogni scenario
        for s0 in fuori:
            e0 = s0["economia"]
            tot["wallbox"] += int(s0.get("n_wallbox_casa") or 0)
            tot["capex"] += float(s0.get("capex_eur") or 0)
            tot["carburante"] += float(e0.get("carburante_evitato_eur_anno") or 0)
            tot["risparmio"] += float(e0.get("risparmio_a_regime_eur") or 0)
            tot["costo_energia"] += (float(e0.get("carburante_evitato_eur_anno") or 0) - float(e0.get("risparmio_a_regime_eur") or 0)
                                     + _manut_netta(e0))
        tot["punti_dc"] = int(g.get("punti_dc", 0))
        if q == quota_piano:
            # la riga del piano e' il piano
            tot.update(capex=float(g["capex_eur"]), risparmio=float(g["risparmio_a_regime_eur"]),
                       payback_mesi=bc.get("payback_mesi"), van_eur=bc.get("van_eur"),
                       payback_esteso_mesi=_variante_bc(bc, g["capex_eur"], float(g.get("adeguamento_rete_eur") or 0),
                                                        g["risparmio_a_regime_eur"], tasso)["payback_esteso_mesi"])
        else:
            k_c = tot["capex"] / g["capex_eur"] if g.get("capex_eur") else 1.0
            k_r = tot["risparmio"] / g["risparmio_a_regime_eur"] if g.get("risparmio_a_regime_eur") else 1.0
            tot.update(_variante_bc(bc, g["capex_eur"], float(g.get("adeguamento_rete_eur") or 0), g["risparmio_a_regime_eur"],
                                    tasso, k_c, k_r))
        tot["attuale"] = q == quota_piano
        tot["dichiarata"] = len(attuali) == 1 and q in attuali
        out.append(tot)
    base0 = next((s for s in out if s["quota"] == 0), None)
    for s in out:
        if base0 and s["wallbox_sede"] > base0["wallbox_sede"]:
            # risparmio in piu' rispetto a nessuno a casa, per wallbox in piu' (solo auto che vengono in sede)
            s["risparmio_per_wallbox"] = (s["risparmio"] - base0["risparmio"]) / (s["wallbox_sede"] - base0["wallbox_sede"])
        else:
            s["risparmio_per_wallbox"] = None
    return out


def premio_canone(van: Optional[float], rampa: list, n_veicoli: int, tasso: float, anni: int = 5) -> Optional[float]:
    """Premio di canone mensile per veicolo (EV rispetto al termico) che porta il VAN a 5 anni a zero.
    Il premio si paga per i veicoli convertiti, che crescono con la stessa rampa del risparmio."""
    if van is None or n_veicoli <= 0:
        return None
    fatt = sum(12 * n_veicoli * (rampa[t] if t < len(rampa) else 1.0) / (1 + tasso) ** (t + 1) for t in range(anni))
    return van / fatt if fatt else None


def piano_ondate(analisi: dict, profilo: dict, stimatori: dict, extra_sedi: dict) -> list:
    """Ondate annuali di conversione: plug-in in flotta e punti AC cumulati per sede.
    Calendario: per sede o di flotta (scadenze_nlt_mesi / conversioni_per_anno), altrimenti la rampa del piano."""
    from app.chat_analysis import _lista, _mesi_conversione
    sedi = analisi["sedi"]
    flotta = _mesi_conversione({"scadenze_nlt_mesi": _lista(profilo.get("scadenze_nlt_mesi")),
                                "conversioni_per_anno": _lista(profilo.get("conversioni_per_anno"))})
    rampa = (analisi["gruppo"]["business_case"].get("rampa_adozione") or [0.3, 0.9, 1.0])
    info = []
    for s in sedi:
        ex = extra_sedi.get(s["nome"], {})
        esist = int(ex.get("n_bev_esistenti", 0) or 0) + int(ex.get("n_phev_esistenti", 0) or 0)
        n_tot = s["n_phev"] + s["n_bev"]
        mesi = _mesi_conversione(ex) if ex else []
        info.append((s, esist, n_tot, mesi))
    anni = 1
    for _, _, _, mesi in info:
        if mesi:
            anni = max(anni, min(5, math.ceil((max(mesi) + 1e-9) / 12)))
    if flotta:
        anni = max(anni, min(5, math.ceil((max(flotta) + 1e-9) / 12)))
    if not flotta and not any(m for *_, m in info):
        anni = max(anni, min(5, next((i + 1 for i, r in enumerate(rampa) if r >= 0.999), len(rampa))))
    ondate = []
    for a in range(anni):
        fine = 12 * (a + 1)
        riga = {"anno": a + 1, "plugin": 0, "punti_ac": 0, "per_sede": []}
        for s, esist, n_tot, mesi in info:
            da_conv = n_tot - esist
            if mesi:
                conv = sum(1 for m in mesi if m < fine)
            elif flotta:
                conv = round(da_conv * sum(1 for m in flotta if m < fine) / max(1, len(flotta)))
            else:
                conv = round(da_conv * (rampa[a] if a < len(rampa) else 1.0))
            if a == anni - 1:
                conv = da_conv
            plugin = min(n_tot, esist + conv)
            st = stimatori.get(s["nome"])
            if plugin <= 0 or not st:
                punti = 0
            elif plugin >= n_tot:
                punti = st.n_rac
            else:
                pu = s.get("payload_usato") or {}
                stima = st.punti(_gruppi_scalati(pu.get("gruppi", []), plugin / n_tot))
                punti = min(st.n_rac, plugin, max(min(2, st.n_rac), stima))
            riga["plugin"] += plugin
            riga["punti_ac"] += punti
            riga["per_sede"].append({"nome": s["nome"], "plugin": plugin, "punti_ac": punti})
        ondate.append(riga)
    # i punti non diminuiscono da un'ondata alla successiva
    for i in range(1, len(ondate)):
        for j, ps in enumerate(ondate[i]["per_sede"]):
            ps["punti_ac"] = max(ps["punti_ac"], ondate[i - 1]["per_sede"][j]["punti_ac"])
        ondate[i]["punti_ac"] = sum(ps["punti_ac"] for ps in ondate[i]["per_sede"])
    return ondate


def _tubo_dn(sezione_mm2: float, paralleli: int, pe_mm2: Optional[float]) -> Optional[int]:
    """Cavidotto interrato: riempimento <= 40% della sezione interna (CEI 11-17), con riserva
    per una seconda linea uguale (ampliamento). Diametro interno ~ 0,85 x DN."""
    d = DIAMETRO_CAVO_MM.get(int(sezione_mm2))
    if not d:
        return None
    dpe = DIAMETRO_CAVO_MM.get(int(pe_mm2 or sezione_mm2), d)
    area = paralleli * 4 * math.pi * d * d / 4 + math.pi * dpe * dpe / 4
    d_int = math.sqrt(2 * area / 0.40 * 4 / math.pi)
    return next((dn for dn in TUBI_DN if 0.85 * dn >= d_int), TUBI_DN[-1])


def cavidotti(sedi: list) -> list:
    """Dorsale dal quadro generale al quadro di ricarica, per sede e lunghezza (stesso calcolo
    del progetto elettrico: Ib sul limite DLM, sezione, caduta di tensione, interruttore)."""
    from josa_core.progetto_elettrico import dimensiona_impianto
    out = []
    for s in sedi:
        pu = s.get("payload_usato") or {}
        kw = {h["nome"]: h.get("potenza_kw") for h in pu.get("catalogo_hardware", [])}
        pol = pu.get("policy") or {}
        punti = [{"tipo": k, "potenza_kw": kw.get(k) or (22 if not _is_dc(k) else 30), "quantita": int(v)}
                 for k, v in s["configurazione_raccomandata"].items() if v > 0]
        limite = pol.get("p_shaving_kw") or pol.get("p_rete_kw")
        for L in LUNGHEZZE_DORSALE_M:
            try:
                r = dimensiona_impianto({"punti": punti, "potenza_ev_kw": limite, "lunghezza_dorsale_m": L})
            except ValueError:
                continue
            dz = r["zone"][0]["dorsale"]
            pe = re.search(r"\+ 1x(\d+)", dz.get("cavo", ""))
            out.append({"sede": s["nome"], "lunghezza_m": L, "potenza_kw": dz["potenza_kw"], "ib_a": dz["ib_a"],
                        "in_a": dz["in_a"], "cavo": dz["cavo"], "dv_pct": dz["dv_pct"],
                        "tubo_dn": _tubo_dn(dz["sezione_mm2"], int(dz.get("paralleli") or 1),
                                            float(pe.group(1)) if pe else None)})
    return out


# ── percorso guidato (inserimento manuale) ────────────────────────────────

def _tipo_gruppo(g: dict) -> str:
    """PHEV se ha autonomia elettrica o consumo di benzina indicati, oppure batteria piccola senza DC."""
    if g.get("autonomia_elettrica_km") or g.get("consumo_benzina_l100km"):
        return "PHEV"
    if not g.get("accetta_ricarica_dc", True) and float(g.get("batteria_kwh") or 99) < 30:
        return "PHEV"
    return "BEV"


def _payload_guidato(gruppi: list, pct_casa: Optional[float], nome: str, policy: dict, cat: list) -> dict:
    """Sede nel formato della chat (per _risparmio_annuo e gli scenari) dai gruppi del percorso guidato."""
    gg = []
    for g in gruppi:
        g = dict(g)
        if pct_casa is not None:
            g["ricarica_domestica"] = pct_casa > 0
            g["pct_veicoli_con_casa"] = pct_casa
        gg.append(g)
    n = {"PHEV": 0, "BEV": 0}
    for g in gg:
        n[_tipo_gruppo(g)] += int(g["n_veicoli"])
    tot = max(1, sum(n.values()))
    km_g = sum(float(g["km_per_giro"]) * float(g.get("giri_per_veicolo_giorno") or 1) * int(g["n_veicoli"]) for g in gg) / tot
    casa = sum((float(g.get("pct_veicoli_con_casa") or 0) if g.get("ricarica_domestica") else 0.0) * int(g["n_veicoli"])
               for g in gg) / tot
    # _risparmio_annuo cerca i gruppi per nome: il primo PHEV e il primo BEV danno consumo e autonomia
    per_tipo = {}
    for g in gg:
        per_tipo.setdefault(_tipo_gruppo(g), dict(g, gruppo=_tipo_gruppo(g)))
    ini, fine = str(gg[0].get("finestra_inizio") or "08:00")[:5], str(gg[0].get("finestra_fine") or "17:00")[:5]
    return {"nome": nome, "gruppi": gg, "gruppi_tipo": list(per_tipo.values()), "catalogo_hardware": cat, "policy": policy,
            "n_phev": n["PHEV"], "n_bev": n["BEV"], "pct_casa": round(casa, 1), "km_giornalieri": km_g,
            "km_anno_veicolo": km_g * 220, "km_per_gruppo": False, "km_giornalieri_bev": km_g, "km_giornalieri_phev": km_g,
            "n_bev_esistenti": 0, "n_phev_esistenti": 0, "punti_ac_esistenti": 0, "punti_dc_esistenti": 0,
            "spesa_carburante_eur_anno": None, "finestra": f"{ini}-{fine}",
            "notte_in_sede": any(g.get("ricarica_notturna_azienda") for g in gg)}


def _per_risparmio(p: dict) -> dict:
    return dict(p, gruppi=p["gruppi_tipo"])


def guidato_payload_quota(guidato: dict):
    def f(q):
        p0 = guidato["p"]
        p = _payload_guidato(p0["gruppi"], q, p0["nome"], p0["policy"], p0["catalogo_hardware"])
        return [dict(_per_risparmio(p), gruppi_sim=p["gruppi"])], guidato["economia"]
    return f


def analisi_da_percorso_guidato(req: dict) -> dict:
    """Analisi nel formato della chat dai dati del percorso guidato (inserimento manuale):
    configurazione scelta nei risultati, verifica settimanale, risparmio e business case
    con le stesse funzioni della chat. Nessun ricalcolo del dimensionamento."""
    from app.chat_analysis import _business_case, _capex_hw, _energia, _infrastruttura, _risparmio_annuo, _verifica, _ok
    gruppi_d = [g for g in (req.get("gruppi") or []) if int(g.get("n_veicoli") or 0) > 0]
    cfg = {k: int(v) for k, v in (req.get("config") or {}).items() if v and int(v) > 0}
    if not gruppi_d or not cfg:
        raise ValueError("Completa prima l'analisi: mancano flotta o configurazione.")
    cat_d = req.get("catalogo_hardware") or []
    tp = req.get("tco_params") or {}
    gruppi = [schemas.FleetGroup(**g) for g in gruppi_d]
    cat = [schemas.HardwareSpec(**h) for h in cat_d]
    policy = schemas.EnginePolicy(**(req.get("policy") or {}))
    pol_d = policy.model_dump(mode="json")
    gruppi_j = [g.model_dump(mode="json") for g in gruppi]
    cat_j = [h.model_dump(mode="json") for h in cat]
    nome = (str(req.get("nome_sede") or "").strip() or "Sede")[:80]
    econ = profile_to_analysis_payload(dict(n_bev=1, km_giornalieri=50, finestra_inizio="08:00", finestra_fine="17:00",
                                            p_rete_kw=policy.p_rete_kw))["economia"]
    ipotesi = []
    for k_tp, k_ec, lab in (("c_pri_medio", "prezzo_energia_aziendale_eur_kwh", "energia in sede"),
                            ("c_pri_medio", "prezzo_energia_domestica_eur_kwh", None),
                            ("c_pub", "prezzo_energia_pubblica_eur_kwh", "ricarica pubblica"),
                            ("e_l", "prezzo_carburante_eur_l", "carburante")):
        if tp.get(k_tp) is not None:
            econ[k_ec] = float(tp[k_tp])
    if tp.get("km_l"):
        econ["consumo_carburante_l100km"] = 100.0 / float(tp["km_l"])
    if tp.get("fin_discount_rate") is not None:
        econ["tasso_sconto_pct"] = float(tp["fin_discount_rate"]) * 100
    if tp.get("c_mnt_die") is not None and tp.get("c_mnt_ev") is not None:
        econ["risparmio_manutenzione_eur_anno"] = 0.0  # come nella chat: solo se indicato in € l'anno
    energia = _energia(econ)
    p = _payload_guidato(gruppi_j, None, nome, pol_d, cat_j)
    sim = engine.run_simulate(schemas.SimulateRequest(gruppi=gruppi, catalogo_hardware=cat, policy=policy,
                                                      energia=energia, configurazione=schemas.HardwareConfig(quantita=cfg)))
    k = sim.get("kpi", {})
    tl = sim.get("timeline_p_kw") or []
    ver = _verifica(gruppi, cat, policy, energia, cfg, 60.0)
    ver = dict(ver, scenari_non_superati=[sc["scenario"] for sc in ver["scenari"] if not _ok(sc)])
    e = _risparmio_annuo(_per_risparmio(p), econ)
    manut_col = sum(int(v) * float(h.costo_manutenzione_eur_anno or 0) for k, v in cfg.items() for h in cat if h.nome == k)
    risp = float(e["risparmio_energia_eur_anno"]) - manut_col
    capex_hw = _capex_hw(cfg, cat)
    infra = _infrastruttura(cfg, cfg, dict(p, catalogo_hardware=cat_j, policy=pol_d,
                                           lunghezza_dorsale_m=req.get("lunghezza_dorsale_m"),
                                           costo_infrastruttura_eur=req.get("costo_infrastruttura_eur"),
                                           tipo_scavo=req.get("tipo_scavo"), quadro_capiente=req.get("quadro_capiente")))
    capex = capex_hw + infra["totale_eur"]
    tasso = econ["tasso_sconto_pct"] / 100.0
    bc = _business_case(capex, 0.0, risp, tasso, None, False)
    sede = {
        "nome": nome, "n_phev": p["n_phev"], "n_bev": p["n_bev"], "pct_casa": p["pct_casa"],
        "km_giornalieri": p["km_giornalieri"], "mix_dichiarato": True, "finestra": p["finestra"],
        "notte_in_sede": p["notte_in_sede"], "configurazione_ottimizzatore": cfg, "configurazione_raccomandata": cfg,
        "punti_esistenti": {"ac": 0, "dc": 0}, "punti_nuovi": cfg,
        "energia_sede_kwh_giorno": round(float(k.get("e_int", 0.0)), 1),
        "copertura_pct": round(float(k.get("copertura_reale_pct", k.get("perc", 0.0))), 1),
        "picco_kw": round(max(tl), 1) if tl else 0.0, "verifica_settimanale": ver, "stress_wallbox_non_usata": None,
        "capex_hardware_eur": capex_hw, "n_wallbox_casa": 0, "capex_wallbox_casa_eur": 0.0, "adeguamento_rete_eur": 0.0,
        "adeguamento_rete_ipotesi": False, "capex_eur": capex, "infrastruttura_eur": infra["totale_eur"], "infrastruttura": infra,
        "economia": dict(e, risparmio_manutenzione_eur_anno=0, manutenzione_colonnine_eur_anno=round(manut_col),
                         risparmio_a_regime_eur=round(risp)),
        "business_case": bc, "n_plugin_gia_in_flotta": 0,
        "payload_usato": {"gruppi": gruppi_j, "catalogo_hardware": cat_j, "policy": pol_d,
                          "budget_max_eur": req.get("budget_max_eur")},
    }
    gruppo = {
        "n_sedi": 1, "n_veicoli": p["n_phev"] + p["n_bev"], "punti_ac": _n_ac(cfg), "punti_dc": _n_dc(cfg),
        "punti_ac_nuovi": _n_ac(cfg), "punti_dc_nuovi": _n_dc(cfg), "energia_sede_kwh_giorno": sede["energia_sede_kwh_giorno"],
        "capex_hardware_eur": capex_hw, "n_wallbox_casa": 0, "capex_wallbox_casa_eur": 0.0, "adeguamento_rete_eur": 0.0,
        "infrastruttura_eur": infra["totale_eur"], "infrastruttura_min_eur": infra["min_eur"], "infrastruttura_max_eur": infra["max_eur"],
        "capex_eur": capex, "risparmio_a_regime_eur": round(risp), "business_case": bc,
        "tutte_verificate": bool(ver.get("superata")), "stress_wallbox_non_usata": None, "flessibilita": {},
    }
    ipotesi += [
        "dati inseriti nel percorso guidato; configurazione scelta nei risultati",
        f"giorni lavorativi: {econ['giorni_lavorativi_anno']} l'anno (ipotesi standard Y35)",
        f"quota di ricarica pubblica: {num(econ['quota_ricarica_pubblica_pct'])}% (ipotesi standard Y35)",
        "PHEV: 70% dei km in elettrico (ipotesi standard Y35)",
        "tolleranza tra un veicolo e il successivo sulla stessa colonnina: 60 min (prudente)",
        f"tasso di sconto VAN: {num(econ['tasso_sconto_pct'])}%, rampa di adozione 30/90/100%",
        "adeguamento della rete non indicato: escluso",
    ] + ([f"{nome}: {infra['ipotesi']}"] if infra.get("ipotesi") else []) + [
        "risparmio di manutenzione non indicato: escluso dal business case",
    ]
    return {"sedi": [sede], "gruppo": gruppo, "profilo_conversazionale": {}, "ipotesi": ipotesi, "tco_modelli": [],
            "metodo": {"tolleranza_tra_veicoli_min": 60.0, "tasso_sconto_pct": econ["tasso_sconto_pct"],
                       "quota_ricarica_pubblica_pct": econ["quota_ricarica_pubblica_pct"], "presenza_pct": econ["presenza_pct"]},
            "_guidato": {"economia": econ, "p": p}}


# ── costruzione del report ────────────────────────────────────────────────

def _data_it(v) -> str:
    try:
        x = _dt.date.fromisoformat(str(v)[:10])
        return f"{x.day:02d}/{x.month:02d}/{x.year}"
    except (TypeError, ValueError):
        return str(v) if v else "–"


def _pct_segno(v: float, dec: int = 1) -> str:
    return ("+" if v > 0 else "−" if v < 0 else "") + num(abs(v), dec) + "%"


def _intervallo_eur(a, b) -> str:
    lo, hi = sorted([a, b], key=lambda x: (x is None, x or 0))
    return f"{eur(lo)} – {eur(hi)}"


def _sezione_affidabilita(d, aff: dict, capex: float, risparmio: float, rientro: str, van, co2, g: dict, fis: list, econ: dict):
    """Prima pagina: su cosa si basa ogni numero, in che intervallo cade, e i dati da confermare."""
    d.h2("Quanto è sicuro ogni numero")
    lp = aff["linea_preventivo"]
    stimate = [s["nome"] for s in fis if float(s.get("infrastruttura_eur") or 0) > 0 and s["nome"] not in lp]
    linea_txt = "; ".join(x for x in [
        ("linea elettrica da preventivo" + (f" a {_elenco(lp)}" if stimate else "")) if lp else "",
        ("linea elettrica stimata voce per voce, ±25%" + (f" a {_elenco(stimate)}" if lp else "")) if stimate else ""] if x)
    inv_base = "; ".join(x for x in [
        "colonnine da listino Y35" if aff["colonnine_listino"] else "colonnine: costo indicato dal cliente",
        linea_txt,
        ("wallbox: costo indicato dal cliente" if econ.get("costo_wallbox_casa_eur") and g.get("n_wallbox_casa") and
         aff["voci"] and not any(v["nome"].startswith("Costo delle wallbox") for v in aff["voci"]) else
         ("wallbox da listino Y35" if g.get("n_wallbox_casa") else ""))] if x)
    risp_base = "; ".join(x for x in [
        "spesa carburante reale del cliente" if aff["spesa_cliente"] else "km × consumo (stima Y35)",
        "km di ogni auto dall'elenco del cliente" if aff["km_elenco"] else "",
        next((f"ibride: {v['usato']} al giorno in elettrico ({v['origine']})" for v in aff["voci"]
              if v["nome"].startswith("Km in elettrico")), "")] if x)
    pb_lo, pb_hi = aff["payback"]
    righe = [
        ["Investimento", eur(capex), _intervallo_eur(*aff["capex"]), inv_base],
        ["Risparmio a regime", eur(risparmio) + " l'anno", _intervallo_eur(*aff["risparmio"]), risp_base],
        ["Rientro", rientro, (f"{pb_lo} – {pb_hi} mesi" if pb_lo and pb_hi else "–"), "da investimento e risparmio"],
        ["VAN a 5 anni", eur(van), _intervallo_eur(*aff["van"]), "da investimento e risparmio, sconto del piano"],
        ["Punti di ricarica", f"{g.get('punti_ac', 0)} AC" + (f" + {g.get('punti_dc')} DC" if g.get("punti_dc") else ""),
         ("fino a +" + str((g.get('stress_wallbox_non_usata') or {}).get('punti_ac_in_piu')) + " AC se chi ha la wallbox carica in sede")
         if (g.get("stress_wallbox_non_usata") or {}).get("punti_ac_in_piu") else "—",
         "simulazione su settimane con presenza e km delle auto"],
    ]
    if co2 and aff.get("co2_scenari") and aff.get("co2_base_t"):
        k = co2["netta_t"] / aff["co2_base_t"]
        righe.append(["CO₂ evitata", f"{num(co2['netta_t'], 1)} t/anno",
                      f"{num(aff['co2_scenari'][0] * k, 1)} – {num(aff['co2_scenari'][1] * k, 1)} t/anno",
                      "stessi litri e kWh del risparmio, al netto dell'incertezza"])
    d.tab("Su cosa si basa ogni numero e in che intervallo può cadere", ["Numero", "Nel piano", "Intervallo", "Su cosa si basa"],
          righe, allinea="lrrl", larghezze=[1.8, 1.7, 2.2, 3.5])
    d.p("L'intervallo mette insieme, tutte nello stesso verso, queste incertezze: " +
        "; ".join(f"{v['nome'][:1].lower() + v['nome'][1:]}: {v['origine']}" for v in aff["voci"]) +
        ". È quindi più largo di ogni singola prova del Capitolo {cap:robust}. I dati indicati dal cliente non hanno "
        "intervallo: valgono come indicati.")
    if aff["da_confermare"]:
        righe = []
        for v in aff["da_confermare"]:
            sf, fa = v["van"]
            righe.append([v["nome"], v["usato"], v["origine"], _intervallo_eur(sf, fa),
                          ("sì" if v["cambia_decisione"] else "no"), v["conferma"]])
        n = len(righe)
        d.tab((f"I {n} dati da confermare che pesano di più" if n > 1 else "Il dato da confermare che pesa di più") + " sulla decisione",
              ["Dato", "Nel piano", "Origine", "VAN a 5 anni se cambia", "Cambia la decisione?", "Come si conferma"],
              righe, allinea="lrlrll", larghezze=[2.2, 1.3, 1.6, 1.8, 1.1, 2.4])
        flip = [v["nome"][:1].lower() + v["nome"][1:] for v in aff["da_confermare"] if v["cambia_decisione"]]
        d.p(("Attenzione: " + _elenco(flip) + (" può" if len(flip) == 1 else " possono") +
             " portare il VAN a 5 anni sotto zero: " + ("va confermato" if len(flip) == 1 else "vanno confermati") +
             " prima di firmare.") if flip else
            "Nessuno di questi dati, da solo, porta il VAN a 5 anni sotto zero: il piano regge, i dati servono a "
            "stringere l'intervallo.")


def _verdetto(van, van10, rientro: str, par: dict, capex: float, risparmio: float, co2: Optional[dict],
              n_veicoli: int, scen: Optional[dict] = None) -> list:
    """Le tre risposte che il cliente cerca nella prima pagina: conviene, quanto margine c'e', quanta CO2."""
    righe = []
    if van is not None and van >= 0:
        righe.append(["Conviene?", f"Sì: il piano si ripaga in {rientro} e crea {eur(van)} di valore attualizzato "
                                   f"in 5 anni ({eur(van10)} in {VITA_UTILE_ANNI} anni)."])
    elif van10 is not None and van10 >= 0:
        righe.append(["Conviene?", f"Sì, sulla vita utile delle colonnine: rientro in {rientro}. Il VAN è negativo a 5 anni "
                                   f"({eur(van)}) e positivo a {VITA_UTILE_ANNI} anni ({eur(van10)})."])
    else:
        righe.append(["Conviene?", f"Non con i dati attuali: rientro in {rientro}, VAN a 5 anni {eur(van)} e a "
                                   f"{VITA_UTILE_ANNI} anni {eur(van10)}. Le leve per renderlo conveniente sono qui sotto."])
    kc, kr = par.get("k_capex"), par.get("k_risp")
    leve = []
    pos = van is not None and van >= 0
    if kc is not None and kc > 0:
        leve.append(("CAPEX fino a " if pos else "un CAPEX di ") + f"{eur(capex * kc)} ({_pct_segno((kc - 1) * 100, 0)})")
    if kr is not None and kr > 0:
        leve.append(("risparmio fino a " if pos else "un risparmio di ") + f"{eur(risparmio * kr)} l'anno ({_pct_segno((kr - 1) * 100, 0)})")
    if leve:
        if van is not None and van >= 0:
            righe.append(["Quanto margine c'è?", "Il VAN a 5 anni resta positivo con " + " oppure ".join(leve) +
                          ", una variabile alla volta (Cap. {cap:econ})."])
        else:
            righe.append(["Cosa lo rende conveniente?", "Il VAN a 5 anni va in pari con " + " oppure ".join(leve) +
                          ", una variabile alla volta (Cap. {cap:econ})."])
    pr = (scen or {}).get("prudente")
    if pr and pr.get("van_eur") is not None:
        righe.append(["E nel caso prudente?", f"Se le ibride fanno solo {num(pr.get('autonomia_phev_km'))} km al giorno in "
                      f"elettrico il risparmio scende a {eur(pr.get('risparmio_a_regime_eur'))} l'anno e il VAN a 5 anni è "
                      f"{eur(pr.get('van_eur'))} (Cap. {{cap:robust}})."])
    if co2:
        righe.append(["Quanta CO₂ si evita?", f"{num(co2['netta_t'], 1)} tCO₂ l'anno a regime (−{num(co2['riduzione_pct'])}%), "
                                              "valore prudente al netto dell'incertezza (Cap. {cap:esg})."])
    return righe


def _pareggio_testo(van) -> str:
    if van is not None and van >= 0:
        return ("Il piano ha VAN positivo a 5 anni. La tabella indica fin dove ogni variabile può peggiorare, da sola, "
                "prima che il VAN vada a zero.")
    return ("Il piano ha VAN negativo a 5 anni. La tabella indica quanto deve migliorare ogni variabile, da sola, per "
            "portarlo a zero: sono le leve su cui lavorare con i preventivi e con il contratto di fornitura dell'energia.")


def _righe_pareggio(par: dict, capex: float, risparmio: float, econ: dict, sedi: list, kwh_anno: float,
                    litri: float) -> list:
    righe = []
    kc, kr = par.get("k_capex"), par.get("k_risp")
    if kc is not None and kc > 0:
        righe.append(["CAPEX totale", eur(capex), eur(capex * kc), _pct_segno((kc - 1) * 100)])
    if kr is not None:
        righe.append(["Risparmio a regime (€/anno)", eur(risparmio), eur(risparmio * kr), _pct_segno((kr - 1) * 100)])
        delta = risparmio * (1 - kr)          # di quanto puo' scendere (o deve salire) il risparmio
        p_en = sum(float(s["economia"].get("prezzo_energia_medio_eur_kwh") or 0) * float(s["economia"].get("kwh_anno") or 0)
                   for s in sedi) / kwh_anno if kwh_anno else 0
        if p_en > 0:
            p2 = p_en + delta / kwh_anno
            if p2 > 0:
                righe.append(["Prezzo medio dell'energia di ricarica (€/kWh)", num(p_en, 3), num(p2, 3),
                              _pct_segno((p2 / p_en - 1) * 100)])
        p_c = float(econ.get("prezzo_carburante_eur_l") or 0)
        if p_c > 0 and litri > 0:
            p3 = p_c - delta / litri
            if p3 > 0:
                righe.append([f"Prezzo del carburante (€/l)", num(p_c, 3), num(p3, 3), _pct_segno((p3 / p_c - 1) * 100)])
    return righe


def _kwh_in_sede(econ: dict, sedi: list) -> float:
    """kWh l'anno caricati in sede: tolte la quota a casa (readiness) e la quota pubblica."""
    q_pub = float(econ.get("quota_ricarica_pubblica_pct") or 0) / 100.0
    return sum(float((s.get("economia") or {}).get("kwh_anno") or 0) * (1.0 - q_pub)
               * (1.0 - max(0.0, min(100.0, float(s.get("pct_casa") or 0))) / 100.0) for s in sedi)


def _righe_prezzo_energia(bc: dict, capex: float, rete: float, risparmio: float, tasso: float, rientro: str,
                          econ: dict, profilo: dict, sedi: list) -> tuple[list, str]:
    """Sensibilita' sul prezzo dell'energia in azienda: rientro e VAN a 5 anni con il prezzo variato
    (stesso piano, cambia solo il costo dei kWh caricati in sede). Quando il prezzo e' lo standard
    Y35 aggiunge la prova al PUN dell'ultimo mese pubblicato per tutti i 5 anni."""
    from josa_core import ipotesi
    p0 = float(econ.get("prezzo_energia_aziendale_eur_kwh") or 0)
    kwh = _kwh_in_sede(econ, sedi)
    if p0 <= 0 or kwh <= 0 or not risparmio:
        return [], ""
    prove = [("Prezzo −20%", p0 * 0.8), ("Prezzo −10%", p0 * 0.9), ("Prezzo del piano", p0),
             ("Prezzo +10%", p0 * 1.1), ("Prezzo +20%", p0 * 1.2), ("Prezzo +40%", p0 * 1.4)]
    standard = profilo.get("prezzo_energia_aziendale_eur_kwh") is None
    nota = ("Il piano usa il prezzo indicato dal cliente." if not standard else
            "Il piano usa lo standard Y35 senza IVA: prezzo all'ingrosso (PUN) medio degli ultimi 12 mesi più "
            "trasporto, oneri e accisa, aggiornato ogni 3 mesi. Con la bolletta del cliente vale il suo prezzo.")
    if standard:
        t = next((r for r in ipotesi.tabella() if r["voce"] == "prezzo_energia_aziendale_prova_eur_kwh"), None)
        if t and t["valore"]:
            mese = t["descrizione"].split("PUN di ")[-1].split(" per tutto")[0]
            prove.append((f"PUN di {mese} per 5 anni", float(t["valore"])))
    righe = []
    v0 = _variante_bc(bc, capex, rete, risparmio, tasso)
    pb0 = bc.get("payback_esteso_mesi") or bc.get("payback_mesi")
    for lab, p in prove:
        r_p = risparmio - (p - p0) * kwh * float(econ.get("k_iva_non_detraibile") or 1.0)
        v = _variante_bc(bc, capex, rete, risparmio, tasso, k_risp=r_p / risparmio)
        if lab == "Prezzo del piano":
            rient = rientro
        elif pb0 and v0["payback_esteso_mesi"] and v["payback_esteso_mesi"]:
            # rientro del piano (anche mese per mese, da calendario) spostato della differenza
            # calcolata con lo stesso metodo: la tabella resta coerente con il caso base
            m = pb0 + v["payback_esteso_mesi"] - v0["payback_esteso_mesi"]
            rient = rientro_txt(m if m <= 60 else None, m)
        else:
            rient = rientro_txt(v["payback_mesi"], v["payback_esteso_mesi"])
        righe.append([lab, f"{num(p, 3)} €/kWh", eur(r_p), rient, eur(v["van_eur"])])
    return righe, nota


def costo_per_luogo(sedi: list, extra_sedi: dict, econ: dict) -> Optional[dict]:
    """Costo al giorno di un'auto tipo della flotta per luogo di ricarica (casa, azienda, pubblica),
    confrontato con l'auto a combustione di oggi. Stessi prezzi, consumi e quota elettrica dei PHEV
    del business case; i km sono la media della flotta pesata sui veicoli."""
    p_c = econ.get("prezzo_carburante_eur_l")
    l100 = econ.get("consumo_carburante_l100km")
    prezzi = [("A casa", econ.get("prezzo_energia_domestica_eur_kwh")),
              ("In azienda", econ.get("prezzo_energia_aziendale_eur_kwh")),
              ("Colonnina pubblica", econ.get("prezzo_energia_pubblica_eur_kwh"))]
    if not p_c or not l100 or not all(v for _, v in prezzi):
        return None
    tipi = {}
    for s in sedi:
        ex = extra_sedi.get(s["nome"], {})
        cons = {str(g.get("gruppo", "")).upper(): g.get("consumo_kwh_km") for g in (ex.get("gruppi") or []) if isinstance(g, dict)}
        qe = float((s.get("economia") or {}).get("quota_elettrica_phev_pct") or 70) / 100.0
        for tipo, n, km in (("BEV", s.get("n_bev") or 0, ex.get("km_giornalieri_bev") or s["km_giornalieri"]),
                            ("PHEV", s.get("n_phev") or 0, ex.get("km_giornalieri_phev") or s["km_giornalieri"])):
            if not n:
                continue
            t = tipi.setdefault(tipo, {"n": 0, "km": 0.0, "kwh_km": 0.0, "qe": 0.0})
            t["n"] += n
            t["km"] += n * float(km)
            t["kwh_km"] += n * float(cons.get(tipo) or 0.2)
            t["qe"] += n * (qe if tipo == "PHEV" else 1.0)
    if not tipi:
        return None
    out = {"prezzo_carburante": p_c, "l100": l100, "tipi": []}
    for tipo in ("PHEV", "BEV"):
        t = tipi.get(tipo)
        if not t:
            continue
        n = t["n"]
        km, kwh_km, qe = t["km"] / n, t["kwh_km"] / n, t["qe"] / n
        km_el, km_term = km * qe, km * (1 - qe)
        kwh = km_el * kwh_km
        carb_resto = km_term * l100 / 100 * p_c
        oggi = km * l100 / 100 * p_c
        righe = [(lab, kwh * pr + carb_resto) for lab, pr in prezzi]
        out["tipi"].append(dict(tipo=tipo, n=n, km=km, km_el=km_el, km_term=km_term, kwh=kwh,
                                litri_resto=km_term * l100 / 100, carb_resto=carb_resto, oggi=oggi, righe=righe))
    return out


def _profilo_tutte_elettriche(profilo: dict) -> Optional[dict]:
    """Stesso profilo con le PHEV da convertire sostituite da auto elettriche (km medi pesati
    della sede). Le plug-in gia' in flotta restano come sono. None se non ci sono PHEV."""
    pr = copy.deepcopy(profilo)
    sedi = pr.get("sedi") or [pr]
    cambiate = False
    for s in sedi:
        n_p = int(s.get("n_phev") or (pr.get("n_phev") if s is not pr and not pr.get("sedi") else 0) or 0)
        n_b = int(s.get("n_bev") or 0)
        es = int(s.get("n_phev_esistenti") or 0)
        conv = n_p - es
        if conv <= 0:
            continue
        k_p = s.get("km_giornalieri_phev") or pr.get("km_giornalieri_phev") or s.get("km_giornalieri") or pr.get("km_giornalieri")
        k_b = s.get("km_giornalieri_bev") or pr.get("km_giornalieri_bev") or s.get("km_giornalieri") or pr.get("km_giornalieri")
        if not k_p:
            return None
        k_b = k_b or k_p
        km = (float(k_b) * n_b + float(k_p) * conv) / (n_b + conv)
        s.update(n_phev=es, n_bev=n_b + conv, km_giornalieri_bev=round(km, 1), km_giornalieri=round(km, 1))
        if s.get("n_veicoli"):
            s["n_veicoli"] = es + n_b + conv
        if not es:
            for k in ("km_giornalieri_phev", "autonomia_elettrica_km_phev"):
                s.pop(k, None)
        cambiate = True
    if not cambiate:
        return None
    if pr.get("sedi"):
        for k in ("km_giornalieri_phev", "autonomia_elettrica_km_phev"):
            pr.pop(k, None)
    pr.pop("quota_elettrica_phev_pct", None)
    return pr


def confronto_ibride_elettriche(analisi: dict) -> Optional[dict]:
    """Ibride caricate ogni giorno (il piano) / ibride caricate come le auto aziendali reali (ICCT)
    / tutte elettriche. Stessi prezzi, stessa IVA, stesse regole del piano. Le elettriche si
    ridimensionano (colonnine, linea, verifica settimanale); le ibride reali tengono le colonnine
    del piano e cambiano solo km, energia e carburante. Non include canone o prezzo delle auto."""
    from app import chat_analysis as CA
    from josa_core import ipotesi as ipotesi_y35
    profilo = analisi.get("profilo_conversazionale") or {}
    sedi = analisi.get("sedi") or []
    if not profilo or not sedi or any(s.get("flotta_modelli") for s in sedi):
        return None
    if not any(int(s.get("n_phev") or 0) for s in sedi):
        return None
    pr_bev = _profilo_tutte_elettriche(profilo)
    if pr_bev is None:
        return None
    cat = (sedi[0].get("payload_usato") or {}).get("catalogo_hardware")
    g = analisi.get("gruppo") or sedi[0]
    bc = g.get("business_case") or {}
    econ0 = profile_to_analysis_payload(profilo, cat)["economia"]
    tasso = float(econ0.get("tasso_sconto_pct") or 10) / 100.0
    carb = _alimentazione_attuale(profilo)

    def riga(nome, sedi_x, capex, rete, risp, bc_x, k_risp=1.0):
        e = [s.get("economia") or {} for s in sedi_x]
        v5 = _variante_bc(bc_x, capex, rete, risp, tasso, k_risp=k_risp)
        v10 = _variante_bc(bc_x, capex, rete, risp, tasso, k_risp=k_risp, anni=VITA_UTILE_ANNI)
        pb = v5["payback_mesi"] if k_risp != 1.0 else bc_x.get("payback_mesi")
        pbx = v5["payback_esteso_mesi"] if k_risp != 1.0 else (bc_x.get("payback_esteso_mesi") or v5["payback_esteso_mesi"])
        try:
            co2 = (co2_metodologia(sedi_x, econ0, carb) or {}).get("netta_t")
        except Exception:  # pragma: no cover
            co2 = None
        return {"caso": nome, "energia": sum(float(x.get("risparmio_energia_eur_anno") or 0) for x in e),
                "costo_oggi": sum(float(x.get("carburante_oggi_eur_anno") or 0) + float(x.get("energia_oggi_eur_anno") or 0)
                                  for x in e),
                "km_conv": sum(float(x.get("km_convertiti_anno") or 0) for x in e),
                "km_elettrici": sum(float(x.get("km_elettrici_anno") or 0) for x in e),
                "km_carburante": sum(float(x.get("km_phev_a_carburante_anno") or 0) for x in e),
                "risparmio": risp * k_risp, "capex": capex, "rientro": rientro_txt(pb, pbx),
                "van5": v5["van_eur"] if k_risp != 1.0 else bc_x.get("van_eur", v5["van_eur"]), "van10": v10["van_eur"],
                "co2": co2}

    capex = float(g.get("capex_eur") or 0)
    rete = float(g.get("adeguamento_rete_eur") or 0)
    risp = float(g.get("risparmio_a_regime_eur") or 0)
    if capex <= 0 or risp == 0:
        return None
    righe = [riga("Ibride caricate ogni giorno (piano)", sedi, capex, rete, risp, bc)]

    # ibride come le auto aziendali reali: stesse colonnine, meno km in elettrico
    q = float(ipotesi_y35.valore("phev_quota_elettrica_aziendale_reale_pct", 15))
    pay = profile_to_analysis_payload(dict(profilo, quota_elettrica_phev_pct=q), cat)
    sedi_q, risp_q = [], 0.0
    for s, p in zip(sedi, pay["sedi"]):
        e = CA._risparmio_annuo(p, pay["economia"])
        manut = float((s.get("economia") or {}).get("risparmio_a_regime_eur") or 0) - \
            float((s.get("economia") or {}).get("risparmio_energia_eur_anno") or 0)
        risp_q += float(e["risparmio_energia_eur_anno"]) + manut
        sedi_q.append(dict(s, economia=e))
    righe.append(riga(f"Ibride caricate come le auto aziendali reali ({num(q)}% dei km in elettrico)",
                      sedi_q, capex, rete, risp, bc, k_risp=risp_q / risp))

    # tutte elettriche: nuovo dimensionamento
    an = CA.run_chat_analysis(pr_bev, cat)
    sedi_b = an.get("sedi") or []
    g_b = an.get("gruppo") or sedi_b[0]
    righe.append(riga("Tutte elettriche", sedi_b, float(g_b.get("capex_eur") or 0), float(g_b.get("adeguamento_rete_eur") or 0),
                      float(g_b.get("risparmio_a_regime_eur") or 0), g_b.get("business_case") or {}))
    punti = lambda ss: sum(int(v) for s in ss for v in (s.get("configurazione_raccomandata") or {}).values())
    righe[0]["punti"] = righe[1]["punti"] = punti(sedi)
    righe[2]["punti"] = punti(sedi_b)
    righe[0]["cfg"] = righe[1]["cfg"] = _cfg_txt(_somma_cfg(sedi))
    righe[2]["cfg"] = _cfg_txt(_somma_cfg(sedi_b))
    non_servite = []
    for s in sedi_b:
        ver = s.get("verifica_settimanale") or {}
        base = next((x for x in ver.get("scenari", []) if x.get("scenario") == "Base"), {})
        if not ver.get("superata", True) or (base.get("veicoli_non_serviti_max") or 0) > 0:
            non_servite.append({"nome": s["nome"], "veicoli_max": int(base.get("veicoli_non_serviti_max") or 0),
                                "copertura_pct": base.get("copertura_media_pct"),
                                "prove": ver.get("scenari_non_superati") or [],
                                "p_rete_kw": ((s.get("payload_usato") or {}).get("policy") or {}).get("p_rete_kw")})
    conv = sum(int(s.get("n_bev") or 0) for s in (pr_bev.get("sedi") or [pr_bev])) - \
        sum(int(s.get("n_bev") or 0) for s in (profilo.get("sedi") or [profilo]))
    rampa = list(bc.get("rampa_adozione") or [0.3, 0.9, 1.0])
    return {"righe": righe, "quota_reale_pct": q, "non_servite": non_servite,
            "fonte_quota": "ICCT e Fraunhofer ISI, giugno 2022",
            "soglie_canone": soglie_canone(righe, conv, rampa, tasso,
                                           sum(int((x.get("economia") or {}).get("veicoli_nel_risparmio") or 0) for x in sedi_b))}


def soglie_canone(righe: list, n_conv: int, rampa: list, tasso: float, n_tot: int = 0) -> Optional[dict]:
    """Canone in piu' al mese che un'auto elettrica puo' costare rispetto alla plug-in restando in
    pari a 5 anni (VAN della flotta tutta elettrica = VAN con le plug-in), per le n_conv auto che
    passano da plug-in a elettrica, con la stessa rampa del piano. Si divide in: carburante ed
    energia (risparmio a regime in piu', al mese per auto) e colonnine in piu' (investimento,
    linea e manutenzione: la differenza). Due riferimenti: plug-in caricate ogni giorno (il piano)
    e plug-in caricate come le auto aziendali reali."""
    if n_conv <= 0 or len(righe) < 3:
        return None
    r0, r1, r2 = righe
    out = {"auto_convertite": n_conv}
    for chiave, rif in (("piano", r0), ("reale", r1)):
        tot = premio_canone(r2["van5"] - rif["van5"], rampa, n_conv, tasso)
        if tot is None:
            return None
        energia = (r2["energia"] - rif["energia"]) / 12.0 / n_conv
        out[chiave] = {"energia_eur_mese": round(energia, 2), "colonnine_eur_mese": round(tot - energia, 2),
                       "canone_in_piu_max_eur_mese": round(tot, 2)}
    # contro l'auto di oggi: elettrica dalla flotta tutta elettrica (tutte le auto convertite);
    # plug-in = elettrica meno la soglia elettrica/plug-in, cosi' la differenza torna per costruzione
    bev = premio_canone(r2["van5"], rampa, n_tot or n_conv, tasso)
    if bev is not None:
        out["oggi"] = {"elettrica_eur_mese": round(bev, 2),
                       "plugin_piano_eur_mese": round(bev - out["piano"]["canone_in_piu_max_eur_mese"], 2),
                       "plugin_reale_eur_mese": round(bev - out["reale"]["canone_in_piu_max_eur_mese"], 2)}
        # i passaggi di un'auto media per anno: stessi km e stessa auto di oggi per tutte e tre
        nt = n_tot or n_conv
        if r2.get("km_conv") and nt:
            km, oggi = r2["km_conv"] / nt, r2.get("costo_oggi", 0.0) / nt
            risp_b = r2["energia"] / nt
            passi = {"km_anno": km, "costo_oggi": oggi}
            for k, risp, resta in (("elettrica", risp_b, 12 * bev),
                                   ("plugin_piano", risp_b - 12 * out["piano"]["energia_eur_mese"],
                                    12 * out["oggi"]["plugin_piano_eur_mese"]),
                                   ("plugin_reale", risp_b - 12 * out["reale"]["energia_eur_mese"],
                                    12 * out["oggi"]["plugin_reale_eur_mese"])):
                passi[k] = {"costo_dopo": oggi - risp, "risparmio": risp, "colonnine": risp - resta, "resta": resta}
            out["passi"] = passi
    return out


def _soglia_colonnine(cfr: Optional[dict]) -> Optional[dict]:
    """Quota delle colonnine in piu' per auto e per mese (negativa = costo), dal confronto."""
    sc = (cfr or {}).get("soglie_canone")
    return {k: sc[k]["colonnine_eur_mese"] for k in ("piano", "reale")} if sc else None


def confronto_canoni(analisi: dict, cfr: Optional[dict]) -> Optional[dict]:
    """Offerte di noleggio del cliente, auto per auto: canone in piu' dell'elettrica contro quanto
    l'elettrica risparmia al mese (carburante ed energia ai km di quell'auto, colonnine in piu'
    comprese se c'e' il confronto tutte elettriche). Due ipotesi per la plug-in: caricata ogni
    giorno e caricata come le auto aziendali reali."""
    righe = [dict(r, sede=s["nome"]) for s in (analisi.get("sedi") or []) for r in (s.get("canoni_auto") or [])]
    if not righe:
        return None
    col = _soglia_colonnine(cfr)
    out = []
    for r in righe:
        m_p = r["elettrica_risparmia_eur_mese"] + (col["piano"] if col else 0.0)
        m_r = r["elettrica_risparmia_reale_eur_mese"] + (col["reale"] if col else 0.0)
        d = r["canone_in_piu_eur_mese"]
        v_p, v_r = m_p >= d, m_r >= d
        esito = ("Elettrica" if v_p and v_r else "Plug-in" if not v_p and not v_r else
                 "Elettrica se le plug-in caricano poco" if v_r else "Dipende da quanto caricano le plug-in")
        out.append(dict(r, margine_eur_mese=round(m_p - d, 2), margine_reale_eur_mese=round(m_r - d, 2), esito=esito))
    return {"righe": out, "colonnine_comprese": bool(col), "colonnine_eur_mese": col}


def _eur_segno(v) -> str:
    return "–" if v is None else ("+\u00a0" if v > 0 else "") + eur(v)


def base_canone_oggi(profilo: dict) -> tuple:
    """Canone annuo dell'auto di oggi su cui si calcola la percentuale: quello indicato dal cliente
    (canone_ice dei modelli), altrimenti il canone medio di mercato (Dataforce, IVA esclusa)."""
    v = [float(m["canone_ice_mese_eur"]) for m in (profilo.get("modelli") or [])
         if isinstance(m, dict) and m.get("canone_ice_mese_eur")]
    if v:
        return sum(v) / len(v), "canone indicato dal cliente"
    return CANONE_RIFERIMENTO_EUR, "canone medio di mercato di un'auto a noleggio, Dataforce 4° trim. 2025"


def auto_di_oggi_txt(profilo: dict) -> str:
    a = str(profilo.get("alimentazione_attuale") or "").lower()
    if any(x in a for x in ("phev", "plug", "ibrid", "hybrid")):
        return "ibrida plug-in a benzina di oggi, caricata poco"
    return "auto a benzina di oggi" if "benz" in a else "auto a gasolio di oggi"


AUMENTI_CANONE_PCT = (0, 5, 10)


def _verifica_canoni(d, cfr: dict, con_offerte: bool) -> None:
    """Verifica dei canoni: guadagno che resta al cliente per auto e per anno, colonnine gia'
    ripagate, se il canone e' uguale a oggi o piu' alto del 5% e del 10%, per elettrica e plug-in.
    Valore annuo equivalente del VAN a 5 anni (stessa rampa del piano)."""
    sc = cfr["soglie_canone"]
    o = sc["oggi"]
    base, fonte = cfr["base_canone"]
    oggi = cfr.get("auto_di_oggi") or "auto di oggi"
    q = num(cfr["quota_reale_pct"])
    d.sez("Verifica dei canoni: quanto resta al cliente")
    pa = sc.get("passi")
    if pa:
        cols = ("elettrica", "plugin_piano", "plugin_reale")
        d.tab(f"Un'auto media in un anno ({num(pa['km_anno'])} km), rispetto all'{oggi}, a canone uguale "
              "(senza IVA, IVA non detraibile compresa)",
              ["", "Elettrica", "Plug-in caricata ogni giorno", f"Plug-in caricata come le auto aziendali ({q}% km elettrici)"],
              [["Carburante ed energia dell'auto di oggi"] + [eur(pa["costo_oggi"])] * 3,
               ["Ricarica e carburante dell'auto nuova"] + [eur(pa[c]["costo_dopo"]) for c in cols],
               ["Risparmio"] + [eur(pa[c]["risparmio"]) for c in cols],
               ["Colonnine, linea e wallbox ripagate in 5 anni (quota dell'auto, manutenzione compresa)"] +
               [eur(-pa[c]["colonnine"]) for c in cols],
               ["Resta al cliente"] + [_eur_segno(pa[c]["resta"]) for c in cols]],
              allinea="lrrr", larghezze=[3.6, 1.5, 1.7, 2.2])
        d.p(f"Il guadagno è al netto delle colonnine: dal risparmio di carburante ed energia di un'auto (che fa "
            f"{num(pa['km_anno'])} km l'anno, la media delle auto da convertire, weekend e trasferte compresi) si toglie "
            "la sua quota di colonnine, linea elettrica e wallbox, ripagate in 5 anni con la stessa rampa di arrivo "
            "delle auto e il tasso di sconto del piano. Quello che resta è il guadagno per auto all'anno con lo stesso "
            "canone di oggi.")
    righe = []
    for p_ in AUMENTI_CANONE_PCT:
        extra = 12 * base * p_ / 100.0
        lab = "Canone uguale a oggi" if not p_ else f"Canone +{p_}% ({eur(extra)} l'anno in più)"
        righe.append([lab] + [_eur_segno(12 * o[k] - extra) for k in
                              ("elettrica_eur_mese", "plugin_piano_eur_mese", "plugin_reale_eur_mese")])
    d.tab(f"Guadagno che resta al cliente per auto e per anno rispetto all'{oggi}, colonnine già ripagate "
          "(senza IVA, valore equivalente sui 5 anni)",
          ["Canone dell'auto nuova", "Elettrica", "Plug-in caricata ogni giorno",
           f"Plug-in caricata come le auto aziendali ({q}% km elettrici)"], righe,
          allinea="lrrr", larghezze=[3.4, 1.6, 1.9, 2.3])
    d.p(f"Ogni cifra è quello che resta al cliente per ogni auto, ogni anno, dopo aver ripagato colonnine e linea, "
        f"se il canone dell'auto nuova è uguale a quello dell'{oggi} o più alto del 5% o del 10% "
        f"(canone di riferimento {eur(12 * base)} l'anno, {fonte}). Un valore negativo vuol dire che con quel canone "
        "il passaggio non si ripaga in 5 anni. Le plug-in sono contate in due modi: caricate ogni giorno, come nel piano, "
        "e caricate come la media delle auto aziendali." +
        (" Con le offerte di noleggio del cliente il confronto auto per auto è nella tabella seguente." if con_offerte else
         " I canoni delle auto nuove sono ancora da verificare con le offerte della società di noleggio."))
    if cfr["non_servite"]:
        d.p("Per le auto elettriche la verifica vale se la sede dà l'energia a tutte: dove la verifica settimanale non "
            "è superata (vedi sopra) serve prima più potenza, che non è contata.")


def _sezione_canoni(d, canoni: dict, cfr: Optional[dict], multi: bool) -> None:
    rr = canoni["righe"]
    d.sez("Offerte di noleggio: elettrica o plug-in, auto per auto")
    col = canoni["colonnine_eur_mese"]
    righe = []
    for r in rr:
        righe.append([r["auto"] + (f" ({r['sede']})" if multi else "") + (f" × {r['n']}" if r["n"] > 1 else ""),
                      num(r["km_anno"]), eur(r["canone_plugin_eur_mese"]), eur(r["canone_elettrica_eur_mese"]),
                      _eur_segno(r["canone_in_piu_eur_mese"]) + " (" + _pct_segno(
                          100 * r["canone_in_piu_eur_mese"] / r["canone_plugin_eur_mese"], 0) + ")",
                      _eur_segno(r["margine_eur_mese"]), _eur_segno(r["margine_reale_eur_mese"]), r["esito"]])
    d.tab("Canoni offerti al cliente e margine dell'elettrica al mese (per auto, senza IVA)",
          ["Auto", "Km/anno", "Canone plug-in", "Canone elettrica", "Elettrica costa in più",
           "Margine: plug-in caricate ogni giorno", "Margine: plug-in come auto aziendali reali", "Conviene"], righe,
          allinea="lrrrrrrl", larghezze=[2.6, 1.1, 1.2, 1.2, 1.2, 1.5, 1.5, 2.0])
    n_el = sum(r["n"] for r in rr if r["esito"] == "Elettrica")
    n_pl = sum(r["n"] for r in rr if r["esito"] == "Plug-in")
    n_tot = sum(r["n"] for r in rr)
    q = num(cfr["quota_reale_pct"]) if cfr else "15"
    testo = (f"Su {n_tot} auto con le due offerte, l'elettrica conviene comunque per {n_el}, la plug-in per {n_pl}"
             + (f"; per le altre {n_tot - n_el - n_pl} dipende da quanto si caricano davvero le plug-in." if n_tot - n_el - n_pl else ".")
             + " Margine = quanto l'elettrica risparmia al mese su carburante ed energia ai km di quell'auto"
             + (f", meno la sua quota di colonnine in più ({eur(-col['piano'])} al mese con le plug-in caricate ogni giorno, "
                f"{eur(-col['reale'])} con le plug-in reali)" if col else "")
             + ", meno il canone in più dell'elettrica. Positivo: conviene l'elettrica. Le plug-in sono contate in due modi: "
             f"caricate ogni giorno, come nel piano, e caricate come le auto aziendali reali ({q}% dei km in elettrico).")
    if not col:
        testo += (" Le colonnine in più per le auto elettriche non sono contate qui (servono il confronto con la flotta "
                  "tutta elettrica, che si fa quando le auto sono indicate per gruppi e non modello per modello): "
                  "con più colonnine il margine dell'elettrica scende.")
    if any(not r["km_indicati"] for r in rr):
        testo += " Dove i km dell'auto non sono indicati si usano i km medi della sede."
    d.p(testo)


def testo_fuori_sede(fuori: list, frase: bool = False) -> str:
    """Le auto che non vengono in sede, in una riga: quante, con e senza wallbox a casa."""
    con = sum(s["n_phev"] + s["n_bev"] for s in fuori if s.get("fuori_sede") == "con_wallbox")
    senza = sum(s["n_phev"] + s["n_bev"] for s in fuori if s.get("fuori_sede") != "con_wallbox")
    n = con + senza
    parti = ([f"{con} con la wallbox a casa, dove caricano tutto"] if con else []) + (
        [f"{senza} senza wallbox, che caricano alla colonnina pubblica"] if senza else [])
    if frase:
        return (f"{n} auto non vengono in sede e non usano queste colonnine: " + "; ".join(parti) + ".")
    return f"{n}: " + "; ".join(parti)


def _sezione_fuori_sede(d, fuori: list) -> None:
    """Auto dell'elenco che non vengono in sede: dove caricano e quanto risparmiano."""
    d.sez("Auto che non vengono in sede")
    d.p(testo_fuori_sede(fuori, frase=True) + " Non contano per il numero di colonnine; il loro risparmio, le wallbox e "
        "la CO₂ sono nel business case.")
    righe = []
    for s in fuori:
        e = s.get("economia") or {}
        n = s["n_phev"] + s["n_bev"]
        righe.append([s.get("sede_di") or "–", "sì" if s.get("fuori_sede") == "con_wallbox" else "no",
                      f"{n} ({s['n_phev']} PHEV, {s['n_bev']} BEV)",
                      "a casa" if s.get("fuori_sede") == "con_wallbox" else "colonnina pubblica",
                      eur(s.get("capex_wallbox_casa_eur")), eur(e.get("risparmio_a_regime_eur")),
                      eur(float(e.get("risparmio_a_regime_eur") or 0) / n) if n else "–"])
    d.tab("Auto che non vengono in sede: dove caricano e quanto risparmiano",
          ["Sede", "Wallbox a casa", "Auto", "Dove caricano", "CAPEX wallbox", "Risparmio/anno", "Per auto"],
          righe, allinea="lclrrrr", larghezze=[1.4, 1.1, 1.6, 2.4, 1.3, 1.3, 1.1])
    senza = [s for s in fuori if s.get("fuori_sede") != "con_wallbox"]
    if senza:
        d.p("Senza una wallbox a casa queste auto caricano solo alla colonnina pubblica, che costa più della ricarica in "
            "sede o a casa: il loro risparmio è basso o negativo. Una wallbox a casa per questi conducenti è la leva più forte.")


def _somma_cfg(sedi: list) -> dict:
    tot = {}
    for s in sedi:
        for k, v in (s.get("configurazione_raccomandata") or {}).items():
            tot[k] = tot.get(k, 0) + int(v)
    return tot


def costruisci_report(analisi: dict, cliente: dict, grafici=None, confronto: bool = False) -> Doc:
    """analisi: risposta di /api/v1/chat/analyze. cliente: ragione_sociale, referente,
    data_emissione (AAAA-MM-GG), riferimento, emesso_da, note_team, messaggio_chiave.
    confronto=True aggiunge il confronto ibride / tutte elettriche (rifa' il dimensionamento con
    le auto elettriche: richiede il tempo di una seconda analisi)."""
    sedi = analisi.get("sedi") or []
    if not sedi:
        raise ValueError("Analisi senza sedi: avvia prima l'analisi dell'infrastruttura.")
    g = analisi.get("gruppo") or {}
    bc = g.get("business_case") or {}
    profilo = analisi.get("profilo_conversazionale") or {}
    metodo = analisi.get("metodo") or {}
    ipotesi = list(analisi.get("ipotesi") or [])
    tco = analisi.get("tco_modelli") or []
    cat0 = (sedi[0].get("payload_usato") or {}).get("catalogo_hardware")
    if analisi.get("_guidato"):
        econ = analisi["_guidato"]["economia"]
        extra_sedi = {analisi["_guidato"]["p"]["nome"]: analisi["_guidato"]["p"]}
    else:
        try:
            payload = profile_to_analysis_payload(profilo, cat0)
            econ = payload["economia"]
            extra_sedi = {s["nome"]: s for s in payload["sedi"]}
        except Exception:
            econ, extra_sedi = {}, {}

    # analisi di approfondimento: se una non si puo' calcolare, il report esce senza quella sezione
    approf = {}
    try:
        stimatori = {s["nome"]: _Stimatore(s) for s in sedi}
        guidato = analisi.get("_guidato")
        if guidato:
            approf["casa"] = scenari_casa(analisi, guidato_payload_quota(guidato), stimatori, piano_con_wallbox=False)
        elif econ:
            approf["casa"] = scenari_casa(analisi, _payload_quota_chat(profilo, cat0), stimatori)
        approf["ondate"] = piano_ondate(analisi, profilo, stimatori, extra_sedi)
    except Exception as e:  # pragma: no cover - dati di analisi incompleti
        approf["errore"] = str(e)
    try:
        approf["cavidotti"] = cavidotti([s for s in sedi if not s.get("fuori_sede")])
    except Exception:
        approf["cavidotti"] = []

    nome = (cliente.get("ragione_sociale") or "").strip() or "Cliente"
    try:
        data = _dt.date.fromisoformat(str(cliente.get("data_emissione") or ""))
    except ValueError:
        data = _dt.date.today()
    rif = (cliente.get("riferimento") or "").strip() or f"Y35-{slug(nome)}-{data.year}-01"
    # gruppi di auto che non vengono in sede (elenco flotta): nei numeri, non nel dimensionamento
    fis = [s for s in sedi if not s.get("fuori_sede")] or sedi
    fuori_g = [s for s in sedi if s.get("fuori_sede")]
    multi_sedi = len(fis) > 1
    nomi_sedi = [s["nome"] for s in fis]
    n_veicoli = int(g.get("n_veicoli") or sum(s["n_phev"] + s["n_bev"] for s in sedi))
    n_phev = sum(s["n_phev"] for s in sedi)
    n_bev = sum(s["n_bev"] for s in sedi)
    ac, dc = int(g.get("punti_ac", 0)), int(g.get("punti_dc", 0))
    tasso = float(metodo.get("tasso_sconto_pct", 10)) / 100.0
    rete = float(g.get("adeguamento_rete_eur") or 0)
    capex = float(g.get("capex_eur") or 0)
    risparmio = float(g.get("risparmio_a_regime_eur") or 0)
    giorni = int(econ.get("giorni_lavorativi_anno") or 220)
    multi = len(sedi) > 1
    esistenti = any((s.get("punti_esistenti") or {}).get("ac") or (s.get("punti_esistenti") or {}).get("dc") for s in sedi)

    meta = {
        "titolo": "Fleet Electrification Assessment",
        "cliente": nome,
        "sottotitolo": "Piano di transizione all'auto elettrica: baseline di flotta, infrastruttura di ricarica e "
                       "business case — " + ("sedi di " if multi_sedi else "sede di ") + _elenco(nomi_sedi),
        "preparato_da": "Preparato da EV Field Service Srl (brand Y35)",
        "referente": (cliente.get("referente") or "").strip(),
        "data": f"{MESI[data.month - 1]} {data.year}",
        "data_iso": data.isoformat(),
        "riferimento": rif,
        "emesso_da": (cliente.get("emesso_da") or "").strip(),
        "nota_copertina": f"Documento tecnico basato sui dati di flotta forniti da {nome} tramite il modulo di raccolta "
                          f"dati Y35. I parametri economici e tecnici non ancora comunicati sono valorizzati con le "
                          f"ipotesi standard della metodologia Y35, elencate nel Capitolo {{cap:ipotesi}}.",
        "intestazione": f"Fleet Electrification Assessment · {nome}",
        "piede": "EV Field Service Srl · Y35 · Pag. ",
    }
    d = Doc(meta)
    pb = bc.get("payback_mesi")
    van = bc.get("van_eur")
    con_rete = bc.get("con_adeguamento_rete") or {}
    senza_rete = bc.get("senza_adeguamento_rete") or {}
    rete_incl = bool(bc.get("adeguamento_rete_incluso"))
    e_sede = float(g.get("energia_sede_kwh_giorno") or 0)
    kwh_anno = sum(float(s["economia"].get("kwh_anno") or 0) for s in sedi)
    litri = sum(float(s["economia"].get("litri_evitati_anno") or 0) for s in sedi)
    carb_evitato = sum(float(s["economia"].get("carburante_evitato_eur_anno") or 0) for s in sedi)
    verificate = bool(g.get("tutte_verificate"))
    toll = metodo.get("tolleranza_tra_veicoli_min", 60)
    stress = g.get("stress_wallbox_non_usata")
    base5 = _variante_bc(bc, capex, rete, risparmio, tasso)
    pb_esteso = pb if pb is not None else base5["payback_esteso_mesi"]
    rientro = rientro_txt(pb, pb_esteso)
    van10 = _variante_bc(bc, capex, rete, risparmio, tasso, anni=VITA_UTILE_ANNI)["van_eur"]
    par = pareggio(bc, capex, rete, risparmio, tasso) if capex > 0 and risparmio > 0 else {}
    carb = _alimentazione_attuale(profilo)
    try:
        co2 = co2_metodologia(sedi, econ, carb)
    except Exception:  # pragma: no cover - dati incompleti: il report esce senza il calcolo carbon
        co2 = None
    voci_inv = ["colonnine"] + (["linea elettrica"] if g.get("infrastruttura_eur") else []) + \
               (["wallbox domestiche"] if g.get("n_wallbox_casa") else [])
    inv_txt = f"{eur(capex)} di investimento ({_elenco(voci_inv)})"

    cfr = None
    if confronto:
        try:
            cfr = confronto_ibride_elettriche(analisi)
        except Exception:  # pragma: no cover - il report esce comunque, senza il confronto
            cfr = None
    canoni = confronto_canoni(analisi, cfr)
    if cfr:
        cfr["base_canone"] = base_canone_oggi(profilo)
        cfr["auto_di_oggi"] = auto_di_oggi_txt(profilo)

    # ── Executive Summary ──
    d.h1("Executive Summary")
    chiave = (cliente.get("messaggio_chiave") or "").strip()
    if not chiave:
        chiave = (f"{nome} può elettrificare {n_veicoli} veicoli " + (f"su {len(fis)} sedi " if multi_sedi else "") +
                  f"con {ac} punti AC" + (f" e {dc} DC" if dc else "") +
                  " in sede, nel numero minimo calcolato dall'algoritmo Y35 e verificato su settimane simulate. "
                  f"Il piano richiede {inv_txt} e genera un risparmio di {eur(risparmio)} l'anno a regime: "
                  f"rientro in {rientro} e VAN a 5 anni di {eur(van)} (sconto {num(tasso * 100)}%).")
    d.chiave(chiave)
    for x in g.get("sedi_non_fattibili") or []:
        # un progetto che non serve davvero le auto non si presenta come se le servisse
        d.p(f"Attenzione, {x['nome']}: progetto non fattibile così com'è. " + " ".join(x.get("motivi") or []))
    d.tab("Il verdetto in sintesi", ["Domanda", "Risposta"], _verdetto(
        van, van10, rientro, par, capex, risparmio, co2, n_veicoli, g.get("scenari")), allinea="ll", larghezze=[2.6, 6.6])
    d.p("Risparmio e rientro sono calcolati a parità di canone delle auto rispetto a oggi; l'effetto di un canone "
        "diverso è nella verifica dei canoni, tra le prove di robustezza.")
    try:
        aff = report_affidabilita.calcola(
            analisi, profilo, econ, capex, risparmio, van, pb,
            lambda kc, kr: _variante_bc(bc, capex, rete, risparmio, tasso, kc, kr),
            _kwh_in_sede(econ, fis), carb_evitato, co2, approf.get("casa"))
    except Exception:  # pragma: no cover - il report esce comunque, senza la sezione
        aff = None
    if aff:
        _sezione_affidabilita(d, aff, capex, risparmio, rientro, van, co2, g, fis, econ)
    per_sede = risultati_per_sede(sedi, tasso, econ, carb) if multi else []
    if multi:
        _tab_per_sede(d, per_sede, capex, risparmio, rientro, van, van10, co2, tasso, "Risultati per sede")
        d.p(_testo_per_sede(per_sede))
    d.tab("Il filo logico del report", ["Domanda", "Risposta di sintesi", "Dove"], [
        ["1. Da dove partiamo?", f"{n_veicoli} veicoli" + (f" su {len(fis)} sedi" if multi_sedi else "") +
         f", {n_phev} PHEV e {n_bev} BEV nel piano", "Cap. {cap:flotta}–{cap:ipotesi}"],
        ["2. Quanta energia e potenza servono?", f"{num(e_sede)} kWh al giorno in sede; potenza gestita dal DLM "
         f"entro {num(sum(float(s.get('picco_kw') or 0) for s in sedi))} kW", "Cap. {cap:metodo}–{cap:dim}"],
        ["3. Quanti punti?", f"{ac} punti AC" + (f" + {dc} DC" if dc else "") + " calcolati con l'algoritmo Y35", "Cap. {cap:dim}"],
        ["4. Conviene?", f"CAPEX {eur(capex)}, risparmio {eur(risparmio)}/anno, rientro {rientro}", "Cap. {cap:econ}"],
        ["5. Quanto è robusto?", "Verifica settimanale, stress test e sensibilità economica", "Cap. {cap:robust}"],
        ["6. Come si procede?", "Percorso a gate e KPI di governo", "Cap. {cap:impl}, {cap:concl}"],
    ], allinea="lll", larghezze=[2.6, 5.4, 1.2])
    righe_flotta = [
        ["Veicoli nel piano", f"{n_veicoli} ({n_phev} PHEV, {n_bev} BEV)"],
        ["Sedi", ", ".join(f"{s['nome']} ({s['n_phev'] + s['n_bev']} veicoli)" for s in fis)],
        ["Percorrenza media", ", ".join(f"{s['nome']} {num(s['km_giornalieri'])} km/giorno" for s in fis)],
        ["Ricarica a casa", ", ".join(f"{s['nome']} {pct(s['pct_casa'])}" for s in fis) + " dei conducenti"],
        ["Carburante evitato", f"{eur(carb_evitato)} l'anno ({num(litri)} litri)"],
    ]
    if fuori_g:
        righe_flotta.insert(2, ["Auto che non vengono in sede", testo_fuori_sede(fuori_g)])
    if any(s.get("n_plugin_gia_in_flotta") for s in sedi):
        righe_flotta.append(["Plug-in già in flotta", str(sum(s.get("n_plugin_gia_in_flotta") or 0 for s in sedi))])
    d.tab("Flotta oggetto di assessment", ["Voce", "Valore"], righe_flotta, allinea="ll", larghezze=[2.6, 6.6])

    d.h2("Soluzione raccomandata")
    d.p(f"Per ogni sede Y35 ha simulato la giornata a passi di pochi minuti, con le finestre di arrivo e partenza "
        f"dei veicoli e il sistema di gestione dinamica dei carichi (DLM), e ha scelto il numero minimo di punti che "
        f"serve la flotta nelle settimane simulate con {num(toll)} minuti di tolleranza tra un veicolo e il successivo. "
        + ("Tutte le sedi superano la verifica settimanale." if verificate else
           "Dove la verifica settimanale non è superata in tutti gli scenari, il limite è di potenza o di finestra "
           "di sosta e altre colonnine non lo risolvono (Capitolo {cap:robust})."))
    righe = []
    for s in fis:
        cfg = s["configurazione_raccomandata"]
        righe.append([s["nome"], s["n_phev"] + s["n_bev"], num(s.get("picco_kw")), _n_ac(cfg), _n_dc(cfg) or "—",
                      num(s["energia_sede_kwh_giorno"]), eur(s["capex_hardware_eur"])])
    if multi_sedi:
        righe.append(["Totale", sum(s["n_phev"] + s["n_bev"] for s in fis), num(sum(float(s.get("picco_kw") or 0) for s in fis)),
                      ac, dc or "—", num(e_sede), eur(g.get("capex_hardware_eur"))])
    d.tab("Punti di ricarica e potenza per sede (configurazione raccomandata)",
          ["Sede", "Veicoli", "Potenza (kW)", "Punti AC", "Punti DC", "Energia in sede (kWh/g)", "CAPEX colonnine"],
          righe, larghezze=[2.2, 1, 1.2, 1, 1, 1.6, 1.6], totale=multi_sedi)
    if fuori_g:
        d.p(f"Le colonnine sono per le auto che vengono in sede. {testo_fuori_sede(fuori_g, frase=True)}")
    if esistenti:
        d.p("Dove ci sono già punti installati, il numero indicato è il totale a regime; il CAPEX riguarda solo i punti "
            f"nuovi ({g.get('punti_ac_nuovi', 0)} AC" + (f" e {g.get('punti_dc_nuovi', 0)} DC" if g.get("punti_dc_nuovi") else "") + ").")
    righe_bc = [["CAPEX colonnine in sede", eur(g.get("capex_hardware_eur"))]]
    if g.get("infrastruttura_eur"):
        righe_bc.append(["Linea elettrica (dorsale, quadri, cavi, lavoro, scavi; ±25%)",
                         f"{eur(g.get('infrastruttura_eur'))} ({eur(g.get('infrastruttura_min_eur'))} – {eur(g.get('infrastruttura_max_eur'))})"])
    if g.get("n_wallbox_casa"):
        righe_bc.append([f"Wallbox domestiche ({g['n_wallbox_casa']})", eur(g.get("capex_wallbox_casa_eur"))])
    righe_bc += [["CAPEX totale", eur(capex)],
                 ["Adeguamento della fornitura (distributore)",
                  (eur(rete) + (" (incluso nel business case)" if rete_incl else " (voce separata)")) if rete > 0
                  else (("Non necessario: " + _fornitura_non_necessaria_txt(g)) if _fornitura_non_necessaria_txt(g)
                        else "non indicato: da verificare con il sopralluogo")],
                 ["Risparmio a regime", eur(risparmio) + " l'anno"],
                 ["Rientro", rientro],
                 [f"VAN a 5 anni (sconto {num(tasso * 100)}%)", eur(van)],
                 [f"VAN a {VITA_UTILE_ANNI} anni (vita utile delle colonnine)", eur(van10)]]
    if rete > 0:
        righe_bc.append(["Con l'adeguamento della rete" if not rete_incl else "Senza l'adeguamento della rete",
                         f"rientro {mesi_txt((con_rete if not rete_incl else senza_rete).get('payback_mesi'))}, "
                         f"VAN {eur((con_rete if not rete_incl else senza_rete).get('van_eur'))}"])
    d.tab("Sintesi del business case", ["Voce", "Valore"], righe_bc, allinea="lr", larghezze=[4, 5.2])

    d.h2("Condizioni di validità")
    d.p("Il risultato vale con i dati forniti e con le ipotesi standard Y35 usate al posto dei dati mancanti. "
        "Le principali sono qui sotto; l'elenco completo è nel Capitolo {cap:ipotesi}.")
    d.elenco([_it(x) for x in ipotesi[:6]])

    # ── 1. Punto di partenza ──
    d.cap("flotta", f"Punto di Partenza: la Flotta {nome}")
    d.chiave(f"Messaggio chiave. Il piano riguarda {n_veicoli} veicoli plug-in a regime" +
             (f", distribuiti su {len(fis)} sedi" if multi_sedi else "") +
             f": {n_phev} PHEV e {n_bev} BEV. La sosta in sede è il momento in cui l'auto si ricarica al costo più basso.")
    d.sez("Composizione del parco")
    righe = [[s["nome"], s["n_phev"], s["n_bev"], s["n_phev"] + s["n_bev"], s.get("n_plugin_gia_in_flotta") or 0] for s in sedi]
    if multi:
        righe.append(["Totale", n_phev, n_bev, n_veicoli, sum(s.get("n_plugin_gia_in_flotta") or 0 for s in sedi)])
    d.tab("Veicoli del piano per sede e alimentazione di destinazione",
          ["Sede", "PHEV", "BEV", "Totale", "Plug-in già in flotta"], righe, totale=multi)
    d.sez("Sedi e potenza disponibile")
    righe = []
    for s in fis:
        pol = (s.get("payload_usato") or {}).get("policy") or {}
        righe.append([s["nome"], num(pol.get("p_rete_kw")), s.get("finestra") or "–",
                      "sì" if s.get("notte_in_sede") else "no",
                      f"{(s.get('punti_esistenti') or {}).get('ac', 0)} AC" +
                      (f" + {(s.get('punti_esistenti') or {}).get('dc')} DC" if (s.get('punti_esistenti') or {}).get('dc') else "")])
    d.tab("Sedi: potenza per la ricarica, finestra di sosta e punti esistenti",
          ["Sede", "Potenza (kW)", "Finestra in sede", "Notte in sede", "Punti esistenti"], righe, allinea="lrccr")
    d.sez("Percorrenze")
    righe = []
    usi = set()
    for s in sedi:
        ex = extra_sedi.get(s["nome"], {})
        e = s.get("economia") or {}
        nv = e.get("veicoli_nel_risparmio")
        # km dell'anno secondo l'uso dell'auto (weekend, trasferte): quelli di spesa e CO2
        km_anno = (e["km_convertiti_anno"] / nv) if nv and e.get("km_convertiti_anno") else (
            ex.get("km_anno_veicolo") or s["km_giornalieri"] * giorni)
        fuori = max(0.0, km_anno - s["km_giornalieri"] * giorni)
        uso = e.get("uso_auto") or "casa_lavoro"
        usi.add(uso)
        righe.append([s["nome"], USO_AUTO_ETICHETTE.get(uso, uso), num(s["km_giornalieri"]), num(km_anno), num(fuori),
                      eur(ex.get("spesa_carburante_eur_anno")) if ex.get("spesa_carburante_eur_anno") else "non indicata"])
    d.tab("Percorrenze medie per veicolo e spesa carburante dichiarata",
          ["Sede", "Uso dell'auto", "Km/giorno in sede", "Km/anno per veicolo", "di cui weekend e trasferte", "Spesa carburante annua"],
          righe, allinea="llrrrr")
    d.p(f"I km del giorno in sede dimensionano le colonnine; spesa e CO2 contano tutti i km dell'anno. "
        f"Senza il dato annuo, i km annui sono il giorno in sede per {giorni} giorni lavorativi"
        + (", più weekend e ferie dell'uso promiscuo (dati europei: Oeko-Institut 2025)" if "promiscuo" in usi else "")
        + (", con il 58% dei km in 65 giorni di trasferta per l'uso commerciale" if "commerciale" in usi else "") + ".")
    righe = []
    origini = set()
    for s in sedi:
        for tipo, lab in (("PHEV", "plug-in"), ("BEV", "elettriche")):
            a = ((s.get("economia") or {}).get("per_auto") or {}).get(tipo) or {}
            ff = a.get("fasce") or []
            if len(ff) < 2:
                continue
            origini.add(a.get("origine_fasce"))
            for i, f in enumerate(ff):
                righe.append([s["nome"] if i == 0 else "", lab if i == 0 else "", num(f["auto"], 0 if float(f["auto"]).is_integer() else 1),
                              num(f["km_giorno"]), num(f["km_anno"]),
                              pct(f["quota_elettrica_pct"]) if tipo == "PHEV" and f.get("quota_elettrica_pct") is not None else
                              (f"{num(f['soste_ricarica_anno'])} soste" if f.get("soste_ricarica_anno") else "–")])
    if righe:
        d.sez("Km diversi tra le auto")
        d.tab("Auto di ogni gruppo divise per km: giorno in sede, anno e quota in elettrico",
              ["Sede", "Auto", "Numero", "Km/giorno in sede", "Km/anno", "Plug-in: km in elettrico; elettriche: soste per strada"],
              righe, allinea="llrrrr")
        d.p(("Le auto di uno stesso gruppo non fanno tutte gli stessi km. "
             + ("I km di ogni auto vengono dall'elenco del cliente, ordinato e diviso in fasce. " if "elenco" in origini else "")
             + ("Dove ci sono solo i km medi, le auto si dividono in fasce intorno alla media con lo stesso totale, "
                "con la dispersione misurata sulle plug-in europee (scarto tipo pari al 47% della media, Plötz 2015). "
                if origini - {"elenco"} else "")
             + "Ogni fascia ha la sua energia nella simulazione delle colonnine e la sua quota in elettrico: "
               "le plug-in che fanno più km della batteria vanno di più a carburante."))
    d.sez("Disponibilità della ricarica domestica")
    righe = [[s["nome"], pct(s["pct_casa"]), s.get("n_wallbox_casa") or 0, eur(s.get("capex_wallbox_casa_eur"))] for s in sedi]
    d.tab("Conducenti con ricarica a casa e wallbox previste", ["Sede", "Conducenti con casa", "Wallbox", "CAPEX wallbox"], righe)
    d.p("La ricarica a casa riduce l'energia da servire in sede, ma non è imposta: il dimensionamento resta "
        "prudente e lo stress test del Capitolo {cap:robust} verifica cosa succede se chi ha la wallbox ricarica comunque in sede.")

    # ── 2. Ipotesi ──
    d.cap("ipotesi", "Ipotesi e Dati di Partenza")
    d.chiave("Messaggio chiave. Ogni ipotesi non confermata dal cliente è dichiarata, tracciata e sottoposta a prova "
             "di robustezza: il report mostra quanto il risultato dipende da ciascuna.")
    d.sez("Prezzi dell'energia e del carburante")
    righe = []
    for k, lab, fmt in [("prezzo_energia_aziendale_eur_kwh", "Energia in sede", lambda v: f"{num(v, 2)} €/kWh"),
                        ("prezzo_energia_domestica_eur_kwh", "Energia a casa", lambda v: f"{num(v, 2)} €/kWh"),
                        ("prezzo_energia_pubblica_eur_kwh", "Ricarica pubblica", lambda v: f"{num(v, 2)} €/kWh"),
                        ("prezzo_carburante_eur_l", "Carburante", lambda v: f"{num(v, 2)} €/l"),
                        ("consumo_carburante_l100km", "Consumo attuale", lambda v: f"{num(v, 1)} l/100 km")]:
        if econ.get(k) is not None:
            if profilo.get(k) is None:
                origine = "ipotesi standard Y35, senza IVA" if k.startswith("prezzo") else "ipotesi standard Y35"
            elif econ.get(k + "_cliente") is not None and abs(float(econ[k + "_cliente"]) - float(econ[k])) > 1e-9:
                origine = f"dato del cliente {num(econ[k + '_cliente'], 3)} €/l IVA inclusa, qui senza IVA"
            else:
                origine = "dato del cliente"
            righe.append([lab, fmt(econ[k]), origine])
    if righe:
        d.tab("Prezzi usati nel calcolo", ["Voce", "Valore", "Origine"], righe, allinea="lrl", larghezze=[3, 2.4, 3.6])
        det = float(econ.get("iva_detraibile_pct", 100) if econ.get("k_iva_non_detraibile") else 100)
        nota_iva = ("Nota sull'IVA: prezzi e investimento sono senza IVA. "
                    + (f"Nel risparmio si conta anche l'IVA che l'azienda non recupera su carburante ed energia di ricarica: "
                       f"è detraibile al {num(det)}%"
                       + (" (auto aziendali a uso promiscuo, art. 19-bis1 DPR 633/1972)" if det == 40 else "")
                       + f", quindi il {num(100 - det)}% dell'IVA è un costo per entrambi. " if det < 100 else
                       "Carburante ed energia sono con IVA detraibile al 100% (veicoli strumentali). ")
                    + "La verifica finale va fatta con il commercialista del cliente. "
                    "I costi standard Y35 di colonnine, wallbox domestiche e quota della linea nelle "
                    "sedi piccole sono listini IVA inclusa divisi per 1,22 (colonnina AC 2.500 € → 2.049 €, wallbox domestica 2.000 € → 1.639 €); wallbox domestica "
                    "e quota della linea valgono entro 10 m dal contatore. I preventivi del cliente valgono come indicati.")
        if econ.get("carburante_iva_scorporata"):
            nota_iva += (" Il prezzo o la spesa del carburante indicati dal cliente sono stati considerati IVA inclusa"
                         + (" (come indicato dal cliente)" if econ.get("carburante_iva_indicata") else
                            " (il dato non lo specificava: è il caso del prezzo alla pompa e della fuel card)")
                         + " e divisi per 1,22. Se erano già senza IVA, il risparmio va ricalcolato senza questa correzione.")
        d.p(nota_iva)
    d.sez("Uso dei veicoli e ricarica")
    righe = []
    for k, lab, fmt in [("presenza_pct", "Presenza in sede nei giorni lavorativi", lambda v: pct(v)),
                        ("giorni_lavorativi_anno", "Giorni lavorativi all'anno", lambda v: num(v)),
                        ("quota_ricarica_pubblica_pct", "Quota di ricarica pubblica", lambda v: pct(v)),
                        ("quota_elettrica_phev_pct", "PHEV: quota di km in elettrico", lambda v: pct(v)) if not any(
                            (s.get("economia") or {}).get("km_elettrici_anno") for s in sedi) else (None, None, None),
                        ("quota_sede_con_wallbox_pct", "Energia in sede di chi ha la wallbox", lambda v: pct(v)),
                        ("costo_wallbox_casa_eur", "Costo della wallbox domestica", lambda v: eur(v))]:
        if k and econ.get(k) is not None:
            if profilo.get(k) is None:
                origine = "ipotesi standard Y35, senza IVA" if k.startswith("prezzo") else "ipotesi standard Y35"
            elif econ.get(k + "_cliente") is not None and abs(float(econ[k + "_cliente"]) - float(econ[k])) > 1e-9:
                origine = f"dato del cliente {num(econ[k + '_cliente'], 3)} €/l IVA inclusa, qui senza IVA"
            else:
                origine = "dato del cliente"
            righe.append([lab, fmt(econ[k]), origine])
    if righe:
        d.tab("Parametri di uso e ricarica", ["Voce", "Valore", "Origine"], righe, allinea="lrl", larghezze=[3.6, 1.8, 3.6])
    tab_ip = [x for x in (analisi.get("ipotesi_tabella") or []) if isinstance(x, dict)]
    if tab_ip:
        d.sez("Tabella delle ipotesi: valore, fonte e data")
        righe = []
        for x in tab_ip:
            v = x.get("valore")
            if isinstance(v, dict):
                v = " / ".join(f"{num(z) if isinstance(z, (int, float)) else z}" for z in v.values()) + \
                    f" ({' / '.join(str(k) for k in v)})"
            elif isinstance(v, (list, tuple)):
                v = " / ".join(num(z) if isinstance(z, (int, float)) else str(z) for z in v)
            elif isinstance(v, bool):
                v = "sì" if v else "no"
            elif isinstance(v, (int, float)):
                v = num(v) if float(v).is_integer() else f"{float(v):.3f}".rstrip("0").replace(".", ",")
            righe.append([_it(x.get("descrizione") or x.get("voce") or ""), f"{v} {x.get('unita') or ''}".strip(),
                          _it(x.get("fonte") or "–"), _data_it(x.get("data")),
                          "dato del cliente" if x.get("origine") == "cliente" else "standard Y35"])
        d.tab("Ipotesi usate nel calcolo, con fonte e data", ["Voce", "Valore", "Fonte", "Data", "Origine"], righe,
              allinea="lrlll", larghezze=[3.2, 1.6, 3.0, 1.2, 1.4])
        d.p("Un'unica tabella alimenta dimensionamento, business case, CO₂ e report: ogni valore si sostituisce con il "
            "dato del cliente quando è disponibile, e il calcolo si aggiorna con gli stessi criteri.")
    d.sez("Ipotesi standard Y35 usate al posto dei dati mancanti")
    d.elenco([_it(x) for x in ipotesi])
    d.p("Ogni ipotesi va sostituita con il dato reale in fase esecutiva: Y35 aggiorna il calcolo con gli stessi criteri.")

    # ── 3. Metodologia ──
    d.cap("metodo", "Metodologia Y35")
    d.chiave("Messaggio chiave. La metodologia dimensiona la potenza sull'energia da servire e sulla finestra di sosta, "
             "non sul numero di auto: è questa la leva che riduce il CAPEX senza ridurre il servizio.")
    d.tab("Fasi della metodologia", ["Fase", "Contenuto", "Output"], [
        ["1. Dati e percorrenze", "Dati di flotta, sedi, finestre di sosta, km per veicolo", "Energia per veicolo e per sede"],
        ["2. Ricarica in sede", "Simulazione della giornata con DLM, arrivi e partenze", "Potenza e punti minimi per sede"],
        ["3. Verifica settimanale", f"Settimane simulate, tolleranza {num(toll)} min, 5 scenari", "Configurazione verificata"],
        ["4. Ricarica a casa", "Quota di conducenti con wallbox, stress test", "Wallbox e punti di riserva"],
        ["5. Piano economico", "CAPEX, risparmio, rampa di adozione, VAN a 5 anni", "Rientro e VAN"],
        ["6. Robustezza", "Sensibilità su risparmio, CAPEX e rete", "Intervalli di VAN e rientro"],
    ], allinea="lll", larghezze=[2.4, 4, 3])
    d.sez("Gestione dinamica del carico (DLM)")
    d.p("Il DLM ripartisce la potenza disponibile tra i veicoli collegati: la potenza della sede dipende dall'energia "
        "da servire e dalla finestra di sosta, non dal numero di punti. Più punti non richiedono più potenza; "
        "cambia il numero di veicoli che si possono collegare, quindi il CAPEX.")
    d.sez("Verifica su settimane simulate")
    d.p(f"La configurazione proposta dall'ottimizzatore viene verificata su {num((sedi[0].get('verifica_settimanale') or {}).get('giorni_simulati_per_scenario') or 40)} "
        f"giorni simulati per scenario, con {num(toll)} minuti di tolleranza tra un veicolo e il successivo sulla stessa "
        "colonnina, e ridotta al minimo che mantiene il servizio. Gli scenari di prova sono: base, km +50% (giorno di "
        "picco), presenza 100%, potenza −25% e un punto AC guasto.")

    # ── 4. Strategia ──
    d.cap("strategia", "Strategia di Ricarica")
    d.chiave("Messaggio chiave. Si carica dove costa meno e dove l'auto sta ferma: prima la sede, poi, se conviene, "
             "la casa, per ultima la rete pubblica.")
    pa, pd_, pp = econ.get("prezzo_energia_aziendale_eur_kwh"), econ.get("prezzo_energia_domestica_eur_kwh"), econ.get("prezzo_energia_pubblica_eur_kwh")
    luogo = costo_per_luogo(sedi, extra_sedi, econ)
    if luogo:
        d.sez("Quanto costa un'auto al giorno, secondo dove si ricarica")
        for t in luogo["tipi"]:
            if t["tipo"] == "PHEV" and t["km_term"] < 0.5:
                d.p(f"Esempio di una giornata. Un'auto ibrida plug-in della flotta percorre in media {num(t['km'])} km al giorno: "
                    f"con una ricarica completa li fa tutti a batteria ({num(t['kwh'], 1)} kWh), senza usare carburante. "
                    "Il costo dipende solo da dove si ricarica.")
            elif t["tipo"] == "PHEV":
                d.p(f"Esempio di una giornata. Un'auto ibrida plug-in della flotta percorre in media {num(t['km'])} km al giorno: "
                    f"i primi {num(t['km_el'])} km a batteria ({num(t['kwh'], 1)} kWh) e i restanti {num(t['km_term'])} km a carburante "
                    f"({num(t['litri_resto'], 1)} litri a {num(luogo['l100'], 1)} l/100 km, {eur2(t['carb_resto'])}). "
                    "Il costo dell'elettrico dipende da dove si ricarica; quello del carburante resta uguale.")
            else:
                d.p(f"Un'auto elettrica (BEV) della flotta percorre in media {num(t['km'])} km al giorno con {num(t['kwh'], 1)} kWh: "
                    "tutto il costo dipende da dove si ricarica.")
        righe = []
        for t in luogo["tipi"]:
            righe.append([f"Auto di oggi a combustione, {num(t['km'])} km ({num(luogo['l100'], 1)} l/100 km, "
                          f"€ {num(luogo['prezzo_carburante'], 2)}/l)", eur2(t["oggi"]), "–", "–"])
            for lab, c in t["righe"]:
                righe.append([f"{t['tipo']} ricaricata {lab.lower().replace('colonnina pubblica', 'alla colonnina pubblica')}",
                              eur2(c), eur2(t["oggi"] - c), eur((t["oggi"] - c) * giorni)])
        d.tab("Costo di energia e carburante per auto al giorno, per luogo di ricarica",
              ["Auto e ricarica", "Costo al giorno", "Risparmio al giorno", f"Risparmio in {giorni} giorni"], righe,
              allinea="lrrr", larghezze=[4.2, 1.6, 1.7, 1.8])
        peggio = [f"{t['tipo']} {lab.lower()}" for t in luogo["tipi"] for lab, c in t["righe"] if c >= t["oggi"]]
        d.p("Il risparmio si fa dove l'auto sta ferma e l'energia costa meno. " +
            (f"Con la sola ricarica pubblica si spende più di oggi ({_elenco(peggio)}): è il motivo per cui il piano "
             "porta in sede la maggior parte dell'energia. " if peggio else
             "Anche con la ricarica pubblica si spende meno di oggi, ma il risparmio si riduce molto. ") +
            "Per le ibride plug-in il risultato vale se l'auto viene ricaricata ogni giorno: un'ibrida che non si "
            "ricarica viaggia a carburante e il risparmio sparisce.")
    d.sez("Massimizzare la ricarica in azienda")
    if pa and pd_ and pd_ < pa:
        d.p(f"La ricarica in sede (€ {num(pa, 2)}/kWh) costa poco più di quella a casa (€ {num(pd_, 2)}/kWh) e molto meno di "
            f"quella pubblica" + (f" (€ {num(pp, 2)}/kWh)" if pp else "") + ", ed è l'unica che l'azienda controlla e misura: "
            "la strategia serve in sede l'intera energia dei giorni di presenza, nella finestra di sosta.")
    else:
        d.p(f"La ricarica in sede è la più economica" + (f" (€ {num(pa, 2)}/kWh contro € {num(pp, 2)} in pubblico)" if pa and pp else "") +
            ": la strategia serve in sede l'intera energia dei giorni di presenza, nella finestra di sosta.")
    d.sez("Ricarica domestica")
    d.p("La wallbox a casa si propone dove il conducente la può installare" + (f" (energia a € {num(pd_, 2)}/kWh)" if pd_ else "") +
        ": sostituisce la ricarica pubblica nei giorni fuori ufficio. È un plus da incentivare, non una condizione del piano.")
    d.sez("Ricarica pubblica")
    d.p(f"Resta il canale residuo per i viaggi lunghi e i giorni fuori sede" +
        (f" (circa il {pct(econ.get('quota_ricarica_pubblica_pct'))} dell'energia)" if econ.get("quota_ricarica_pubblica_pct") is not None else "") + ".")
    d.sez("Il ruolo dei PHEV")
    d.p("I PHEV si ricaricano solo in corrente alternata e con potenze di bordo contenute: occupano il punto più a "
        "lungo per energia caricata, ma con la rotazione gestita dal DLM condividono gli stessi punti dei BEV.")

    # ── 5. Parametri ──
    d.cap("param", "Parametri e Criteri di Dimensionamento")
    righe = []
    for s in fis:
        pol = (s.get("payload_usato") or {}).get("policy") or {}
        righe.append([s["nome"], num(pol.get("p_rete_kw")), num(pol.get("p_shaving_kw")), s.get("finestra") or "–",
                      num(pol.get("max_ac_veicoli_per_punto")), pct(pol.get("company_buffer_pct"))])
    d.tab("Parametri di dimensionamento per sede",
          ["Sede", "Potenza rete (kW)", "Limite DLM (kW)", "Finestra", "Max veicoli per punto AC", "Riserva di energia in sede"],
          righe, allinea="lrrcrr", larghezze=[2.2, 1.3, 1.3, 1.5, 1.5, 1.5])
    d.elenco([
        "Criterio di servizio: almeno il 99% dei veicoli pronto a fine giornata nel giorno medio.",
        f"Rotazione: un conducente sposta l'auto a ricarica finita; tolleranza di {num(toll)} minuti tra due veicoli.",
        "Potenza: il DLM non supera mai il limite indicato; le colonnine AC sono installate a 22 kW ed erogano la potenza di bordo del veicolo.",
        "CAPEX: costi unitari del catalogo Y35, da sostituire con preventivi; dorsale e opere civili escluse se non indicate.",
    ])

    # ── 6. Dimensionamento ──
    d.cap("dim", "Dimensionamento dell'Infrastruttura di Ricarica")
    d.chiave(f"Messaggio chiave. Servono {ac} punti AC" + (f" e {dc} DC" if dc else "") +
             f" per {num(e_sede)} kWh al giorno in sede. Il numero di punti è il minimo che supera la verifica sulle settimane simulate.")
    for i, s in enumerate(fis, 1):
        cfg = s["configurazione_raccomandata"]
        ver = s.get("verifica_settimanale") or {}
        d.sez(s['nome'] if str(s['nome']).lower().startswith('sede') else f"Sede di {s['nome']}")
        d.p(f"{s['n_phev'] + s['n_bev']} veicoli ({s['n_phev']} PHEV, {s['n_bev']} BEV), {num(s['km_giornalieri'])} km al giorno "
            f"in media, finestra in sede {s.get('finestra') or '–'}. L'ottimizzatore propone {_cfg_txt(s.get('configurazione_ottimizzatore'))}; "
            f"la verifica settimanale porta a {_cfg_txt(cfg)}"
            + (", scelta confrontando il costo a 5 anni delle soluzioni con sole AC e con DC (Capitolo {cap:robust})."
               if (s.get("mix_ac_dc") or {}).get("migliore_con_dc") else "."))
        righe = [["Configurazione raccomandata", _cfg_txt(cfg)],
                 ["Punti nuovi da installare", _cfg_txt(s.get("punti_nuovi")) if s.get("punti_nuovi") else "nessuno"],
                 ["Energia in sede", f"{num(s['energia_sede_kwh_giorno'])} kWh/giorno"],
                 ["Picco di potenza (DLM)", f"{num(s.get('picco_kw'))} kW"],
                 ["Copertura nel giorno tipo", pct(s.get("copertura_pct"), 1)],
                 ["Verifica settimanale", "superata" if ver.get("superata") else
                  "non superata in: " + ", ".join(ver.get("scenari_non_superati") or [])]]
        d.tab(f"Risultati — {s['nome']}", ["Voce", "Valore"], righe, allinea="lr", larghezze=[4, 5.2])
        if grafici:
            tl = _profilo_potenza(s)
            if tl:
                pol = (s.get("payload_usato") or {}).get("policy") or {}
                d.img(grafici.profilo_potenza(tl, float(pol.get("p_shaving_kw") or pol.get("p_rete_kw") or 0), s["nome"]),
                      f"Potenza di ricarica in sede nella giornata tipo — {s['nome']}")
        if ver.get("scenari"):
            righe = []
            for sc in ver["scenari"]:
                ok = sc.get("c5_robustezza_ok")
                righe.append([sc["scenario"], _cfg_txt(sc.get("configurazione")), pct(sc.get("copertura_media_pct"), 1),
                              pct(sc.get("copertura_giorni_peggiori_pct"), 1), sc.get("veicoli_non_serviti_max", "–"),
                              "sì" if ok else ("no" if ok is False else "–")])
            d.tab(f"Verifica settimanale per scenario — {s['nome']}",
                  ["Scenario", "Punti", "Copertura media", "Giorni peggiori", "Veicoli non serviti (max)", "Superato"],
                  righe, allinea="lcrrrc", larghezze=[2.4, 1.3, 1.4, 1.4, 1.6, 1])

    if fuori_g:
        _sezione_fuori_sede(d, fuori_g)
    cav = approf.get("cavidotti") or []
    if cav:
        d.sez("Cavidotto e dorsale fino a 100 m dal quadro generale")
        d.p("La dorsale collega il quadro generale esistente (o la cabina) al quadro della ricarica ed è dimensionata "
            "sul limite del DLM, non sulla somma delle colonnine: con la gestione dinamica la corrente non supera mai "
            "quel valore. Stesso calcolo del progetto elettrico Y35 (posa in tubo interrato, cavo FG16OR16, "
            "caduta di tensione ammessa sulla dorsale 1,5%).")
        d.tab("Dorsale e cavidotto per sede e distanza", ["Sede", "Distanza", "Potenza (kW)", "Corrente (A)", "Cavo",
                                                          "Caduta di tensione", "Interruttore", "Tubo"],
              [[c["sede"], f"{c['lunghezza_m']} m", num(c["potenza_kw"]), num(c["ib_a"], 1), c["cavo"].replace("FG16OR16 ", ""),
                pct(c["dv_pct"], 2), f"{c['in_a']} A", f"DN {c['tubo_dn']}" if c.get("tubo_dn") else "–"] for c in cav],
              allinea="lrrrlrrr", larghezze=[1.8, 1, 1.1, 1.1, 2.4, 1.1, 1.1, 1])
        d.p("Tubo: corrugato a doppia parete con riempimento non oltre il 40% della sezione interna e riserva per una "
            "seconda linea uguale, così l'ampliamento non richiede nuovi scavi. Valori preliminari: sezione e "
            "protezioni definitive nel progetto esecutivo, con distanze e corrente di cortocircuito misurate.")

    casa = approf.get("casa") or []
    if casa:
        d.cap("casa", "Ricarica Domestica: un Plus da Incentivare, non da Imporre")
        migliore = max(casa, key=lambda x: x.get("van_eur") or -1e12)
        piano_c = next((x for x in casa if x.get("attuale")), None)
        if piano_c and migliore is not piano_c and (migliore.get("van_eur") or 0) - (piano_c.get("van_eur") or 0) > 1000:
            confr = (f"il VAN a 5 anni migliore si ha con il {pct(migliore['quota'])} dei conducenti a casa "
                     f"({eur(migliore['van_eur'])} contro {eur(piano_c['van_eur'])} del piano, che usa la quota indicata dal cliente).")
        elif piano_c:
            confr = (f"con la quota indicata dal cliente ({pct(piano_c['quota'])}) il piano ha già il VAN a 5 anni più alto "
                     f"tra gli scenari o quasi ({eur(piano_c['van_eur'])}).")
        else:
            confr = f"il VAN a 5 anni migliore si ha con il {pct(migliore['quota'])} dei conducenti a casa ({eur(migliore['van_eur'])})."
        d.chiave("Messaggio chiave. La quota di conducenti che ricarica a casa cambia l'energia da servire in sede e "
                 "quindi i punti e la potenza; il piano non la impone: " + confr)
        d.sez("Scenari di ricarica a casa: 0%, 25% e 50% dei conducenti")
        righe = []
        limitati = []
        for x in casa:
            lim = bool(x.get("limitato"))
            if lim:
                limitati.append(x)
            righe.append([pct(x["quota"]) + (" (piano)" if x.get("attuale") else (" (oggi)" if x.get("dichiarata") else "")), x["wallbox"], num(x["energia_sede"]),
                          f"{x['punti_ac']}" + (" *" if lim else ""), pct(x.get("copertura_min"), 1), eur(x["capex"]),
                          eur(x["costo_energia"]), eur(x["risparmio"]), rientro_txt(x["payback_mesi"], x.get("payback_esteso_mesi")), eur(x["van_eur"])])
        d.tab("Scenari di ricarica a casa (stessa flotta, stessi prezzi, stessa rampa del piano)",
              ["Quota casa", "Wallbox", "kWh/g in sede", "Punti AC", "Copertura", "CAPEX",
               "Costo energia", "Risparmio", "Rientro", "VAN 5 anni"], righe,
              larghezze=[1.5, 1, 1.3, 0.9, 1.1, 1.3, 1.3, 1.3, 1.1, 1.3])
        d.p(f"Oggi la flotta spende circa {eur(casa[0]['carburante'])} l'anno di carburante sul perimetro convertito. "
            "La riga del piano riporta i numeri del piano; per le altre quote punti AC, CAPEX e risparmio cambiano della "
            "differenza calcolata sulla giornata tipo, e la configurazione raccomandata resta quella verificata sulle settimane "
            "simulate. " + ("Le auto che non vengono in sede sono uguali in tutti gli scenari (wallbox e ricarica come nel piano). "
                            if any(s.get("fuori_sede") for s in sedi) else ""))
        if limitati:
            d.p("* Con questa quota di ricarica a casa la potenza disponibile in sede non basta a caricare tutti i veicoli "
                "nella finestra di sosta (copertura indicata): servono più kW, non più punti. L'energia che non si carica in sede "
                "è valutata a tariffa pubblica nel costo e nel risparmio dello scenario. È il motivo per cui la "
                "ricarica a casa va incentivata, oppure la potenza della sede va aumentata.")
        if grafici:
            d.img(grafici.scenari_casa([pct(x["quota"]) for x in casa], [x["capex"] for x in casa],
                                       [x["van_eur"] for x in casa]),
                  "CAPEX e VAN a 5 anni per quota di ricarica a casa", larghezza=0.8)
        d.sez("Quando conviene la wallbox a casa")
        righe = [[pct(x["quota"]), x["wallbox_sede"], eur(x["risparmio_per_wallbox"]),
                  (num(econ.get("costo_wallbox_casa_eur", 1500) / x["risparmio_per_wallbox"], 1) + " anni")
                  if x.get("risparmio_per_wallbox") and x["risparmio_per_wallbox"] > 0 else "non rientra"]
                 for x in casa if x.get("wallbox_sede")]
        if righe:
            d.tab("Risparmio di energia per wallbox rispetto allo scenario senza casa",
                  ["Quota casa", "Wallbox", "Risparmio €/anno per wallbox", "Rientro della wallbox"], righe)
        p_casa, p_sede = econ.get("prezzo_energia_domestica_eur_kwh"), econ.get("prezzo_energia_aziendale_eur_kwh")
        conv = [x for x in casa if x.get("wallbox_sede") and (x.get("risparmio_per_wallbox") or 0) >= 500]
        zero = next((x for x in casa if x["quota"] == 0), None)
        meglio = max((x for x in casa if x.get("wallbox_sede")), key=lambda x: x.get("van_eur") or -1e12, default=None)
        prezzi_txt = (f"Con energia a casa a {num(p_casa, 2)} €/kWh e in sede a {num(p_sede, 2)} €/kWh " if p_casa and p_sede else "")
        if conv:
            testo_wb = (prezzi_txt + "il criterio è soddisfatto: la wallbox conviene, per l'energia e per i punti e la "
                        "potenza che non servono in sede, oltre che per la ricarica pubblica evitata nei giorni fuori ufficio.")
        elif zero and meglio and (meglio.get("van_eur") or -1e12) > (zero.get("van_eur") or -1e12):
            testo_wb = (prezzi_txt + "la wallbox non rientra con il solo risparmio di energia. Il piano nel suo insieme "
                        f"però migliora con il {pct(meglio['quota'])} dei conducenti a casa (VAN {eur(meglio['van_eur'])} "
                        f"contro {eur(zero['van_eur'])} senza casa), perché in sede servono meno punti e meno linea: "
                        "la wallbox si giustifica per questo, non per il risparmio del singolo conducente.")
        else:
            testo_wb = (prezzi_txt + "il criterio non è soddisfatto: l'energia a casa non costa meno di quella in sede e i "
                        "punti risparmiati in sede non compensano il costo delle wallbox. Conviene proporla solo a chi fa "
                        "molti giorni fuori ufficio (evita la ricarica pubblica) o con un prezzo dell'energia domestica più basso.")
        d.p("Criterio Y35: la wallbox si propone al conducente quando fa risparmiare almeno € 500 l'anno, cioè "
            f"rientra in circa 3 anni (costo {eur(econ.get('costo_wallbox_casa_eur', 1500))}). " + testo_wb)
        d.sez("Politica di incentivo")
        d.elenco([
            "Rimborso a kWh dell'energia caricata a casa, misurata dalla wallbox (contatore MID), al prezzo concordato.",
            "Wallbox a carico dell'azienda solo per i conducenti che superano il criterio dei € 500 l'anno.",
            "Ricarica di scorta in sede sempre disponibile: la casa resta un plus, non una condizione del servizio.",
            "Trattamento fiscale del rimborso secondo le risposte dell'Agenzia delle Entrate (interpelli 421/2023 e 237/2025).",
        ])

    # ── 7. Piano economico ──
    d.cap("econ", "Piano Economico")
    d.chiave(f"Messaggio chiave. Con {eur(capex)} di investimento" + (" (punti di ricarica e linea elettrica)" if g.get("infrastruttura_eur") else " di hardware") + f" il piano risparmia {eur(risparmio)} l'anno a regime: "
             f"rientro in {rientro} e VAN a 5 anni di {eur(van)}" +
             (f" ({eur(van10)} a {VITA_UTILE_ANNI} anni)." if van10 is not None else "."))
    d.sez("Investimento: punti di ricarica e linea elettrica")
    righe = [[s["nome"], eur(s["capex_hardware_eur"]), eur(s.get("infrastruttura_eur")), eur(s.get("capex_wallbox_casa_eur")), eur(s["capex_eur"]), eur(s.get("adeguamento_rete_eur"))] for s in sedi]
    if multi:
        righe.append(["Totale", eur(g.get("capex_hardware_eur")), eur(g.get("infrastruttura_eur")), eur(g.get("capex_wallbox_casa_eur")), eur(capex), eur(rete)])
    d.tab("CAPEX per sede", ["Sede", "Colonnine in sede", "Linea elettrica", "Wallbox domestiche", "CAPEX totale", "Adeguamento rete"],
          righe, totale=multi)
    linee = [s for s in sedi if (s.get("infrastruttura") or {}).get("categorie")]
    if linee:
        cats = ["Quadri", "Linee elettriche", "Lavoro elettrico", "Scavi e opere civili"]
        righe = [[s["nome"], f"{num((s['infrastruttura'].get('dorsale') or {}).get('lunghezza_m'))} m, {(s['infrastruttura'].get('dorsale') or {}).get('cavo', '')}"]
                 + [eur(s["infrastruttura"]["categorie"].get(c)) for c in cats]
                 + [eur(s["infrastruttura"]["ingegneria_eur"] + s["infrastruttura"]["oneri_sicurezza_eur"]), eur(s["infrastruttura_eur"])]
                 for s in linee]
        d.tab("Costo della linea elettrica per sede (colonnine escluse; valori centrali, intervallo ±25%)",
              ["Sede", "Dorsale", *cats, "Ingegneria e sicurezza", "Totale"], righe)
        d.p("La linea comprende dorsale dal quadro esistente, quadro generale e quadro di campo (nelle sedi con meno di "
            "5 colonnine un solo quadretto), linee di punto, cavo dati, lavoro elettrico, scavi, tubi e pozzetti, "
            "ingegneria e oneri della sicurezza (3,95%). "
            "Prezzi da offerte EV Field Service 2023 attualizzati al 2026 (ISTAT costo di costruzione ×1,065, rame ×1,30) e "
            "listino di fornitura 2026; lavoro a € 42,6 l'ora. La linea comprende anche l'impianto interno che i report "
            "standard stimano a forfait (quadro, distribuzione ai punti, DLM): non si somma un adeguamento della rete "
            "interna in più.")
        d.p("Non sono nella linea: le colonnine con la loro installazione (protezioni, basamento, collegamento e collaudo "
            "di ogni punto, nel costo del punto); segnaletica orizzontale e paracolpi; un nuovo armadio di consegna Enel e "
            "nuovi dispersori (si usano contatore e impianto di terra esistenti); l'apparato DC; l'adeguamento della "
            "fornitura con il distributore; gli imprevisti di scavo. Se la distanza dalla cabina o dal contatore non è "
            "indicata, la dorsale è di 30 m e i punti sono in fila lungo il parcheggio, uno ogni 2,5 m: il sopralluogo e "
            "la planimetria sostituiscono queste lunghezze.")
    piccole = [s for s in sedi if (s.get("infrastruttura") or {}).get("forfait_sede_piccola")]
    graduali = [s for s in sedi if (s.get("infrastruttura") or {}).get("metodo_linea") == "graduale"]
    if piccole or graduali:
        inf0 = (piccole or graduali)[0]["infrastruttura"]
        d.p(f"Per le sedi con meno di 5 colonnine il costo della linea è una quota budgettaria di {eur(inf0.get('eur_per_punto'))} "
            "a colonnina, da confermare con il sopralluogo"
            + (f" ({_elenco([s['nome'] for s in piccole])})" if piccole else "") + ". "
            + ("Da 5 a 7 colonnine la linea passa in modo graduale dalla quota budgettaria al computo voce per voce "
               "(a 5 colonnine pesa per un quarto, a 6 per metà, a 7 per tre quarti; da 8 in su vale solo il computo)"
               + (f": {_elenco([s['nome'] for s in graduali])}" if graduali else "") + ". ")
            + "Se il cliente indica un preventivo della linea, la distanza dal quadro o il tipo di scavo, si usa il computo "
              "voce per voce con quei dati (o il preventivo).")
    cant = [s for s in sedi if (s.get("infrastruttura") or {}).get("risposte_cantiere")]
    if cant:
        from josa_core.costo_infrastruttura import SCAVO, LUNGHEZZA_DORSALE_STANDARD_M
        metodo_txt = {"quota budgettaria": "quota budgettaria", "graduale": "graduale", "voce per voce": "voce per voce",
                      "voce per voce, sede piccola": "voce per voce (sede piccola)"}

        def _r(s):
            inf = s["infrastruttura"]
            r = inf["risposte_cantiere"]
            return [s["nome"],
                    f"{num(r['lunghezza_dorsale_m'])} m" if r.get("lunghezza_dorsale_m") else f"non lo so ({num(LUNGHEZZA_DORSALE_STANDARD_M)} m)",
                    SCAVO[r["tipo_scavo"]]["testo"] if r.get("tipo_scavo") else "non lo so (asfalto)",
                    ("sì" if r["quadro_capiente"] else "no") if r.get("quadro_capiente") is not None else "non lo so (quadro nuovo)",
                    metodo_txt.get(inf.get("metodo_linea"), "voce per voce"), eur(s.get("infrastruttura_eur"))]
        d.tab("Dati del cantiere per sede e metodo di stima della linea",
              ["Sede", "Distanza quadro–parcheggio", "Scavo", "Spazio e potenza nel quadro", "Metodo", "Linea"],
              [_r(s) for s in cant], allinea="llllll", larghezze=[1.8, 1.9, 2.4, 1.8, 1.4, 1.2])
    d.p("I costi unitari sono quelli del catalogo Y35 e vanno confermati con preventivi dopo il sopralluogo. "
        + ("L'adeguamento della fornitura è " + ("incluso" if rete_incl else "esposto come voce separata e non incluso") +
           " nel rientro e nel VAN principali." if rete > 0 else
           ("L'aumento di potenza col distributore non serve: " + _fornitura_non_necessaria_txt(g)) if _fornitura_non_necessaria_txt(g) else
           "L'adeguamento della fornitura con il distributore non è indicato e non è nel rientro: si verifica al sopralluogo."))
    d.sez("Risparmio annuo")
    righe = []
    for s in sedi:
        e = s["economia"]
        righe.append([s["nome"], num(e.get("kwh_anno")), num(e.get("litri_evitati_anno")), eur(e.get("carburante_evitato_eur_anno")),
                      eur(e.get("risparmio_energia_eur_anno")), eur(_manut_netta(e)), eur(e.get("risparmio_a_regime_eur"))])
    if multi:
        righe.append(["Totale", num(kwh_anno), num(litri), eur(carb_evitato),
                      eur(sum(s["economia"].get("risparmio_energia_eur_anno") or 0 for s in sedi)),
                      eur(sum(_manut_netta(s["economia"]) for s in sedi)), eur(risparmio)])
    d.tab("Risparmio a regime per sede", ["Sede", "kWh/anno", "Litri evitati", "Carburante evitato", "Risparmio energia",
                                          "Manutenzione (auto - colonnine)", "Risparmio totale"], righe, totale=multi,
          larghezze=[2, 1.2, 1.2, 1.5, 1.5, 1.3, 1.5])
    if multi:
        d.sez("Rientro e VAN per sede")
        _tab_per_sede(d, per_sede, capex, risparmio, rientro, van, van10, co2, tasso,
                      "Rientro, VAN e CO2 di ogni sede da sola")
        d.p(_testo_per_sede(per_sede) + (" Il calendario delle conversioni è indicato per tutta la flotta: ogni sede "
            "converte la stessa quota dei suoi veicoli negli stessi mesi e paga il suo investimento con le stesse "
            "quote annue del gruppo." if any((s.get("business_case") or {}).get("calendario_di_flotta") for s in sedi) else ""))
    d.sez("Flusso di cassa e rientro")
    flussi = bc.get("cashflow_annuo_eur") or []
    cumul = bc.get("cashflow_cumulativo_eur") or []
    rampa = bc.get("rampa_adozione") or []
    capex_anni = bc.get("capex_per_anno_eur") or []
    conv = bc.get("veicoli_convertiti_per_anno") or []
    righe = []
    for a in range(len(flussi)):
        r = rampa[a] if a < len(rampa) else 1.0
        inv = capex_anni[a] if a < len(capex_anni) else 0
        righe.append([f"Anno {a + 1}"] + ([num(conv[a] if a < len(conv) else 0)] if conv else []) +
                     [pct(r * 100), eur(risparmio * r), eur(inv), eur(flussi[a]), eur(cumul[a] if a < len(cumul) else None)])
    d.tab("Flusso di cassa del piano, anno per anno", ["Anno"] + (["Veicoli convertiti"] if conv else []) +
          ["Quota del risparmio", "Risparmio", "Investimento", "Flusso netto", "Cumulato"], righe)
    if grafici and flussi:
        d.img(grafici.flusso_cassa(flussi, cumul), "Flusso di cassa annuo e cumulato", larghezza=0.8)
    d.p(("Il calendario segue le scadenze dei contratti: investimento e risparmio crescono con i veicoli convertiti. "
         + ("Il rientro è contato mese per mese: ogni veicolo risparmia dal mese della sua scadenza e l'investimento "
            "di ogni anno si paga all'inizio dell'anno. " if bc.get("payback_metodo") == "mensile" else "")
         if bc.get("da_calendario_nlt") else
         f"Rampa di adozione standard Y35: {', '.join(pct(r * 100) for r in rampa)} del risparmio a regime nei primi anni. ") +
        f"VAN calcolato al {num(tasso * 100)}% sui 5 anni.")
    if par:
        d.sez("Punto di pareggio e margine di sicurezza")
        d.p(_pareggio_testo(van))
        d.tab("Valori a cui il VAN a 5 anni è pari a zero (una variabile alla volta, le altre come nel piano)",
              ["Variabile", "Nel piano", "Pareggio", "Margine"], _righe_pareggio(par, capex, risparmio, econ, sedi, kwh_anno, litri),
              allinea="lrrr", larghezze=[3.6, 1.9, 1.9, 1.8])
        d.p("Il margine dice di quanto può peggiorare ciascuna variabile prima che il piano smetta di ripagarsi in 5 anni "
            "(se il VAN è negativo, di quanto deve migliorare). È il dato da confrontare con i preventivi dopo il "
            "sopralluogo e con l'andamento dei prezzi di energia e carburante.")
    d.sez("Adeguamento della rete")
    if rete > 0:
        d.tab("Rientro e VAN con e senza l'adeguamento della rete", ["Caso", "Rientro", "VAN a 5 anni"], [
            ["Senza adeguamento della rete", mesi_txt(senza_rete.get("payback_mesi")), eur(senza_rete.get("van_eur"))],
            [f"Con adeguamento della rete ({eur(rete)})", mesi_txt(con_rete.get("payback_mesi")), eur(con_rete.get("van_eur"))],
        ], larghezze=[4.4, 2, 2.4])
    elif _fornitura_non_necessaria_txt(g):
        d.p("L'impianto interno (quadri, dorsale, distribuzione ai punti, DLM) è già nella linea elettrica del CAPEX. "
            "L'aumento di potenza col distributore non serve: " + _fornitura_non_necessaria_txt(g) +
            " Se la potenza disponibile fosse più bassa, il DLM caricherebbe più lentamente; solo l'energia che non "
            "entra nella sosta andrebbe caricata fuori sede, e il suo costo è già nel risparmio. L'aumento di potenza "
            "si riconsidera solo se i dati reali delle colonnine mostrano energia non servita.")
    else:
        d.p("L'impianto interno (quadri, dorsale, distribuzione ai punti, DLM) è già nella linea elettrica del CAPEX. "
            "Un eventuale adeguamento della fornitura con il distributore (aumento di potenza) non è indicato: "
            "si verifica con il sopralluogo e, se serve, si aggiunge come voce separata.")
    n_conv = int(sum(s["economia"].get("veicoli_nel_risparmio") or 0 for s in sedi)) or n_veicoli
    canone_rif = next((float(m["canone_ice_mese_eur"]) for m in (profilo.get("modelli") or [])
                       if isinstance(m, dict) and m.get("canone_ice_mese_eur")), None)
    canone_txt = "canone termico indicato dal cliente" if canone_rif else "canone medio di mercato (Dataforce, 4° trim. 2025)"
    canone_rif = canone_rif or CANONE_RIFERIMENTO_EUR
    d.sez("Premio di canone sostenibile")
    premi = []
    casi_premio = [("Piano raccomandato", van)] + [(f"Casa {pct(x['quota'])}", x["van_eur"]) for x in casa if not x.get("attuale")]
    righe = []
    for lab, v in casi_premio:
        pr = premio_canone(v, rampa or [0.3, 0.9, 1.0], n_conv, tasso)
        if pr is not None:
            premi.append(pr)
        righe.append([lab, eur(v), (("+ " if pr >= 0 else "") + eur(pr)) if pr is not None else "–",
                      _pct_segno(100 * pr / canone_rif) if pr is not None else "–",
                      _pct_segno(100 * pr / 700) if pr is not None else "–"])
    d.tab("Premio massimo di canone per veicolo elettrificato (VAN a 5 anni pari a zero)",
          ["Scenario", "VAN a 5 anni", "Differenza di canone €/mese", f"% di {eur(canone_rif)}", "% di € 700"], righe,
          larghezze=[2.6, 1.6, 1.6, 1.5, 1.3])
    d.p(f"Il premio di canone è la differenza mensile che l'azienda può pagare per un veicolo plug-in rispetto al "
        f"termico ({n_conv} veicoli convertiti, stessa rampa del risparmio) restando a VAN zero sui 5 anni. "
        f"Riferimento: {canone_txt}, {eur(canone_rif)} al mese IVA esclusa; € 700 per il segmento medio-alto. "
        "Il premio non entra nel VAN del piano: serve a confrontare le offerte di noleggio." +
        (" Un valore negativo significa che, con questi numeri, il piano non lascia margine per un canone più alto: "
         "per restare in pari a 5 anni il noleggio del veicolo elettrico dovrebbe costare meno del termico di quella "
         "cifra al mese, oppure vanno usate le leve del punto di pareggio." if premi and min(premi) < 0 else ""))

    # ── 8. Implementazione ──
    d.cap("impl", "Piano di Implementazione")
    d.chiave("Messaggio chiave. Si predispongono subito dorsale e quadro per la potenza a regime e si installano i punti "
             "seguendo l'arrivo dei veicoli plug-in.")
    ondate = approf.get("ondate") or []
    if ondate:
        d.sez("Piano di conversione per ondate")
        righe = []
        for o in ondate:
            dett = "; ".join(f"{x['nome']} {x['plugin']} {'veicolo' if x['plugin'] == 1 else 'veicoli'}, {x['punti_ac']} AC" for x in o["per_sede"]) if multi else ""
            inv = capex_anni[o["anno"] - 1] if o["anno"] - 1 < len(capex_anni) else 0
            righe.append([f"Anno {o['anno']} (entro il mese {12 * o['anno']})", o["plugin"], o["punti_ac"], eur(inv)] + ([dett] if multi else []))
        d.tab("Piano anno per anno: plug-in in flotta, punti AC cumulati e investimento", ["Anno", "Plug-in in flotta", "Punti AC cumulati", "Investimento"] +
              (["Dettaglio per sede"] if multi else []), righe,
              allinea="lrrr" + ("l" if multi else ""), larghezze=[2.2, 1.3, 1.3, 1.4] + ([4.2] if multi else []))
        d.p("I punti di ogni ondata sono il minimo che serve i veicoli già convertiti nella giornata tipo, in proporzione "
            "alla configurazione a regime (almeno 2 per sede, mai più dei veicoli presenti); si installano qualche mese "
            "prima delle scadenze che li richiedono. " + ("Calendario dalle scadenze dei contratti indicate." if
                                                          bc.get("da_calendario_nlt") else
                                                          "Senza calendario dei contratti si usa la rampa di adozione del piano."))
        if grafici:
            d.img(grafici.ondate([f"Mese {12 * o['anno']}" for o in ondate], [o["plugin"] for o in ondate],
                                 [o["punti_ac"] for o in ondate]), "Crescita di veicoli plug-in e punti AC", larghezza=0.75)
    d.sez("Calendario degli investimenti")
    if len(capex_anni) > 1:
        d.tab("Investimento per anno", ["Anno", "Investimento", "Quota del CAPEX"],
              [[f"Anno {i + 1}", eur(c), pct(100 * c / capex if capex else 0)] for i, c in enumerate(capex_anni)])
    else:
        d.p("L'investimento in hardware si concentra nel primo anno; il risparmio cresce con la rampa di adozione.")
    d.sez("Gate decisionali")
    d.tab("Percorso a gate", ["Gate", "Decisione", "Dato che la sblocca"], [
        ["G0 – Dati", "Confermare i dati segnati come ipotesi (Cap. {cap:ipotesi})", "Prezzi, km, ricarica a casa, potenza disponibile"],
        ["G1 – Fase 1", "Predisporre dorsale e quadro; installare i primi punti con DLM", "Sopralluogo, preventivi, potenza al POD"],
        ["G2 – Mese 12", "Estendere i punti con i veicoli convertiti", "KPI di servizio e utilizzo dei primi 12 mesi"],
        ["G3 – Regime", "Completare i punti per la flotta a regime", "Calendario dei contratti, km reali"],
    ], allinea="lll", larghezze=[1.8, 4, 3.4])
    d.sez("KPI di governo")
    d.tab("KPI di governo (perimetro controllabile)", ["KPI", "Misura", "Soglia / obiettivo"], [
        ["Servizio in sede", "Auto pronte a fine giornata (%)", "≥ 99% nel giorno medio, ≥ 95% nel giorno di picco"],
        ["Utilizzo dei punti", "Ore-punto usate / disponibili", "Sotto l'80% nel giorno medio; oltre il 90% richiede l'ampliamento"],
        ["Disponibilità del sistema", "Uptime di punti e sistema di gestione", "≥ 98%"],
        ["Quota di energia in sede", "kWh in sede / kWh dei veicoli plug-in", "≥ 80%"],
        ["Rispetto del cronoprogramma", "Punti installati / punti previsti", "100% alla scadenza dei contratti della fase"],
    ], allinea="lll", larghezze=[2.6, 3.2, 3.4])

    # ── 9. ESG ──
    d.cap("esg", "Impatto ESG")
    ef = EF_BENZINA_KG_L if carb == "benzina" else EF_GASOLIO_KG_L
    if co2:
        t_netta = co2["netta_t"]
        rampa5 = [rampa[t] if t < len(rampa) else 1.0 for t in range(5)] if rampa else [0.3, 0.9, 1, 1, 1]
        t_5anni = t_netta * sum(rampa5)
        d.chiave(f"Messaggio chiave. A regime il piano riduce le emissioni della flotta di {num(t_netta, 1)} tCO₂ l'anno "
                 f"(−{num(co2['riduzione_pct'])}% rispetto alla flotta a combustione), circa {num(t_5anni)} tCO₂ nei primi 5 anni "
                 "con la rampa del piano. È un valore prudente: include la benzina residua dei PHEV ed è già ridotto "
                 "dell'incertezza calcolata sui dati.")
        d.sez("Riduzione delle emissioni (Scope 1 e 2)")
        d.tab("Emissioni annue a regime: flotta a combustione e piano", ["Voce", "Quantità annua", "tCO₂/anno"], [
            [f"Flotta a combustione ({carb}) sugli stessi km", f"{num(co2['km'])} km", num(co2["baseline_t"], 1)],
            ["Piano: energia elettrica di ricarica", f"{num(co2['kwh'])} kWh", num(co2["elettrico_t"], 1)],
        ] + ([["Piano: benzina residua dei PHEV", "", num(co2["phev_benzina_t"], 1)]] if co2["phev_benzina_t"] > 0.05 else []) + [
            ["Riduzione lorda", "", num(co2["lorda_t"], 1)],
            [f"Sconto per incertezza (−{num(co2['sconto_pct'], 1)}%)", "", "− " + num(co2["lorda_t"] - t_netta, 1)],
            ["Riduzione netta dichiarabile", "", num(t_netta, 1)],
        ], allinea="lrr", larghezze=[4.6, 2.4, 1.8], totale=True)
        d.p(f"Stessi km, litri e kWh del business case. Fattori: {carb} {num(ef, 3)} kgCO₂/l e benzina "
            f"{num(EF_BENZINA_KG_L, 3)} kgCO₂/l (parametri standard nazionali MASE, media 2022–2024); mix elettrico "
            "ISPRA 2023 per i consumi elettrici (234,7 gCO₂/kWh), metodo location-based. Lo sconto per incertezza "
            "propaga l'incertezza di km, consumi, kWh e fattori (IPCC 2006, Approach 1) e la toglie dalla riduzione, "
            "così il numero dichiarato è prudente. Lo Scope 1 si riduce per il carburante evitato; "
            "l'energia di ricarica è un'emissione indiretta (Scope 2), che le garanzie di origine o il fotovoltaico "
            "in sede possono azzerare.")
        d.p("Metodologia allineata alla ISO 14064-2, verificabile da terza parte. Questa è una stima ex-ante: "
            "dopo l'avvio, la stessa metodologia si applica ai kWh misurati dalle colonnine e ai km reali.")
    else:
        t_prima = litri * ef / 1000.0
        t_dopo = kwh_anno * EF_RETE_KG_KWH / 1000.0
        t_netta = t_prima - t_dopo
        d.chiave(f"Messaggio chiave. Il piano riduce le emissioni del perimetro convertito di circa {num(t_netta)} tCO₂ l'anno.")
        d.sez("Riduzione delle emissioni (Scope 1 e 2)")
        d.tab("Emissioni del perimetro convertito", ["Voce", "Quantità annua", "Fattore", "tCO₂/anno"], [
            [f"Carburante evitato ({carb})", f"{num(litri)} l", f"{num(ef, 2)} kgCO₂/l", num(t_prima, 1)],
            ["Energia elettrica di ricarica", f"{num(kwh_anno)} kWh", f"{num(EF_RETE_KG_KWH, 4)} kgCO₂/kWh", num(t_dopo, 1)],
            ["Riduzione netta", "", "", num(t_netta, 1)],
        ], allinea="lrrr", larghezze=[3.4, 2, 2, 1.6], totale=True)
        d.p("Metodologia allineata alla ISO 14064-2, verificabile da terza parte.")

    # ── 10. Robustezza ──
    d.cap("robust", "Prove di Robustezza")
    d.chiave("Messaggio chiave. Il piano è stato messo alla prova su potenza, presenza, percorrenze, guasti e variabili "
             "economiche: le tabelle mostrano dove il risultato tiene e dove serve un margine.")
    d.sez("Sensibilità economica")
    varianti = [("Caso base", 1.0, 1.0), ("Risparmio −20%", 1.0, 0.8), ("Risparmio −10%", 1.0, 0.9),
                ("Risparmio +10%", 1.0, 1.1), ("CAPEX +25%", 1.25, 1.0), ("CAPEX −25%", 0.75, 1.0),
                ("CAPEX +25% e risparmio −20%", 1.25, 0.8)]
    righe = []
    for lab, kc, kr in varianti:
        v = _variante_bc(bc, capex, rete, risparmio, tasso, kc, kr)
        righe.append([lab, eur(capex * kc), eur(risparmio * kr), rientro if (kc, kr) == (1.0, 1.0) else
                      rientro_txt(v["payback_mesi"], v["payback_esteso_mesi"]), eur(v["van_eur"])])
    d.tab("Rientro e VAN a 5 anni al variare di risparmio e CAPEX", ["Prova", "CAPEX", "Risparmio a regime", "Rientro", "VAN a 5 anni"],
          righe, larghezze=[3.2, 1.5, 1.7, 1.4, 1.5])
    if grafici:
        d.img(grafici.sensibilita([r[0] for r in righe], [_variante_bc(bc, capex, rete, risparmio, tasso, kc, kr)["van_eur"]
                                                          for _, kc, kr in varianti]),
              "VAN a 5 anni nelle prove di sensibilità", larghezza=0.8)
    mixs = [s for s in sedi if (s.get("mix_ac_dc") or {}).get("candidati")]
    if mixs:
        d.sez("Colonnine AC o DC: il confronto dei costi")
        m0 = mixs[0]["mix_ac_dc"]
        d.p("Per ogni sede con auto elettriche Y35 confronta tre soluzioni: solo colonnine AC, una DC e due DC (delle "
            "taglie più piccole), ogni volta con le AC ridotte al minimo che serve la flotta. Tutte devono superare la stessa "
            "verifica settimanale. Vince quella che costa meno in 5 anni, contando colonnine, linea e manutenzione, l'energia che la "
            "sede non riesce a dare (caricata su strada al prezzo pubblico) e il tempo di lavoro perso a ogni sosta, che serve "
            "solo a giustificare una DC e non entra nel risparmio, nel rientro né nel VAN del piano: "
            "30 minuti (20 di ricarica, test ADAC, più 10 di deviazione) a "
            + (f"{eur(m0['costo_orario_eur'])} l'ora, costo del cliente." if m0.get("costo_orario_del_cliente") else
               f"{eur(m0['costo_orario_eur'])} l'ora, punto medio scelto da Y35 dell'intervallo 35-51 € l'ora (si sostituisce "
               "con il costo del cliente)."))
        righe = []
        for s in mixs:
            m = s["mix_ac_dc"]
            per = m.get("per_numero_dc") or {"0": m.get("migliore_solo_ac"), "1": m.get("migliore_con_dc"), "2": None}
            riga = [s["nome"]]
            for n in ("0", "1", "2"):
                x = per.get(n)
                riga += ([_cfg_txt(x["configurazione"]) + ("" if x["servizio_ok"] else " (non serve la flotta)"),
                          eur(x["totale_5_anni_eur"])] if x else ["–", "–"])
            riga.append(_cfg_txt(m["scelta"]))
            righe.append(riga)
        d.p("Ogni soluzione confrontata passa dalla stessa simulazione delle settimane tipo, con il bilanciamento dinamico "
            "della potenza della sede: il numero di AC e di DC segue l'energia che si riesce davvero a dare nel tempo di sosta "
            "delle auto, non un rapporto fisso di auto per punto.")
        d.tab("Energia richiesta e potenza disponibile per sede",
              ["Sede", "Energia richiesta in sede (kWh/giorno)", "Potenza della sede (kW)", "Ore di sosta",
               "Energia erogabile nella sosta (kWh/giorno)"],
              [[s["nome"], num(s["mix_ac_dc"]["domanda_sede_kwh_giorno"]), num(s["mix_ac_dc"]["p_rete_kw"]),
                num(s["mix_ac_dc"]["ore_finestra"], 1), num(s["mix_ac_dc"]["erogabile_finestra_kwh"])] for s in mixs],
              larghezze=[2.4, 2.2, 1.6, 1.3, 2.2])
        d.tab("Migliore soluzione con 0, 1 e 2 DC, costo totale a 5 anni (valore attuale, senza IVA)",
              ["Sede", "Solo AC", "Costo 5 anni", "1 DC", "Costo 5 anni", "2 DC", "Costo 5 anni", "Scelta"], righe,
              larghezze=[1.8, 1.4, 1.3, 1.6, 1.3, 1.6, 1.3, 1.6])
        cambia = [s["nome"] for s in mixs if len(set(s["mix_ac_dc"]["vince_per_costo_orario"].values())) > 1]
        if not m0.get("costo_orario_del_cliente"):
            d.p("Con il costo orario a 35 o a 51 € l'ora " + (
                "la scelta cambia per " + ", ".join(cambia) + ": va decisa con il costo orario del cliente." if cambia else
                "la scelta non cambia in nessuna sede."))
        perde = [s for s in mixs if s["mix_ac_dc"]["vince"] != "con DC" and s["mix_ac_dc"].get("soste_anno_per_cambiare_esito")]
        if perde:
            d.p("Perché la DC convenga dovrebbe evitare ogni anno, rispetto alle sole AC, almeno queste soste su strada in più: "
                + "; ".join(f"{s['nome']}: {num(s['mix_ac_dc']['soste_anno_per_cambiare_esito'])}" for s in perde)
                + f" (una sosta vale {eur2(m0['valore_sosta_eur'])} tra energia e tempo). Succede con soste in sede brevi o con "
                "più giri al giorno, quando le AC non fanno in tempo a caricare.")
        mancanti = [s["nome"] for s in mixs if any(x["giorni_lunghi_senza_dato"] for x in s["mix_ac_dc"]["candidati"])]
        if mancanti:
            d.p("Nei giorni oltre 250 km (25 l'anno per auto quando la media supera circa 91 km al giorno, stima Y35 su dati "
                "Öko-Institut 2025) una DC in sede evita una sosta solo a chi riparte dalla sede dopo una sosta breve. Questa "
                "quota non è stata indicata per " + ", ".join(mancanti) + ": quei giorni non sono contati e la scelta va "
                "rivista quando il dato ci sarà.")
    if cfr:
        d.sez("Ibride plug-in o tutte elettriche?")
        r0, r1, r2 = cfr["righe"]
        d.p("Il piano assume che le ibride plug-in si ricarichino ogni giorno e usino prima la batteria: con i km "
            f"di questa flotta fanno così in elettrico {pct(100 * r0['km_elettrici'] / max(1, r0['km_elettrici'] + r0['km_carburante']))} "
            "dei km. Nelle auto aziendali reali la quota è molto più bassa: per questo il confronto mostra anche le ibride "
            f"caricate come la media delle auto aziendali europee ({num(cfr['quota_reale_pct'])}% dei km in elettrico, "
            f"{cfr['fonte_quota']}) e la flotta tutta elettrica, ridimensionata con le stesse regole.")
        rr = cfr["righe"]
        d.tab("Ibride caricate ogni giorno, ibride reali e flotta tutta elettrica (valori senza IVA, stesso calcolo del piano)",
              ["", "Ibride caricate ogni giorno (piano)",
               f"Ibride come le auto aziendali reali ({num(cfr['quota_reale_pct'])}% km elettrici)", "Tutte elettriche"],
              [["Punti di ricarica"] + [r["cfg"] for r in rr],
               ["km in elettrico all'anno"] + [num(r["km_elettrici"]) for r in rr],
               ["km a carburante all'anno"] + [num(r["km_carburante"]) for r in rr],
               ["Risparmio annuo"] + [eur(r["risparmio"]) for r in rr],
               ["Investimento"] + [eur(r["capex"]) for r in rr],
               ["Rientro"] + [r["rientro"] for r in rr],
               ["VAN a 5 anni"] + [eur(r["van5"]) for r in rr],
               ["VAN a 10 anni"] + [eur(r["van10"]) for r in rr],
               ["CO₂ evitata (t/anno)"] + [num(r["co2"], 1) if r["co2"] is not None else "–" for r in rr]],
              larghezze=[3.4, 3.4, 3.4, 3.4])
        d_risp = r2["risparmio"] - r0["risparmio"]
        q_txt = (f"scende a {eur(r1['risparmio'])} l'anno" if r1["risparmio"] >= 0
                 else f"diventa una perdita di {eur(-r1['risparmio'])} l'anno")
        d.p(f"Da cosa dipende la differenza: con le ibride caricate ogni giorno restano a carburante solo "
            f"{num(r0['km_carburante'])} km l'anno, quindi passare tutto all'elettrico aggiunge "
            f"{eur(d_risp)} l'anno di risparmio, a fronte di {num(r2['punti'] - r0['punti'])} punti di ricarica e "
            f"{eur(r2['capex'] - r0['capex'])} di investimento in più. Se invece le ibride si caricano come nella media "
            f"aziendale, il risparmio del piano {q_txt} e la flotta tutta elettrica rende "
            f"{eur(r2['risparmio'] - r1['risparmio'])} l'anno in più. Per questo la prima cosa da misurare, con i dati "
            "delle colonnine, è quanto si caricano davvero le ibride.")

        def _sede(n):
            return "la " + n[0].lower() + n[1:] if n.lower().startswith("sede") else f"la sede {n}"
        if cfr["non_servite"]:
            d.p("Attenzione: con la flotta tutta elettrica " + "; ".join(
                f"{_sede(x['nome'])} non supera la verifica settimanale con {num(x['p_rete_kw'])} kW"
                + (f" (fino a {x['veicoli_max']} auto non caricat{'a' if x['veicoli_max'] == 1 else 'e'} in un giorno)"
                   if x["veicoli_max"] else "")
                for x in cfr["non_servite"]) + ". Il risparmio di quelle auto non è garantito senza più potenza o una "
                "finestra di ricarica più lunga, e il costo dell'aumento di potenza non è incluso.")
        d.p("Non sono inclusi: la differenza di canone o di prezzo tra auto elettriche e ibride, la manutenzione e "
            "l'eventuale aumento della potenza contrattuale. Il confronto riguarda colonnine, linea, energia e carburante. "
            "I canoni sono nella verifica qui sotto.")
        sc = cfr.get("soglie_canone")
        if sc and sc.get("oggi"):
            _verifica_canoni(d, cfr, bool(canoni))
    if canoni:
        _sezione_canoni(d, canoni, cfr, multi)
    fx = next((s.get("fascia_elettrica_plugin") for s in sedi if s.get("fascia_elettrica_plugin")), None)
    if fx and fx.get("righe"):
        d.sez("Elettrica o plug-in: secondo i km")
        d.tab("Costo di carburante ed energia di un'auto per un anno, secondo i km del giorno in sede (senza IVA, "
              "IVA non detraibile compresa)",
              ["Km/giorno in sede", "Km/anno", "Auto di oggi", "Plug-in", "di cui km in elettrico", "Elettrica",
               "Elettrica risparmia sulla plug-in"],
              [[num(r["km_giorno"]), num(r["km_anno"]), eur(r["oggi_eur_anno"]), eur(r["plugin_eur_anno"]),
                pct(r["quota_elettrica_plugin_pct"]), eur(r["elettrica_eur_anno"]), eur(r["elettrica_meno_plugin_eur_anno"])]
               for r in fx["righe"]], allinea="rrrrrrr")
        so = fx.get("km_giorno_soglia_per_canone_eur_mese") or {}
        frasi = [f"oltre circa {num(v)} km al giorno se il canone dell'elettrica costa {k} €/mese in più"
                 for k, v in so.items() if v]
        d.p(f"La plug-in ha {num(fx['autonomia_plugin_km'])} km di batteria: finché i km restano sotto, le due auto costano "
            "quasi uguale; sopra, la plug-in va a carburante e l'elettrica risparmia di più ogni km. "
            + (("Sull'energia l'elettrica ripaga la differenza di canone " + " e ".join(frasi) + ". ") if frasi else "")
            + "Oltre 250 km in un giorno l'elettrica ricarica alla colonnina veloce e il vantaggio cala. Tabella con "
              f"l'uso dell'auto della sede ({USO_AUTO_ETICHETTE.get(fx.get('uso_auto'), fx.get('uso_auto'))}); "
              "il canone delle auto non è incluso.")
    righe, nota = _righe_prezzo_energia(bc, capex, rete, risparmio, tasso, rientro, econ, profilo, sedi)
    if righe:
        d.sez("Sensibilità al prezzo dell'energia in azienda")
        d.tab("Rientro e VAN a 5 anni al variare del prezzo dell'energia caricata in sede (senza IVA)",
              ["Prova", "Prezzo", "Risparmio a regime", "Rientro", "VAN a 5 anni"], righe, larghezze=[3.2, 1.5, 1.7, 1.4, 1.5])
        d.p(nota + " Cambia solo il costo dei kWh caricati in sede; casa e ricarica pubblica restano come nel piano.")
    scen = g.get("scenari") or {}
    if all(k in scen for k in ("prudente", "base", "ottimo")):
        d.sez("Scenari prudente, base e ottimo")
        righe = []
        c_base = float(scen["base"].get("co2_netta_t_anno") or 0)
        for k, lab in (("prudente", "Prudente"), ("base", "Base (piano)"), ("ottimo", "Ottimo")):
            x = scen[k]
            r_s = float(x.get("risparmio_a_regime_eur") or 0)
            v = _variante_bc(bc, capex, rete, risparmio, tasso, k_risp=r_s / risparmio) if risparmio else {}
            pb_s = x.get("payback_mesi")
            righe.append([lab, f"{num(x.get('autonomia_phev_km'))} km" if x.get("autonomia_phev_km") is not None else "–",
                          eur(r_s), rientro if k == "base" else rientro_txt(pb_s, pb_s if pb_s is not None else v.get("payback_esteso_mesi")),
                          eur(x.get("van_eur")),
                          num(co2["netta_t"] * float(x.get("co2_netta_t_anno") or 0) / c_base, 1) if co2 and c_base > 0
                          else (num(x.get("co2_netta_t_anno"), 1) if x.get("co2_netta_t_anno") is not None else "–")])
        d.tab("Risultato se le ibride plug-in fanno più o meno km in elettrico (stesse colonnine e stesso CAPEX)",
              ["Scenario", "Km in elettrico al giorno (PHEV)", "Risparmio a regime", "Rientro", "VAN a 5 anni", "tCO₂ evitate/anno"],
              righe, allinea="lrrrrr", larghezze=[2, 1.9, 1.6, 1.3, 1.5, 1.4])
        d.p("Le colonnine e il CAPEX sono dimensionati sullo scenario base e restano uguali; cambiano il risparmio e la CO₂, "
            "perché cambiano i km che le ibride fanno a batteria. I risultati valgono se le ibride vengono ricaricate ogni "
            "giorno: è la prima cosa da misurare con i dati delle colonnine nei primi mesi.")
    d.sez("Prove tecniche")
    righe = []
    for s in fis:
        for sc in (s.get("verifica_settimanale") or {}).get("scenari") or []:
            if sc["scenario"] != "Base":
                righe.append([s["nome"], sc["scenario"], pct(sc.get("copertura_media_pct"), 1),
                              "sì" if sc.get("c5_robustezza_ok") else "no"])
    if righe:
        d.tab("Copertura negli scenari di stress tecnico", ["Sede", "Scenario", "Copertura media", "Superato"], righe, allinea="llrc")
    if stress and not stress.get("punti_ac_in_piu"):
        d.sez("Stress test della ricarica domestica")
        d.p(f"Se il {pct(stress.get('quota_wallbox_non_usata_pct'))} di chi ha la wallbox a casa ricaricasse comunque in sede, "
            f"la configurazione raccomandata reggerebbe: servizio al {pct(stress.get('servizio_min_pct'), 1)} senza punti in più. "
            "La ricarica a casa resta un plus, non una condizione del piano.")
    elif stress:
        d.sez("Stress test della ricarica domestica")
        d.p(f"Se il {pct(stress.get('quota_wallbox_non_usata_pct'))} di chi ha la wallbox a casa ricaricasse comunque in sede, "
            f"con la configurazione raccomandata il servizio scenderebbe fino al {pct(stress.get('servizio_min_pct'), 1)}. "
            f"Per coprire anche questo caso servirebbero {stress.get('punti_ac_in_piu')} punti AC in più "
            f"({stress.get('punti_ac_necessari')} in totale): conviene predisporre dorsale e quadro per questa eventualità "
            "e installare i punti solo se i KPI di utilizzo lo richiedono.")

    # ── 11. TCO ──
    if tco:
        d.cap("tco", "Confronto tra Powertrain")
        d.p("Costo mensile per veicolo (canone, energia o carburante) con le percorrenze medie della flotta.")
        d.tab("TCO mensile per modello", ["Modello", "Endotermico", "PHEV", "BEV", "Indicazione"],
              [[t.get("modello"), eur(t.get("ice_mese_eur")), eur(t.get("phev_mese_eur")), eur(t.get("bev_mese_eur")),
                t.get("raccomandazione") or ""] for t in tco], allinea="lrrrl", larghezze=[2.2, 1.3, 1.3, 1.3, 3])

    # ── 12. Conclusioni ──
    d.cap("concl", "Conclusioni e Raccomandazioni")
    d.chiave("Messaggio chiave. Si può partire subito con la parte comune a tutti gli scenari; le scelte che dipendono "
             "dai dati da confermare si prendono ai gate successivi.")
    d.sez("Cosa dicono i dati")
    d.elenco([
        f"{n_veicoli} veicoli plug-in a regime" + (f" su {len(fis)} sedi" if multi_sedi else "") +
        f" richiedono {num(e_sede)} kWh al giorno in sede, serviti da {ac} punti AC" + (f" e {dc} DC" if dc else "") + " con DLM.",
        f"L'investimento è di {eur(capex)} ({_elenco(voci_inv)}); il risparmio a regime è di {eur(risparmio)} l'anno.",
        f"Rientro in {rientro}, VAN a 5 anni di {eur(van)} e a {VITA_UTILE_ANNI} anni di {eur(van10)}" +
        (f"; con l'adeguamento della rete ({eur(rete)}) rientro in {mesi_txt(con_rete.get('payback_mesi'))}." if rete and not rete_incl else "."),
        f"Le emissioni della flotta scendono di {num(t_netta, 1)} tCO₂ l'anno a regime (valore prudente, al netto dell'incertezza).",
        "La verifica settimanale è superata in tutte le sedi." if verificate else
        "La verifica settimanale segnala scenari al limite: il vincolo è la potenza o la finestra di sosta (Cap. {cap:robust}).",
    ])
    d.sez("Come procedere")
    d.p("Proponiamo di avviare la Fase 1, comune a tutti gli scenari: sopralluogo, predisposizione di dorsale e quadro "
        "per la potenza a regime e installazione dei primi punti con il sistema di gestione dei carichi. "
        "In parallelo si completano i dati segnati come ipotesi, così da aggiornare il piano al gate successivo.")
    d.sez("Condizioni e prossimi passi")
    d.p("I costi unitari sono parametri standard e vanno sostituiti con preventivi; dorsale, opere civili e adeguamento "
        "di rete sono stimati se non indicati. Dopo la conferma dei dati, Y35 aggiorna il piano per fase e il sistema di "
        "gestione dei carichi.")
    note = (cliente.get("note_team") or "").strip()
    if note:
        d.sez("Note del team Y35")
        for par in [x.strip() for x in note.split("\n") if x.strip()]:
            d.p(par)

    # ── Allegato ──
    veicoli = []
    for s in sedi:
        ex = extra_sedi.get(s["nome"], {})
        for k, m in enumerate(sorted(ex.get("scadenze_nlt_mesi") or []), 1):
            veicoli.append([s["nome"], k, num(m), f"Anno {int(m // 12) + 1}"])
    if not veicoli and profilo.get("scadenze_nlt_mesi"):
        for k, m in enumerate(sorted(float(x) for x in profilo["scadenze_nlt_mesi"]), 1):
            veicoli.append(["Flotta", k, num(m), f"Anno {int(m // 12) + 1}"])
    if veicoli:
        d.h1("Allegato B – Piano di Conversione per Veicolo")
        d.tab("Veicoli del piano in ordine di scadenza del contratto", ["Sede", "N.", "Mesi alla scadenza", "Ondata"],
              veicoli[:400], allinea="lrrl")
    d.h1("Allegato A – Fonti e Riferimenti")
    d.tab("Fonti dei parametri esterni", ["Parametro", "Valore", "Fonte"], [
        ["Fattore del mix elettrico", "234,7 gCO₂/kWh (2023)", "ISPRA, Rapporti 413/2025, Tab. 1.3"],
        ["Fattore del gasolio", "2,63 kgCO₂/l", "MASE, parametri standard nazionali 2022–2024"],
        ["Fattore della benzina", "2,348 kgCO₂/l", "MASE, parametri standard nazionali 2022–2024"],
        ["Fasce orarie F1/F2/F3", "Calendario ARERA", "ARERA"],
        ["Requisiti di ricarica negli edifici", "Allegato 1, Tab. 4 e 5", "DM 28 ottobre 2025"],
        ["Impianti di ricarica", "Sezione 722", "CEI 64-8; DM 37/2008"],
        ["Metodologia di quantificazione CO₂", "Allineata alla ISO 14064-2", "Y35"],
        ["Canone medio NLT autovetture", "€ 588,41/mese IVA esclusa (4° trim. 2025)", "Osservatorio Canoni Noleggio Dataforce"],
        ["Rimborso della ricarica domestica", "Risposte 421/2023 e 237/2025", "Agenzia delle Entrate, interpelli"],
        ["Cavidotti e linee interrate", "Riempimento dei tubi, posa", "CEI 11-17; CEI-UNEL 35026"],
    ], allinea="lll", larghezze=[3, 2.6, 3.6])
    d.p(f"Documento emesso dal team Y35 · Rif. {rif} · {meta['data']}" +
        (f" · Emesso da {meta['emesso_da']}" if meta["emesso_da"] else "") + ".")
    d.risolvi_riferimenti()
    # controllo di coerenza: se due parti del report si contraddicono, il report non esce
    problemi = report_coerenza.controlla(analisi, approf.get("casa"), per_sede, aff, co2)
    if problemi and not cliente.get("_salta_controllo_coerenza"):
        raise report_coerenza.ReportIncoerente(problemi)
    d.meta["controllo_coerenza"] = problemi or "superato"
    return d

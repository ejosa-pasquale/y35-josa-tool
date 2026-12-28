"""
josa_core.modelli_auto.flotta — elenco flotta del cliente -> dati reali di ogni modello.

Il cliente carica l'elenco delle auto (Excel, CSV o testo incollato). Ogni riga viene
abbinata a un modello del catalogo (catalogo_it.json) e il calcolo usa, per ogni auto:

- BEV: autonomia reale e consumo reale del modello (EV Database);
- PHEV: autonomia elettrica REALE del modello (misurata, oppure WLTP x 0,80 se si conosce
  solo il dato dichiarato). Ogni giorno l'auto percorre prima i km in elettrico, fino
  all'autonomia reale; i km oltre li fa a benzina o a gasolio con il consumo medio
  pubblicato (tabella delle ipotesi Y35), non con il dato del costruttore.

Autonomia WLTP (dichiarata) e autonomia reale restano due campi distinti, ognuno con la
sua fonte. Se il modello non e' nel catalogo si usano i valori standard Y35 e la riga
lo dice. Il motore non cambia: alla sede arrivano solo consumi e autonomie medie della
flotta, pesate sui km di ogni auto.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Optional

_DIR = Path(__file__).resolve().parent

# Valori di riserva se la tabella delle ipotesi Y35 non e' disponibile (stessi numeri).
_RISERVA = {
    "phev_autonomia_elettrica_km": 105.0,      # reale, standard Y35 (Pasquale)
    "phev_autonomia_scenari_km": [80.0, 105.0, 120.0],
    "phev_consumo_benzina_l100km": 7.4,        # OBFCM a batteria scarica
    "phev_consumo_diesel_l100km": 6.5,
    "phev_consumo_kwh_km": 0.17,
    "bev_consumo_kwh_km": 0.18,
    "giorni_lavorativi_anno": 220,
}
_BEV_BATTERIA_STD_KWH = 70.0
SCENARI = ("prudente", "base", "ottimo")


def _ipotesi(voce: str):
    """Valore dalla tabella unica delle ipotesi Y35, se c'e'; altrimenti il valore di riserva."""
    try:
        from josa_core import ipotesi  # type: ignore
        v = ipotesi.valore(voce)
        if v is not None:
            return v
    except Exception:
        pass
    return _RISERVA[voce]


@lru_cache(maxsize=1)
def catalogo() -> dict:
    with open(_DIR / "catalogo_it.json", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- abbinamento ai modelli

_MARCHE_ALIAS = {
    "vw": "volkswagen", "mercedes benz": "mercedes", "mb": "mercedes", "merc": "mercedes",
    "skoda": "skoda", "citroen": "citroen", "lynk co": "lynk", "lynk and co": "lynk",
    "alfa": "alfa romeo",
}


def _norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " ").replace("+", " plus ")
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    s = re.sub(r"\s+", " ", s)
    for k, v in _MARCHE_ALIAS.items():
        s = re.sub(rf"\b{k}\b", v, s)
    return s.replace("mercedes benz", "mercedes")


def _contiene(testo: str, ago: str) -> bool:
    return bool(ago) and f" {ago} " in f" {testo} "


def _alim_da_testo(t: str) -> Optional[str]:
    if re.search(r"\b(phev|plug in|plugin|ibrid[ao] plug|ehybrid|e hybrid|4xe|recharge t|dm i)\b", t):
        return "PHEV"
    if re.search(r"\b(bev|elettric[ao]|full electric|100 elettric)\b", t):
        return "BEV"
    if re.search(r"\b(diesel|gasolio|benzina|ibrid[ao]|hybrid|mhev|hev|metano|gpl|tdi|tsi|dci|hdi|jtd|multijet)\b", t):
        return "ICE"
    return None


def _alim_norm(v) -> Optional[str]:
    t = _norm(v)
    if not t:
        return None
    return _alim_da_testo(t) or ("BEV" if t in ("ev", "e") else None)


@lru_cache(maxsize=512)
def _alias_cache(mid: str) -> tuple:
    m = next(x for x in catalogo()["modelli"] if x["id"] == mid)
    modello = _norm(m["modello"])
    tok = {x for x in modello.split() if len(x) >= 2 or x.isdigit()}
    unito = modello.replace(" ", "")
    mod, ver = [], []
    for a in m.get("alias", []):
        a = _norm(a)
        if set(a.split()) & tok or a.replace(" ", "") == unito or unito in a.replace(" ", ""):
            mod.append(a)       # nome del modello scritto in un altro modo (es. "golf gte", "c300e")
        else:
            ver.append(a)       # solo la versione (es. "long range awd"): da sola non basta
    return tuple(mod), tuple(ver)


def _alias(m: dict) -> tuple[list, list]:
    mod, ver = _alias_cache(m["id"])
    return list(mod), list(ver)


def trova_modello(testo: str, alimentazione: Optional[str] = None, anno: Optional[int] = None):
    """(voce del catalogo | None, punteggio). Il modello deve comparire nel testo (nome o alias);
    marca e versione alzano il punteggio. A parita' vince la generazione piu' recente, salvo
    un anno indicato che la esclude."""
    t = _norm(testo)
    if not t:
        return None, 0
    alim = alimentazione or _alim_da_testo(t)
    migliore, best = None, 0.0
    for m in catalogo()["modelli"]:
        if alim in ("BEV", "PHEV") and m["alimentazione"] != alim:
            continue
        marca, modello, versione = _norm(m["marca"]), _norm(m["modello"]), _norm(m["versione"])
        alias_mod, alias_ver = _alias(m)
        presenti = [n for n in [modello] + alias_mod if _contiene(t, n)]
        if not presenti:
            continue
        con_marca = _contiene(t, marca) or _contiene(t, marca.split()[0])
        if max(len(n) for n in presenti) <= 2 and not con_marca:
            continue    # nomi brevi (es. Polestar "2") solo con la marca
        p = 10.0 + max(len(n) for n in presenti) / 10.0
        p += 1.5 * sum(1 for a in alias_ver if _contiene(t, a))
        if con_marca:
            p += 3
        tok_v = [x for x in versione.split() if x not in ("kwh", "generazione", "fino", "al", "dal", "e")]
        p += sum(1.0 for x in tok_v if _contiene(t, x))
        dal, fino = m.get("dal"), m.get("fino")
        if anno:
            if (dal and anno < dal) or (fino and anno > fino):
                p -= 6
            else:
                p += 2
        else:
            p += (dal or 2000) / 10000.0   # spareggio: la generazione piu' recente
        if p > best:
            migliore, best = m, p
    return migliore, round(best, 2)


# ---------------------------------------------------------------- lettura dell'elenco

_COLONNE = {
    "modello": ("modello", "veicolo", "auto", "marca e modello", "marca modello", "descrizione", "vettura",
                "model", "vehicle", "allestimento", "versione"),
    "marca": ("marca", "brand", "costruttore", "make"),
    "n": ("quantita", "qta", "q ta", "n", "numero", "pezzi", "qty", "n veicoli", "numero veicoli", "nr"),
    "alimentazione": ("alimentazione", "motorizzazione", "tipo", "carburante", "powertrain", "fuel"),
    "km_anno": ("km anno", "km annui", "percorrenza annua", "km anno veicolo", "km year", "km annuali", "percorrenza"),
    "km_giorno": ("km giorno", "km giornalieri", "km al giorno", "km day", "km giornata"),
    "sede": ("sede", "stabilimento", "filiale", "site", "sito", "deposito", "unita locale"),
    "anno": ("anno", "anno immatricolazione", "immatricolazione", "anno modello", "year"),
    "autonomia_reale_km": ("autonomia reale", "autonomia reale km", "autonomia elettrica reale"),
    "gia_in_flotta": ("gia in flotta", "gia in flotta oggi", "gia elettrica", "esistente"),
    "spesa": ("spesa carburante", "spesa carburante oggi", "spesa carburante anno"),
    "litri_mese": ("carburante al mese litri", "litri al mese", "litri mese", "carburante al mese"),
    "spesa_mese": ("spesa carburante al mese", "spesa al mese", "spesa mese"),
    "carburante_oggi": ("carburante oggi", "carburante di oggi", "alimentazione oggi"),
    # offerte di noleggio per la stessa auto: ibrida plug-in o elettrica (euro al mese, IVA esclusa)
    "canone_phev_mese_eur": ("canone plug in", "canone ibrida", "canone ibrida plug in", "canone phev"),
    "canone_bev_mese_eur": ("canone elettrica", "canone elettrico", "canone bev", "canone auto elettrica"),
    # l'auto viene in sede? 1 = ogni giorno, 0,5 = circa meta' dei giorni, 0 = non viene (vuoto = in sede)
    "in_sede": ("in sede", "presenza in sede", "auto in sede", "viene in sede", "gravita in sede",
                "veicolo che gravita abitualmente in sede"),
    # il conducente ha (o avra') la wallbox a casa? si / no (vuoto = quota della sede)
    "wallbox_casa": ("wallbox a casa", "wallbox casa", "ricarica a casa", "ricarica domestica",
                     "ricarica domestica disponibile"),
}


def _colonna(intest: str) -> Optional[str]:
    h = _norm(intest)
    for chiave, sin in _COLONNE.items():
        if h in sin:
            return chiave
    # intestazione piu' lunga (es. "Spesa carburante al mese (€)"): vince il sinonimo piu' lungo
    migliore, lung = None, 0
    for chiave, sin in _COLONNE.items():
        for x in sin:
            if len(x) > 3 and h.startswith(x) and len(x) > lung:
                migliore, lung = chiave, len(x)
    return migliore


def _num(v) -> Optional[float]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", s):
        s = s.replace(".", "")
    s = s.replace(",", ".")
    m = re.search(r"-?\d+(\.\d+)?", s)
    return float(m.group()) if m else None


def _righe_da_tabella(tabella: list[list]) -> list[dict]:
    # intestazione = prima riga con almeno una colonna riconosciuta
    for i, riga in enumerate(tabella[:10]):
        mappa = {j: _colonna(c) for j, c in enumerate(riga) if c not in (None, "")}
        if "modello" in mappa.values():
            break
    else:
        raise ValueError("Non trovo la colonna del modello: serve almeno una colonna 'Modello' (o 'Veicolo').")
    out = []
    for k, riga in enumerate(tabella[i + 1:], start=i + 2):
        r = {}
        for j, chiave in mappa.items():
            if chiave and j < len(riga) and riga[j] not in (None, ""):
                r.setdefault(chiave, riga[j])
        if not r.get("modello"):
            continue
        testo = f"{r.get('marca', '')} {r['modello']}".strip()
        out.append(_riga(testo, r, k))
    return out


def _riga(testo: str, r: dict, n_riga: int) -> dict:
    anno = _num(r.get("anno"))
    if anno and anno > 3000:   # data di immatricolazione Excel o gg/mm/aaaa
        anno = None
    m = re.search(r"(19|20)\d{2}", str(r.get("anno") or ""))
    if m and not anno:
        anno = float(m.group())
    n = _num(r.get("n"))
    return {
        "riga": n_riga, "testo": str(testo).strip(),
        "n": int(n) if n and n > 0 else 1,
        "alimentazione": _alim_norm(r.get("alimentazione")),
        "km_anno": _num(r.get("km_anno")), "km_giorno": _num(r.get("km_giorno")),
        "sede": str(r["sede"]).strip() if r.get("sede") not in (None, "") else None,
        "anno": int(anno) if anno else None,
        "autonomia_reale_km": _num(r.get("autonomia_reale_km")),
        "gia_in_flotta": _norm(r.get("gia_in_flotta")) in ("si", "s", "yes", "x", "1", "true"),
        "spesa": _num(r.get("spesa")),
        "litri_mese": _num(r.get("litri_mese")), "spesa_mese": _num(r.get("spesa_mese")),
        "carburante_oggi": ("benzina" if "benzin" in _norm(r.get("carburante_oggi")) else
                            "gasolio" if r.get("carburante_oggi") not in (None, "") else None),
        "canone_phev_mese_eur": _num(r.get("canone_phev_mese_eur")),
        "canone_bev_mese_eur": _num(r.get("canone_bev_mese_eur")),
        "in_sede": _presenza(r.get("in_sede")),
        "wallbox_casa": _si_no(r.get("wallbox_casa")),
    }


def _presenza(v) -> Optional[float]:
    """Quanto l'auto viene in sede: 1 ogni giorno, 0,5 circa meta' dei giorni, 0 mai; None se non indicato."""
    if v is None or v == "":
        return None
    t = _norm(v)
    if t in ("si", "s", "sempre", "yes", "x", "true", "ogni giorno", "tutti i giorni", "in sede"):
        return 1.0
    if t in ("no", "mai", "never", "false", "fuori sede", "fuori"):
        return 0.0
    if t in ("meta", "a volte", "saltuaria", "saltuariamente", "meta dei giorni", "circa meta dei giorni"):
        return 0.5
    x = _num(v)
    if x is None:
        return None
    if x > 1.0:          # percentuale (es. 50)
        x /= 100.0
    return max(0.0, min(1.0, x))


def _si_no(v) -> Optional[bool]:
    """Si' / no; None se non indicato o da verificare."""
    t = _norm(v)
    if t in ("si", "s", "yes", "x", "1", "true", "presente", "disponibile"):
        return True
    if t in ("no", "n", "0", "false", "assente", "non disponibile"):
        return False
    return None


def _righe_da_testo(testo: str) -> list[dict]:
    """Testo incollato: una riga per modello, es. '3x Tesla Model Y', 'BMW 330e 2', '5 Golf eHybrid'."""
    out = []
    for k, linea in enumerate(str(testo).splitlines(), start=1):
        s = linea.strip(" -*•\t;,")
        if not s:
            continue
        n = 1
        m = re.match(r"^(\d+)\s*(x|×|pz|auto|veicoli)?\s+(.*)$", s, re.I)
        if m:
            n, s = int(m.group(1)), m.group(3)
        else:
            m = re.match(r"^(.*?)\s*(x|×)\s*(\d+)$", s, re.I) or re.match(r"^(.*\D)\s+(\d{1,3})\s*(pz|auto|veicoli)?$", s, re.I)
            if m and m.group(1).strip():
                g = [x for x in m.groups() if x and x.isdigit()]
                n, s = int(g[-1]), m.group(1)
        out.append(_riga(s, {"n": n}, k))
    return out


def leggi_elenco(contenuto, nome_file: str = "") -> list[dict]:
    """Righe dell'elenco flotta da un file Excel (.xlsx), CSV o da testo incollato.
    Le targhe e gli altri campi non usati non vengono letti ne' conservati."""
    nome = (nome_file or "").lower()
    if isinstance(contenuto, (bytes, bytearray)) and (nome.endswith((".xlsx", ".xlsm")) or contenuto[:2] == b"PK"):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(contenuto), read_only=True, data_only=True)
        righe = []
        for ws in wb.worksheets:
            tab = [list(r) for r in ws.iter_rows(values_only=True)]
            try:
                righe = _righe_da_tabella(tab)
            except ValueError:
                continue
            if righe:
                break
        if not righe:
            raise ValueError("Nel file Excel non trovo un foglio con la colonna 'Modello'.")
        return righe
    if isinstance(contenuto, (bytes, bytearray)):
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                contenuto = contenuto.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    testo = str(contenuto or "")
    prima = testo.strip().splitlines()[0] if testo.strip() else ""
    if any(sep in prima for sep in (";", ",", "\t")) and _colonna_in(prima):
        sep = max((";", ",", "\t"), key=prima.count)
        tab = list(csv.reader(io.StringIO(testo), delimiter=sep))
        return _righe_da_tabella(tab)
    return _righe_da_testo(testo)


def _colonna_in(linea: str) -> bool:
    return any(_colonna(c) == "modello" for c in re.split(r"[;,\t]", linea))


# ---------------------------------------------------------------- valutazione

def _fattore_scenario(scenario: str) -> float:
    sc = _ipotesi("phev_autonomia_scenari_km")
    base = float(_ipotesi("phev_autonomia_elettrica_km"))
    if isinstance(sc, dict):
        return float(sc.get(scenario, base)) / base
    s = [float(x) for x in sc]
    return {"prudente": min(s) / base, "ottimo": max(s) / base}.get(scenario, 1.0)


def dati_modello(m: Optional[dict], alimentazione: Optional[str]) -> dict:
    """Dati da usare per un'auto: dal catalogo, oppure standard Y35 se il modello non c'e'."""
    alim = (m or {}).get("alimentazione") or alimentazione
    fonti = catalogo()["fonti"]
    if m and alim == "BEV":
        perdite = catalogo()["perdite_ricarica_ac"]["valore"]
        return {"alimentazione": "BEV",
                # EV Database misura alla batteria: al contatore si aggiungono le perdite di ricarica AC
                "consumo_kwh_km": round(m["consumo_reale_kwh_100km"] / 100.0 / (1.0 - perdite), 4),
                "consumo_batteria_kwh_km": m["consumo_reale_kwh_100km"] / 100.0,
                "autonomia_reale_km": m["autonomia_reale_km"], "autonomia_wltp_km": m.get("autonomia_wltp_km"),
                "batteria_utile_kwh": m.get("batteria_utile_kwh"),
                "fonte": fonti[m["fonte_reale"]]["nome"], "origine": "catalogo"}
    if m and alim == "PHEV":
        fattore = catalogo()["fattore_reale_su_wltp_phev"]["valore"]
        if m.get("autonomia_reale_km"):
            reale, origine = float(m["autonomia_reale_km"]), "misurata"
            fonte = fonti[m["fonte_reale"]]["nome"]
        else:
            reale, origine = round(m["autonomia_wltp_km"] * fattore), "WLTP x %.2f" % fattore
            fonte = fonti[m["fonte_wltp"]]["nome"]
        carb = m.get("carburante") or "benzina"
        return {"alimentazione": "PHEV", "carburante": carb,
                "consumo_kwh_km": (m.get("consumo_reale_kwh_100km") or _ipotesi("phev_consumo_kwh_km") * 100) / 100.0,
                "autonomia_reale_km": reale, "autonomia_wltp_km": m.get("autonomia_wltp_km"),
                "consumo_l100km": float(_ipotesi(f"phev_consumo_{carb}_l100km")),
                "fonte": fonte, "origine": origine}
    if alim == "PHEV":
        return {"alimentazione": "PHEV", "carburante": "benzina",
                "consumo_kwh_km": float(_ipotesi("phev_consumo_kwh_km")),
                "autonomia_reale_km": float(_ipotesi("phev_autonomia_elettrica_km")), "autonomia_wltp_km": None,
                "consumo_l100km": float(_ipotesi("phev_consumo_benzina_l100km")),
                "fonte": "Standard Y35 (modello non in catalogo)", "origine": "standard"}
    if alim == "BEV":
        return {"alimentazione": "BEV", "consumo_kwh_km": float(_ipotesi("bev_consumo_kwh_km")),
                "autonomia_reale_km": None, "autonomia_wltp_km": None, "batteria_utile_kwh": None,
                "fonte": "Standard Y35 (modello non in catalogo)", "origine": "standard"}
    return {"alimentazione": None, "origine": "non riconosciuto"}


def _valuta_riga(r: dict, km_giorno_default: Optional[float], giorni: float, fattore: float) -> dict:
    m, punteggio = trova_modello(r["testo"], r.get("alimentazione") if r.get("alimentazione") in ("BEV", "PHEV") else None,
                                 r.get("anno"))
    alim_dich = r.get("alimentazione")
    if not alim_dich and not m:
        alim_dich = _alim_da_testo(_norm(r["testo"]))
    if alim_dich == "ICE" and not m:
        return {**r, "modello": None, "alimentazione": "ICE", "origine": "termica",
                "nota": "Auto termica: non entra nel dimensionamento delle colonnine"}
    d = dati_modello(m, alim_dich)
    out = {**r, "modello": (f"{m['marca']} {m['modello']} {m['versione']}".strip() if m else None),
           "id_modello": m["id"] if m else None, **d}
    if not d.get("alimentazione"):
        out["nota"] = "Modello non riconosciuto: indica se e' elettrica (BEV) o ibrida plug-in (PHEV), altrimenti la riga resta fuori"
        return out
    if r.get("autonomia_reale_km"):
        out["autonomia_reale_km"], out["origine"] = float(r["autonomia_reale_km"]), "indicata dal cliente"
    if isinstance(km_giorno_default, dict):
        km_giorno_default = km_giorno_default.get(d["alimentazione"]) or km_giorno_default.get("tutti")
    km = r.get("km_giorno") or (r["km_anno"] / giorni if r.get("km_anno") else None) or km_giorno_default
    out["km_giorno"] = round(km, 1) if km else None
    out["km_indicato"] = bool(r.get("km_giorno") or r.get("km_anno"))      # km propri dell'auto, non la media
    if d["alimentazione"] == "PHEV":
        aut = out["autonomia_reale_km"] * fattore
        out["autonomia_scenario_km"] = round(aut, 1)
        if km:
            km_el = min(km, aut)
            out.update(km_elettrici_giorno=round(km_el, 1), km_carburante_giorno=round(km - km_el, 1),
                       quota_elettrica_pct=round(100 * km_el / km, 1),
                       kwh_giorno=round(km_el * out["consumo_kwh_km"], 2),
                       litri_giorno=round((km - km_el) * out["consumo_l100km"] / 100.0, 2))
    elif km:
        out.update(km_elettrici_giorno=round(km, 1), km_carburante_giorno=0.0, quota_elettrica_pct=100.0,
                   kwh_giorno=round(km * out["consumo_kwh_km"], 2), litri_giorno=0.0)
        if out.get("autonomia_reale_km") and km > out["autonomia_reale_km"]:
            out["nota"] = "I km del giorno superano l'autonomia reale: serve una ricarica durante il giorno"
    if d["origine"] == "standard":
        out["nota"] = "Modello non in catalogo: valori standard Y35"
    return out


def _aggrega(righe: list[dict]) -> dict:
    """Medie della flotta pesate su numero di auto e km: i campi che la sede passa al motore."""
    tot = {"n_phev": 0, "n_bev": 0, "n_termiche": 0, "n_escluse": 0}
    acc = {"BEV": {"km": 0.0, "kwh": 0.0, "n_km": 0, "batt": 0.0, "n_batt": 0, "cons_n": 0.0},
           "PHEV": {"km": 0.0, "km_el": 0.0, "kwh": 0.0, "litri": 0.0, "n_km": 0, "cons_n": 0.0,
                    "l100_n": 0.0, "aut_n": 0.0, "n_diesel": 0}}
    for r in righe:
        a, n = r.get("alimentazione"), r["n"]
        if a == "ICE":
            tot["n_termiche"] += n
            continue
        if a not in ("BEV", "PHEV"):
            tot["n_escluse"] += n
            continue
        tot["n_" + a.lower()] += n
        g = acc[a]
        g["cons_n"] += n * r["consumo_kwh_km"]
        if a == "BEV" and r.get("batteria_utile_kwh"):
            g["batt"] += n * r["batteria_utile_kwh"]
            g["n_batt"] += n
        if a == "PHEV":
            g["n_diesel"] += n if r.get("carburante") == "diesel" else 0
            g["l100_n"] += n * r["consumo_l100km"]
            g["aut_n"] += n * r["autonomia_scenario_km"]
        if r.get("km_giorno"):
            g["n_km"] += n
            g["km"] += n * r["km_giorno"]
            g["kwh"] += n * r["kwh_giorno"]
            if a == "PHEV":
                g["km_el"] += n * r["km_elettrici_giorno"]
                g["litri"] += n * r["litri_giorno"]
    campi = {}
    b, p = acc["BEV"], acc["PHEV"]
    if tot["n_bev"]:
        campi["consumo_kwh_km_bev"] = round(b["kwh"] / b["km"], 4) if b["km"] else round(b["cons_n"] / tot["n_bev"], 4)
        if b["n_batt"]:
            campi["batteria_kwh_bev"] = round(b["batt"] / b["n_batt"], 1)
        if b["n_km"] == tot["n_bev"]:
            campi["km_giornalieri_bev"] = round(b["km"] / tot["n_bev"], 1)
    if tot["n_phev"]:
        # prezzo del carburante: quello della maggioranza dei PHEV (il consumo resta pesato sui km)
        campi["alimentazione_phev"] = "diesel" if p["n_diesel"] * 2 > tot["n_phev"] else "benzina"
        if p["km"] and p["n_km"] == tot["n_phev"]:
            km_medio = p["km"] / tot["n_phev"]
            # autonomia equivalente: con min(1, autonomia/km medio) da' gli stessi km elettrici delle singole auto
            campi["autonomia_elettrica_km_phev"] = round(p["km_el"] / tot["n_phev"], 1)
            campi["km_giornalieri_phev"] = round(km_medio, 1)
            campi["consumo_kwh_km_phev"] = round(p["kwh"] / p["km_el"], 4) if p["km_el"] else round(p["cons_n"] / tot["n_phev"], 4)
            km_term = p["km"] - p["km_el"]
            campi["consumo_carburante_phev_l100km"] = round(100 * p["litri"] / km_term, 2) if km_term > 0 \
                else round(p["l100_n"] / tot["n_phev"], 2)
            campi["quota_elettrica_phev_pct"] = round(100 * p["km_el"] / p["km"], 1)
        else:
            campi["autonomia_elettrica_km_phev"] = round(p["aut_n"] / tot["n_phev"], 1)
            campi["consumo_kwh_km_phev"] = round(p["cons_n"] / tot["n_phev"], 4)
            campi["consumo_carburante_phev_l100km"] = round(p["l100_n"] / tot["n_phev"], 2)
    n_el = tot["n_phev"] + tot["n_bev"]
    km_tutti = b["km"] + p["km"]
    if n_el and b["n_km"] + p["n_km"] == n_el:
        campi["km_giornalieri"] = round(km_tutti / n_el, 1)
    return {**tot, "campi_sede": campi,
            "kwh_giorno": round(b["kwh"] + p["kwh"], 1) if km_tutti else None,
            "litri_giorno_phev": round(p["litri"], 1) if p["km"] else None}


def valuta_flotta(righe: list[dict], km_giorno_default: Optional[float] = None,
                  giorni_anno: Optional[float] = None, scenario: str = "base") -> dict:
    """Abbina ogni riga al suo modello e calcola, per sede, i valori medi della flotta.
    scenario: prudente/base/ottimo sposta l'autonomia reale dei PHEV come i test sui 105 km
    (80/105/120 km nella tabella delle ipotesi)."""
    giorni = float(giorni_anno or _ipotesi("giorni_lavorativi_anno"))
    fattore = _fattore_scenario(scenario)
    valutate = [_valuta_riga(r, km_giorno_default, giorni, fattore) for r in righe]
    sedi = {}
    for r in valutate:
        sedi.setdefault(r.get("sede") or "", []).append(r)
    per_sede = []
    for nome, rr in sedi.items():
        per_sede.append({"nome": nome or None, **_aggrega(rr)})
    riconosciute = sum(r["n"] for r in valutate if r.get("origine") not in ("standard", "non riconosciuto"))
    return {
        "scenario": scenario, "righe": valutate, "sedi": per_sede, "totale": _aggrega(valutate),
        "auto_totali": sum(r["n"] for r in valutate), "auto_riconosciute": riconosciute,
        "catalogo_versione": catalogo()["versione"],
        "regola_phev": ("Ogni giorno prima i km con la batteria, fino all'autonomia reale del modello; "
                        "i km oltre a benzina o gasolio con il consumo medio pubblicato."),
    }


def applica_flotta_sede(sede: dict, km_giorno_default: Optional[float] = None,
                        giorni_anno: Optional[float] = None) -> tuple[dict, Optional[dict]]:
    """Se il profilo ha l'elenco flotta ('flotta_modelli'), la sede usa consumi e autonomie dei
    modelli reali al posto delle medie; i km e i conteggi indicati dall'utente restano.
    Ritorna (sede aggiornata, valutazione della flotta della sede | None)."""
    righe = sede.get("flotta_modelli")
    if not isinstance(righe, list) or not righe:
        return sede, None
    righe = [r for r in righe if isinstance(r, dict) and r.get("testo")]
    nome = _norm(sede.get("nome"))
    con_sede = [r for r in righe if r.get("sede")]
    proprie = [r for r in con_sede if _norm(r["sede"]) == nome]
    if proprie:
        righe, conta = proprie, True
    elif not con_sede or len({_norm(r["sede"]) for r in con_sede}) == 1:
        # elenco senza sedi (o una sola): vale per la sede; i conteggi solo se e' l'unica sede
        conta = bool(sede.get("_unica_sede", True))
    else:
        conta = False
    km_def = km_giorno_default or _num(sede.get("km_giornalieri"))
    if not km_def and _num(sede.get("km_anno")):
        km_def = _num(sede.get("km_anno")) / float(giorni_anno or _ipotesi("giorni_lavorativi_anno"))
    km_def = {"tutti": km_def, "BEV": _num(sede.get("km_giornalieri_bev")), "PHEV": _num(sede.get("km_giornalieri_phev"))}
    val = valuta_flotta([{**r, "sede": None} for r in righe], km_def, giorni_anno)
    agg = val["sedi"][0]
    nuova = dict(sede)
    # consumi: per un gruppo di soli modelli fuori catalogo il valore standard non vince su quello del cliente
    fuori_catalogo = {f"consumo_kwh_km_{a.lower()}" for a in ("BEV", "PHEV")
                      if (rr := [r for r in val["righe"] if r.get("alimentazione") == a])
                      and all(not r.get("id_modello") for r in rr)}
    for k, v in agg["campi_sede"].items():
        if k == "km_giornalieri" and _num(sede.get(k)):
            continue
        if k in ("km_giornalieri_bev", "km_giornalieri_phev") and not (agg["n_phev"] and agg["n_bev"]):
            continue    # un solo gruppo: bastano i km della sede
        # consumi e autonomie: valgono quelli dei modelli; km e conteggi indicati restano
        if k == "alimentazione_phev":
            nuova[k] = v
        elif k == "consumo_carburante_phev_l100km" and _num(sede.get(k)) is None:
            # standard pubblicato dei modelli (OBFCM), non un dato del cliente: si puo' scalare sul consumo reale
            nuova[k], nuova["_consumo_phev_da_elenco"] = v, True
        elif k in fuori_catalogo and _num(sede.get(k)) is not None:
            continue    # modelli non in catalogo: vale il consumo indicato dal cliente, non lo standard Y35
        elif _num(sede.get(k)) is None or k.startswith(("consumo_", "autonomia_", "batteria_")):
            nuova[k] = v
    if conta and agg["n_phev"] + agg["n_bev"] > 0:
        nuova["n_phev"], nuova["n_bev"] = agg["n_phev"], agg["n_bev"]
        nuova["n_veicoli"] = agg["n_phev"] + agg["n_bev"]
    return nuova, val


# ---------------------------------------------------------------- auto che non vengono in sede

FUORI_SEDE_CON = "con_wallbox"
FUORI_SEDE_SENZA = "senza_wallbox"
_ETICHETTA_FUORI_SEDE = {FUORI_SEDE_CON: "auto fuori sede con wallbox a casa",
                         FUORI_SEDE_SENZA: "auto fuori sede senza wallbox a casa"}


def nome_gruppo_fuori_sede(sede: str, tipo: str) -> str:
    return f"{sede} – {_ETICHETTA_FUORI_SEDE[tipo]}"


def _km_anno_riga(r: dict, giorni: float) -> float:
    if _num(r.get("km_anno")):
        return float(r["km_anno"])
    return float(_num(r.get("km_giorno")) or 0.0) * giorni


def separa_auto_fuori_sede(sedi: list[dict], giorni_anno: Optional[float] = None) -> list[dict]:
    """Auto dell'elenco che non vengono in sede (colonna "In sede" = 0): non caricano alle colonnine
    della sede e non entrano nel suo dimensionamento.

    Per ogni sede che ne ha, nascono fino a due gruppi senza punti di ricarica:
    - con wallbox a casa: caricano tutto a casa (wallbox nel CAPEX come per le altre auto);
    - senza wallbox: elettriche e plug-in caricano alla colonnina pubblica.
    La wallbox e' quella indicata auto per auto; se manca vale la quota della sede (pct_casa),
    distribuita in modo uniforme sui km. Spesa di carburante della sede ripartita sui km delle auto
    da convertire. Le auto che vengono in sede solo una parte dei giorni (0,5) restano in sede:
    il giorno di picco possono esserci tutte. Senza la colonna nulla cambia."""
    righe0 = next((s.get("flotta_modelli") for s in sedi if isinstance(s.get("flotta_modelli"), list)), None)
    if not righe0 or not any(isinstance(r, dict) and r.get("in_sede") == 0 for r in righe0):
        return sedi
    giorni = float(giorni_anno or _ipotesi("giorni_lavorativi_anno"))
    righe = [dict(r) for r in righe0 if isinstance(r, dict)]
    plug = lambda r: _alim_norm(r.get("alimentazione")) in ("BEV", "PHEV")  # noqa: E731
    out, extra = [], []
    for s in sedi:
        nome = s.get("nome") or "Sede"
        mie = [r for r in righe if r.get("testo") and r.get("sede") and _norm(r["sede"]) == _norm(nome)]
        if not mie and len(sedi) == 1:
            mie = [r for r in righe if r.get("testo") and not r.get("sede")]
        fuori = [r for r in mie if r.get("in_sede") == 0 and plug(r)]
        if not fuori:
            out.append(s)
            continue
        for r in mie:
            r["sede"] = nome
        # wallbox: auto per auto; dove non e' indicata, la quota della sede alternata sui km
        pct = max(0.0, min(100.0, float(_num(s.get("pct_casa")) or 0.0)))
        for tipo in ("BEV", "PHEV"):
            ignote = sorted([r for r in fuori if r.get("wallbox_casa") is None and _alim_norm(r.get("alimentazione")) == tipo],
                            key=lambda r: -_km_anno_riga(r, giorni))
            dati, tot = 0, 0
            for r in ignote:
                tot += int(r.get("n") or 1)
                con = math.floor(tot * pct / 100.0 + 0.5) > dati
                r["_wallbox_assegnata"] = con
                dati += int(r.get("n") or 1) if con else 0
        nuove = [r for r in mie if plug(r) and not r.get("gia_in_flotta")]
        km_tot = sum(int(r.get("n") or 1) * _km_anno_riga(r, giorni) for r in nuove)
        spesa = _num(s.get("spesa_carburante_eur_anno"))
        resta = dict(s, _unica_sede=False)
        for tipo in (FUORI_SEDE_CON, FUORI_SEDE_SENZA):
            gr = [r for r in fuori if (r["wallbox_casa"] if r.get("wallbox_casa") is not None
                                       else r.get("_wallbox_assegnata")) == (tipo == FUORI_SEDE_CON)]
            if not gr:
                continue
            nome_g = nome_gruppo_fuori_sede(nome, tipo)
            es = {a: sum(int(r.get("n") or 1) for r in gr if r.get("gia_in_flotta") and _alim_norm(r.get("alimentazione")) == a)
                  for a in ("BEV", "PHEV")}
            km_g = sum(int(r.get("n") or 1) * _km_anno_riga(r, giorni) for r in gr if not r.get("gia_in_flotta"))
            v = dict(s, nome=nome_g, fuori_sede=tipo, sede_di=nome, _unica_sede=False,
                     pct_casa=100.0 if tipo == FUORI_SEDE_CON else 0.0,
                     n_veicoli=None, n_phev=None, n_bev=None,
                     n_bev_esistenti=es["BEV"], n_phev_esistenti=es["PHEV"],
                     punti_ac_esistenti=0, punti_dc_esistenti=0, adeguamento_rete_eur=0.0,
                     n_posti_auto=None, lunghezza_dorsale_m=None, costo_infrastruttura_eur=None,
                     spesa_carburante_eur_anno=round(spesa * km_g / km_tot, 2) if spesa and km_tot else None)
            for r in gr:
                r["sede"] = nome_g
            for a, k in (("BEV", "n_bev_esistenti"), ("PHEV", "n_phev_esistenti")):
                if _num(resta.get(k)):
                    resta[k] = max(0.0, float(resta[k]) - es[a])
            if spesa:
                resta["spesa_carburante_eur_anno"] = round(float(resta["spesa_carburante_eur_anno"]) - (v["spesa_carburante_eur_anno"] or 0), 2)
            extra.append(v)
        resta["auto_fuori_sede"] = sum(int(r.get("n") or 1) for r in fuori)
        out.append(resta)
    for r in righe:
        r.pop("_wallbox_assegnata", None)
    out += extra
    for s in out:
        if isinstance(s.get("flotta_modelli"), list):
            s["flotta_modelli"] = righe
    return out

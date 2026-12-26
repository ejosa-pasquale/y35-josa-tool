"""
Confronto costi Gasolio vs Elettrico e misura del risparmio (IPMVP opzione B).

Criteri di accettazione:
- gasolio 2,208 EUR/l IVA inclusa, IVA 22% detraibile al 100% -> prezzo netto 1,81 EUR/l
- diesel 5,5 l/100 km -> 9,95 EUR/100 km (9,954 a precisione piena; 9,96 se si arrotonda
  prima il prezzo a 1,81)
- elettrico 18 kWh/100 km complessivi, 100% in azienda a 0,225 EUR/kWh -> 4,05 EUR/100 km
- prezzo di pareggio ~ 0,553 EUR/kWh
- 30.000 km/anno: risparmio energetico 1.771,23 EUR/anno a precisione piena
  (1.773 EUR con i valori gia' arrotondati per 100 km: (9,96 - 4,05) x 300)
- un mix che non somma a 100% da' errore chiaro; un canale con quota nel mix ma senza prezzo
  blocca il calcolo chiedendo il prezzo; un canale a 0% senza prezzo non si calcola ed e' segnalato.
Piu': IVA parzialmente detraibile, FV, manutenzione, sensitivita', CO2 dal modulo carbon,
base di partenza firmata (alterazione rilevata), verifica del risparmio con aggiustamenti
e success fee, endpoint API e PDF.

Uso: python3 test_confronto_costi.py
"""
import copy
import json
import os
from pathlib import Path

os.environ.setdefault("IPMVP_FIRMA_SECRET", "chiave-solo-per-i-test")

from fastapi.testclient import TestClient

from app import auth
from app.main import app
from josa_core.confronto_costi import calcola_confronto, costo_netto, eur, num
from josa_core.confronto_costi.calcolo import co2_evitata
from josa_core.confronto_costi.ipmvp import base_di_partenza, controlla_base, piano_mv, verifica_risparmio


def vicino(a, b, tol=1e-6):
    return abs(a - b) <= tol


# ----------------------------------------------------------------------------- 1. criteri di accettazione
CASO = {
    "gruppi": [{"nome": "Caso", "km_anno": 30000, "consumo_diesel_l100km": 5.5, "consumo_el_kwh100km": 18, "perdite_pct": 0}],
    "prezzi": {"gasolio": {"valore": 2.208, "iva_inclusa": True, "fonte": "MIMIT media self", "data": "2026-11-16"},
               "azienda": {"valore": 0.225, "iva_inclusa": False, "fonte": "Eurostat non domestici", "data": "2026-S1"}},
    "mix": {"azienda": 100},
    "fiscale": {"iva_pct": 22, "detraibile_carburante_pct": 100, "detraibile_energia_pct": 100},
}
r = calcola_confronto(copy.deepcopy(CASO))
g = r["gruppi"][0]
p_gas = r["prezzi"]["gasolio"]["costo_netto_eur_l"]
print("[accettazione] gasolio netto", p_gas, "diesel", g["diesel_eur_100km"], "elettrico", g["elettrico_eur_100km"],
      "pareggio", g["pareggio_eur_kwh"], "risparmio", g["risparmio_veicolo_anno"])
assert num(p_gas) == "1,81"
assert vicino(p_gas, 2.208 / 1.22)
assert vicino(g["diesel_eur_100km"], 5.5 * 2.208 / 1.22)
assert num(g["diesel_eur_100km"]) == "9,95"
assert num(5.5 * round(p_gas, 2)) in ("9,96", "9,95")  # 9,955: dipende dall'arrotondamento del prezzo
assert vicino(g["elettrico_eur_100km"], 4.05)
assert num(g["elettrico_eur_100km"]) == "4,05"
assert abs(g["pareggio_eur_kwh"] - 0.553) < 0.0005
assert num(g["pareggio_eur_kwh"], 3) == "0,553"
assert vicino(g["risparmio_veicolo_anno"], (5.5 * 2.208 / 1.22 - 4.05) / 100 * 30000)
assert eur(g["risparmio_veicolo_anno"]) == "1.771,23 €"
assert abs(g["risparmio_veicolo_anno"] - 1773) < 2.5            # il ~1.773 del brief
assert vicino((9.96 - 4.05) * 300, 1773.0)                       # spiegazione dell'arrotondamento
assert r["mix_completo"]
assert r["flotta"]["risparmio_anno"] == g["risparmio_veicolo_anno"]

# Default: 17 kWh/100 km + 6% di perdite = 18,02 kWh/100 km
r_def = calcola_confronto({"gruppi": [{"km_anno": 30000}], "mix": {"azienda": 100}})
assert vicino(r_def["gruppi"][0]["kwh_100km_con_perdite"], 18.02)
assert r_def["prezzi"]["gasolio"]["fonte"].startswith("MIMIT")   # prezzo di riferimento dal file dati
assert r_def["prezzi"]["gasolio"]["data"] and r_def["prezzi"]["gasolio"]["fonte"].startswith("MIMIT")
assert r_def["prezzi"]["canali"][0]["prezzo"]["fonte"].startswith("Standard Y35")   # stesso prezzo in azienda di tutto il tool
assert r_def["prezzi"]["canali"][0]["prezzo"]["valore"] == 0.26 and not r_def["prezzi"]["canali"][0]["prezzo"]["iva_inclusa"]
# il gasolio resta IVA inclusa come pubblicato dal MIMIT: la pagina toglie l'IVA una volta sola
assert r_def["prezzi"]["gasolio"]["valore"] == 2.124 and r_def["prezzi"]["gasolio"]["iva_inclusa"]

# Mix che non somma a 100%: errore chiaro
for mix in ({"azienda": 50}, {"azienda": 60, "casa": 50}):
    try:
        calcola_confronto({**copy.deepcopy(CASO), "mix": mix})
        raise AssertionError("il mix sbagliato doveva dare errore")
    except ValueError as e:
        print("[mix errato]", e)
        assert "deve fare 100%" in str(e) and "somma a" in str(e)

# Canale con quota nel mix ma senza prezzo: il calcolo si ferma con un errore che chiede il prezzo
for mix in ({"azienda": 80, "casa": 20}, {"pubblico_dc": 100}):
    try:
        calcola_confronto({**copy.deepcopy(CASO), "mix": mix})
        raise AssertionError("canale senza prezzo accettato")
    except ValueError as e:
        print("[canale senza prezzo]", e)
        assert "Manca il prezzo" in str(e) and "0%" in str(e)
# Canale a 0% senza prezzo: non calcolato e segnalato, fuori da grafico e sensitivita'
assert [s["canale"] for s in r["segnalazioni"]] == ["casa", "pubblico_ac", "pubblico_dc"]
assert any("non calcolati" in a for a in r["avvertenze"])
casa = next(c for c in r["flotta"]["per_canale"] if c["canale"] == "casa")
assert casa["calcolato"] is False and "elettrico_eur_100km" not in casa
assert all("casa" not in x["scenario"] for x in r["sensitivita"]["righe"])

# ----------------------------------------------------------------------------- 2. IVA, mix, FV, manutenzione
assert vicino(costo_netto(1.22, True, 22, 100), 1.0)
assert vicino(costo_netto(1.22, True, 22, 40), 1.0 + 0.22 * 0.6)  # auto a uso promiscuo: 40% detraibile
promiscuo = copy.deepcopy(CASO)
promiscuo["fiscale"] = {"iva_pct": 22, "detraibile_carburante_pct": 40, "detraibile_energia_pct": 40}
r_pr = calcola_confronto(promiscuo)
assert vicino(r_pr["gruppi"][0]["diesel_eur_100km"], 5.5 * 2.208 / 1.22 * (1 + 0.22 * 0.6))
assert vicino(r_pr["gruppi"][0]["elettrico_eur_100km"], 18 * 0.225 * (1 + 0.22 * 0.6))
assert vicino(costo_netto(1.0, False, 22, 0), 1.22)

mix4 = copy.deepcopy(CASO)
mix4["prezzi"].update({"casa": {"valore": 0.305, "iva_inclusa": True, "fonte": "bolletta domestica", "data": "2026-11"},
                       "pubblico_ac": {"valore": 0.61, "iva_inclusa": True, "fonte": "tariffa CPO", "data": "2026-11"},
                       "pubblico_dc": {"valore": 0.732, "iva_inclusa": True, "fonte": "tariffa CPO", "data": "2026-11"}})
mix4["mix"] = {"azienda": 50, "casa": 30, "pubblico_ac": 10, "pubblico_dc": 10}
r4 = calcola_confronto(mix4)
atteso = 0.5 * 0.225 + 0.3 * 0.25 + 0.1 * 0.5 + 0.1 * 0.6
assert vicino(r4["prezzo_elettrico_medio_eur_kwh"], atteso)
assert vicino(r4["gruppi"][0]["elettrico_eur_100km"], 18 * atteso)
assert len(r4["sensitivita"]["righe"]) == 5  # mix inserito + 4 canali al 100%
# Sensitivita': gasolio +-20%, colonna centrale = risultato base
riga = r4["sensitivita"]["righe"][0]["risparmio_flotta_anno"]
assert r4["sensitivita"]["variazioni_gasolio_pct"] == [-20.0, -10.0, 0.0, 10.0, 20.0]
assert vicino(riga[2], r4["flotta"]["risparmio_anno"]) and riga[0] < riga[2] < riga[4]
assert vicino(riga[4] - riga[2], 0.2 * 5.5 * p_gas / 100 * 30000)

fv = copy.deepcopy(CASO)
fv["fotovoltaico"] = {"quota_pct": 40, "costo_eur_kwh": 0.05, "fonte": "costo livellato FV", "data": "2026"}
r_fv = calcola_confronto(fv)
assert vicino(r_fv["prezzo_elettrico_medio_eur_kwh"], 0.6 * 0.225 + 0.4 * 0.05)

mn = copy.deepcopy(CASO)
mn["gruppi"][0].update({"manut_diesel_eur_km": 0.04, "manut_el_eur_km": 0.025, "n_veicoli": 10})
r_mn = calcola_confronto(mn)
assert vicino(r_mn["gruppi"][0]["risparmio_manutenzione_veicolo_anno"], 0.015 * 30000)
assert vicino(r_mn["flotta"]["risparmio_anno"], 10 * (g["risparmio_veicolo_anno"] + 450))
solo_uno = copy.deepcopy(CASO)
solo_uno["gruppi"][0]["manut_diesel_eur_km"] = 0.04
assert calcola_confronto(solo_uno)["avvertenze"]  # inserita per una sola alimentazione: non considerata

# ----------------------------------------------------------------------------- 3. CO2 dal modulo carbon
co2 = co2_evitata(r)
litri = 5.5 / 100 * 30000
print("[CO2]", co2["riduzione_netta_tco2e_anno"], "t/anno")
assert abs(co2["baseline_tco2e_anno"] - litri * 2.63 / 1000) < 0.01   # stesso fattore della libreria carbon
assert 0 < co2["riduzione_netta_tco2e_anno"] < co2["baseline_tco2e_anno"]
assert "certificat" not in json.dumps(co2).lower()

# ----------------------------------------------------------------------------- 4. IPMVP
piano = piano_mv({"cliente": "Caso", "veicoli": [{"id": "AA001BB"}], "colonnine": [{"id": "CP1", "contatore_mid": "M1"}],
                  "periodo_base": {"da": "2025-01-01", "a": "2025-12-31"}, "periodo_misura": {"da": "2026-01-01", "a": "2026-12-31"},
                  "indice_prezzo": {"nome": "Media mensile gasolio self", "fonte": "MIMIT"}})
assert piano["opzione"]["codice"] == "B" and not piano["avvertenze"]
assert piano["periodo_base"]["durata_mesi"] == 12
assert len(piano["formule"]) >= 4 and piano["responsabilita"]["gestore_colonnine"]
assert piano_mv({"periodo_base": {"da": "2025-01-01", "a": "2025-06-30"}})["avvertenze"]

BASE = {"cliente": "Caso", "periodo": {"da": "2025-01-01", "a": "2025-12-31"},
        "veicoli": [{"id": "AA001BB", "km": 30000, "litri": 1650, "spesa_eur": 1650 * 2.196},
                    {"id": "AA002BB", "km": 20000, "litri": 1200, "spesa_eur": 1200 * 2.196, "manutenzione_eur": 800}],
        "fiscale": {"iva_pct": 22, "detraibile_carburante_pct": 100, "detraibile_energia_pct": 100},
        "indice_prezzo": {"nome": "MIMIT", "fonte": "MIMIT", "valore_medio_periodo": 2.196}}
b = base_di_partenza(BASE)
base = b["base"]
print("[base]", b["riepilogo"]["testo"])
assert base["firma_hmac_sha256"] and len(base["sha256"]) == 64
assert vicino(b["riepilogo"]["l100km"], 2850 / 50000 * 100)
assert vicino(base["contenuto"]["totali"]["prezzo_medio_netto_eur_l"], 2.196 / 1.22)
assert controlla_base(base) == {"impronta": "valida", "firma": "valida"}
# Base alterata: rifiutata (contenuto cambiato, o impronta ricalcolata senza la firma giusta)
alterata = copy.deepcopy(base)
alterata["contenuto"]["totali"]["l100km"] = 9.0
for tentativo in (alterata,):
    try:
        controlla_base(tentativo)
        raise AssertionError("base alterata accettata")
    except ValueError as e:
        assert "alterata" in str(e)
from josa_core.confronto_costi.ipmvp import _sha256
rifirmata = copy.deepcopy(alterata)
rifirmata["sha256"] = _sha256(rifirmata["contenuto"])
try:
    controlla_base(rifirmata)
    raise AssertionError("base con impronta ricalcolata accettata")
except ValueError as e:
    assert "firma" in str(e)

MISURA = {"periodo": {"da": "2026-01-01", "a": "2026-12-31"},
          "veicoli": [{"id": "AA001BB", "km": 33000}, {"id": "AA002BB", "km": 20000}],
          "energia": {"azienda": {"kwh": 7000, "prezzo": {"valore": 0.225, "iva_inclusa": False, "fonte": "Eurostat", "data": "2026-S1"}, "fonte": "MID"},
                      "pubblico_dc": {"kwh": 1000, "spesa_eur": 732, "spesa_iva_inclusa": True, "fonte": "fatture CPO"}},
          "indice_prezzo_periodo": {"valore": 2.208, "fonte": "MIMIT", "data": "2026"},
          "success_fee": {"percentuale_pct": 30, "tetto_eur": 1000}}
v = verifica_risparmio(base, MISURA)
p_rip = 2.196 / 1.22 * 2.208 / 2.196
costo_rip = (1650 / 30000 * 33000 + 1200 / 20000 * 20000) * p_rip
costo_mis = 7000 * 0.225 + 732 / 1.22
print("[verifica]", v["testo"], "success fee", v["success_fee"]["importo_eur"])
assert vicino(v["prezzo_gasolio"]["riportato_netto_eur_l"], p_rip)
assert vicino(v["costo_partenza_riportato_eur"], costo_rip, 1e-6)
assert vicino(v["costo_misurato_eur"], costo_mis, 1e-6)
assert vicino(v["risparmio_verificato_eur"], costo_rip - costo_mis, 1e-6)
assert vicino(v["success_fee"]["importo_eur"], min(1000, 0.3 * (costo_rip - costo_mis)))
assert "misurato e verificato secondo il protocollo IPMVP" in v["testo"]
assert v["manutenzione"] is None  # manutenzione solo in partenza: non considerata
assert v["avvertenze"]

# Aggiustamenti straordinari: veicolo aggiunto e tolto con motivazione, voce manuale
m2 = copy.deepcopy(MISURA)
m2["veicoli"] = [{"id": "AA001BB", "km": 33000}, {"id": "CC003DD", "km": 10000}]
for manca in ("motivazione_veicoli_aggiunti", "motivazione_veicoli_tolti"):
    m_err = copy.deepcopy(m2)
    m_err["motivazione_veicoli_aggiunti"] = "nuovo assunto" if manca != "motivazione_veicoli_aggiunti" else ""
    m_err["motivazione_veicoli_tolti"] = "restituito" if manca != "motivazione_veicoli_tolti" else ""
    try:
        verifica_risparmio(base, m_err)
        raise AssertionError("aggiustamento senza motivazione accettato")
    except ValueError as e:
        assert "motivazione" in str(e)
m2.update({"motivazione_veicoli_aggiunti": "nuovo assunto", "motivazione_veicoli_tolti": "veicolo restituito",
           "aggiustamenti_straordinari": [{"descrizione": "Fermo", "motivazione": "incidente", "importo_eur": -100}]})
v2 = verifica_risparmio(base, m2)
assert [a["tipo"] for a in v2["aggiustamenti_straordinari"]] == ["veicoli aggiunti", "veicoli tolti", "manuale"]
nuovo = next(x for x in v2["veicoli"] if x["id"] == "CC003DD")
assert nuovo["nuovo"] and vicino(nuovo["l100km_partenza"], b["riepilogo"]["l100km"])
assert vicino(v2["risparmio_verificato_eur"], v2["costo_partenza_riportato_eur"] - 100 - v2["costo_misurato_eur"])
m3 = copy.deepcopy(MISURA)
m3["aggiustamenti_straordinari"] = [{"descrizione": "x", "motivazione": "", "importo_eur": 5}]
try:
    verifica_risparmio(base, m3)
    raise AssertionError("straordinario senza motivazione accettato")
except ValueError:
    pass
# Periodo di misura sovrapposto alla partenza: errore
m4 = copy.deepcopy(MISURA)
m4["periodo"] = {"da": "2025-06-01", "a": "2026-05-31"}
try:
    verifica_risparmio(base, m4)
    raise AssertionError("periodo sovrapposto accettato")
except ValueError:
    pass
# Success fee mai su risparmio negativo
m5 = copy.deepcopy(MISURA)
m5["energia"]["pubblico_dc"]["spesa_eur"] = 50000
v5 = verifica_risparmio(base, m5)
assert v5["risparmio_verificato_eur"] < 0 and v5["success_fee"]["importo_eur"] == 0

# ----------------------------------------------------------------------------- 5. API, PDF, diciture
app.dependency_overrides[auth.richiede_accesso_valido] = lambda: None
c = TestClient(app)
rif = c.get("/api/v1/confronto-costi/prezzi").json()
assert all(p.get("fonte") and p.get("data") for p in rif["prezzi"].values())
# Invito "Verifica il tuo risparmio": percentuale configurata in un solo punto (file dati)
assert rif["offerta_verifica"]["success_fee_pct"] > 0
pagina = (Path(__file__).parent / "frontend/confronto.html").read_text(encoding="utf-8")
assert "offerta_verifica" in pagina and "paghi solo il" in pagina
assert "5%" not in pagina and "5 %" not in pagina
ra = c.post("/api/v1/confronto-costi/calcola", json=CASO)
assert ra.status_code == 200 and vicino(ra.json()["flotta"]["risparmio_anno"], g["risparmio_veicolo_anno"])
assert ra.json()["co2"]["riduzione_netta_tco2e_anno"] > 0
re = c.post("/api/v1/confronto-costi/calcola", json={**CASO, "mix": {"azienda": 90}})
assert re.status_code == 422 and "100%" in re.json()["detail"]
re = c.post("/api/v1/confronto-costi/calcola", json={**CASO, "mix": {"azienda": 90, "casa": 10}})
assert re.status_code == 422 and "Manca il prezzo" in re.json()["detail"]
rb = c.post("/api/v1/confronto-costi/ipmvp/base-di-partenza", json=BASE)
assert rb.status_code == 200
rv = c.post("/api/v1/confronto-costi/ipmvp/verifica", json={"base": rb.json()["base"], "misura": MISURA})
assert rv.status_code == 200 and vicino(rv.json()["risparmio_verificato_eur"], v["risparmio_verificato_eur"], 1e-6)
bad = copy.deepcopy(rb.json()["base"])
bad["contenuto"]["veicoli"][0]["km"] = 1
assert c.post("/api/v1/confronto-costi/ipmvp/verifica", json={"base": bad, "misura": MISURA}).status_code == 422
assert c.post("/api/v1/confronto-costi/ipmvp/piano", json={"cliente": "Caso"}).status_code == 200
rp = c.post("/api/v1/confronto-costi/report-pdf", json={"confronto": promiscuo, "cliente": "Caso",
                                                       "piano": {"cliente": "Caso"}, "base": rb.json()["base"], "misura": MISURA})
assert rp.status_code == 200 and rp.content[:4] == b"%PDF" and len(rp.content) > 20000
from io import BytesIO
from pypdf import PdfReader
testo_pdf = " ".join(pg.extract_text() for pg in PdfReader(BytesIO(rp.content)).pages)
assert "uso promiscuo" in testo_pdf
assert "IPMVP" in testo_pdf and "MIMIT" in testo_pdf and "2026-11-16" in testo_pdf
assert "certificat" not in testo_pdf.lower()
schema = c.get("/openapi.json").json()
for path in ("/api/v1/confronto-costi/calcola", "/api/v1/confronto-costi/ipmvp/base-di-partenza",
             "/api/v1/confronto-costi/ipmvp/verifica", "/api/v1/confronto-costi/report-pdf"):
    assert path in schema["paths"], path
assert c.get("/confronto").status_code == 200

# Nessun prezzo di mercato scritto nel codice del modulo
radice = Path(__file__).parent
for f in ("josa_core/confronto_costi/calcolo.py", "josa_core/confronto_costi/ipmvp.py",
          "josa_core/confronto_costi/report_pdf.py", "app/confronto_costi.py", "frontend/confronto.html"):
    t = (radice / f).read_text(encoding="utf-8")
    for prezzo in ("2.208", "2,208", "0.225", "0,225"):
        assert prezzo not in t, f"{prezzo} scritto in {f}"
    assert "certificato" not in t.lower().replace("certificato\" è ammesso", ""), f
print("OK")

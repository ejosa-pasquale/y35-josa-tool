"""
Test del modulo Carbon Accounting (josa_core/carbon + endpoint /api/v1/carbon/*).

Uso: python3 test_carbon.py
"""
import os
import re
from datetime import date, time
from pathlib import Path

from app import schemas, engine
from josa_core import carbon
from josa_core.carbon.monitoring import import_sessions_csv

ROOT = Path(__file__).parent
lib = carbon.load_default_library()
FE_DIESEL = lib.get("gasolio_combustione")["valore"]
FE_BENZ = lib.get("benzina_combustione")["valore"]
FE_EL = lib.electricity_location()["valore"]


def close(a, b, tol=1e-3):
    return abs(a - b) <= tol


# --- 1. Caso calcolato a mano ---
# 10 furgoni x 100 km/giorno, diesel 10 km/L, 365 giorni.
# Elettricita' 200 kWh/giorno: 70% deposito, 20% casa, 10% pubblica.
groups = [carbon.GroupActivity(gruppo="Van", n_veicoli=10, km=1000.0, baseline_km_l=10.0)]
energy = carbon.EnergyActivity(kwh_deposito=140.0, kwh_domestica=40.0, kwh_pubblica=20.0)
r = carbon.quantify(groups, energy, carbon.CarbonAssumptions())
be = 1000 * 365 / 10 * FE_DIESEL / 1000
pe = 200 * 365 * FE_EL / 1000
assert close(r["baseline_tco2e"], be), (r["baseline_tco2e"], be)
assert close(r["progetto_tco2e"], pe), (r["progetto_tco2e"], pe)
# v1.1.0: la riduzione netta e' scontata dell'incertezza calcolata (default); la lorda resta BE - PE
assert close(r["riduzione_lorda_tco2e"], be - pe), r["riduzione_lorda_tco2e"]
sc = r["incertezza"]["sconto_applicato_pct"]
assert 0 < sc < 50 and r["incertezza"]["metodo"] == "calcolata", r["incertezza"]
assert close(r["riduzione_netta_tco2e_anno"], (be - pe) * (1 - sc / 100), tol=2e-3), r["riduzione_netta_tco2e_anno"]
r0 = carbon.quantify(groups, energy, carbon.CarbonAssumptions(incertezza_metodo="manuale", incertezza_pct=0))
assert close(r0["riduzione_netta_tco2e_anno"], be - pe)
assert sum(x["tco2e"] for x in r["breakdown"] if x["scenario"] == "progetto") - pe < 1e-3
print(f"[mano] BE {be:.3f} t | PE {pe:.3f} t | ER {be - pe:.3f} t/anno | {r['riduzione_pct']}%")

# --- 2. Elettricita': non si applicano perdite in piu' (gia' nel fattore ISPRA consumi) ---
assert "perdite" in lib.electricity_location()["note"].lower()
assert lib.electricity_location()["stato"] == "definitivo"
assert lib.electricity_location(2024)["stato"] == "preliminare"

# --- 3. PHEV: la benzina oltre l'autonomia entra nel progetto ---
fg_phev = schemas.FleetGroup(gruppo="PHEV", profilo="Sales", n_veicoli=5, km_per_giro=80,
                             giri_per_veicolo_giorno=1, autonomia_elettrica_km=50,
                             consumo_benzina_l100km=6.0)
acts = carbon.activities_from_groups([fg_phev], diesel_km_l=12.0)
assert close(acts[0].km, 400.0) and close(acts[0].km_termici_phev, 150.0)
r_phev = carbon.quantify(acts, carbon.EnergyActivity(kwh_deposito=250 * 0.2), carbon.CarbonAssumptions())
attesa = 150 * 6 / 100 * 365 * FE_BENZ / 1000
assert close(r_phev["progetto_per_fonte_tco2e"]["phev_benzina"], attesa), r_phev["progetto_per_fonte_tco2e"]

# --- 4. Pool car: km attesi ridotti dalla probabilita' di utilizzo; pendolari 1 giro ---
pool = schemas.FleetGroup(gruppo="Pool", profilo="Last-mile", n_veicoli=10, km_per_giro=40,
                          giri_per_veicolo_giorno=2, probabilita_utilizzo_pct=50)
pend = schemas.FleetGroup(gruppo="Pend", profilo="Pendolare", n_veicoli=2, km_per_giro=70,
                          giri_per_veicolo_giorno=3)
a = {x.gruppo: x for x in carbon.activities_from_groups([pool, pend], 10.0)}
assert close(a["Pool"].km, 400.0) and close(a["Pend"].km, 140.0)

# --- 5. Conservativita': incertezza e WTT non gonfiano la riduzione ---
r_unc = carbon.quantify(groups, energy, carbon.CarbonAssumptions(incertezza_metodo="manuale", incertezza_pct=10))
assert r_unc["riduzione_netta_tco2e_anno"] < r0["riduzione_netta_tco2e_anno"]
assert close(r_unc["riduzione_netta_tco2e_anno"], r["riduzione_lorda_tco2e"] * 0.9)
r_bio = carbon.quantify(groups, energy, carbon.CarbonAssumptions(quota_biocarburante_pct=7))
assert r_bio["riduzione_netta_tco2e_anno"] < r["riduzione_netta_tco2e_anno"]
try:
    carbon.quantify(groups, energy, carbon.CarbonAssumptions(includi_well_to_tank=True))
    raise AssertionError("WTT senza fattore upstream elettrico deve essere rifiutato")
except ValueError:
    pass
r_wtt = carbon.quantify(groups, energy, carbon.CarbonAssumptions(includi_well_to_tank=True, fe_upstream_elettricita_kg_kwh=0.05))
assert r_wtt["baseline_tco2e"] > r["baseline_tco2e"] and r_wtt["progetto_tco2e"] > r["progetto_tco2e"]

# --- 6. Market-based: GO 100% azzera il deposito, casa e pubblica restano su residual mix ---
r_mkt = carbon.quantify(groups, energy, carbon.CarbonAssumptions(
    metodo_elettricita="market", quota_rinnovabile_deposito_pct=100, fe_residual_mix_kg_kwh=0.45))
assert r_mkt["progetto_per_fonte_tco2e"]["deposito"] == 0.0
assert close(r_mkt["progetto_per_fonte_tco2e"]["domestica"], 40 * 365 * 0.45 / 1000)
try:
    carbon.quantify(groups, energy, carbon.CarbonAssumptions(metodo_elettricita="market"))
    raise AssertionError("market-based senza residual mix deve essere rifiutato")
except ValueError:
    pass
# Location-based ignora le GO (con avviso)
r_loc_go = carbon.quantify(groups, energy, carbon.CarbonAssumptions(quota_rinnovabile_deposito_pct=100))
assert close(r_loc_go["progetto_tco2e"], r["progetto_tco2e"])
# FV in sito: azzera la quota autoconsumata in entrambi i metodi
r_fv = carbon.quantify(groups, energy, carbon.CarbonAssumptions(fv_autoconsumo_kwh_anno=140 * 365))
assert r_fv["progetto_per_fonte_tco2e"]["deposito"] == 0.0

# --- 7. Override fattori tracciato ---
r_ov = carbon.quantify(groups, energy, carbon.CarbonAssumptions(
    fattori_override={"elettricita_it_consumi_2023": {"valore": 0.3, "fonte": "test"}}))
f_ov = [f for f in r_ov["fattori_usati"] if f["id"] == "elettricita_it_consumi_2023"][0]
assert f_ov["stato"] == "override_utente" and f_ov["valore"] == 0.3

# --- 8. Valore economico: ETS2 solo dal 2028 e solo sul carburante fossile ---
r_ets = carbon.quantify(groups, energy, carbon.CarbonAssumptions(
    prezzo_carbonio_modalita="ets2", prezzo_carbonio_eur_t=45, anno_inizio=2026, orizzonte_anni=4))
v = r_ets["valore_economico"]
assert v["eur_per_anno"][0] == 0 and v["eur_per_anno"][1] == 0
assert close(v["eur_per_anno"][2], round(be * 45, 0), tol=1)
r_ombra = carbon.quantify(groups, energy, carbon.CarbonAssumptions(prezzo_carbonio_modalita="ombra", prezzo_carbonio_eur_t=100))
assert close(r_ombra["valore_economico"]["eur_anno"], round(r_ombra["riduzione_netta_tco2e_anno"] * 100, 0), tol=1)
assert r["valore_economico"]["eur_anno"] == 0

# --- 9. Integrazione con la simulazione: KPI co2 = riduzione netta ---
gruppi = [
    schemas.FleetGroup(gruppo="Last Mile", profilo="Last-mile", n_veicoli=12, km_per_giro=60,
                       giri_per_veicolo_giorno=1.7, consumo_kwh_km=0.22, batteria_kwh=75,
                       tempo_disponibile_min=20, finestra_inizio=time(9, 0), finestra_fine=time(19, 0),
                       contemporanei_max=9, k_factor=1.5),
]
catalogo = [
    schemas.HardwareSpec(nome="AC 22kW", potenza_kw=22.0, costo_acquisto_eur=1000.0,
                         costo_installazione_eur=1600.0, costo_manutenzione_eur_anno=60.0),
    schemas.HardwareSpec(nome="DC 30kW", potenza_kw=30.0, costo_acquisto_eur=5000.0,
                         costo_installazione_eur=5000.0, costo_manutenzione_eur_anno=350.0),
]
policy = schemas.EnginePolicy(p_rete_kw=250.0, p_shaving_kw=250.0, max_ac_veicoli_per_punto=4,
                              max_dc_veicoli_per_punto=6, limite_ora_turno=19.0)
qreq = schemas.CarbonQuantifyRequest(gruppi=gruppi, catalogo_hardware=catalogo, policy=policy,
                                     configurazione=schemas.HardwareConfig(quantita={"AC 22kW": 6, "DC 30kW": 1}))
sim = engine.run_simulate(qreq)
q = engine.run_carbon_quantify(qreq)
assert close(sim["kpi"]["co2"], q["riduzione_netta_tco2e_anno"]), (sim["kpi"]["co2"], q["riduzione_netta_tco2e_anno"])
assert sim["kpi"]["co2"] < sim["kpi"]["co2_lorda_scarico"]
print(f"[simulate] co2 netta {sim['kpi']['co2']:.2f} t/anno (lorda allo scarico {sim['kpi']['co2_lorda_scarico']:.2f})")

opt = engine.run_optimize(schemas.OptimizeRequest(
    gruppi=gruppi, catalogo_hardware=catalogo, policy=policy, tipi_hardware_da_esplorare=["AC 22kW", "DC 30kW"],
    budget_max_eur=120000.0, beam_size=3, patience=5, max_steps=30))
assert opt["soluzioni"] and all(s["carbon"]["dicitura"] == carbon.DICITURA_METODOLOGIA for s in opt["soluzioni"])

# --- 10. Ex-post e controlli di qualita' ---
ep = engine.run_carbon_ex_post(schemas.CarbonExPostRequest(
    gruppi=gruppi,
    periodi=[
        schemas.CarbonMonitoringPeriod(periodo_da=date(2026, 1, 1), periodo_a=date(2026, 1, 31),
                                       kwh_deposito=20000, kwh_domestica=0, kwh_pubblica=1500,
                                       km_per_gruppo={"Last Mile": 100000}, fonte_dati="CPMS"),
        schemas.CarbonMonitoringPeriod(periodo_da=date(2026, 2, 1), periodo_a=date(2026, 2, 28),
                                       kwh_deposito=19000, kwh_pubblica=1000,
                                       km_per_gruppo={"Last Mile": 90000}, fonte_dati="CPMS"),
    ]))
be_gen = 100000 / schemas.FuelCostsIn().diesel_km_l * FE_DIESEL / 1000  # consumo standard della tabella ipotesi
pe_gen = 21500 * FE_EL / 1000
assert close(ep["periodi"][0]["riduzione_lorda_tco2e"], be_gen - pe_gen)
assert close(ep["totale"]["riduzione_lorda_tco2e"], sum(p["riduzione_lorda_tco2e"] for p in ep["periodi"]), tol=2e-3)
# lo sconto di incertezza si calcola sul totale: la netta totale non e' la somma delle nette dei periodi
assert ep["totale"]["riduzione_netta_tco2e"] < ep["totale"]["riduzione_lorda_tco2e"]
assert ep["totale"]["giorni_periodo"] == 59
assert not [c for c in ep["controlli_qualita"] if c["livello"] == "errore"], ep["controlli_qualita"]
bad = engine.run_carbon_ex_post(schemas.CarbonExPostRequest(
    gruppi=gruppi,
    periodi=[schemas.CarbonMonitoringPeriod(periodo_da=date(2026, 1, 1), periodo_a=date(2026, 1, 31),
                                            kwh_deposito=90000, km_per_gruppo={"Last Mile": 10000})]))
assert any("kWh/km" in c["messaggio"] for c in bad["controlli_qualita"])

# --- 11. Import sessioni CPMS (OCPP) ---
csv_ocpp = """transactionId;chargeBoxId;connectorId;idTag;startTimestamp;stopTimestamp;meterStart;meterStop
1;CP-01;1;VAN1;2026-01-03T18:00:00Z;2026-01-03T22:00:00Z;100000;140500
2;CP-02;1;VAN2;2026-01-04T18:10:00Z;2026-01-04T21:00:00Z;5000;35000
2;CP-02;1;VAN2;2026-01-04T18:10:00Z;2026-01-04T21:00:00Z;5000;35000
3;CP-01;1;VAN3;2026-02-01T18:00:00Z;2026-02-01T20:00:00Z;140500;160500
4;CP-01;1;VAN3;2026-02-02T18:00:00Z;2026-02-02T20:00:00Z;abc;160500
"""
imp = import_sessions_csv(csv_ocpp)
assert imp["sessioni_valide"] == 3, imp
assert close(imp["kwh_deposito_totale"], 40.5 + 30 + 20)
assert imp["kwh_per_mese"] == {"2026-01": 70.5, "2026-02": 20.0}
assert len(imp["sessioni_scartate"]) == 2
csv_simple = "inizio,colonnina,energia_kwh\n03/01/2026 18:00,CP-01,\"12,5\"\n"
assert close(import_sessions_csv(csv_simple)["kwh_deposito_totale"], 12.5)

# --- 12. Pacchetto evidenze riproducibile ---
ev_req = schemas.CarbonEvidenceRequest(tipo="ex_ante", ex_ante=qreq)
ev1 = engine.run_carbon_evidence(ev_req, "test")
ev2 = engine.run_carbon_evidence(ev_req, "test")
assert ev1["hash_input_sha256"] == ev2["hash_input_sha256"]
assert ev1["hash_risultato_sha256"] == ev2["hash_risultato_sha256"]
assert ev1["dicitura"] == carbon.DICITURA_METODOLOGIA
assert "fattore_id" in ev1["breakdown_csv"]

# --- 13. API via HTTP (gate disattivato se ACCESS_PASSWORD non e' impostata) ---
if not os.environ.get("ACCESS_PASSWORD"):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    assert c.get("/api/v1/carbon/factors").json()["dicitura"] == carbon.DICITURA_METODOLOGIA
    resp = c.post("/api/v1/carbon/quantify", json=qreq.model_dump(mode="json"))
    assert resp.status_code == 200, resp.text
    assert close(resp.json()["riduzione_netta_tco2e_anno"], q["riduzione_netta_tco2e_anno"])
    bad_req = qreq.model_dump(mode="json")
    bad_req["carbon"]["metodo_elettricita"] = "market"
    assert c.post("/api/v1/carbon/quantify", json=bad_req).status_code == 422
    assert c.post("/api/v1/carbon/sessions/import", json={"csv_text": csv_ocpp}).status_code == 200
    rq = c.post("/api/v1/carbon/quick", json={"n_veicoli": 50, "elettrificazione_pct": 60, "ricarica_aziendale_pct": 70})
    assert rq.status_code == 200, rq.text
    assert c.post("/api/v1/carbon/quick", json={"n_veicoli": 5, "ricarica_aziendale_pct": 150}).status_code == 422
    print("[api] endpoint /api/v1/carbon/* ok")

# --- 13b. Stima rapida (home): 50 veicoli x 25.000 km, 60% elettrificati, 70% in azienda ---
qr = engine.run_carbon_quick(schemas.CarbonQuickRequest(
    n_veicoli=50, km_anno_veicolo=25000, elettrificazione_pct=60, ricarica_aziendale_pct=70))
be_ev = 30 * 25000 / schemas.FuelCostsIn().diesel_km_l * FE_DIESEL / 1000.0  # consumo standard della tabella ipotesi
pe_ev = 30 * 25000 * 0.22 * FE_EL / 1000.0
assert close(qr["baseline_tco2e"], be_ev, 0.01), qr["baseline_tco2e"]
assert close(qr["progetto_tco2e"], pe_ev, 0.01), qr["progetto_tco2e"]
assert close(qr["riduzione_lorda_tco2e"], be_ev - pe_ev, 0.01)
assert qr["riduzione_netta_tco2e_anno"] < qr["riduzione_lorda_tco2e"]
sr = qr["stima_rapida"]
assert close(sr["baseline_flotta_tco2e_anno"], 50 * 25000 / schemas.FuelCostsIn().diesel_km_l * FE_DIESEL / 1000.0, 0.01)
assert close(sr["riduzione_pct_flotta"], qr["riduzione_netta_tco2e_anno"] / sr["baseline_flotta_tco2e_anno"] * 100, 0.1)
assert sr["ricarica_pubblica_pct"] == 30.0
# Location-based senza FV: la % in azienda non cambia la CO2; con FV in sito si'
q0 = engine.run_carbon_quick(schemas.CarbonQuickRequest(n_veicoli=50, elettrificazione_pct=60, ricarica_aziendale_pct=10,
                                                        carbon={"fv_autoconsumo_kwh_anno": 100000}))
q1 = engine.run_carbon_quick(schemas.CarbonQuickRequest(n_veicoli=50, elettrificazione_pct=60, ricarica_aziendale_pct=90,
                                                        carbon={"fv_autoconsumo_kwh_anno": 100000}))
assert q1["riduzione_netta_tco2e_anno"] > q0["riduzione_netta_tco2e_anno"]
# Elettrificazione 0%: nessuna riduzione, nessun errore
qz = engine.run_carbon_quick(schemas.CarbonQuickRequest(n_veicoli=10, elettrificazione_pct=0))
assert qz["riduzione_netta_tco2e_anno"] == 0 and qz["stima_rapida"]["riduzione_pct_flotta"] == 0
try:
    schemas.CarbonQuickRequest(n_veicoli=10, ricarica_aziendale_pct=80, ricarica_domestica_pct=30)
    raise AssertionError("quote > 100% accettate")
except ValueError:
    pass
qe = engine.run_carbon_quick(schemas.CarbonQuickRequest(n_veicoli=50, km_anno_veicolo=25000, elettrificazione_pct=60,
                                                        carbon={"prezzo_carbonio_modalita": "ets2", "prezzo_carbonio_eur_t": 45}))
assert qe["valore_economico"]["modalita"] == "ets2"
assert close(qe["valore_economico"]["eur_anno"], round(be_ev * 45), 1.0), qe["valore_economico"]
assert qe["dicitura"] == carbon.DICITURA_METODOLOGIA
print("[quick] stima rapida dalla home ok")

# --- 14. Dicitura: solo le due formule ammesse, mai "certificato ISO", "certificazione ISO 14064",
#         "verificato da terza parte" (codice, UI e documenti generati) ---
FORMULE = (carbon.DICITURA_METODOLOGIA, carbon.DICITURA_ASSEVERAZIONE)
pattern = re.compile(r"certific\w*[^\n]{0,40}14064|14064[^\n]{0,40}certific\w*", re.IGNORECASE)
vietate = re.compile("|".join(re.escape(f) for f in carbon.FORMULE_VIETATE), re.IGNORECASE)
definizione = ROOT / "josa_core" / "carbon" / "methodology.py"
for folder in ("app", "josa_core", "frontend"):
    for f in (ROOT / folder).rglob("*"):
        if f.suffix in (".py", ".html", ".js", ".json", ".md") and f.is_file() and f != definizione:
            testo = f.read_text(encoding="utf-8", errors="ignore")
            hit = pattern.search(testo) or vietate.search(testo)
            assert not hit, f"Dicitura non ammessa in {f}: '{hit.group(0)}'"
assert "certific" not in carbon.DICITURA_METODOLOGIA.lower()
assert "certific" not in carbon.DICITURA_ASSEVERAZIONE.lower()


def verifica_dicitura_documento(testo: str, nome: str):
    """Nei documenti 'ISO 14064' compare solo dentro le due formule ammesse."""
    t = re.sub(r"\s+", " ", testo)
    assert not vietate.search(t), f"{nome}: formula vietata '{vietate.search(t).group(0)}'"
    assert not pattern.search(t), f"{nome}: dicitura non ammessa"
    resto = t
    for fm in FORMULE:
        resto = re.sub(re.escape(fm), "", resto, flags=re.IGNORECASE)
    assert "14064" not in resto, f"{nome}: riferimento alla ISO 14064 fuori dalle formule ammesse: " \
                                 f"'{resto[max(0, resto.find('14064') - 80):resto.find('14064') + 40]}'"


# --- 15. Versione metodologia 1.2.0 ---
assert carbon.METODOLOGIA_VERSIONE == "1.2.0"
assert r["versione_metodologia"] == "1.2.0"
assert "1.2.0" in (ROOT / "docs" / "carbon_methodology.md").read_text(encoding="utf-8")

# --- 16. Baseline tra alternative ---
from josa_core.carbon.quantify import AVVISO_SOSTITUTO
g_alt = [carbon.GroupActivity(gruppo="Van", n_veicoli=10, km=1000.0, baseline_km_l=10.0, baseline_sostituto_km_l=12.5)]
ra_cons = carbon.quantify(g_alt, energy, carbon.CarbonAssumptions(incertezza_metodo="manuale"))
ra_att = carbon.quantify(g_alt, energy, carbon.CarbonAssumptions(incertezza_metodo="manuale", baseline_metodo="veicolo_attuale"))
ra_sos = carbon.quantify(g_alt, energy, carbon.CarbonAssumptions(incertezza_metodo="manuale", baseline_metodo="sostituto_combustione"))
# piu_conservativa: il sostituto consuma meno (12,5 km/L) -> baseline piu' bassa
assert close(ra_cons["baseline_tco2e"], 1000 * 365 / 12.5 * FE_DIESEL / 1000)
assert close(ra_att["baseline_tco2e"], be) and close(ra_sos["baseline_tco2e"], ra_cons["baseline_tco2e"])
ba = ra_cons["baseline_alternative"]
assert ba["metodo"] == "piu_conservativa" and ba["per_gruppo"][0]["scelta"] == "sostituto_combustione"
alt = {x["alternativa"]: x["tco2e"] for x in ba["alternative_considerate"]}
assert close(alt["veicolo_attuale"], be) and close(alt["sostituto_combustione"], ra_cons["baseline_tco2e"])
assert ba["motivazione"]
# sostituto meno efficiente: con piu_conservativa resta il veicolo attuale
g_alt2 = [carbon.GroupActivity(gruppo="Van", n_veicoli=10, km=1000.0, baseline_km_l=10.0, baseline_sostituto_km_l=8.0)]
assert close(carbon.quantify(g_alt2, energy, carbon.CarbonAssumptions())["baseline_tco2e"], be)
# dopo la fine del contratto si usa sempre il sostituto (anche se meno efficiente): meta' anno 2026
g_alt3 = [carbon.GroupActivity(gruppo="Van", n_veicoli=10, km=1000.0, baseline_km_l=10.0, baseline_sostituto_km_l=8.0,
                               data_fine_contratto=date(2026, 7, 1))]
r3 = carbon.quantify(g_alt3, energy, carbon.CarbonAssumptions(anno_inizio=2026))
f_post = (date(2026, 12, 31) - date(2026, 7, 1)).days / 365
atteso3 = 1000 * 365 * ((1 - f_post) / 10 + f_post / 8) * FE_DIESEL / 1000
assert close(r3["baseline_tco2e"], atteso3), (r3["baseline_tco2e"], atteso3)
# senza sostituto: avvertenza
assert any(AVVISO_SOSTITUTO.lower() in w.lower() for w in r["avvertenze"])
assert not any(AVVISO_SOSTITUTO.lower() in w.lower() for w in ra_cons["avvertenze"])
# il gruppo flotta accetta i nuovi campi e li passa al calcolo
fg_alt = schemas.FleetGroup(gruppo="V", profilo="Last-mile", n_veicoli=2, km_per_giro=50, giri_per_veicolo_giorno=1,
                            baseline_sostituto_km_l=15, data_fine_contratto="2027-03-31")
ga = carbon.activities_from_groups([fg_alt], 10.0)[0]
assert ga.baseline_sostituto_km_l == 15 and ga.data_fine_contratto == date(2027, 3, 31)

# --- 17. Baseline storica da fuel card ---
from josa_core.carbon.monitoring import import_fuel_card_csv
csv_fc = """targa;data;litri;odometro
AA111AA;2025-01-05;40;10000
AA111AA;2025-02-10;45;10600
AA111AA;2025-06-20;50;11200
AA111AA;2025-12-20;-3;11300
BB222BB;2025-01-10;30;5000
BB222BB;2025-12-30;60;5900
CC333CC;2025-03-01;40;100
"""
fc = import_fuel_card_csv(csv_fc, {"AA111AA": "Last Mile", "BB222BB": "Last Mile"}, date(2026, 1, 1))
pg = fc["per_gruppo"]["Last Mile"]
# pieno-pieno: AA 1200 km / 95 L; BB 900 km / 60 L
assert close(pg["km_l_misurato"], (1200 + 900) / (95 + 60)), pg
assert pg["n_rifornimenti"] == 5 and pg["periodo_da"] == "2025-01-05" and pg["periodo_a"] == "2025-12-30"
msgs = " | ".join(c["messaggio"] for c in fc["controlli_qualita"])
assert "Litri negativi" in msgs and "CC333CC" in msgs and "giorni" in msgs, msgs
fc_bad = import_fuel_card_csv("gruppo,data,litri,km\nX,2025-01-01,10,400\nX,2025-01-20,10,400\n")
assert fc_bad["per_gruppo"]["X"]["km_l"] is None and fc_bad["esito_qa"] == "errori"
# ex-post con baseline storica: la fonte nel breakdown e' storico_fuel_card e la qualita' resta idonea
periodo_ok = schemas.CarbonMonitoringPeriod(periodo_da=date(2026, 1, 1), periodo_a=date(2026, 1, 31),
                                           kwh_deposito=20000, kwh_pubblica=1500, km_per_gruppo={"Last Mile": 100000},
                                           fonte_dati="contatore MID e telematica")
ep_st = engine.run_carbon_ex_post(schemas.CarbonExPostRequest(
    gruppi=gruppi, periodi=[periodo_ok], baseline_storica=fc["per_gruppo"],
    carbon={"quota_biocarburante_pct": 7}))
tot = ep_st["totale"]
assert all(b.get("fonte_km_l") == "storico_fuel_card" for b in tot["breakdown"] if b["voce"].startswith("Combustione"))
assert close(tot["per_gruppo"][0]["baseline_km_l"], pg["km_l"])
assert tot["qualita_dati"] == carbon.QUALITA_IDONEA, tot["qualita_dati_motivi"]
assert tot["fonti_dati"]["km"] == "telematica" and tot["fonti_dati"]["kwh_deposito"] == "contatore_mid"
# senza baseline storica: parametro, avvertenza e non idoneo
ep_par = engine.run_carbon_ex_post(schemas.CarbonExPostRequest(gruppi=gruppi, periodi=[periodo_ok], carbon={"quota_biocarburante_pct": 7}))
assert ep_par["totale"]["qualita_dati"] == carbon.QUALITA_NON_IDONEA
assert any("Baseline da parametro" in w for w in ep_par["totale"]["avvertenze"])
assert all(b.get("fonte_km_l") == "parametro" for b in ep_par["totale"]["breakdown"] if b["voce"].startswith("Combustione"))

# --- 18. Quota biogenica dalla libreria ---
voce_bio = lib.quota_bio_gasolio()
assert voce_bio is not None and voce_bio["valore"] is None and voce_bio["stato"] == "da_compilare"
assert r["qualita_dati"] == carbon.QUALITA_NON_IDONEA and r["quota_biocarburante_usata_pct"]["diesel"] == 0
assert any("Quota biogenica" in w for w in r["avvertenze"])
# con la voce compilata (override tracciato) la quota entra nel calcolo e la qualita' torna idonea
r_lib = carbon.quantify(groups, energy, carbon.CarbonAssumptions(
    fattori_override={voce_bio["id"]: {"valore": 7.0, "fonte": "test"}}))
assert close(r_lib["baseline_tco2e"], be * 0.93) and r_lib["qualita_dati"] == carbon.QUALITA_IDONEA
assert close(r_bio["baseline_tco2e"], be * 0.93)

# --- 19. Incertezza calcolata (IPCC Approach 1) ---
import math
inc = r["incertezza"]
tab = lib.incertezze()
u_kml = tab["fonti_dati"]["parametro"]["valore_pct"] / 100
u_fe = tab["fattori"]["gasolio_combustione"]["valore_pct"] / 100
assert close(inc["baseline_tco2e"], be * math.sqrt(u_kml ** 2 + u_fe ** 2), tol=1e-3)
u_er = math.sqrt(inc["baseline_tco2e"] ** 2 + inc["progetto_tco2e"] ** 2 + inc["comune_tco2e"] ** 2)
assert close(inc["riduzione_tco2e"], u_er, tol=1e-3)
assert close(inc["sconto_applicato_pct"], u_er / (be - pe) * 100, tol=0.01)
assert all(c["motivazione"] for c in inc["per_fonte"])
for sez in ("fonti_dati", "fattori"):
    assert all(v.get("motivazione") for v in tab[sez].values())
# dati misurati: incertezza piu' bassa della stima con parametro
assert tot["incertezza"]["riduzione_pct_calcolata"] < ep_par["totale"]["incertezza"]["riduzione_pct_calcolata"]
assert r_unc["incertezza"]["metodo"] == "manuale" and r_unc["incertezza"]["sconto_applicato_pct"] == 10

# --- 20. Fattore elettrico in CO2e ---
v_co2e = lib.electricity_location_co2e(2023)
assert v_co2e is not None and v_co2e["valore"] is None and v_co2e["stato"] == "da_compilare" and v_co2e["url"]
assert r["elettricita_gas"] == "co2"
rig = [x for x in r["confine"] if x["ssr"].startswith("Produzione dell'elettricita'")][0]
assert "0,68%" in rig["motivazione"] and "Tab. 1.5" in rig["motivazione"]
try:
    carbon.quantify(groups, energy, carbon.CarbonAssumptions(elettricita_gas="co2e"))
    raise AssertionError("co2e con voce da compilare deve essere rifiutato")
except ValueError:
    pass
r_e = carbon.quantify(groups, energy, carbon.CarbonAssumptions(
    incertezza_metodo="manuale", fattori_override={v_co2e["id"]: {"valore": 0.2363, "fonte": "test"}}))
assert r_e["elettricita_gas"] == "co2e" and close(r_e["progetto_tco2e"], 200 * 365 * 0.2363 / 1000)

# --- 21. Proponente e doppio conteggio ---
prop_dip = {"ragione_sociale": "Alfa Srl", "titolarita_ricarica_domestica": "dipendente",
            "nessun_credito_venduto": True, "nessun_altro_programma": True}
r_dip = carbon.quantify(groups, energy, carbon.CarbonAssumptions(incertezza_metodo="manuale"), proponente=prop_dip)
q_home = 40 / 200
assert close(r_dip["baseline_tco2e"], be * (1 - q_home)) and r_dip["energia_kwh"]["domestica"] == 0
assert close(r_dip["progetto_tco2e"], 160 * 365 * FE_EL / 1000)
assert r_dip["doppio_conteggio"]["quota_esclusa_pct"] == 20.0
r_seg = carbon.quantify(groups, energy, carbon.CarbonAssumptions(incertezza_metodo="manuale", doppio_conteggio_domestica="segnala"),
                        proponente=prop_dip)
assert close(r_seg["baseline_tco2e"], be) and r_seg["doppio_conteggio"]["rischi"]
r_az = carbon.quantify(groups, energy, carbon.CarbonAssumptions(incertezza_metodo="manuale"),
                       proponente={**prop_dip, "titolarita_ricarica_domestica": "azienda"})
assert close(r_az["baseline_tco2e"], be) and r_az["doppio_conteggio"] is None
r_cred = carbon.quantify(groups, energy, carbon.CarbonAssumptions(), proponente={"nessun_credito_venduto": False})
assert r_cred["doppio_conteggio"]["rischi"]
qreq_p = qreq.model_copy(update={"proponente": schemas.CarbonProponente(**prop_dip)})
ev_p = engine.run_carbon_evidence(schemas.CarbonEvidenceRequest(tipo="ex_ante", ex_ante=qreq_p), "test")
assert ev_p["proponente"]["ragione_sociale"] == "Alfa Srl" and ev_p["proponente"]["ruolo_y35"] == "consulente"
assert ev_p["baseline_alternative"]["metodo"] == "piu_conservativa" and ev_p["incertezza"]["per_fonte"]
assert ev_p["hash_input_sha256"] != ev1["hash_input_sha256"]

# --- 22. Documenti per il cliente: Piano di progetto GHG e Relazione asseverata ---
import io
from pypdf import PdfReader
from docx import Document as _Docx
from app.carbon_documenti import piano_di_progetto, relazione_asseverata
from josa_core.report_cliente import genera_docx, genera_pdf


def _testo_doc(d):
    out = []
    for b in d.blocchi:
        out += [b.get("testo", ""), b.get("didascalia", "")] + b.get("voci", []) + b.get("intest", []) + [c for rr in b.get("righe", []) for c in rr]
    return " ".join(out + [str(v) for v in d.meta.values()])


def _testo_docx(dati):
    dd = _Docx(io.BytesIO(dati))
    parti = [p.text for p in dd.paragraphs]
    for t in dd.tables:
        for row in t.rows:
            parti += [c.text for c in row.cells]
    return " ".join(parti)


def _testo_pdf(dati):
    return " ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(dati)).pages)


plan_req = schemas.CarbonProjectPlanRequest(ex_ante=qreq, proponente=schemas.CarbonProponente(**prop_dip),
                                            progetto={"titolo": "Elettrificazione flotta furgoni", "sedi": "Bologna"})
d_plan = piano_di_progetto(plan_req, "test")
t_plan = _testo_doc(d_plan)
for sezione in ("Descrizione del progetto", "Proponente e ruoli", "Confine di progetto", "Scenario di baseline e alternative",
                "Metodo di quantificazione", "Piano di monitoraggio", "Gestione della qualità dei dati e conservazione dei registri",
                "Incertezza", "Versione della metodologia e dei fattori"):
    assert sezione in t_plan, sezione
assert "almeno 5 anni" in t_plan and carbon.DICITURA_METODOLOGIA in t_plan
verifica_dicitura_documento(t_plan, "piano (blocchi)")
pdf_plan = genera_pdf(d_plan)
docx_plan = genera_docx(d_plan)
assert pdf_plan[:4] == b"%PDF" and docx_plan[:2] == b"PK"
verifica_dicitura_documento(_testo_docx(docx_plan), "piano (Word)")
assert not vietate.search(re.sub(r"\s+", " ", _testo_pdf(pdf_plan)))

tecnico = {"nome": "Ing. Mario Rossi", "ordine_ingegneri_di": "Bologna", "numero_iscrizione": "1234/A",
           "polizza_rc_compagnia": "Compagnia Esempio", "polizza_rc_numero": "RC-0001",
           "ruolo_rispetto_al_progetto": "consulente che ha predisposto il calcolo"}
rel_req = schemas.CarbonRelazioneRequest(
    ex_post=schemas.CarbonExPostRequest(gruppi=gruppi, periodi=[periodo_ok], baseline_storica=fc["per_gruppo"],
                                        proponente=schemas.CarbonProponente(**prop_dip)),
    tecnico=tecnico)
d_rel = relazione_asseverata(rel_req, "test")
t_rel = _testo_doc(d_rel)
ev_rel = engine.run_carbon_evidence(schemas.CarbonEvidenceRequest(tipo="ex_post", ex_post=rel_req.ex_post), "test")
for atteso in ("Ing. Mario Rossi", "Ordine degli Ingegneri di", "1234/A", "Compagnia Esempio", "RC-0001",
               "consulente che ha predisposto il calcolo", "Firma", "Timbro", ev_rel["hash_input_sha256"],
               ev_rel["hash_risultato_sha256"], carbon.DICITURA_ASSEVERAZIONE, "Incertezza", "Fonti dati"):
    assert atteso in t_rel, atteso
verifica_dicitura_documento(t_rel, "relazione (blocchi)")
pdf_rel, docx_rel = genera_pdf(d_rel), genera_docx(d_rel)
verifica_dicitura_documento(_testo_docx(docx_rel), "relazione (Word)")
assert not vietate.search(re.sub(r"\s+", " ", _testo_pdf(pdf_rel)))
# il ruolo del tecnico e' obbligatorio
try:
    schemas.CarbonTecnico(**{**tecnico, "ruolo_rispetto_al_progetto": ""})
    raise AssertionError("ruolo del tecnico vuoto accettato")
except ValueError:
    pass

# --- 23. Nuovi endpoint via HTTP ---
if not os.environ.get("ACCESS_PASSWORD"):
    assert c.post("/api/v1/carbon/baseline/import", json={
        "csv_text": csv_fc, "assegnazione_targhe": {"AA111AA": "Last Mile", "BB222BB": "Last Mile"},
        "data_inizio_progetto": "2026-01-01"}).json()["per_gruppo"]["Last Mile"]["n_rifornimenti"] == 5
    # i documenti per il cliente si emettono solo con l'Accesso team Y35
    assert c.post("/api/v1/carbon/project-plan", json=plan_req.model_dump(mode="json")).status_code == 403
    from app import auth as _auth
    tok = _auth.genera_token("int")
    if True:
        rp = c.post("/api/v1/carbon/project-plan", json=plan_req.model_dump(mode="json"), headers={"X-Access-Token": tok})
        assert rp.status_code == 200 and rp.content[:4] == b"%PDF", rp.text[:300]
        rr = c.post("/api/v1/carbon/relazione-asseverata", json={**rel_req.model_dump(mode="json"), "formato": "docx"},
                    headers={"X-Access-Token": tok})
        assert rr.status_code == 200 and rr.content[:2] == b"PK", rr.text[:300]
    print("[api] baseline/import, project-plan, relazione-asseverata ok")

print("OK: Carbon Accounting 1.2.0 — quantificazione, alternative di baseline, baseline storica, quota biogenica, "
      "incertezza, CO2e, doppio conteggio, documenti, evidenze e dicitura verificati.")

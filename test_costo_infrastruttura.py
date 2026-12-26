"""Costo della linea elettrica di sede (dorsale, quadri, cavi, lavoro, scavi) e collegamento
dello studio della chat alle altre pagine.

1. Il computo rifa' il report Muno (dic. 2026, Tab. 17, 20-22): Palazzolo voce per voce,
   Arzignano e Castelfranco sul totale, sezioni della dorsale come nel report.
2. Nella chat la linea entra nel CAPEX e nel business case; il dimensionamento non cambia.
3. Normativa DM 28/10/2025 dalla chat: calcolata solo con i posti auto, altrimenti "da fare".
4. Business report allineato all'analisi calibrata (stesso CAPEX e payback dei risultati).
"""
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from app.chat_analysis import run_chat_analysis
from app.main import app
from josa_core.costo_infrastruttura import costo_infrastruttura, dimensiona_dorsale

# --- 1. Caso Muno ---
# perimetro del report Muno: armadio Enel, dispersori, voci di installazione dei punti e segnaletica
MUNO = dict(nuovo_contatore=True, terra_nuova=True, voci_installazione=True)
pal = costo_infrastruttura(8, 1, 100, 100, dlm=True, **MUNO)
assert abs(pal["totale_eur"] - 49415) <= 50, pal["totale_eur"]                      # Tab. 20
assert abs(pal["quota_fissa_eur"] - 35236) <= 50 and abs(pal["quota_variabile_eur"] - 14181) <= 50
cat = pal["categorie"]
for k, v in {"Quadri": 10587, "Linee elettriche": 9151, "Lavoro elettrico": 6543, "Scavi e opere civili": 18695}.items():
    assert abs(cat[k] - v) <= 10, (k, cat[k], v)
arz = costo_infrastruttura(3, 0, 30, 50, **MUNO)
cas = costo_infrastruttura(2, 0, 20, 50, **MUNO)
assert abs(arz["totale_eur"] - 22519) / 22519 <= 0.03 and abs(cas["totale_eur"] - 20185) / 20185 <= 0.03
tot = pal["totale_eur"] + arz["totale_eur"] + cas["totale_eur"]
assert abs(tot - 92120) / 92120 <= 0.01, tot                                         # Tab. 22
for (p_kw, l_m), s_mm2 in {(70, 100): 95, (30, 100): 50, (30, 50): 25, (20, 50): 16, (100, 100): 95}.items():
    assert dimensiona_dorsale(p_kw, l_m)["sezione_mm2"] == s_mm2, (p_kw, l_m)          # Tab. 17
assert costo_infrastruttura(0, 0, 50)["totale_eur"] == 0
assert "x (FG16R16" in dimensiona_dorsale(400, 50)["cavo"], "oltre 240 mm² cavi in parallelo"
std = costo_infrastruttura(8, 1, 100, 100, dlm=True)
assert std["totale_eur"] < pal["totale_eur"] - 4000, "senza Enel, terra, voci dei punti e segnaletica costa meno"
print(f"[muno] Palazzolo {pal['totale_eur']:,.0f} € (report 49.415), tre sedi {tot:,.0f} € (report 92.120)")

# --- 2. Chat: linea nel CAPEX, dimensionamento invariato ---
# PHEV dei casi reali: le auto del cliente (12 kWh utili, circa 70 km), non lo standard Y35 di 105 km
caso_a = dict(autonomia_elettrica_km_phev=70.6, n_veicoli=44, n_phev=41, n_bev=3, km_giornalieri=108, profilo="Office", finestra_inizio="08:00",
              finestra_fine="18:00", pct_casa=0, p_rete_kw=100, prezzo_energia_aziendale_eur_kwh=0.32,
              prezzo_energia_pubblica_eur_kwh=0.66, prezzo_carburante_eur_l=1.80, presenza_pct=90)
s = run_chat_analysis(caso_a)["sedi"][0]
assert 13 <= s["configurazione_raccomandata"]["Colonnina AC trifase"] <= 16
assert s["infrastruttura_eur"] > 0 and abs(s["capex_eur"] - s["capex_hardware_eur"] - s["infrastruttura_eur"]) < 1
assert s["infrastruttura"]["min_eur"] < s["infrastruttura_eur"] < s["infrastruttura"]["max_eur"]
assert s["normativa"] is None, "senza posti auto la normativa resta da fare"
s100 = run_chat_analysis(dict(caso_a, lunghezza_dorsale_m=100))["sedi"][0]
assert s100["infrastruttura_eur"] > s["infrastruttura_eur"], "dorsale piu' lunga, linea piu' cara"
sp = run_chat_analysis(dict(caso_a, costo_infrastruttura_eur=30000))["sedi"][0]
assert sp["infrastruttura_eur"] == 30000 and sp["infrastruttura"]["da_preventivo"]
print(f"[chat] caso A: {s['configurazione_raccomandata']}, linea {s['infrastruttura_eur']:,.0f} €, "
      f"CAPEX {s['capex_eur']:,.0f} €, payback {s['business_case']['payback_mesi']} mesi")

# --- 3. Normativa dalla chat ---
sn = run_chat_analysis(dict(caso_a, n_posti_auto=120))["sedi"][0]
n = sn["normativa"]
assert n and n["posti_auto"] == 120 and n["confronto_con_configurazione"]["conforme_su_soglia_aggregata"]
multi = run_chat_analysis(dict(profilo="Office", finestra_inizio="08:00", finestra_fine="17:00", sedi=[
    dict(nome="A", n_phev=10, n_bev=0, km_giornalieri=60, p_rete_kw=50, n_posti_auto=80),
    dict(nome="B", n_phev=4, n_bev=0, km_giornalieri=40, p_rete_kw=30)]))
assert multi["sedi"][0]["normativa"]["posti_auto"] == 80 and multi["sedi"][1]["normativa"] is None
print(f"[normativa] 120 posti: almeno {n['punti_tipologia_a_applicabili_oggi']} punti, soglia rispettata")

# --- 4. Endpoint e business report allineato ---
c = TestClient(app)
pu = jsonable_encoder(s["payload_usato"])
r = c.post("/api/v1/costo-infrastruttura", json={"config": s["configurazione_raccomandata"],
                                                 "catalogo_hardware": pu["catalogo_hardware"], "policy": pu["policy"]})
assert r.status_code == 200 and abs(r.json()["totale_eur"] - s["infrastruttura_eur"]) < 1
assert c.post("/api/v1/costo-infrastruttura", json={"config": {}}).status_code == 422
bc = s["business_case"]
req = dict(gruppi=pu["gruppi"], catalogo_hardware=pu["catalogo_hardware"], policy=pu["policy"],
           config=s["configurazione_raccomandata"], budget_max_eur=pu["budget_max_eur"],
           analisi_calibrata=dict(capex_eur=s["capex_eur"], capex_hardware_eur=s["capex_hardware_eur"],
                                  infrastruttura_eur=s["infrastruttura_eur"], risparmio_a_regime_eur=s["economia"]["risparmio_a_regime_eur"],
                                  payback_mesi=bc["payback_mesi"], van_eur=bc["van_eur"], copertura_pct=s["copertura_pct"],
                                  verifica_superata=True, budget_indicato=False))
br = c.post("/api/v1/business-report", json=req).json()
assert br["capex_totale_eur"] == s["capex_eur"] and br["npv_eur"] == bc["van_eur"]
assert br["simple_payback_anni"] == round(bc["payback_mesi"] / 12, 2) and br["budget_ratio_pct"] is None
assert br["status"]["copertura"] == "OK"
del req["analisi_calibrata"]
bg = c.post("/api/v1/business-report", json=req).json()
assert bg["infrastruttura_eur"] > 0, "percorso guidato: CAPEX del report con la linea elettrica"
print(f"[business report] dalla chat CAPEX {br['capex_totale_eur']:,.0f} €, payback {br['simple_payback_anni']} anni "
      f"= risultati; percorso guidato con linea {bg['infrastruttura_eur']:,.0f} €")
print("OK costo infrastruttura e studio collegato")

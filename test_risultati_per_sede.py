"""Risultati per sede (non cumulati): ogni sede ha CAPEX, risparmio, rientro, VAN a 5 e 10 anni e
CO2 sue; le sedi sommano al totale di gruppo, che non cambia."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.chat_analysis import run_chat_analysis

# Caso D (Muno): tre sedi, rampa standard 30/90/100
MUNO = dict(profilo="Office", finestra_inizio="08:00", finestra_fine="17:30", notte_in_sede=False,
            prezzo_energia_aziendale_eur_kwh=0.25, prezzo_energia_domestica_eur_kwh=0.25,
            prezzo_energia_pubblica_eur_kwh=0.69, prezzo_carburante_eur_l=1.557, consumo_carburante_l100km=7.4,
            consumo_kwh_km_bev=0.20, consumo_kwh_km_phev=0.20, presenza_pct=80, pct_casa=0,
            sedi=[dict(nome="Palazzolo", n_phev=14, n_bev=5, km_giornalieri_phev=74, km_giornalieri_bev=122,
                       km_giornalieri=86, p_rete_kw=50, lunghezza_dorsale_m=100, autonomia_elettrica_km_phev=60),
                  dict(nome="Arzignano", n_phev=1, n_bev=4, km_giornalieri_phev=97, km_giornalieri_bev=120,
                       km_giornalieri=116, p_rete_kw=30, lunghezza_dorsale_m=50, autonomia_elettrica_km_phev=60),
                  dict(nome="Castelfranco", n_phev=0, n_bev=3, km_giornalieri_bev=116, km_giornalieri=116,
                       p_rete_kw=20, lunghezza_dorsale_m=50)],
            autonomia_elettrica_km_phev=60)
out = run_chat_analysis(MUNO)
from app.report_cliente import costruisci_report
_doc = costruisci_report(out, dict(ragione_sociale="Caso D"))
_tabs = [b for b in _doc.blocchi if b["t"] == "tab" and ("Risultati per sede" in b["didascalia"] or "di ogni sede da sola" in b["didascalia"])]
assert len(_tabs) == 2 and [r[0] for r in _tabs[0]["righe"]] == ["Palazzolo", "Arzignano", "Castelfranco", "Totale gruppo"]
g, ps = out["gruppo"], out["gruppo"]["per_sede"]
assert [r["nome"] for r in ps] == ["Palazzolo", "Arzignano", "Castelfranco"]
pal = ps[0]
assert pal["payback_mesi"] == 54 and abs(pal["van_eur"] + 5379) <= 50 and abs(pal["van_10_anni_eur"] - 34671) <= 50, pal
assert abs(sum(r["van_eur"] for r in ps) - g["business_case"]["van_eur"]) <= 2
assert abs(sum(r["van_10_anni_eur"] for r in ps) - g["business_case"]["van_10_anni_eur"]) <= 2
assert abs(sum(r["capex_eur"] for r in ps) - g["capex_eur"]) <= 2
assert abs(sum(r["co2_netta_t_anno"] for r in ps) - g["co2_netta_t_anno"]) <= 0.05
assert ps[2]["van_10_anni_eur"] < 0 and ps[2]["payback_mesi"] is None and ps[2]["payback_esteso_mesi"] > 60

# Calendario delle conversioni solo per la flotta: le sedi lo seguono e sommano al totale
CAL = dict(profilo="Office", finestra_inizio="08:30", finestra_fine="16:30", notte_in_sede=False,
           prezzo_energia_aziendale_eur_kwh=0.25, prezzo_carburante_eur_l=2.0, pct_casa=0,
           conversioni_per_anno=[4, 4, 2],
           sedi=[dict(nome="Nord", n_bev=6, n_phev=0, km_giornalieri_bev=90, p_rete_kw=60),
                 dict(nome="Sud", n_bev=4, n_phev=0, km_giornalieri_bev=60, p_rete_kw=40)])
out = run_chat_analysis(CAL)
g = out["gruppo"]
assert g["business_case"]["da_calendario_nlt"]
for s in out["sedi"]:
    assert s["business_case"].get("calendario_di_flotta"), s["nome"]
    assert s["business_case"]["rampa_adozione"] == g["business_case"]["rampa_adozione"]
assert abs(sum(s["business_case"]["van_eur"] for s in out["sedi"]) - g["business_case"]["van_eur"]) <= 3
assert any(x.startswith("Risultati per sede:") for x in out["ipotesi"])
print("risultati per sede OK")

# Sedi con meno di 5 colonnine e distanza dal quadro non indicata: linea = quota budgettaria
# di 1.500 € a colonnina nuova (tabella ipotesi); con la distanza indicata vale il computo
import copy
piccole = copy.deepcopy(MUNO)
for s in piccole["sedi"][1:]:
    s.pop("lunghezza_dorsale_m")
out = run_chat_analysis(piccole)
linee = {s["nome"]: s["infrastruttura"] for s in out["sedi"]}
assert linee["Arzignano"]["forfait_sede_piccola"] and linee["Arzignano"]["totale_eur"] == 6000
assert linee["Castelfranco"]["totale_eur"] == 4500
assert not linee["Palazzolo"].get("forfait_sede_piccola") and linee["Palazzolo"]["totale_eur"] > 40000
assert any("quota budgettaria" in x for x in out["ipotesi"])
assert all(s["adeguamento_rete_eur"] == 0 for s in out["sedi"])
_doc = costruisci_report(out, dict(ragione_sociale="Caso D"))
assert any(b["t"] == "p" and "quota budgettaria" in b["testo"] for b in _doc.blocchi)
print("quota budgettaria sedi piccole OK")

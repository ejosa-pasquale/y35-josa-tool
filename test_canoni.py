"""Canoni di noleggio: elettrica o plug-in (Pasquale, 27/12/2026).

1. Soglia nel report: fino a quanti euro al mese di canone in piu' l'elettrica conviene sulla
   plug-in, colonnine in piu' comprese (VAN a 5 anni della flotta tutta elettrica = VAN con le
   plug-in), con le plug-in caricate ogni giorno e come le auto aziendali reali.
2. Canoni offerti al cliente (chat o foglio Auto dell'Excel): auto per auto chi conviene."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import chat_analysis as CA
from app import report_cliente as R

# 1. Soglia: scomposizione esatta (carburante ed energia + colonnine = canone massimo) e VAN in pari
righe = [{"van5": 20000.0, "energia": 25000.0}, {"van5": -50000.0, "energia": 5000.0}, {"van5": 70000.0, "energia": 47000.0}]
rampa, tasso, n = [0.3, 0.9, 1.0], 0.10, 40
sc = R.soglie_canone(righe, n, rampa, tasso)
fatt = sum(12 * n * (rampa[t] if t < 3 else 1.0) / 1.1 ** (t + 1) for t in range(5))
for k, rif in (("piano", righe[0]), ("reale", righe[1])):
    x = sc[k]
    assert abs(x["canone_in_piu_max_eur_mese"] * fatt - (70000 - rif["van5"])) < 1.0 * fatt / 100
    assert abs(x["energia_eur_mese"] + x["colonnine_eur_mese"] - x["canone_in_piu_max_eur_mese"]) < 0.02
assert sc["piano"]["energia_eur_mese"] == round((47000 - 25000) / 12 / 40, 2)
assert sc["reale"]["canone_in_piu_max_eur_mese"] > sc["piano"]["canone_in_piu_max_eur_mese"]
assert R.soglie_canone(righe, 0, rampa, tasso) is None
# contro l'auto di oggi: elettrica - plug-in = soglia elettrica/plug-in
sc2 = R.soglie_canone(righe, n, rampa, tasso, n_tot=50)
o = sc2["oggi"]
assert abs(o["elettrica_eur_mese"] * 50 / 40 * fatt - 70000) < fatt / 100 * 50 / 40
assert abs(o["elettrica_eur_mese"] - o["plugin_piano_eur_mese"] - sc2["piano"]["canone_in_piu_max_eur_mese"]) < 0.02
print("soglia: carburante ed energia + colonnine = canone massimo, VAN in pari OK")

# 2. Canoni dalla chat: due offerte, una con pochi km e una con tanti
PROF = dict(n_phev=4, n_bev=2, km_giornalieri=60, profilo="Office", finestra_inizio="08:00", finestra_fine="17:00",
            pct_casa=0, p_rete_kw=50, autonomia_elettrica_km_phev=70, km_dispersione_cv=0,
            modelli=[{"nome": "Auto da 15.000 km", "n": 2, "km_anno": 15000, "canone_phev_mese_eur": 600, "canone_bev_mese_eur": 650},
                     {"nome": "Auto da 40.000 km", "n": 2, "km_anno": 40000, "canone_phev_mese_eur": 600, "canone_bev_mese_eur": 650},
                     {"nome": "Solo ICE", "canone_ice_mese_eur": 500}])
an = CA.run_chat_analysis(PROF)
ca = an["sedi"][0]["canoni_auto"]
assert [r["auto"] for r in ca] == ["Auto da 15.000 km", "Auto da 40.000 km"], ca
basso, alto = ca
assert basso["canone_in_piu_eur_mese"] == 50 and abs(basso["km_anno"] - 15000) <= 1 and abs(alto["km_anno"] - 40000) <= 1
# con piu' km la plug-in va di piu' a carburante: l'elettrica risparmia di piu'
assert alto["elettrica_risparmia_eur_mese"] > basso["elettrica_risparmia_eur_mese"] > 0
# plug-in reali (15% dei km in elettrico): l'elettrica risparmia ancora di piu'
assert basso["elettrica_risparmia_reale_eur_mese"] > basso["elettrica_risparmia_eur_mese"]
# stesso calcolo della tabella per km della sede
p = CA.profile_to_analysis_payload(PROF)
c = CA._costo_anno_plugin_elettrica(p["sedi"][0], p["economia"], 50)
fx = an["sedi"][0]["fascia_elettrica_plugin"]["righe"][1]
assert fx["km_giorno"] == 50 and abs(fx["elettrica_meno_plugin_eur_anno"] - (c["plugin_eur_anno"] - c["elettrica_eur_anno"])) <= 1
print("canoni dalla chat: km dell'auto, due ipotesi per la plug-in OK", basso["elettrica_risparmia_eur_mese"],
      alto["elettrica_risparmia_eur_mese"])

# 3. Esito auto per auto, con la quota delle colonnine in piu'
cfr = {"soglie_canone": {"auto_convertite": 4, "piano": {"energia_eur_mese": 0, "colonnine_eur_mese": -10.0, "canone_in_piu_max_eur_mese": 0},
                         "reale": {"energia_eur_mese": 0, "colonnine_eur_mese": -10.0, "canone_in_piu_max_eur_mese": 0}},
       "quota_reale_pct": 15}
x = R.confronto_canoni(an, cfr)
for r in x["righe"]:
    m = r["elettrica_risparmia_eur_mese"] - 10.0 - 50
    assert abs(r["margine_eur_mese"] - m) < 0.02
    assert r["esito"] == ("Elettrica" if r["margine_eur_mese"] >= 0 and r["margine_reale_eur_mese"] >= 0 else
                          "Plug-in" if r["margine_reale_eur_mese"] < 0 else "Elettrica se le plug-in caricano poco")
senza = R.confronto_canoni(an, None)
assert not senza["colonnine_comprese"] and senza["righe"][0]["margine_eur_mese"] == round(basso["elettrica_risparmia_eur_mese"] - 50, 2)
print("esito auto per auto OK", [(r["auto"], r["margine_eur_mese"], r["margine_reale_eur_mese"], r["esito"]) for r in x["righe"]])

# 4. Report: soglia nel sommario e nella sezione, tabella delle offerte
doc = R.costruisci_report(an, dict(ragione_sociale="Prova", data_emissione="2026-12-27"), confronto=True)
testi = [b.get("testo") or "" for b in doc.blocchi if b["t"] == "p"]
didas = [b.get("didascalia") or "" for b in doc.blocchi if b["t"] == "tab"]
assert any(t.startswith("Risparmio e rientro sono calcolati a parità di canone") for t in testi)   # sommario
assert not any("al massimo" in t and "canone" in t for t in testi)          # niente soglia massima nel report
tv = next(b for b in doc.blocchi if b["t"] == "tab" and "Guadagno che resta al cliente" in (b.get("didascalia") or ""))
assert tv["righe"][0][0] == "Canone uguale a oggi" and "€\u00a0300" in tv["righe"][1][0] and "€\u00a0600" in tv["righe"][2][0]   # canone ICE del cliente: 500 al mese
assert any("Canoni offerti al cliente" in t for t in didas)
print("report: soglia e offerte OK")

# 5. Foglio Auto dell'Excel: le due colonne dei canoni arrivano alle righe della flotta
from josa_core.modelli_auto.modello_excel import genera_modello, leggi_modello
r = leggi_modello(genera_modello(esempio=True))
golf = next(x for x in r["profilo"]["flotta_modelli"] if x["testo"] == "Volkswagen Golf eHybrid")
assert golf["canone_phev_mese_eur"] == 560 and golf["canone_bev_mese_eur"] == 610
pr = r["profilo"]
righe_mi = CA._righe_canoni(pr, pr["sedi"][0], "Milano", ["Milano", "Bologna"])
righe_bo = CA._righe_canoni(pr, pr["sedi"][1], "Bologna", ["Milano", "Bologna"])
assert [x["testo"] for x in righe_mi] == ["Volkswagen Golf eHybrid", "BMW X1 xDrive30e"] and righe_bo == []
print("Excel: canoni plug-in ed elettrica per auto OK")

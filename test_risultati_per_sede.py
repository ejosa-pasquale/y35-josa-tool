"""Risultati per sede (non cumulati): ogni sede ha CAPEX, risparmio, rientro, VAN a 5 e 10 anni e
CO2 sue; le sedi sommano al totale di gruppo, che non cambia."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.chat_analysis import run_chat_analysis

# Caso D (Muno): tre sedi, rampa standard 30/90/100. Valori di riferimento calcolati con il solo
# casa-lavoro (i km del report Muno); l'uso promiscuo standard e' provato in test_uso_auto.py
MUNO = dict(uso_auto="casa_lavoro", km_dispersione_cv=0, carburante_iva_inclusa=False, profilo="Office", finestra_inizio="08:00", finestra_fine="17:30", notte_in_sede=False,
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
# benzina delle PHEV a batteria scarica: standard MIMIT senza IVA (1,529 EUR/l), dal 26/12/2026
# costi standard senza IVA (colonnine, linea delle sedi piccole: listini IVA inclusa / 1,22), dal 26/12/2026
# con il 60% di IVA non detraibile e la manutenzione delle colonnine nuove tolta ogni anno (27/12/2026)
# consumo delle PHEV a batteria scarica scalato sul consumo reale delle auto di oggi (7,4 contro 6,9 l/100 km), 27/12/2026
assert pal["payback_mesi"] == 41 and abs(pal["van_eur"] - 13398) <= 50 and abs(pal["van_10_anni_eur"] - 59135) <= 50, pal
assert abs(sum(r["van_eur"] for r in ps) - g["business_case"]["van_eur"]) <= 2
assert abs(sum(r["van_10_anni_eur"] for r in ps) - g["business_case"]["van_10_anni_eur"]) <= 2
assert abs(sum(r["capex_eur"] for r in ps) - g["capex_eur"]) <= 2
assert abs(sum(r["co2_netta_t_anno"] for r in ps) - g["co2_netta_t_anno"]) <= 0.05
assert out["sedi"][2]["infrastruttura"]["sede_piccola"] and ps[2]["payback_esteso_mesi"] is not None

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
assert linee["Arzignano"]["forfait_sede_piccola"] and abs(linee["Arzignano"]["totale_eur"] - 4 * 1229.51) < 0.05   # 1.500 EUR IVA inclusa / 1,22 a colonnina
assert abs(linee["Castelfranco"]["totale_eur"] - 3 * 1229.51) < 0.05
assert not linee["Palazzolo"].get("forfait_sede_piccola") and linee["Palazzolo"]["totale_eur"] > 30000
assert any("quota budgettaria" in x for x in out["ipotesi"])
assert all(s["adeguamento_rete_eur"] == 0 for s in out["sedi"])
_doc = costruisci_report(out, dict(ragione_sociale="Caso D"))
assert any(b["t"] == "p" and "quota budgettaria" in b["testo"] for b in _doc.blocchi)
print("quota budgettaria sedi piccole OK")

# Linea graduale tra 5 e 7 colonnine, e computo voce per voce con le risposte sul cantiere
from app.chat_analysis import _infrastruttura
_s = out["sedi"][0]
_base = dict(catalogo_hardware=_s["payload_usato"]["catalogo_hardware"], policy=_s["payload_usato"]["policy"])
_ac = next(iter(_s["configurazione_raccomandata"]))
_lin = {n: _infrastruttura({_ac: n}, {_ac: n}, _base)["totale_eur"] for n in range(1, 11)}
assert abs(_lin[4] - 4 * 1229.51) < 0.05 and _lin[4] < _lin[5] < _lin[6] < _lin[7] < _lin[8] < _lin[9]
assert max(_lin[n + 1] - _lin[n] for n in range(1, 10)) < 6500, _lin          # niente salto a 5 colonnine
_v8 = _infrastruttura({_ac: 8}, {_ac: 8}, dict(_base, lunghezza_dorsale_m=30))["totale_eur"]
assert abs(_lin[8] - _v8) < 1                                                   # da 8 in su: computo pieno
_terra = _infrastruttura({_ac: 3}, {_ac: 3}, dict(_base, tipo_scavo="Terra"))
assert _terra["metodo_linea"].startswith("voce per voce") and _terra["risposte_cantiere"]["tipo_scavo"] == "terra"
_can = _infrastruttura({_ac: 8}, {_ac: 8}, dict(_base, tipo_scavo="canalina già presente"))["totale_eur"]
_q = _infrastruttura({_ac: 8}, {_ac: 8}, dict(_base, quadro_capiente=True))["totale_eur"]
assert _can < _v8 and _q < _v8
print("linea graduale e domande sul cantiere OK")

# Sede piccola con dati del cantiere: un quadretto, niente armadio Enel, terra e segnaletica esistenti,
# niente voci gia' nell'installazione della colonnina
_p4 = _infrastruttura({_ac: 4}, {_ac: 4}, dict(_base, lunghezza_dorsale_m=20, tipo_scavo="canalina"))
_nomi = " ".join(v["voce"] for v in _p4["voci"])
assert _p4["sede_piccola"] and 4000 < _p4["totale_eur"] < 7000, _p4["totale_eur"]
for _x in ("Quadro di campo", "Armadio", "Dispersori", "Segnaletica", "Protezioni di punto", "Basamenti dei punti", "Collaudo"):
    assert _x not in _nomi, _x
_w = [_infrastruttura({_ac: n}, {_ac: n}, dict(_base, lunghezza_dorsale_m=20, tipo_scavo="canalina"))["totale_eur"] for n in range(1, 11)]
assert all(b > a for a, b in zip(_w, _w[1:])) and max(b - a for a, b in zip(_w, _w[1:])) < 6000, _w
print("sede piccola con dati del cantiere OK")

# Quota della linea nelle sedi piccole: vale entro 10 m dal contatore; oltre, computo voce per voce
vicine = copy.deepcopy(MUNO)
for s in vicine["sedi"][1:]:
    s["lunghezza_dorsale_m"] = 8
out_v = run_chat_analysis(vicine)
lv = {s["nome"]: s["infrastruttura"] for s in out_v["sedi"]}
assert lv["Arzignano"]["forfait_sede_piccola"] and abs(lv["Arzignano"]["totale_eur"] - 4 * 1229.51) < 0.05
assert not linee["Palazzolo"].get("forfait_sede_piccola")
print("quota della linea entro 10 m OK")

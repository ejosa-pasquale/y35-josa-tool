"""Uso dell'auto (Pasquale, 27/12/2026): casa-lavoro, promiscuo (standard) e commerciale.

I km annui reali del cliente sono il totale (niente doppio conteggio); i km del giorno tipo
dimensionano. Il lunedi' le auto senza wallbox ricaricano in sede i km del weekend, dentro la
stessa verifica settimanale. Le ore di sosta per strada non entrano nel risparmio."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import schemas
from app.chat_analysis import _risparmio_annuo
from app.engine import _dividi_gruppo_giorno
from josa_core import uso_auto
from josa_core.chat_engine import profile_to_analysis_payload

BASE = dict(n_phev=10, n_bev=10, km_giornalieri=60, profilo="Office", finestra_inizio="08:00",
            finestra_fine="17:00", pct_casa=0, p_rete_kw=100, autonomia_elettrica_km_phev=70,
            km_dispersione_cv=0)   # qui si prova l'uso dell'auto; i km diversi tra le auto in test_km_tra_auto.py


def econ(**k):
    p = profile_to_analysis_payload(dict(BASE, **k))
    return p, _risparmio_annuo(p["sedi"][0], p["economia"])


# 1. Standard = promiscuo: ai km del casa-lavoro si aggiungono weekend e ferie (5.260 km per auto)
p0, e_cl = econ(uso_auto="casa_lavoro")
p1, e_pr = econ()
assert p1["economia"]["uso_auto"] == "promiscuo" and not p1["economia"]["uso_auto_indicato"]
assert e_cl["km_convertiti_anno"] == 20 * 60 * 220 and e_cl["km_weekend_anno"] == 0
assert abs(e_pr["km_convertiti_anno"] - 20 * (60 * 220 + 5260)) <= 1
assert any("uso delle auto non indicato" in x for x in p1["ipotesi"])
# casa-lavoro: nessun giorno speciale nella verifica (calcolo di prima)
assert "giorni_speciali" not in p0["sedi"][0]["policy"]
print("standard promiscuo: +5.260 km di weekend e ferie per auto OK")

# 2. Senza wallbox la PHEV fa il weekend quasi tutto a benzina, l'elettrica in elettrico: il
#    vantaggio dell'elettrica cresce con l'uso promiscuo
q_cl, q_pr = e_cl["quota_elettrica_phev_pct"], e_pr["quota_elettrica_phev_pct"]
assert q_cl == 100.0 and q_pr < 85.0, (q_cl, q_pr)
pb = e_pr["per_auto"]["BEV"]
assert pb["km_elettrici_anno"] == pb["km_anno"]
print(f"PHEV senza wallbox: quota elettrica {q_cl:.0f}% -> {q_pr:.0f}% OK")

# 3. Lunedi' in sede: le auto senza wallbox ricaricano i km del giorno piu' quelli del weekend
sp = p1["sedi"][0]["policy"]["giorni_speciali"]
wk = uso_auto.km_weekend_medio(uso_auto.giorni_tipo("promiscuo", 60, 220))
assert abs(wk - 105.2) < 0.1 and sp["BEV"][0] == [[1.0, round(60 + wk, 1)]] and sp["BEV"][1:] == [[], [], [], []]
schemas.EnginePolicy(**p1["sedi"][0]["policy"])     # il campo passa la validazione
print("lunedi' in sede nella verifica settimanale OK")

# 4. Km annui reali: sono il totale, non si aggiunge niente sopra (nessun doppio conteggio)
_, e_anno = econ(km_anno=25000)
assert abs(e_anno["km_convertiti_anno"] - 20 * 25000) <= 1, e_anno["km_convertiti_anno"]
_, e_spesa = econ(spesa_carburante_eur_anno=40000)
assert e_spesa["km_weekend_anno"] == 0 and e_spesa["km_convertiti_anno"] == 20 * 60 * 220
print("km annui reali e spesa reale: nessun km aggiunto OK")

# 5. Commerciale: 58% dei km in 65 giorni lunghi; oltre 250 km l'elettrica ricarica alla colonnina
#    veloce; le ore di sosta sono indicate ma non entrano nel risparmio
_, e_co = econ(uso_auto="commerciale", km_anno=30000)
assert abs(e_co["km_convertiti_anno"] - 20 * 30000) <= 1
assert e_co["kwh_ricarica_veloce_anno"] > 0 and e_co["soste_ricarica_strada_anno"] == 10 * 25
assert e_co["ore_sosta_ricarica_anno"] == 0.5 * e_co["soste_ricarica_strada_anno"]
lunghi = [g for g in e_co["per_auto"]["BEV"]["giorni"] if g["tipo"] == "lungo"]
assert sum(g["giorni"] for g in lunghi) == 65
assert abs(sum(g["km"] * g["giorni"] for g in lunghi) - 0.58 * 30000) < 5      # km arrotondati a 0,1
print("commerciale: giorni lunghi, ricarica veloce e soste OK")

# 6. Verifica settimanale: il gruppo si divide solo nel giorno indicato, i veicoli tornano
g = schemas.FleetGroup(gruppo="BEV", profilo="Office", n_veicoli=10, km_per_giro=60, giri_per_veicolo_giorno=1, consumo_kwh_km=0.18,
                       batteria_kwh=70, ricarica_domestica=True, pct_veicoli_con_casa=30, contemporanei_max=10)
parti = _dividi_gruppo_giorno(g, [[1.0, 165.2]])
assert sum(x.n_veicoli for x in parti) == 10
assert [(x.n_veicoli, x.km_per_giro, x.pct_veicoli_con_casa) for x in parti] == [(3, 60, 100.0), (7, 165.2, 0.0)]
print("divisione del gruppo nel giorno speciale OK")

# 7. Km annui molto sopra il casa-lavoro: weekend fino allo standard, il resto trasferte nei giorni lavorativi
_, e_big = econ(km_anno=25000)
gg = e_big["per_auto"]["BEV"]["giorni"]
assert any(g["tipo"] == "lungo" and g["giorni"] == 65 for g in gg)
assert abs(sum(g["km"] * g["giorni"] for g in gg if g["tipo"] == "weekend") - 5260) < 5
print("km annui oltre lo standard: trasferte nei giorni lavorativi OK")

"""Calibrazioni dai casi reali (dicembre 2026, decise da Pasquale):

1. Linea elettrica senza doppio conteggio: quando il tool stima la linea (dorsale, quadri,
   distribuzione, DLM) non somma l'adeguamento standard "rete interna" dei report A e B, che e'
   la stessa opera. Distanza cabina/contatore chiesta in chat; senza, dorsale di 30 m e punti in
   fila, dichiarati nelle ipotesi.
2. Wallbox domestiche nel CAPEX solo se le paga l'azienda.
3. Calendario NLT: rientro contato mese per mese sulle scadenze; cash flow, investimento e
   veicoli convertiti anno per anno.
4. Cambio auto: 60 min di default, 30 min con rotazione gestita (notifiche del CPMS).
"""
from app.chat_analysis import (_flussi_mensili, _payback_da_mensili, _piano_temporale, run_chat_analysis)

# --- 1. Caso A (GVS): linea al posto dei 50.000 € standard ---
# PHEV dei casi reali: le auto del cliente (12 kWh utili: circa 70 km a 0,17 kWh/km, 60 km a 0,20), non lo standard Y35 di 105 km
caso_a = dict(autonomia_elettrica_km_phev=70.6, n_veicoli=44, n_phev=41, n_bev=3, km_giornalieri=108, profilo="Office", finestra_inizio="08:00",
              finestra_fine="18:00", pct_casa=0, p_rete_kw=100, prezzo_energia_aziendale_eur_kwh=0.32,
              prezzo_energia_pubblica_eur_kwh=0.66, prezzo_carburante_eur_l=1.80, presenza_pct=90)
out = run_chat_analysis(caso_a)
s, bc = out["sedi"][0], out["gruppo"]["business_case"]
assert s["adeguamento_rete_eur"] == 0 and s["infrastruttura"]["dorsale"]["lunghezza_m"] == 30
assert abs(s["capex_eur"] - s["capex_hardware_eur"] - s["infrastruttura_eur"]) < 1
assert any("30 m" in x and "in fila" in x for x in out["ipotesi"])
assert any("fornitura con il distributore" in x for x in out["ipotesi"])
assert bc["payback_mesi"] <= 46, "senza doppio conteggio il rientro non supera quello del report (46 mesi)"
print(f"[caso A] CAPEX {s['capex_eur']:,.0f} € (punti {s['capex_hardware_eur']:,.0f} + linea {s['infrastruttura_eur']:,.0f}), "
      f"rete 0, payback {bc['payback_mesi']} mesi (report 46, con 103.000 € e risparmio 33.719)")
# distanza indicata: vale quella; adeguamento indicato dall'utente: resta
out = run_chat_analysis(dict(caso_a, lunghezza_dorsale_m=80, adeguamento_rete_eur=15000))
s = out["sedi"][0]
assert s["infrastruttura"]["dorsale"]["lunghezza_m"] == 80
# aumento di potenza indicato: resta in evidenza; nel piano solo se con il DLM la potenza non basta (Pasquale, 31/12/2026)
af = s["adeguamento_fornitura"]
assert af["indicato_eur"] == 15000 and (s["adeguamento_rete_eur"] == 15000) == af["necessario"]
assert not any("distanza non indicata" in x for x in out["ipotesi"])

# --- 2. Wallbox domestiche: nel CAPEX solo se le paga l'azienda ---
base = dict(n_bev=20, km_giornalieri=80, profilo="Office", finestra_inizio="09:00", finestra_fine="17:00",
            pct_casa=50, p_rete_kw=60)
paga = run_chat_analysis(base)["gruppo"]
dip = run_chat_analysis(dict(base, wallbox_a_carico_azienda=False))
assert paga["n_wallbox_casa"] == 10 and abs(paga["capex_wallbox_casa_eur"] - 10 * 1639.34) < 0.5   # 2.000 EUR IVA inclusa / 1,22
assert dip["gruppo"]["n_wallbox_casa"] == 10 and dip["gruppo"]["capex_wallbox_casa_eur"] == 0
assert abs(dip["gruppo"]["capex_eur"] - (paga["capex_eur"] - 10 * 1639.34)) < 0.01
assert any("a carico dei dipendenti" in x for x in dip["ipotesi"])
print("[wallbox] a carico dei dipendenti: fuori dal CAPEX, stesse wallbox nel dimensionamento")

# --- 3. Calendario NLT: rientro mensile, numeri anno per anno ---
mesi = [6.0, 18.0]
rampa, capex_anni = _piano_temporale(mesi, 0, 2, 1000.0)
f = _flussi_mensili(mesi, 2, 1200.0, capex_anni)
annui = [sum(f[12 * a:12 * (a + 1)]) for a in range(5)]
attesi = [1200.0 * r - (capex_anni[a] if a < len(capex_anni) else 0) for a, r in enumerate(list(rampa) + [1.0] * 5)][:5]
assert all(abs(x - y) < 1e-6 for x, y in zip(annui, attesi)), "i mesi sommano agli stessi flussi annui"
assert _payback_da_mensili([-100.0] + [10.0] * 20) == 11
caso_c = dict(profilo="Office", finestra_inizio="08:30", finestra_fine="16:30", notte_in_sede=False,
              prezzo_energia_aziendale_eur_kwh=0.25, prezzo_carburante_eur_l=2.20, presenza_pct=90,
              adeguamento_rete_nel_payback=False,
              sedi=[dict(nome="Sede 1", n_bev=12, km_giornalieri=150, pct_casa=0, p_rete_kw=100,
                         scadenze_nlt_mesi=[10, 11, 11, 22, 22, 23, 23, 34, 35, 35, 46, 47])])
bc = run_chat_analysis(caso_c)["gruppo"]["business_case"]
assert bc["da_calendario_nlt"] and bc["payback_metodo"] == "mensile"
assert bc["veicoli_convertiti_per_anno"] == [3, 4, 3, 2, 0]
assert len(bc["flussi_mensili_eur"]) == 60 and _payback_da_mensili(bc["flussi_mensili_eur"]) == bc["payback_mesi"]
print(f"[calendario] scadenze a fine anno: rientro {bc['payback_mesi']} mesi contato mese per mese, "
      f"veicoli per anno {bc['veicoli_convertiti_per_anno']}, investimento per anno {bc['capex_per_anno_eur']}")

# --- 4. Cambio auto: 60 min di default, 30 con rotazione gestita (caso D, Muno: report 7 / 3 / 2) ---
# km uguali per auto del gruppo, come nel report Muno (i km diversi tra le auto: test_km_tra_auto.py)
com = dict(km_dispersione_cv=0, uso_auto="casa_lavoro", profilo="Office", finestra_inizio="08:00", finestra_fine="17:30", notte_in_sede=False,
           prezzo_energia_aziendale_eur_kwh=0.25, prezzo_carburante_eur_l=1.557, consumo_carburante_l100km=7.4,
           consumo_kwh_km_bev=0.20, consumo_kwh_km_phev=0.20, presenza_pct=80, pct_casa=0,
           sedi=[dict(nome="Palazzolo", autonomia_elettrica_km_phev=60, n_phev=14, n_bev=5, km_giornalieri_phev=74, km_giornalieri_bev=122, km_giornalieri=86, p_rete_kw=50, lunghezza_dorsale_m=100),
                 dict(nome="Arzignano", autonomia_elettrica_km_phev=60, n_phev=1, n_bev=4, km_giornalieri_phev=97, km_giornalieri_bev=120, km_giornalieri=116, p_rete_kw=30, lunghezza_dorsale_m=50),
                 dict(nome="Castelfranco", n_phev=0, n_bev=3, km_giornalieri_bev=116, km_giornalieri=116, p_rete_kw=20, lunghezza_dorsale_m=50)])
ac = lambda o: [s["configurazione_raccomandata"].get("Colonnina AC trifase", 0) for s in o["sedi"]]
prudente, gestita = run_chat_analysis(com), run_chat_analysis(dict(com, rotazione_gestita=True))
assert prudente["metodo"]["tolleranza_tra_veicoli_min"] == 60 and gestita["metodo"]["tolleranza_tra_veicoli_min"] == 30
assert ac(gestita) == [7, 3, 2], ac(gestita)
assert sum(ac(prudente)) > sum(ac(gestita))
assert all(s["verifica_settimanale"]["superata"] for s in gestita["sedi"])
print(f"[cambio auto] Muno 60 min {ac(prudente)}, rotazione gestita 30 min {ac(gestita)} (report 7/3/2); "
      f"VAN senza rete {prudente['gruppo']['business_case']['van_eur']:,.0f} € (report D1 -41.643)")

print("\nOK: calibrazioni dai casi reali (linea, wallbox, calendario mensile, cambio auto)")

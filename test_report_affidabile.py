"""Report affidabile (Pasquale, 31/12/2026):

1. Aumento di potenza col distributore: con il DLM si conta solo se la potenza non basta.
2. Quanto e' sicuro ogni numero: origine, intervallo, dati da confermare.
3. Controllo automatico di coerenza: un report che si contraddice non esce.
4. Rientro: con risparmio negativo non si rientra (prima: "2 mesi").
5. Finestra a cavallo della mezzanotte: auto in sede la notte, non 15 minuti di sosta.
6. Furgoni: consumo diesel dei veicoli commerciali (fonte UE), non quello dell'auto.
"""
import copy

from app import report_affidabilita, report_coerenza
from app.chat_analysis import _payback_da_mensili, run_chat_analysis
from app.report_cliente import costruisci_report

# --- 1. aumento di potenza indicato, picco con DLM sotto la potenza: non nel piano ---
base = dict(profilo="Office", finestra_inizio="08:00", finestra_fine="18:00", prezzo_energia_aziendale_eur_kwh=0.25,
            sedi=[dict(nome="Sede", n_bev=10, km_giornalieri=60, p_rete_kw=100, adeguamento_rete_eur=40000)])
out = run_chat_analysis(base)
s = out["sedi"][0]
assert s["adeguamento_fornitura"]["indicato_eur"] == 40000 and not s["adeguamento_fornitura"]["necessario"]
assert s["adeguamento_rete_eur"] == 0 and s["picco_kw"] < 100
assert out["gruppo"]["adeguamento_fornitura_non_necessario"][0]["nome"] == "Sede"
assert any("non necessario" in x for x in out["ipotesi"])
# potenza che non basta: l'aumento resta nel piano
poca = copy.deepcopy(base)
poca["sedi"][0].update(p_rete_kw=8, km_giornalieri=150)
s2 = run_chat_analysis(poca)["sedi"][0]
assert s2["adeguamento_fornitura"]["necessario"] and s2["adeguamento_rete_eur"] == 40000
print(f"[potenza] picco {s['picco_kw']:.0f} kW su 100: 40.000 € fuori dal piano; con 8 kW resta nel piano")

# --- 2 e 3. report: sezione di affidabilita' e controllo di coerenza ---
doc = costruisci_report(out, {"ragione_sociale": "Esempio", "data_emissione": "2026-12-31"})
testi = " ".join(b.get("testo", "") + b.get("didascalia", "") for b in doc.blocchi)
assert "Quanto è sicuro ogni numero" in testi and "intervallo" in testi
assert doc.meta["controllo_coerenza"] == "superato"
tab = next(b for b in doc.blocchi if b["t"] == "tab" and "Su cosa si basa" in b["didascalia"])
assert [r[0] for r in tab["righe"]][:4] == ["Investimento", "Risparmio a regime", "Rientro", "VAN a 5 anni"]
# l'intervallo contiene sempre il valore del piano
g = out["gruppo"]
aff = report_affidabilita.calcola(out, out["profilo_conversazionale"], {"prezzo_energia_aziendale_eur_kwh": 0.25},
                                  g["capex_eur"], g["risparmio_a_regime_eur"], g["business_case"]["van_eur"],
                                  g["business_case"]["payback_mesi"], lambda kc, kr: {"van_eur": 1000 * kr - 1000 * kc,
                                                                                       "payback_mesi": 40, "payback_esteso_mesi": 40},
                                  10000.0, 20000.0)
assert aff["capex"][0] <= g["capex_eur"] <= aff["capex"][1] and aff["risparmio"][0] <= g["risparmio_a_regime_eur"] <= aff["risparmio"][1]
assert len(aff["da_confermare"]) <= 3 and all(v["confermabile"] for v in aff["da_confermare"])

# un'analisi che si contraddice: il report non esce
rotta = copy.deepcopy(out)
rotta["gruppo"]["risparmio_a_regime_eur"] += 20000
rotta["sedi"][0]["business_case"]["payback_mesi"] = 2
rotta["sedi"][0]["economia"]["risparmio_a_regime_eur"] = -100
problemi = report_coerenza.controlla(rotta)
assert any("somma delle sedi" in p for p in problemi) and any("risparmio negativo" in p for p in problemi)
try:
    costruisci_report(rotta, {"ragione_sociale": "Esempio"})
    raise AssertionError("il report incoerente e' uscito")
except report_coerenza.ReportIncoerente as e:
    assert "Report non emesso" in str(e)
print(f"[coerenza] report coerente emesso; analisi alterata bloccata con {len(problemi)} contraddizioni")

# --- 4. rientro: solo da un cumulato negativo ---
assert _payback_da_mensili([0.0, -10.0, -10.0, -10.0]) is None
assert _payback_da_mensili([0.0, 0.0, 5.0]) == 1
assert _payback_da_mensili([-100.0] + [10.0] * 20) == 11

# --- 5. finestra a cavallo della mezzanotte ---
notte = dict(profilo="Office", sedi=[dict(nome="Deposito", n_bev=6, km_giornalieri=120, p_rete_kw=40,
                                          finestra_inizio="19:00", finestra_fine="07:00")])
sn = run_chat_analysis(notte)["sedi"][0]
gr = sn["payload_usato"]["gruppi"][0]
assert gr["tempo_disponibile_min"] == 720 and sn["notte_in_sede"] is True
assert sn["fattibilita"]["fattibile"] and sn["copertura_pct"] >= 99
print(f"[notte] 19:00-07:00: 12 ore in sede, {sum(sn['configurazione_raccomandata'].values())} punti, copertura {sn['copertura_pct']}%")

# --- 6. furgoni diesel: 7,9 l/100 km (dati UE sui furgoni), non 6,9 dell'auto ---
auto = dict(profilo="Office", n_bev=10, km_giornalieri=100, p_rete_kw=60, finestra_inizio="08:00", finestra_fine="18:00")
furg = dict(auto, categoria_veicolo="furgone medio")
la = run_chat_analysis(auto)["sedi"][0]["economia"]["litri_oggi_anno"]
of = run_chat_analysis(furg)
lf = of["sedi"][0]["economia"]["litri_oggi_anno"]
assert abs(lf / la - 7.9 / 6.9) < 0.01, (la, lf)
assert any("furgoni diesel" in x and "7.9" in x for x in of["ipotesi"])
voce = next(x for x in of["ipotesi_tabella"] if x["voce"] == "furgone_diesel_l100km")
assert "185,3" in voce["fonte"] and voce["url"].startswith("https://climate.ec.europa.eu")
print(f"[furgoni] litri di oggi {la:,.0f} (auto) -> {lf:,.0f} (furgoni)")
print("OK report affidabile")

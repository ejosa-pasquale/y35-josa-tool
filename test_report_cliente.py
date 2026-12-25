"""
Report cliente (Fleet Electrification Assessment) in PDF e Word.

- solo il team Y35 (token dell'accesso interno) lo emette: 403 per gli altri token;
- i numeri del report sono quelli dell'analisi calibrata (nessun ricalcolo del dimensionamento);
- PDF e Word si aprono e contengono le sezioni del template Y35.

Uso: python3 test_report_cliente.py
"""
import io
import os
import re

os.environ.setdefault("ACCESS_TOKEN_SECRET", "test-report-cliente")
os.environ["ACCESS_PASSWORD_INTERNA"] = "team-y35"

from docx import Document
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app import auth
from app.chat_analysis import run_chat_analysis
from app.main import app
from app.report_cliente import costruisci_report, eur
from josa_core.report_cliente import genera_docx, genera_pdf, grafici

PROFILO = dict(profilo="Office", finestra_inizio="08:30", finestra_fine="17:00", p_rete_kw=60,
               prezzo_energia_aziendale_eur_kwh=0.25, prezzo_carburante_eur_l=1.9,
               sedi=[dict(nome="Bologna", n_phev=6, n_bev=4, km_giornalieri=70, pct_casa=30),
                     dict(nome="Milano", n_phev=0, n_bev=3, km_giornalieri=90, pct_casa=30, p_rete_kw=30)])
analisi = run_chat_analysis(PROFILO)
g = analisi["gruppo"]
CLIENTE = dict(ragione_sociale="Prova Srl", referente="Ufficio Flotte", data_emissione="2026-12-04",
               emesso_da="Team Y35", note_team="Sopralluogo previsto a gennaio.")

# --- 1. contenuto: numeri dell'analisi, struttura del template ---
doc = costruisci_report(analisi, CLIENTE, grafici)
titoli = [b["testo"] for b in doc.blocchi if b["t"] == "h1"]
for atteso in ("Executive Summary", "1. Punto di Partenza: la Flotta Prova Srl", "3. Metodologia Y35",
               "6. Dimensionamento dell'Infrastruttura di Ricarica",
               "7. Ricarica Domestica: un Plus da Incentivare, non da Imporre", "8. Piano Economico",
               "10. Impatto ESG", "11. Prove di Robustezza", "Allegato A – Fonti e Riferimenti"):
    assert atteso in titoli, atteso
sezioni = [b["testo"] for b in doc.blocchi if b["t"] == "h2"]
for atteso in ("Cavidotto e dorsale fino a 100 m dal quadro generale", "Scenari di ricarica a casa: 0%, 25% e 50% dei conducenti",
               "Premio di canone sostenibile", "Piano di conversione per ondate"):
    assert any(x.endswith(atteso) for x in sezioni), atteso
assert "{cap:" not in str([b.get("testo") for b in doc.blocchi]), "riferimenti ai capitoli risolti"
testo = " ".join(str(b.get("testo", "")) + " " + " ".join(" ".join(r) for r in b.get("righe", [])) for b in doc.blocchi)
assert eur(g["capex_eur"]) in testo and eur(g["risparmio_a_regime_eur"]) in testo
assert f"{g['punti_ac']} punti AC" in testo
assert doc.meta["riferimento"] == "Y35-PROVA-2026-01"
assert "Sopralluogo previsto a gennaio." in testo
assert sum(1 for b in doc.blocchi if b["t"] == "img") >= 5, "profili di potenza, scenari casa, flusso di cassa, ondate, sensibilita'"
# scenario casa della quota del piano = numeri del piano; ultima ondata = configurazione a regime
casa = next(b for b in doc.blocchi if b["t"] == "tab" and "Scenari di ricarica a casa" in b["didascalia"])
assert [r[0] for r in casa["righe"]] == ["0%", "25%", "30% (piano)", "50%"], [r[0] for r in casa["righe"]]
piano = casa["righe"][2]
assert piano[3].rstrip(" *") == str(g["punti_ac"]) and piano[9] == eur(g["business_case"]["van_eur"]), piano
ond = next(b for b in doc.blocchi if b["t"] == "tab" and "Piano anno per anno" in b["didascalia"])
assert int(ond["righe"][-1][2]) == g["punti_ac"]
cav = next(b for b in doc.blocchi if b["t"] == "tab" and "cavidotto" in b["didascalia"])
assert len(cav["righe"]) == 4 and all(r[-1].startswith("DN ") for r in cav["righe"])
# la sensibilita' del caso base coincide con il business case dell'analisi
sens = next(b for b in doc.blocchi if b["t"] == "tab" and "variare di risparmio" in b["didascalia"])
assert sens["righe"][0][4] == eur(g["business_case"]["van_eur"]), (sens["righe"][0], g["business_case"]["van_eur"])
# --- 1b. verdetto, punto di pareggio, CO2 con la metodologia carbon, testi coerenti ---
from app.report_cliente import _variante_bc, co2_metodologia, pareggio
bc = g["business_case"]
ver = next(b for b in doc.blocchi if b["t"] == "tab" and "Il verdetto" in b["didascalia"])
assert [r[0] for r in ver["righe"]][0] == "Conviene?" and len(ver["righe"]) == 3, ver["righe"]
assert eur(bc["van_eur"]) in ver["righe"][0][1]
tasso = analisi["metodo"].get("tasso_sconto_pct", 10) / 100
par = pareggio(bc, g["capex_eur"], g["adeguamento_rete_eur"] or 0, g["risparmio_a_regime_eur"], tasso)
for k, kw in (("k_capex", "k_capex"), ("k_risp", "k_risp")):
    v0 = _variante_bc(bc, g["capex_eur"], g["adeguamento_rete_eur"] or 0, g["risparmio_a_regime_eur"], tasso, **{kw: par[k]})["van_eur"]
    assert abs(v0) <= 2, (k, par[k], v0)   # al punto di pareggio il VAN a 5 anni e' zero
assert any(b["t"] == "tab" and "VAN a 5 anni è pari a zero" in b["didascalia"] for b in doc.blocchi)
co2 = co2_metodologia(analisi["sedi"], {"consumo_carburante_l100km": 6.0, "quota_ricarica_pubblica_pct": 10}, "gasolio")
assert 0 < co2["netta_t"] < co2["lorda_t"] < co2["baseline_t"] and co2["sconto_pct"] > 0, co2
esg = next(b for b in doc.blocchi if b["t"] == "tab" and "Emissioni annue a regime" in b["didascalia"])
assert esg["righe"][-1][-1] == f"{co2['netta_t']:.1f}".replace(".", ","), esg["righe"][-1]
assert "di hardware" not in testo and "0 punti AC in più" not in testo and "Premio max" not in testo
assert not re.search(r"\d\.\d{1,2} €/kWh", testo), "decimali all'italiana nelle ipotesi"
print(f"[verdetto] {ver['righe'][0][1][:60]}... | pareggio CAPEX x{par['k_capex']:.2f}, risparmio x{par['k_risp']:.2f} | "
      f"CO2 netta {co2['netta_t']} t (sconto {co2['sconto_pct']}%)")
print(f"[contenuto] {len(titoli)} capitoli, {len(doc.blocchi)} blocchi, CAPEX {eur(g['capex_eur'])}, "
      f"{g['punti_ac']} AC: numeri dell'analisi")

# --- 2. PDF e Word ---
pdf = genera_pdf(doc)
r = PdfReader(io.BytesIO(pdf))
assert len(r.pages) >= 12
testo_pdf = "".join(p.extract_text() for p in r.pages)
assert "Fleet Electrification Assessment" in testo_pdf and "Prova Srl" in testo_pdf and "Indice" in testo_pdf
docx = genera_docx(doc)
w = Document(io.BytesIO(docx))
assert any(p.text == "Executive Summary" for p in w.paragraphs)
assert len(w.tables) >= 15 and len(w.inline_shapes) >= 4
print(f"[file] PDF {len(r.pages)} pagine ({len(pdf) // 1024} KB), Word {len(w.tables)} tabelle ({len(docx) // 1024} KB)")

# --- 3. endpoint: solo team Y35 ---
c = TestClient(app)
body = {"analisi": jsonable_encoder(analisi), "cliente": CLIENTE, "formato": "pdf"}
assert c.post("/api/v1/report-cliente", json=body).status_code == 403
assert c.post("/api/v1/report-cliente", json=body, headers={"X-Access-Token": auth.genera_token("email")}).status_code == 403
tok = auth.genera_token("int")
res = c.post("/api/v1/report-cliente", json=body, headers={"X-Access-Token": tok})
assert res.status_code == 200 and res.headers["content-type"] == "application/pdf", res.text[:300]
assert res.headers["x-riferimento"] == "Y35-PROVA-2026-01"
res = c.post("/api/v1/report-cliente", json=dict(body, formato="docx"), headers={"X-Access-Token": tok})
assert res.status_code == 200 and "wordprocessingml" in res.headers["content-type"]
assert 'filename="Y35-Fleet-Electrification-Assessment-Prova.docx"' in res.headers["content-disposition"]
res = c.post("/api/v1/report-cliente", json=dict(body, analisi={"sedi": []}), headers={"X-Access-Token": tok})
assert res.status_code == 422
print("[endpoint] 403 senza accesso team, PDF e Word con accesso team, 422 senza analisi")

# --- 4. percorso guidato: stessa struttura, configurazione scelta nei risultati ---
guidato = {"gruppi": [dict(gruppo="Auto BEV", n_veicoli=10, consumo_kwh_km=0.18, km_per_giro=80, batteria_kwh=60,
                           contemporanei_max=10, potenza_max_ricarica_ac_kw=11, profilo="Office", giri_per_veicolo_giorno=1,
                           finestra_inizio="08:00", finestra_fine="17:00", tempo_disponibile_min=540),
                      dict(gruppo="Ibride", n_veicoli=6, consumo_kwh_km=0.17, km_per_giro=50, batteria_kwh=17,
                           contemporanei_max=6, potenza_max_ricarica_ac_kw=6.6, autonomia_elettrica_km=60,
                           accetta_ricarica_dc=False, profilo="Office", giri_per_veicolo_giorno=1, finestra_inizio="08:00", finestra_fine="17:00",
                           tempo_disponibile_min=540)],
           "catalogo_hardware": [dict(nome="Colonnina AC trifase", potenza_kw=22, costo_acquisto_eur=1500,
                                      costo_installazione_eur=1000, costo_manutenzione_eur_anno=0)],
           "policy": {"p_rete_kw": 80, "p_shaving_kw": 80}, "config": {"Colonnina AC trifase": 6},
           "tco_params": {"c_pri_medio": 0.25, "c_pub": 0.65, "km_l": 14, "e_l": 1.85, "fin_discount_rate": 0.08},
           "nome_sede": "Sede di prova"}
from app.report_cliente import analisi_da_percorso_guidato
ag = analisi_da_percorso_guidato(guidato)
assert ag["sedi"][0]["configurazione_raccomandata"] == {"Colonnina AC trifase": 6}
g_ag = ag["gruppo"]
assert g_ag["capex_hardware_eur"] == 15000 and g_ag["infrastruttura_eur"] > 0
assert abs(g_ag["capex_eur"] - 15000 - g_ag["infrastruttura_eur"]) < 1, "CAPEX = punti + linea elettrica"
assert ag["sedi"][0]["n_phev"] == 6 and ag["sedi"][0]["n_bev"] == 10
dg = costruisci_report(jsonable_encoder(ag), CLIENTE, grafici)
assert any(b["t"] == "h1" and b["testo"].endswith("Ricarica Domestica: un Plus da Incentivare, non da Imporre") for b in dg.blocchi)
res = c.post("/api/v1/report-cliente", json={"percorso_guidato": guidato, "cliente": CLIENTE, "formato": "docx"},
             headers={"X-Access-Token": tok})
assert res.status_code == 200 and "wordprocessingml" in res.headers["content-type"], res.text[:300]
print(f"[percorso guidato] 6 AC scelti nei risultati, CAPEX {eur(ag['gruppo']['capex_eur'])}, "
      f"rientro {ag['gruppo']['business_case']['payback_mesi']} mesi: report Word emesso")
print("OK report cliente")

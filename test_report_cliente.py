"""
Report cliente (Fleet Electrification Assessment) in PDF e Word.

- solo il team Y35 (token dell'accesso interno) lo emette: 403 per gli altri token;
- i numeri del report sono quelli dell'analisi calibrata (nessun ricalcolo del dimensionamento);
- PDF e Word si aprono e contengono le sezioni del template Y35.

Uso: python3 test_report_cliente.py
"""
import io
import os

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
                     dict(nome="Milano", n_phev=0, n_bev=3, km_giornalieri=90, pct_casa=0, p_rete_kw=30)])
analisi = run_chat_analysis(PROFILO)
g = analisi["gruppo"]
CLIENTE = dict(ragione_sociale="Prova Srl", referente="Ufficio Flotte", data_emissione="2026-12-04",
               emesso_da="Team Y35", note_team="Sopralluogo previsto a gennaio.")

# --- 1. contenuto: numeri dell'analisi, struttura del template ---
doc = costruisci_report(analisi, CLIENTE, grafici)
titoli = [b["testo"] for b in doc.blocchi if b["t"] == "h1"]
for atteso in ("Executive Summary", "1. Punto di Partenza: la Flotta Prova Srl", "3. Metodologia Y35",
               "6. Dimensionamento dell'Infrastruttura di Ricarica", "7. Piano Economico", "9. Impatto ESG",
               "10. Prove di Robustezza", "Allegato A – Fonti e Riferimenti"):
    assert atteso in titoli, atteso
testo = " ".join(str(b.get("testo", "")) + " " + " ".join(" ".join(r) for r in b.get("righe", [])) for b in doc.blocchi)
assert eur(g["capex_eur"]) in testo and eur(g["risparmio_a_regime_eur"]) in testo
assert f"{g['punti_ac']} punti AC" in testo
assert doc.meta["riferimento"] == "Y35-PROVA-2026-01"
assert "Sopralluogo previsto a gennaio." in testo
assert sum(1 for b in doc.blocchi if b["t"] == "img") >= 3, "profili di potenza, flusso di cassa, sensibilita'"
# la sensibilita' del caso base coincide con il business case dell'analisi
sens = next(b for b in doc.blocchi if b["t"] == "tab" and "variare di risparmio" in b["didascalia"])
assert sens["righe"][0][4] == eur(g["business_case"]["van_eur"]), (sens["righe"][0], g["business_case"]["van_eur"])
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
print("OK report cliente")

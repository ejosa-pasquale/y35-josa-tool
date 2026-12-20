"""
Test della misura reale della CO2 (sessioni colonnine + foto contachilometri e ricevute).

Uso: python3 test_misura_reale.py
"""
import base64
import os
import tempfile

os.environ["MISURA_DIR"] = tempfile.mkdtemp(prefix="y35-misura-test-")
os.environ.pop("ANTHROPIC_API_KEY", None)

from fastapi.testclient import TestClient

from app import auth
from app.main import app
from josa_core import carbon
from josa_core.carbon import lettura_foto, misura_reale

client = TestClient(app)
TEAM = {"X-Access-Token": auth.genera_token("int")}
lib = carbon.load_default_library()
FE_DIESEL = lib.get("gasolio_combustione")["valore"]
FE_EL = lib.electricity_location()["valore"]


def close(a, b, tol=1e-6):
    return abs(a - b) <= tol


# --- 1. Aggregazione pura, calcolata a mano ---
flotta = {
    "veicoli": [{"targa": "AB123CD", "gruppo": "Commerciali", "badge": ["TAG1"]},
                {"targa": "EF456GH", "gruppo": "Commerciali", "badge": ["TAG2"]}],
    "gruppi": {"Commerciali": {"baseline_km_l": 15.0, "consumo_kwh_km": 0.18}},
    "colonnine_mid": True,
}
letture = [{"targa": "AB123CD", "data": "2026-01-01", "km": 10000},
           {"targa": "AB123CD", "data": "2026-01-31", "km": 11500}]          # 30 giorni x 50 km
sessioni = [{"data": "2026-01-10", "kwh": 120.0, "id_tag": "tag1", "colonnina": "CP1", "tx_id": "1"},
            {"data": "2026-01-20", "kwh": 80.0, "id_tag": "TAG1", "colonnina": "CP1", "tx_id": "2"},
            {"data": "2026-01-01", "kwh": 9.0, "id_tag": "TAG1", "colonnina": "CP1", "tx_id": "3"},   # giorno della prima foto: fuori
            {"data": "2026-01-12", "kwh": 50.0, "id_tag": "OSPITE", "colonnina": "CP2", "tx_id": "4"}]
ricevute = [{"targa": "AB123CD", "data": "2026-01-15", "kwh": 30.0, "tipo_ricarica": "pubblica"}]
agg = misura_reale.aggrega(flotta, letture, ricevute, sessioni)
assert len(agg["periodi"]) == 1, agg["periodi"]
p = agg["periodi"][0]
assert p["km_per_gruppo"] == {"Commerciali": 1500.0}, p
assert close(p["kwh_deposito"], 200.0) and close(p["kwh_pubblica"], 30.0), p
# atteso 1500 x 0,18 = 270 kWh; documentati 230 -> 40 kWh stimati come ricarica non documentata
assert close(p["kwh_domestica"], 40.0) and close(p["kwh_stimati_non_documentati"], 40.0), p
assert p["fonte_km"] == "odometro_foto" and p["fonte_kwh_deposito"] == "contatore_mid", p
assert p["fonte_kwh_domestica"] == "rimborsi_casa_stimati" and p["fonte_kwh_pubblica"] == "ricevute_conducente", p
assert str(p["periodo_da"]) == "2026-01-02" and str(p["periodo_a"]) == "2026-01-31", p
assert agg["sessioni_non_attribuite"]["kwh"] == 50.0, agg["sessioni_non_attribuite"]
assert any("badge non" in c["messaggio"] for c in agg["controlli"]), agg["controlli"]
assert any("non ancora coperti" in c["messaggio"] for c in agg["controlli"]), agg["controlli"]
assert any(c["targa"] == "EF456GH" and "due foto" in c["messaggio"] for c in agg["controlli"])

# Energia documentata completa: nessuna stima, la quota casa usa le ricevute
r2 = misura_reale.aggrega(flotta, letture, ricevute + [{"targa": "AB123CD", "data": "2026-01-25", "kwh": 45.0,
                                                         "tipo_ricarica": "casa"}], sessioni)["periodi"][0]
assert close(r2["kwh_stimati_non_documentati"], 0.0) and close(r2["kwh_domestica"], 45.0), r2
assert r2["fonte_kwh_domestica"] == "ricevute_conducente", r2

# Km ripartiti sui mesi in proporzione ai giorni
lett2 = [{"targa": "AB123CD", "data": "2026-01-21", "km": 1000}, {"targa": "AB123CD", "data": "2026-02-10", "km": 3000}]
pp = misura_reale.aggrega(flotta, lett2, [], [])["periodi"]
assert [x["km_per_gruppo"]["Commerciali"] for x in pp] == [1000.0, 1000.0], pp   # 10 giorni a gennaio, 10 a febbraio

# Contachilometri in diminuzione e salti impossibili: esclusi e segnalati
bad = misura_reale.aggrega(flotta, [{"targa": "AB123CD", "data": "2026-01-01", "km": 5000},
                                    {"targa": "AB123CD", "data": "2026-01-10", "km": 4000},
                                    {"targa": "AB123CD", "data": "2026-01-11", "km": 9000}], [], [])
assert not bad["periodi"], bad["periodi"]
assert sum(1 for c in bad["controlli"] if c["livello"] == "errore") == 2, bad["controlli"]
print("[aggregazione] km per giorno, energia nella stessa finestra, stima prudente, badge ignoti ok")

# --- 2. Quantificazione ex-post con le nuove fonti ---
from josa_core.carbon.monitoring import quantify_ex_post
res = quantify_ex_post(misura_reale.gruppi_per_quantificazione(flotta), 10.0, [dict(p)], carbon.CarbonAssumptions())
tot = res["totale"]
be = 1500 / 15.0 * FE_DIESEL / 1000
pe = 270.0 * FE_EL / 1000
assert close(tot["baseline_tco2e"], be, 1e-3), (tot["baseline_tco2e"], be)
assert close(tot["progetto_tco2e"], pe, 1e-3), (tot["progetto_tco2e"], pe)
fonti = {c["fonte"] for c in tot["incertezza"]["per_fonte"]}
assert {"odometro_foto", "contatore_mid", "ricevute_conducente", "rimborsi_casa_stimati"} <= fonti, fonti
sc_param = tot["incertezza"]["sconto_applicato_pct"]
assert tot["qualita_dati"] == carbon.QUALITA_NON_IDONEA, tot["qualita_dati"]   # baseline km/L da parametro
# Con la baseline storica della fuel card lo sconto scende: resta il peso di foto e ricevute
storico = {"Commerciali": {"km_l": 15.0, "periodo_da": "2025-01-01", "periodo_a": "2025-12-31"}}
res_s = quantify_ex_post(misura_reale.gruppi_per_quantificazione(flotta), 10.0, [dict(p)], carbon.CarbonAssumptions(),
                         baseline_storica=storico)
sc = res_s["totale"]["incertezza"]["sconto_applicato_pct"]
assert 5 < sc < 12 and sc < sc_param, (sc, sc_param)
print(f"[quantificazione] baseline {be:.4f} t, progetto {pe:.4f} t, sconto {sc_param:.1f}% con km/L da parametro, "
      f"{sc:.1f}% con baseline fuel card ok")

# --- 3. API: flotta, sessioni CSV, link conducente, foto, risultato ---
r = client.post("/api/v1/misura/flotte", json={"nome": "Caso test"}, headers={"X-Access-Token": auth.genera_token("email")})
assert r.status_code == 403, r.status_code
r = client.post("/api/v1/misura/flotte", headers=TEAM, json={
    "nome": "Flotta test", "colonnine_mid": True,
    "veicoli": [{"targa": "ab 123 cd", "gruppo": "Commerciali", "conducente": "Mario", "badge": ["tag1"]},
                {"targa": "EF456GH", "gruppo": "Commerciali", "badge": ["TAG2"]}],
    "gruppi": {"Commerciali": {"baseline_km_l": 15, "consumo_kwh_km": 0.18}}})
assert r.status_code == 200, r.text
fl = r.json()
fid = fl["id"]
assert fl["archivio_persistente"] and fl["veicoli"][0]["targa"] == "AB123CD", fl
tok = fl["veicoli"][0]["token"]
GUIDA = {"X-Conducente": tok}

csv_ocpp = ("transactionId;chargeBoxId;idTag;startTimestamp;stopTimestamp;meterStart;meterStop\n"
            "1;CP1;TAG1;2026-01-10T08:00:00Z;2026-01-10T12:00:00Z;0;120000\n"
            "2;CP1;TAG1;2026-01-20T08:00:00Z;2026-01-20T12:00:00Z;120000;200000\n"
            "3;CP2;OSPITE;2026-01-12T08:00:00Z;2026-01-12T12:00:00Z;0;50000\n")
r = client.post(f"/api/v1/misura/flotte/{fid}/sessioni", headers=TEAM, json={"csv_text": csv_ocpp})
assert r.status_code == 200 and r.json()["nuove"] == 3 and r.json()["non_attribuite"]["sessioni"] == 1, r.text
r = client.post(f"/api/v1/misura/flotte/{fid}/sessioni", headers=TEAM, json={"csv_text": csv_ocpp})
assert r.json()["nuove"] == 0 and r.json()["gia_presenti"] == 3, r.text   # reimport idempotente
r = client.post(f"/api/v1/misura/flotte/{fid}/sessioni", headers=TEAM, json={"csv_text": "start;kwh\n2026-01-01 08:00;3\n"})
assert r.status_code == 422 and "badge" in r.json()["detail"], r.text

# Conducente: link non valido, poi foto del contachilometri senza lettura automatica (chiave assente)
assert client.get("/api/v1/misura/conducente", headers={"X-Conducente": tok[:-1] + ("1" if tok.endswith("0") else "0")}).status_code == 401
r = client.get("/api/v1/misura/conducente", headers=GUIDA)
assert r.status_code == 200 and r.json()["targa"] == "AB123CD" and not r.json()["lettura_automatica"], r.text
png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + os.urandom(64)).decode()
r = client.post("/api/v1/misura/conducente/leggi-km", headers=GUIDA, json={"file_base64": png, "media_type": "image/png"})
assert r.status_code == 200 and r.json()["lettura"] is None, r.text
sha = r.json()["foto_sha"]
assert client.post("/api/v1/misura/conducente/leggi-km", headers=GUIDA,
                   json={"file_base64": png, "media_type": "text/plain"}).status_code == 422
r = client.post("/api/v1/misura/conducente/km", headers=GUIDA, json={"foto_sha": sha, "km": 11500})
assert r.status_code == 200 and r.json()["fonte"] == "foto_conducente", r.text
r = client.post("/api/v1/misura/conducente/km", headers=GUIDA, json={"foto_sha": sha, "km": 11000})
assert r.status_code == 422 and "meno" in r.json()["detail"], r.text

# Lettura automatica simulata: il conducente corregge -> segnalato
lettura_foto.disponibile = lambda: True
lettura_foto.leggi_contachilometri = lambda d, m: {"leggibile": True, "km": 11600, "unita": "km", "nota": ""}
lettura_foto.leggi_ricevuta = lambda d, m: {"leggibile": True, "data": "2026-01-15", "kwh": 30.0, "tipo": "pubblica",
                                            "operatore": "CPO", "importo_eur": 18.0, "nota": ""}
png2 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + os.urandom(64)).decode()
r = client.post("/api/v1/misura/conducente/leggi-km", headers=GUIDA, json={"file_base64": png2, "media_type": "image/png"})
assert r.json()["lettura"]["km"] == 11600, r.text
r = client.post("/api/v1/misura/conducente/km", headers=GUIDA, json={"foto_sha": r.json()["foto_sha"], "km": 11650})
assert r.json()["corretto_a_mano"] is True, r.text
evento_da_annullare = r.json()["id"]
pdf = base64.b64encode(b"%PDF-1.4 ricevuta").decode()
r = client.post("/api/v1/misura/conducente/leggi-ricevuta", headers=GUIDA, json={"file_base64": pdf, "media_type": "application/pdf"})
assert r.status_code == 200 and r.json()["lettura"]["kwh"] == 30.0, r.text
sha_r = r.json()["foto_sha"]
ric = {"foto_sha": sha_r, "data": "2026-01-15", "kwh": 30.0, "tipo": "pubblica"}
assert client.post("/api/v1/misura/conducente/ricevuta", headers=GUIDA, json=ric).status_code == 200
assert client.post("/api/v1/misura/conducente/ricevuta", headers=GUIDA, json=ric).status_code == 422   # doppia
# La foto di un'altra auto non vale
tok2 = fl["veicoli"][1]["token"]
assert client.post("/api/v1/misura/conducente/km", headers={"X-Conducente": tok2},
                   json={"foto_sha": sha, "km": 5}).status_code == 422

# Il team annulla la lettura sbagliata e inserisce quella di consegna (le foto hanno la data di oggi:
# per il calcolo usiamo letture del team con date di gennaio)
assert client.post(f"/api/v1/misura/flotte/{fid}/eventi/{evento_da_annullare}/annulla", headers=TEAM).status_code == 200
st = client.get(f"/api/v1/misura/flotte/{fid}", headers=TEAM).json()
assert all(e["id"] != evento_da_annullare for e in st["eventi"]), "annullata"
for d, km in (("2026-01-01", 10000), ("2026-01-31", 11500)):
    assert client.post(f"/api/v1/misura/flotte/{fid}/letture", headers=TEAM,
                       json={"targa": "AB123CD", "data": d, "km": km}).status_code == 200
r = client.post(f"/api/v1/misura/flotte/{fid}/risultato", headers=TEAM, json={"mese_a": "2026-01"})
assert r.status_code == 200, r.text
out = r.json()
pg = out["aggregazione"]["periodi"][0]
assert pg["km_per_gruppo"] == {"Commerciali": 1500.0} and close(pg["kwh_deposito"], 200.0) and close(pg["kwh_pubblica"], 30.0), pg
assert close(out["risultato"]["totale"]["baseline_tco2e"], be, 1e-3), out["risultato"]["totale"]
assert any("corrett" in c["messaggio"] for c in out["aggregazione"]["controlli"]) is False   # la corretta e' annullata
# Stessa richiesta riproducibile con l'endpoint ex-post e l'evidence pack
r = client.post("/api/v1/carbon/ex-post", json=out["richiesta_ex_post"])
assert r.status_code == 200, r.text
assert close(r.json()["totale"]["riduzione_netta_tco2e"], out["risultato"]["totale"]["riduzione_netta_tco2e"], 1e-6)
r = client.post("/api/v1/carbon/evidence-pack", json={"tipo": "ex_post", "ex_post": out["richiesta_ex_post"]})
assert r.status_code == 200, r.text

# Baseline storica dalla fuel card: targhe assegnate ai gruppi dalla flotta
fuel = "targa;data;litri;km\n" + "".join(f"AB123CD;2025-{m:02d}-15;40;600\n" for m in range(1, 13))
r = client.post(f"/api/v1/misura/flotte/{fid}/baseline", headers=TEAM, json={"csv_text": fuel})
assert r.status_code == 200 and r.json()["per_gruppo"]["Commerciali"]["km_l"] == 15.0, r.text
out_s = client.post(f"/api/v1/misura/flotte/{fid}/risultato", headers=TEAM, json={"mese_a": "2026-01"}).json()
tot_s = out_s["risultato"]["totale"]
assert tot_s["incertezza"]["sconto_applicato_pct"] < out["risultato"]["totale"]["incertezza"]["sconto_applicato_pct"]
assert out_s["richiesta_ex_post"]["baseline_storica"]["Commerciali"]["km_l"] == 15.0
out = out_s

# Archivio: scarica, svuota, ricarica
z = client.get(f"/api/v1/misura/flotte/{fid}/archivio", headers=TEAM)
assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
import shutil
shutil.rmtree(os.path.join(os.environ["MISURA_DIR"], "flotte", fid))
assert client.get(f"/api/v1/misura/flotte/{fid}", headers=TEAM).status_code == 404
r = client.post("/api/v1/misura/archivio", headers=TEAM, json={"zip_base64": base64.b64encode(z.content).decode()})
assert r.status_code == 200 and r.json()["flotte"] == [fid], r.text
r2 = client.post(f"/api/v1/misura/flotte/{fid}/risultato", headers=TEAM, json={"mese_a": "2026-01"}).json()
assert r2["risultato"]["totale"]["riduzione_netta_tco2e"] == out["risultato"]["totale"]["riduzione_netta_tco2e"]
assert client.get("/misura").status_code == 200 and client.get("/auto").status_code == 200
print("[api] flotta, import OCPP idempotente, link conducente, foto e ricevute, annullamento, risultato, archivio ok")

# --- 3b. Flotta dallo studio: senza misure vale la stima dello studio ---
studio = {"salvato": "2026-12-13T09:00:00Z", "co2_t_anno": 12.4, "km_l": 14,
          "gruppi": [{"gruppo": "Commerciali", "n_veicoli": 2, "consumo_kwh_km": 0.19, "km_giorno": 80}]}
r = client.post("/api/v1/misura/flotte", headers=TEAM, json={
    "nome": "Dallo studio", "studio": studio,
    "veicoli": [{"targa": "COMM01", "gruppo": "Commerciali"}, {"targa": "COMM02", "gruppo": "Commerciali"}],
    "gruppi": {"Commerciali": {"baseline_km_l": 14, "consumo_kwh_km": 0.19}}})
assert r.status_code == 200, r.text
fid_s = r.json()["id"]
out_st = client.post(f"/api/v1/misura/flotte/{fid_s}/risultato", headers=TEAM, json={}).json()
assert out_st["risultato"] is None and out_st["studio"]["co2_t_anno"] == 12.4, out_st["studio"]
# la targa vera sostituisce il codice provvisorio; lo studio resta
r = client.put(f"/api/v1/misura/flotte/{fid_s}", headers=TEAM, json={
    "nome": "Dallo studio", "veicoli": [{"targa": "GH111AA", "gruppo": "Commerciali", "badge": ["B1"]},
                                        {"targa": "COMM02", "gruppo": "Commerciali"}]})
assert r.json()["studio"]["co2_t_anno"] == 12.4
for d, km in (("2026-01-01", 10000), ("2026-01-31", 12400)):
    client.post(f"/api/v1/misura/flotte/{fid_s}/letture", headers=TEAM, json={"targa": "GH111AA", "data": d, "km": km})
out_st = client.post(f"/api/v1/misura/flotte/{fid_s}/risultato", headers=TEAM, json={}).json()
assert out_st["studio"]["giorni_misurati"] == 30 and close(out_st["studio"]["co2_t_stessi_giorni"], round(12.4 * 30 / 365, 3))
assert out_st["risultato"] is not None
print("[studio] flotta dallo studio, stima ex-ante finche' mancano misure, confronto sugli stessi giorni ok")

# --- 4. Dicitura ---
for nome in ("frontend/misura.html", "frontend/auto.html"):
    testo = open(nome, encoding="utf-8").read().lower()
    for vietata in carbon.FORMULE_VIETATE:
        assert vietata.lower() not in testo, (nome, vietata)
assert carbon.DICITURA_METODOLOGIA in open("frontend/misura.html", encoding="utf-8").read()
print("\nOK: misura reale della CO2 verificata.")

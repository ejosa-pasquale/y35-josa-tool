"""
Studio salvato (file firmato), previsto vs reale, accesso al wizard e traduzione EN dal server.

Uso: python3 test_studio.py
"""
import json
import os
import random
from datetime import date, datetime, timedelta

os.environ["ACCESS_PASSWORD"] = "password-di-prova"
os.environ["ACCESS_TOKEN_SECRET"] = "chiave-di-prova"
os.environ.pop("STUDIO_FIRMA_SECRET", None)
os.environ.pop("IPMVP_FIRMA_SECRET", None)
os.environ.pop("ANTHROPIC_API_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.main import app  # noqa: E402
from josa_core import studio, traduzione  # noqa: E402

client = TestClient(app)
EMAIL = {"x-access-token": auth.genera_token("email")}
PWD = {"x-access-token": auth.genera_token("pwd")}


def _sede(nome, n, ac, dc=0, energia=500.0, sessioni=40, picco=95.0, co2=200.0):
    cfg = {"Colonnina AC trifase": ac}
    if dc:
        cfg["Colonnina DC 50 kW"] = dc
    return {"nome": nome, "n_phev": n - 3, "n_bev": 3, "configurazione_raccomandata": cfg,
            "energia_sede_kwh_giorno": energia, "picco_kw": picco,
            "payload_usato": {"policy": {"p_rete_kw": 100, "max_ac_veicoli_per_punto": 4, "max_dc_veicoli_per_punto": 6}},
            "soluzioni": [{"kpi": {"sim_days": 1, "sessions_total": sessioni, "co2": co2}}]}


ANALISI_1 = {"sedi": [_sede("Sede", 44, 15, energia=530.9, sessioni=43, picco=99.1, co2=228.282)]}
ANALISI_2 = {"sedi": [_sede("Bologna", 30, 10, 1, energia=400, sessioni=30), _sede("Milano", 20, 6, energia=250, sessioni=20, picco=60)]}


def _csv(colonnine, giorni=120, auto=40, inizio_h=8, finestra_min=540, durata=(2.5, 5.0), kwh=(8, 16), seed=1):
    random.seed(seed)
    righe = ["transactionId;chargeBoxId;idTag;startTimestamp;stopTimestamp;energy_kwh"]
    tx = 0
    for k in range(giorni):
        g = date(2027, 1, 4) + timedelta(days=k)
        if g.weekday() >= 5:
            continue
        for v in range(auto):
            tx += 1
            st = datetime(g.year, g.month, g.day, inizio_h) + timedelta(minutes=random.randint(0, finestra_min))
            fine = st + timedelta(hours=random.uniform(*durata))
            righe.append(f"{tx};{colonnine[v % len(colonnine)]};TAG{v};{st:%Y-%m-%d %H:%M:%S};{fine:%Y-%m-%d %H:%M:%S};"
                         f"{random.uniform(*kwh):.2f}".replace(".", ",", 0))
    return "\n".join(righe)


def test_wizard_richiede_password():
    r = client.post("/api/v1/optimize", headers=EMAIL, json={})
    assert r.status_code == 403, r.status_code
    r = client.post("/api/v1/optimize", headers=PWD, json={})
    assert r.status_code == 422, r.status_code          # passa il controllo, poi la validazione
    r = client.post("/api/v1/optimize", headers={"x-access-token": auth.genera_token("int")}, json={})
    assert r.status_code == 422
    r = client.post("/api/v1/simulate", headers=EMAIL, json={})
    assert r.status_code == 422                          # chat e strumenti restano aperti all'email
    print("[accesso] /optimize: email 403, password e team ok; gli strumenti restano con l'email")


def test_traduzione_dal_server():
    r = client.post("/api/v1/traduci", json={"testi": ["Ciao"]})
    assert r.status_code == 503, r.status_code
    r = client.post("/api/v1/traduci", json={"testi": ["x"] * 61})
    assert r.status_code == 413
    r = client.post("/api/v1/traduci", json={"testi": ["x" * 601]})
    assert r.status_code == 413
    chiamate = []
    orig = traduzione._chiedi
    traduzione._chiedi = lambda t: chiamate.append(list(t)) or [x.upper() for x in t]
    os.environ["ANTHROPIC_API_KEY"] = "finta"
    try:
        a = client.post("/api/v1/traduci", json={"testi": ["ciao", "sede", "ciao"]}).json()
        b = client.post("/api/v1/traduci", json={"testi": ["sede", "ciao"]}).json()
    finally:
        traduzione._chiedi = orig
        os.environ.pop("ANTHROPIC_API_KEY", None)
    assert a["traduzioni"] == ["CIAO", "SEDE", "CIAO"] and b["traduzioni"] == ["SEDE", "CIAO"]
    assert chiamate == [["ciao", "sede"]], chiamate     # la seconda richiesta viene tutta dalla cache
    with open("frontend/index.html", encoding="utf-8") as f:
        assert "https://api.anthropic.com" not in f.read(), "il browser chiama ancora Claude direttamente"
    print("[EN] traduzione sul server, cache in memoria, nessuna chiamata a Claude dal browser")


def test_salva_e_riapri():
    r = client.post("/api/v1/studio/salva", headers=EMAIL, json={"titolo": "Caso A <b>", "analisi": ANALISI_1, "dati": {"fonte": "chat", "x": 5.0}})
    assert r.status_code == 200, r.text
    testo = r.text
    f = json.loads(testo)
    assert f["firmato"] and f["titolo"] == "Caso A b" and f["riferimento"].startswith("Y35-ST-")
    p = f["piano"]["sedi"][0]
    assert (p["punti_ac"], p["punti_dc"], p["energia_sede_kwh_giorno"], p["sessioni_per_punto_giorno"]) == (15, 0, 530.9, 2.87)
    assert p["energia_sede_kwh_anno"] == round(530.9 * 220)
    a = client.post("/api/v1/studio/apri", headers=EMAIL, json={"file": testo}).json()
    assert a["valido"] and a["stato"] == "valido" and a["dati"]["x"] == 5
    # il browser riscrive 5.0 come 5: la firma resta valida
    assert studio.apri(testo.replace('"x": 5.0', '"x": 5'))["valido"]
    g = json.loads(testo)
    g["piano"]["sedi"][0]["punti_ac"] = 12
    assert studio.apri(json.dumps(g))["stato"] == "modificato"
    os.environ["ACCESS_TOKEN_SECRET"] = "altra-chiave"
    try:
        assert studio.apri(testo)["stato"] == "firma_non_valida"
    finally:
        os.environ["ACCESS_TOKEN_SECRET"] = "chiave-di-prova"
    assert client.post("/api/v1/studio/apri", headers=EMAIL, json={"file": "{}"}).status_code == 422
    assert client.post("/api/v1/studio/salva", headers=EMAIL, json={"analisi": {}}).status_code == 422
    assert client.post("/api/v1/studio/salva", json={"analisi": ANALISI_1}).status_code == 401
    print(f"[studio] salvato {f['riferimento']}: 15 AC, 530,9 kWh/giorno; riaperto valido; modifica e chiave diversa riconosciute")


def test_previsto_reale_una_sede():
    testo = json.dumps(studio.salva("Caso A", ANALISI_1, {}))
    out = studio.previsto_vs_reale(testo, _csv([f"CP{i:02d}" for i in range(1, 16)]), 15, {"Sede": 40})
    s = out["sedi"][0]
    ind = {i["chiave"]: i for i in s["indicatori"]}
    assert out["studio"]["valido"] and s["esito"] == "tenuto", s["esito_testo"]
    assert ind["sessioni_giorno"]["reale"] == 40.0 and ind["energia_giorno"]["stato"] == "in linea"
    assert ind["picco"]["reale"] is not None and ind["picco"]["reale"] < 100
    assert s["colonnine_nell_export"] == 15 and s["badge_nell_export"] == 40
    # tutte le auto attaccate alle 8: il picco supera i 100 kW disponibili
    stretto = studio.previsto_vs_reale(testo, _csv([f"CP{i:02d}" for i in range(1, 16)], finestra_min=30, durata=(2, 3)))
    assert stretto["sedi"][0]["esito"] == "da_verificare", stretto["sedi"][0]["esito_testo"]
    # piu' auto del previsto: la domanda e' superiore
    di_piu = studio.previsto_vs_reale(testo, _csv([f"CP{i:02d}" for i in range(1, 16)], auto=50, kwh=(12, 20)))
    assert di_piu["sedi"][0]["esito"] in ("domanda_superiore", "da_verificare")
    print(f"[previsto vs reale] una sede: {s['esito_testo']}")


def test_previsto_reale_piu_sedi():
    testo = json.dumps(studio.salva("Due sedi", ANALISI_2, {}))
    colonnine = [f"BOLOGNA-{i}" for i in range(1, 12)] + [f"MILANO-{i}" for i in range(1, 7)] + ["IGNOTA-1"]
    out = studio.previsto_vs_reale(testo, _csv(colonnine, auto=57))
    per = {s["nome"]: s for s in out["sedi"]}
    assert per["Bologna"]["colonnine_nell_export"] == 11 and per["Milano"]["colonnine_nell_export"] == 6
    assert "IGNOTA-1" in out["colonnine_senza_sede"] and out["avvertenze"]
    m = studio.previsto_vs_reale(testo, _csv(["X1", "X2"]), colonnine_per_sede={"Milano": ["X1", "X2"]})
    assert m["sedi"][1]["sessioni"] > 0 and m["sedi"][0]["esito"] == "dati_insufficienti"
    print("[previsto vs reale] piu' sedi: abbinamento dal nome nella colonnina o dall'elenco")


def test_esportazione_carbon_invariata():
    from josa_core.carbon.monitoring import import_sessions_csv
    out = import_sessions_csv("startTimestamp,stopTimestamp,energy_kwh\n2027-01-04 08:00:00,2027-01-04 10:00:00,10\n")
    assert out["kwh_deposito_totale"] == 10.0 and out["sessioni_valide"] == 1
    print("[carbon] import sessioni invariato")


def _curva(d0, giorni, f):
    righe = ["Data e ora;Potenza attiva kW"]
    for k in range(giorni * 96):
        t = datetime(d0.year, d0.month, d0.day) + timedelta(minutes=15 * k)
        righe.append(f"{t:%d/%m/%Y %H:%M};{f(t):.3f}".replace(".", ","))
    return "\n".join(righe)


def _sede_kw(t):
    h = t.hour + t.minute / 60
    return 15.0 if t.weekday() >= 5 else (60.0 if 8 <= h < 18 else 15.0)


def _auto_kw(t):
    h = t.hour + t.minute / 60
    return 90.0 if (t.weekday() < 5 and 8 <= h < 14) else 0.0     # 540 kWh al giorno feriale


def test_previsto_reale_contatore():
    import math
    testo = json.dumps(studio.salva("Caso A", ANALISI_1, {}))
    # contatore dedicato: energia e picco misurati
    o = studio.previsto_vs_reale_contatore(testo, "dedicato", _curva(date(2027, 3, 1), 28, _auto_kw))
    ind = {i["chiave"]: i for i in o["sedi"][0]["indicatori"]}
    assert math.isclose(ind["energia_giorno"]["reale"], 540.0) and ind["picco"]["reale"] == 90.0
    assert o["esito"] == "tenuto" and o["sedi"][0]["sessioni"] is None
    # POD: picco della sede contro il contratto; energia delle auto = dopo - prima
    dopo = _curva(date(2027, 3, 1), 28, lambda t: _sede_kw(t) + _auto_kw(t))
    prima = _curva(date(2026, 3, 2), 28, _sede_kw)
    o = studio.previsto_vs_reale_contatore(testo, "pod", dopo, prima, contratto_kw=200)
    ind = {i["chiave"]: i for i in o["sedi"][0]["indicatori"]}
    assert math.isclose(ind["energia_giorno"]["reale"], 540.0) and ind["picco_sede"]["reale"] == 150.0
    assert o["esito"] == "tenuto"
    o = studio.previsto_vs_reale_contatore(testo, "pod", dopo, None, contratto_kw=120)
    assert o["esito"] == "da_verificare" and "energia_giorno" not in {i["chiave"] for i in o["sedi"][0]["indicatori"]}
    assert any("curva di un periodo prima" in a for a in o["avvertenze"])
    # studio con piu' sedi: la sede va indicata
    due = json.dumps(studio.salva("Due sedi", ANALISI_2, {}))
    try:
        studio.previsto_vs_reale_contatore(due, "dedicato", _curva(date(2027, 3, 1), 7, _auto_kw))
        assert False, "serviva l'indicazione della sede"
    except ValueError:
        pass
    assert studio.previsto_vs_reale_contatore(due, "dedicato", _curva(date(2027, 3, 1), 7, _auto_kw), sede="Milano")["sedi"][0]["nome"] == "Milano"
    r = client.post("/api/v1/studio/previsto-reale-contatore", headers=EMAIL,
                    json={"file": testo, "tipo": "pod", "csv": dopo, "csv_prima": prima, "contratto_kw": 200})
    assert r.status_code == 200 and r.json()["esito"] == "tenuto", r.text
    print("[contatore] dedicato: 540 kWh e 90 kW misurati; POD: picco sede 150 kW sul contratto, auto 540 kWh da dopo-prima")


def test_previsto_reale_due_fonti():
    """Colonnine + contatore insieme: energia e picco dal contatore della linea, sessioni dalle
    colonnine, controllo incrociato, risparmio e CO2 sull'energia migliore."""
    import math
    analisi = {"sedi": [dict(_sede("Sede", 44, 15, energia=530.9, sessioni=43, picco=99.1, co2=228.282),
                             economia={"risparmio_a_regime_eur": 35765})]}
    testo = json.dumps(studio.salva("Caso A", analisi, {}))
    assert json.loads(testo)["piano"]["sedi"][0]["risparmio_eur_anno"] == 35765
    csv = _csv([f"CP{i:02d}" for i in range(1, 16)], giorni=28)
    # curva della linea coerente con le sessioni (+3% di perdite)
    sess, *_ = __import__("josa_core.carbon.monitoring", fromlist=["x"]).leggi_sessioni_csv(csv)
    slot = {}
    for x in sess:
        a, b = datetime.fromisoformat(x["inizio"]), datetime.fromisoformat(x["fine"])
        kw = x["kwh"] / ((b - a).total_seconds() / 3600) * 1.03
        t = a.replace(minute=a.minute // 15 * 15, second=0)
        while t < b:
            e = t + timedelta(minutes=15)
            slot[t] = slot.get(t, 0) + kw * (min(b, e) - max(a, t)).total_seconds() / 900
            t = e
    curva = _curva(date(2027, 1, 4), 28, lambda t: slot.get(t, 0.0))
    r = client.post("/api/v1/studio/previsto-reale", headers=EMAIL,
                    json={"file": testo, "csv": csv, "curva": curva, "tipo_curva": "dedicato"})
    assert r.status_code == 200, r.text
    s = r.json()["sedi"][0]
    ind = {i["chiave"]: i for i in s["indicatori"]}
    v = s["verifiche_fonti"][0]
    assert v["ok"] and "contatore della linea" in v["dettaglio"]
    assert "media dei giorni feriali con ricariche, dal contatore" in ind["energia_giorno"]["nota"]
    assert ind["sessioni_giorno"]["reale"] == 40.0 and len(s["fonti"]) == 2
    e_anno = ind["energia_anno"]["reale"]
    assert math.isclose(ind["risparmio"]["reale"], round(35765 * e_anno / json.loads(testo)["piano"]["sedi"][0]["energia_sede_kwh_anno"]))
    # contatore che non torna con le colonnine: avviso, non blocca l'esito
    storta = _curva(date(2027, 1, 4), 28, lambda t: slot.get(t, 0.0) * 0.6)
    o = studio.previsto_vs_reale_unito(testo, csv, storta, "dedicato")
    assert not o["sedi"][0]["verifiche_fonti"][0]["ok"]
    # POD con le colonnine: energia dalle colonnine, picco della sede dal POD
    pod = _curva(date(2027, 1, 4), 28, lambda t: _sede_kw(t) + slot.get(t, 0.0))
    o = studio.previsto_vs_reale_unito(testo, csv, pod, "pod", contratto_kw=100)
    s = o["sedi"][0]
    assert {i["chiave"] for i in s["indicatori"]} >= {"sessioni_giorno", "picco_sede", "energia_giorno"}
    assert o["esito"] == "da_verificare" and "contratto" in s["esito_testo"]
    try:
        studio.previsto_vs_reale_unito(testo)
        assert False
    except ValueError:
        pass
    print(f"[due fonti] energia dal contatore, sessioni dalle colonnine, coerenza {v['dettaglio']}")


if __name__ == "__main__":
    test_wizard_richiede_password()
    test_traduzione_dal_server()
    test_salva_e_riapri()
    test_previsto_reale_una_sede()
    test_previsto_reale_piu_sedi()
    test_esportazione_carbon_invariata()
    test_previsto_reale_contatore()
    test_previsto_reale_due_fonti()
    print("OK")

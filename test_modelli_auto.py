"""Modelli reali delle auto: catalogo con fonti, lettura dell'elenco flotta, regola PHEV."""

import io

import pytest

from josa_core.modelli_auto import applica_flotta_sede, catalogo, leggi_elenco, trova_modello, valuta_flotta


def test_catalogo_ogni_dato_ha_la_sua_fonte():
    cat = catalogo()
    fonti = cat["fonti"]
    assert all(f.get("url") and f.get("consultato") for f in fonti.values())
    for m in cat["modelli"]:
        assert m["alimentazione"] in ("BEV", "PHEV")
        if m["alimentazione"] == "BEV":
            assert m["autonomia_reale_km"] and m["consumo_reale_kwh_100km"] and m["fonte_reale"] in fonti
        else:
            # WLTP e reale sono campi distinti: almeno uno, ognuno con la sua fonte
            assert m["autonomia_wltp_km"] or m["autonomia_reale_km"], m["id"]
            if m["autonomia_wltp_km"]:
                assert m["fonte_wltp"] in fonti
            if m["autonomia_reale_km"]:
                assert m["fonte_reale"] in fonti
                if m["autonomia_wltp_km"]:
                    assert m["autonomia_reale_km"] <= m["autonomia_wltp_km"]
            assert m["carburante"] in ("benzina", "diesel")


@pytest.mark.parametrize("testo,atteso", [
    ("VW Golf GTE", "volkswagen-golf-ehybrid-1-5-ehybrid-19-7-kwh"),
    ("Mercedes C300de", "mercedes-benz-c-300-de-generazione-fino-al-2021"),
    ("BMW Serie 3 330e", "bmw-330e"),
    ("Tesla Model Y Long Range AWD", "tesla-model-y-premium-awd-long-range"),
    ("Peugeot e-208", "peugeot-e-208-54-kwh"),
    ("Škoda Superb iV", "skoda-superb-1-5-tsi-phev-iv"),
])
def test_abbinamento(testo, atteso):
    m, _ = trova_modello(testo)
    assert m and m["id"] == atteso


def test_anno_sceglie_la_generazione():
    nuova, _ = trova_modello("Golf eHybrid")
    vecchia, _ = trova_modello("Golf eHybrid", anno=2021)
    assert nuova["autonomia_wltp_km"] == 143 and vecchia["autonomia_reale_km"] == 51


def test_testo_incollato():
    righe = leggi_elenco("3x Tesla Model Y\nBMW 330e 2\n5 VW Golf eHybrid\nFiat Panda 1.2 benzina")
    assert [r["n"] for r in righe] == [3, 2, 5, 1]
    v = valuta_flotta(righe, km_giorno_default=80)
    assert v["totale"]["n_bev"] == 3 and v["totale"]["n_phev"] == 7 and v["totale"]["n_termiche"] == 1


def test_csv_con_sedi_e_km():
    csv = "Targa;Modello;Quantità;Alimentazione;Km/anno;Sede\nAA000AA;VW Golf eHybrid;2;PHEV;22.000;Milano\n" \
          "BB111BB;Tesla Model 3;1;BEV;44000;Bologna\n"
    righe = leggi_elenco(csv.encode("utf-8"), "flotta.csv")
    assert all("targa" not in r for r in righe)
    assert righe[0]["km_anno"] == 22000 and righe[0]["sede"] == "Milano"
    v = valuta_flotta(righe, giorni_anno=220)
    sedi = {s["nome"]: s for s in v["sedi"]}
    assert sedi["Milano"]["n_phev"] == 2 and sedi["Bologna"]["n_bev"] == 1
    assert sedi["Bologna"]["campi_sede"]["km_giornalieri"] == 200.0


def test_excel():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Elenco auto aziendali"])
    ws.append(["Marca", "Modello", "N"])
    ws.append(["BMW", "X1 xDrive30e", 4])
    ws.append(["Kia", "EV3", 2])
    buf = io.BytesIO()
    wb.save(buf)
    righe = leggi_elenco(buf.getvalue(), "flotta.xlsx")
    v = valuta_flotta(righe, km_giorno_default=50)
    assert v["auto_riconosciute"] == 6
    x1 = v["righe"][0]
    assert x1["autonomia_reale_km"] == 70 and x1["autonomia_wltp_km"] == 83


def test_regola_phev_prima_batteria_poi_carburante():
    # 140 km al giorno, modello sconosciuto: 105 km reali in elettrico, 35 km a benzina a 7,4 l/100 km
    v = valuta_flotta(leggi_elenco("1 Ibrida plug-in sconosciuta PHEV"), km_giorno_default=140)
    r = v["righe"][0]
    assert r["origine"] == "standard"
    assert r["km_elettrici_giorno"] == 105 and r["km_carburante_giorno"] == 35
    assert r["litri_giorno"] == pytest.approx(35 * 7.4 / 100, abs=0.01)
    # PHEV diesel: consumo medio diesel, non benzina
    d = valuta_flotta(leggi_elenco("Mercedes GLC 300 de"), km_giorno_default=140)["righe"][0]
    assert d["carburante"] == "diesel" and d["consumo_l100km"] < 7.4


def test_wltp_non_e_autonomia_reale():
    r = valuta_flotta(leggi_elenco("Skoda Superb iV"), km_giorno_default=200)["righe"][0]
    assert r["autonomia_wltp_km"] == 137 and r["autonomia_reale_km"] == round(137 * 0.80)
    assert r["origine"].startswith("WLTP x")


def test_scenari_prudente_base_ottimo():
    righe = leggi_elenco("1 PHEV qualsiasi plug-in")
    km = {s: valuta_flotta(righe, km_giorno_default=200, scenario=s)["righe"][0]["km_elettrici_giorno"]
          for s in ("prudente", "base", "ottimo")}
    assert km == {"prudente": 80.0, "base": 105.0, "ottimo": 120.0}


def test_autonomia_equivalente_della_sede():
    # 1 auto da 39 km e 1 da 114 km a 80 km/giorno: 39 + 80 km elettrici -> media 59,5 km
    sede, val = applica_flotta_sede({"nome": "Sede", "km_giornalieri": 80,
                                     "flotta_modelli": leggi_elenco("BMW 330e\nVW Golf eHybrid")})
    assert sede["autonomia_elettrica_km_phev"] == 59.5
    assert sede["n_phev"] == 2 and val["auto_riconosciute"] == 2


def test_senza_elenco_il_payload_non_cambia():
    from josa_core.chat_engine import parametri_economici, payload_sede
    eco, _ = parametri_economici({})
    sede = {"nome": "S", "n_phev": 10, "n_bev": 5, "km_giornalieri": 60, "p_rete_kw": 80, "profilo": "Office"}
    p = payload_sede(dict(sede), eco)
    assert p["flotta_modelli"] is None
    phev = next(g for g in p["gruppi"] if g["gruppo"] == "PHEV")
    # i valori standard del motore, identici a quelli senza il modulo dei modelli
    from josa_core.chat_engine import PHEV_STD
    aut = PHEV_STD.get("autonomia_elettrica_km") or PHEV_STD["batteria_utile_kwh"] / PHEV_STD["consumo_kwh_km"]
    assert phev["autonomia_elettrica_km"] == round(aut, 1)


def test_endpoint():
    from fastapi.testclient import TestClient
    from app import auth
    from app.main import app
    app.dependency_overrides[auth.richiede_accesso_valido] = lambda: None
    try:
        c = TestClient(app)
        r = c.post("/api/v1/flotta/elenco", json={"testo": "2 Tesla Model 3\n3 BMW 530e"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["totale"]["n_bev"] == 2 and d["totale"]["n_phev"] == 3 and len(d["righe_input"]) == 2
        assert c.post("/api/v1/flotta/elenco", json={}).status_code == 422
        assert c.get("/api/v1/flotta/catalogo").json()["modelli"]
    finally:
        app.dependency_overrides.clear()


def test_modello_excel_y35():
    from josa_core.modelli_auto.modello_excel import e_modello_y35, genera_modello, leggi_modello
    vuoto = genera_modello()
    assert e_modello_y35(vuoto)
    with pytest.raises(ValueError):
        leggi_modello(vuoto)          # senza sedi non si parte
    r = leggi_modello(genera_modello(esempio=True))
    assert r["pronto"] and not r["mancanti"]
    p = r["profilo"]
    assert [s["nome"] for s in p["sedi"]] == ["Milano", "Bologna"]
    assert p["sedi"][0]["finestra_inizio"] == "08:30" and p["sedi"][0]["n_phev_esistenti"] == 2
    assert p["wallbox_a_carico_azienda"] is False and p["n_bev"] + p["n_phev"] == 26


def test_modello_excel_campi_mancanti():
    from openpyxl import load_workbook
    from josa_core.modelli_auto.modello_excel import genera_modello, leggi_modello
    wb = load_workbook(io.BytesIO(genera_modello(esempio=True)))
    wb["Sedi"]["B3"] = None          # Bologna senza potenza
    wb["Auto"]["D2"] = None          # una riga senza sede (le sedi sono due)
    buf = io.BytesIO()
    wb.save(buf)
    r = leggi_modello(buf.getvalue())
    assert not r["pronto"] and len(r["mancanti"]) == 2


def test_endpoint_modello_excel():
    import base64
    from fastapi.testclient import TestClient
    from app import auth
    from app.main import app
    from josa_core.modelli_auto.modello_excel import genera_modello
    app.dependency_overrides[auth.richiede_accesso_valido] = lambda: None
    try:
        c = TestClient(app)
        r = c.get("/api/v1/flotta/modello-excel?esempio=true")
        assert r.status_code == 200 and r.content[:2] == b"PK"
        d = c.post("/api/v1/flotta/elenco", json={"file": base64.b64encode(genera_modello(True)).decode(),
                                                  "nome_file": "Y35.xlsx"}).json()
        assert d["pronto"] and len(d["profilo"]["sedi"]) == 2
    finally:
        app.dependency_overrides.clear()


def test_modello_excel_km_dal_carburante():
    from josa_core.modelli_auto.modello_excel import genera_modello, leggi_modello
    r = leggi_modello(genera_modello(esempio=True))
    righe = {x["testo"]: x for x in r["flotta"]["righe"]}
    # Bologna: 1.350 litri di gasolio al mese per 9 auto -> 16.200 / 6,9 * 100 / 9 km/anno ciascuna
    assert righe["Peugeot e-208"]["km_giorno"] == round(16200 / 6.9 * 100 / 9 / 220, 1)
    # Tesla: 200 litri di benzina al mese -> 2.400 / 7,9 * 100 km/anno
    assert righe["Tesla Model Y"]["km_giorno"] == round(round(2400 / 7.9 * 100) / 220, 1)
    bo = r["profilo"]["sedi"][1]
    assert bo["finestra_fine"] == "19:00" and bo["spesa_carburante_eur_anno"] > 0


def test_modello_excel_carburante_totale_della_riga_segnalato():
    from openpyxl import load_workbook
    from josa_core.modelli_auto.modello_excel import genera_modello, leggi_modello
    wb = load_workbook(io.BytesIO(genera_modello(esempio=True)))
    assert "per auto" in wb["Auto"]["F1"].value and "per auto" in wb["Auto"]["G1"].value
    wb["Auto"]["G2"] = 340 * 6        # spesa delle 6 Golf scritta come totale
    wb["Auto"]["E2"] = None
    buf = io.BytesIO()
    wb.save(buf)
    r = leggi_modello(buf.getvalue())
    assert any("forse è il totale" in a for a in r["avvisi"])

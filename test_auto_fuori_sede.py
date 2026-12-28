"""Auto che non vengono in sede (colonna "In sede" dell'elenco flotta): non caricano alle colonnine
della sede. Con la wallbox caricano a casa; senza, alla colonnina pubblica. Senza la colonna il
calcolo non cambia."""
import copy

from app import chat_analysis as CA
from josa_core.chat_engine import sedi_dal_profilo
from josa_core.modelli_auto import applica_flotta_sede, separa_auto_fuori_sede
from josa_core.modelli_auto.flotta import _righe_da_tabella


def _riga(i, alim, km, in_sede=None, wb=None, sede="Sede A"):
    return {"riga": i, "testo": "Auto elettrica" if alim == "BEV" else "Ibrida plug-in", "n": 1, "alimentazione": alim,
            "km_anno": km, "km_giorno": None, "sede": sede, "anno": None, "autonomia_reale_km": 100.0 if alim == "PHEV" else None,
            "gia_in_flotta": False, "in_sede": in_sede, "wallbox_casa": wb}


def _profilo(righe):
    return dict(profilo="Office", finestra_inizio="08:00", finestra_fine="18:00", presenza_pct=90,
                prezzo_energia_aziendale_eur_kwh=0.25, prezzo_energia_domestica_eur_kwh=0.22,
                prezzo_energia_pubblica_eur_kwh=0.65, carburante_iva_inclusa=False,
                flotta_modelli=righe,
                sedi=[dict(nome="Sede A", p_rete_kw=60, pct_casa=50, spesa_carburante_eur_anno=30000.0)])


IN_SEDE = [_riga(1, "PHEV", 30000), _riga(2, "PHEV", 25000), _riga(3, "BEV", 40000), _riga(4, "PHEV", 20000, 0.5)]
FUORI = [_riga(5, "PHEV", 35000, 0, True), _riga(6, "PHEV", 33000, 0, False), _riga(7, "BEV", 45000, 0, False),
         _riga(8, "PHEV", 28000, 0)]


def test_senza_colonna_nulla_cambia():
    righe = [dict(r, in_sede=None) for r in IN_SEDE + FUORI]
    sedi = sedi_dal_profilo(_profilo(righe))
    assert [s["nome"] for s in sedi] == ["Sede A"]
    assert "fuori_sede" not in sedi[0]
    # anche 0,5 (meta' dei giorni) resta in sede: il giorno di picco puo' esserci
    assert separa_auto_fuori_sede([dict(sedi[0], flotta_modelli=IN_SEDE)])[0]["nome"] == "Sede A"


def test_gruppi_fuori_sede():
    sedi = sedi_dal_profilo(_profilo(IN_SEDE + FUORI))
    nomi = [s["nome"] for s in sedi]
    assert nomi == ["Sede A", "Sede A – auto fuori sede con wallbox a casa", "Sede A – auto fuori sede senza wallbox a casa"]
    righe = sedi[0]["flotta_modelli"]
    per = {n: sorted(r["riga"] for r in righe if r["sede"] == n) for n in nomi}
    # riga 8 senza wallbox indicata: la quota della sede (50%) alternata sui km -> la prima PHEV ignota ha la wallbox
    assert per == {nomi[0]: [1, 2, 3, 4], nomi[1]: [5, 8], nomi[2]: [6, 7]}
    con, senza = sedi[1], sedi[2]
    assert (con["pct_casa"], senza["pct_casa"]) == (100.0, 0.0)
    assert con["fuori_sede"] == "con_wallbox" and senza["sede_di"] == "Sede A"
    # spesa di carburante ripartita sui km delle auto: il totale non cambia
    km = {r["riga"]: r["km_anno"] for r in righe}
    tot = sum(km.values())
    assert abs(con["spesa_carburante_eur_anno"] - 30000 * (km[5] + km[8]) / tot) < 0.01
    assert abs(sum(s["spesa_carburante_eur_anno"] for s in sedi) - 30000) < 0.05
    assert sedi[0]["auto_fuori_sede"] == 4


def test_analisi_auto_fuori_sede():
    out = CA.run_chat_analysis(copy.deepcopy(_profilo(IN_SEDE + FUORI)), None)
    s = {x["nome"]: x for x in out["sedi"]}
    sede, con, senza = s["Sede A"], s["Sede A – auto fuori sede con wallbox a casa"], s["Sede A – auto fuori sede senza wallbox a casa"]
    # solo le 4 auto in sede contano per le colonnine
    assert sede["n_phev"] + sede["n_bev"] == 4
    assert sum(sede["configurazione_raccomandata"].values()) >= 1
    for g in (con, senza):
        assert sum(g["configurazione_raccomandata"].values()) == 0
        assert g["capex_hardware_eur"] == 0 and g["infrastruttura_eur"] == 0
        assert g["fuori_sede"] and g["verifica_settimanale"]["superata"] is None
    assert out["gruppo"]["n_veicoli"] == 8
    assert out["gruppo"]["tutte_verificate"] == sede["verifica_settimanale"]["superata"]
    # con wallbox: tutto a casa, nessuna energia non servita, una wallbox per auto
    assert con["fattibilita"]["quota_non_servita"] == 0 and con["n_wallbox_casa"] == 2
    # senza wallbox: elettriche e plug-in caricano alla colonnina pubblica (regola di Pasquale, 28/12/2026)
    e = senza["economia"]
    assert senza["fattibilita"]["quota_non_servita"] == 0 and senza["n_wallbox_casa"] == 0
    assert e["per_auto"]["PHEV"]["km_elettrici_anno"] > 0
    assert abs(e["prezzo_energia_medio_eur_kwh"] - 0.65) < 0.005
    # risparmio per auto: chi ha la wallbox risparmia piu' di chi non ce l'ha
    assert con["economia"]["risparmio_a_regime_eur"] / 2 > e["risparmio_a_regime_eur"] / 2


def test_colonne_excel():
    tab = [["Modello *", "Alimentazione", "Sede *", "Km/anno per auto", "In sede (1 / 0,5 / 0)", "Wallbox a casa"],
           ["Golf eHybrid", "PHEV", "A", 30000, 1, "Sì"],
           ["Tesla Model Y", "BEV", "A", 40000, "0,5", None],
           ["Jeep Compass PHEV", "PHEV", "A", 20000, 0, "No"],
           ["Peugeot e-208", "BEV", "A", 15000, None, "da verificare"]]
    r = _righe_da_tabella(tab)
    assert [x["in_sede"] for x in r] == [1.0, 0.5, 0.0, None]
    assert [x["wallbox_casa"] for x in r] == [True, None, False, None]
    # intestazioni del modulo di raccolta dati di EV Field Service
    tab2 = [["Modello", "Veicolo che gravita abitualmente in sede", "Ricarica domestica\ndisponibile (box/posto auto)"],
            ["Golf eHybrid", 1, "Sì"]]
    r2 = _righe_da_tabella(tab2)[0]
    assert (r2["in_sede"], r2["wallbox_casa"]) == (1.0, True)
    # modulo aggiornato (28/12/2026): risposte a scelta in parole
    tab3 = [["Modello", "Viene in sede\n(Ogni giorno / Metà dei giorni / Mai)", "Wallbox a casa\n(Sì / No / Da verificare)"],
            ["Golf eHybrid", "Ogni giorno", "Sì"], ["Golf eHybrid", "Metà dei giorni", "No"], ["Golf eHybrid", "Mai", "Da verificare"]]
    assert [(x["in_sede"], x["wallbox_casa"]) for x in _righe_da_tabella(tab3)] == [(1.0, True), (0.5, False), (0.0, None)]
    # modello Excel del tool (28/12/2026): si chiede solo se l'auto e' in sede o fuori sede
    tab4 = [["Modello *", "In sede o fuori sede"], ["Golf eHybrid", "In sede"], ["Golf eHybrid", "Metà dei giorni"],
            ["Golf eHybrid", "Fuori sede"], ["Golf eHybrid", None]]
    assert [x["in_sede"] for x in _righe_da_tabella(tab4)] == [1.0, 0.5, 0.0, None]


def test_consumo_del_cliente_con_modelli_fuori_catalogo():
    righe = [_riga(1, "BEV", 40000), _riga(2, "BEV", 30000)]
    sede = dict(nome="Sede A", consumo_kwh_km_bev=0.22, flotta_modelli=righe)
    nuova, _ = applica_flotta_sede(sede, giorni_anno=220)
    assert nuova["consumo_kwh_km_bev"] == 0.22
    # con un modello del catalogo vale il consumo reale del modello
    righe2 = [dict(_riga(1, "BEV", 40000), testo="Tesla Model Y")]
    nuova2, _ = applica_flotta_sede(dict(sede, flotta_modelli=righe2), giorni_anno=220)
    assert nuova2["consumo_kwh_km_bev"] != 0.22


def test_consumo_phev_scalato_anche_con_elenco_auto():
    """Con l'elenco auto per auto il consumo a benzina delle PHEV del catalogo (media OBFCM) va scalato sul
    consumo reale delle auto di oggi, come senza elenco (correzione del 27/12/2026, estesa il 28/12/2026)."""
    from josa_core.chat_engine import profile_to_analysis_payload
    righe = [dict(_riga(i, "PHEV", 30000), testo="Volkswagen Golf eHybrid") for i in range(1, 5)]
    # spesa bassa: le auto di oggi consumano meno della media
    prof = dict(_profilo(righe), sedi=[dict(nome="Sede A", p_rete_kw=60, pct_casa=50, spesa_carburante_eur_anno=9000.0)])
    s = profile_to_analysis_payload(prof)["sedi"][0]
    c = s.get("consumo_phev_adattato")
    assert c and c["rapporto"] < 1, c
    phev = next(g for g in s["gruppi"] if g["gruppo"] == "PHEV")
    assert phev["consumo_benzina_l100km"] == c["l100km_adattato"] < c["l100km_standard"]
    # un consumo PHEV indicato dal cliente resta com'e'
    prof2 = dict(prof, sedi=[dict(prof["sedi"][0], consumo_carburante_phev_l100km=6.0)])
    assert profile_to_analysis_payload(prof2)["sedi"][0].get("consumo_phev_adattato") is None

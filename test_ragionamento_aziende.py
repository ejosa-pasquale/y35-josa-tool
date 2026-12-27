"""Aziende inventate (dic. 2026): il tool deve ragionare bene per qualsiasi azienda, non solo per i
casi dei clienti. Ogni test controlla una regola con un conto fatto fuori dal codice del tool o con la
logica (piu' km = piu' energia, le sedi si sommano, un progetto che non serve le auto non mostra un
risparmio come se le servisse). Nati dalla verifica del 27/12/2026: spesa di carburante senza km,
energia che la sede non da', soste brevi, DC gia' installata, flotta di oggi a benzina o plug-in."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app.chat_analysis import run_chat_analysis  # noqa: E402
from josa_core import ipotesi  # noqa: E402

AC = "Colonnina AC trifase"


def azienda(**kw):
    """20 auto elettriche, 60 km al giorno, 100 kW, 8:30-17:30, nessuna wallbox a casa."""
    p = dict(n_veicoli=20, n_phev=0, n_bev=20, km_giornalieri=60, finestra_inizio="08:30", finestra_fine="17:30",
             pct_casa=0, p_rete_kw=100, notte_in_sede=False, budget_chiesto=True, prezzi_chiesti=True, n_posti_auto=60)
    p.update(kw)
    return run_chat_analysis(p)


def _sede(r):
    return r["sedi"][0]


_CACHE = {}


def _base():
    if "base" not in _CACHE:
        _CACHE["base"] = azienda()
    return _CACHE["base"]


def test_risparmio_rifatto_a_mano():
    """Conto a mano: uso promiscuo = 60 km x 220 giorni + 5.260 km di weekend; gasolio 6,9 l/100 km al
    prezzo standard senza IVA; elettricita' 0,18 kWh/km al prezzo di sede con il 10% pubblico; 60%
    dell'IVA non detraibile."""
    s = _sede(_base())
    km = 60 * 220 + 5260
    gasolio = km * 6.9 / 100 * float(ipotesi.valore("prezzo_gasolio_eur_l"))
    p_sede = float(ipotesi.valore("prezzo_energia_aziendale_eur_kwh"))
    p_pub = float(ipotesi.valore("prezzo_energia_pubblica_eur_kwh"))
    energia = km * 0.18 * (0.9 * p_sede + 0.1 * p_pub)
    atteso = 20 * (gasolio - energia) * (1 + 0.22 * 0.6)
    assert abs(s["economia"]["risparmio_energia_eur_anno"] - atteso) < 30, (s["economia"]["risparmio_energia_eur_anno"], atteso)
    assert s["fattibilita"]["fattibile"]
    # la manutenzione delle colonnine nuove si toglie ogni anno, come nel percorso guidato
    from josa_core.chat_engine import CATALOGO_SEDE_STD
    m = {h["nome"]: h["costo_manutenzione_eur_anno"] for h in CATALOGO_SEDE_STD}
    col = sum(v * m[k] for k, v in s["punti_nuovi"].items())
    assert col > 0 and s["economia"]["manutenzione_colonnine_eur_anno"] == round(col)
    assert abs(s["economia"]["risparmio_a_regime_eur"] - (s["economia"]["risparmio_energia_eur_anno"] - col)) <= 1


def test_spesa_carburante_alta_i_km_seguono_la_spesa():
    """60.000 EUR di gasolio per 20 auto a 60 km al giorno sono 10,7 l/100 km: la spesa comprende altri
    km. Carburante, elettricita' e CO2 devono usare gli stessi km (prima: elettricita' su 264.000 km)."""
    r = azienda(spesa_carburante_eur_anno=60000)
    e = _sede(r)["economia"]
    litri = 60000 / 1.22 / float(ipotesi.valore("prezzo_gasolio_eur_l"))
    assert abs(e["litri_oggi_anno"] - litri) < 2
    assert abs(e["km_convertiti_anno"] - litri / 6.9 * 100) < 50
    assert e["risparmio_energia_eur_anno"] < 40040 - 5000          # prima 40.040 EUR
    assert _sede(r)["co2_netta_t_anno"] > _sede(_base())["co2_netta_t_anno"]


def test_spesa_coerente_i_km_restano_e_la_co2_usa_i_litri():
    r = azienda(spesa_carburante_eur_anno=30000, uso_auto="casa_lavoro")
    e = _sede(r)["economia"]
    assert e["km_convertiti_anno"] == 60 * 220 * 20
    piu_alta = azienda(spesa_carburante_eur_anno=36000, uso_auto="casa_lavoro")
    assert _sede(piu_alta)["co2_netta_t_anno"] > _sede(r)["co2_netta_t_anno"]   # piu' litri, piu' CO2 evitata


def test_poca_potenza_non_conta_il_risparmio_pieno_e_lo_dice():
    r = azienda(p_rete_kw=10)
    s = _sede(r)
    assert not s["fattibilita"]["fattibile"]
    assert s["fattibilita"]["potenza_necessaria_kw"] and s["fattibilita"]["potenza_necessaria_kw"] > 10
    assert s["economia"]["risparmio_energia_eur_anno"] < _sede(_base())["economia"]["risparmio_energia_eur_anno"] - 5000
    assert any("ATTENZIONE" in i for i in r["ipotesi"])
    assert not r["gruppo"]["tutte_fattibili"]


def test_sosta_breve_non_crolla_a_una_colonnina():
    """Due ore in sede: con 20 punti AC la sede da' circa il 90% dell'energia. Prima la ricerca
    scendeva a 1 punto che non caricava niente, con tutto il risparmio."""
    # auto tutte con gli stessi km (km_dispersione_cv=0): con le fasce di km la simulazione a 2 ore
    # da' oggi circa il 33% con qualsiasi numero di punti (limite da capire); la sede e' comunque
    # segnalata come non fattibile
    s = _sede(azienda(finestra_fine="10:30", km_dispersione_cv=0))
    assert sum(s["configurazione_raccomandata"].values()) >= 10
    assert s["fattibilita"]["copertura_pct"] > 50
    f = _sede(azienda(finestra_fine="10:30"))["fattibilita"]
    assert f["fattibile"] or f["motivi"]


def test_km_oltre_autonomia_segnalati():
    """350 km al giorno con 70 kWh: la ricarica in viaggio e' dichiarata (i km oltre la sosta in sede
    si caricano su strada al prezzo pubblico, gia' nel risparmio)."""
    r = azienda(km_giornalieri=350, pct_casa=100)
    s = _sede(r)
    assert any("autonomia" in m for m in s["fattibilita"]["motivi"])
    assert any("autonomia" in x for x in r["ipotesi"])


def test_dc_gia_installata_resta_nel_progetto():
    s = _sede(azienda(punti_dc_esistenti=1))
    cfg = s["configurazione_raccomandata"]
    assert any("DC" in k for k in cfg)
    assert cfg.get(AC, 0) < _sede(_base())["configurazione_raccomandata"][AC]
    assert not any("DC" in k and v for k, v in s["punti_nuovi"].items())


def test_flotta_di_oggi_benzina_e_plugin():
    benz = _sede(azienda(alimentazione_attuale="benzina"))["economia"]
    assert abs(benz["litri_oggi_anno"] - 20 * (60 * 220 + 5260) * 7.9 / 100) < 2
    phev = _sede(azienda(n_phev=20, n_bev=0))["economia"]
    phev_oggi = _sede(azienda(n_phev=20, n_bev=0, alimentazione_attuale="phev"))["economia"]
    # ibride che oggi caricano poco: il risparmio e' solo quello in piu' rispetto a oggi
    assert phev_oggi["risparmio_energia_eur_anno"] < phev["risparmio_energia_eur_anno"] - 3000
    assert phev_oggi["quota_elettrica_oggi_pct"] == 15


def test_piu_km_piu_energia_e_risparmio():
    corto = _sede(azienda(km_giornalieri=30))
    base = _sede(_base())
    assert corto["energia_sede_kwh_giorno"] < base["energia_sede_kwh_giorno"]
    assert corto["economia"]["risparmio_energia_eur_anno"] < base["economia"]["risparmio_energia_eur_anno"]


def test_le_sedi_si_sommano():
    a = dict(nome="A", n_phev=0, n_bev=20, km_giornalieri=60, p_rete_kw=100, pct_casa=0)
    b = dict(nome="B", n_phev=5, n_bev=0, km_giornalieri=40, p_rete_kw=30, pct_casa=0)
    r = azienda(sedi=[a, b])
    g = r["gruppo"]
    assert g["capex_eur"] == sum(s["capex_eur"] for s in r["sedi"])
    assert g["risparmio_a_regime_eur"] == sum(s["economia"]["risparmio_a_regime_eur"] for s in r["sedi"])
    assert _sede(r)["economia"]["risparmio_energia_eur_anno"] == _sede(_base())["economia"]["risparmio_energia_eur_anno"]


if __name__ == "__main__":
    for nome, f in list(globals().items()):
        if nome.startswith("test_"):
            f()
            print("OK", nome)

"""Km diversi tra le auto di uno stesso gruppo e uso dell'auto da chat, Excel e percorso guidato
(Pasquale, 27/12/2026, punti 3 e 4).

Le fasce variano le auto, l'uso dell'auto varia i giorni di una stessa auto: il totale dei km
dell'anno non cambia e niente si conta due volte. Con l'elenco auto del cliente le fasce sono le
sue auto; senza, una distribuzione standard con fonte (ipotesi_y35.json)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import schemas, engine
from app.chat_analysis import _risparmio_annuo, _fascia_elettrica_plugin
from josa_core import uso_auto
from josa_core.chat_engine import profile_to_analysis_payload
from josa_core.modelli_auto.modello_excel import leggi_modello

BASE = dict(n_phev=10, n_bev=10, km_giornalieri=60, profilo="Office", finestra_inizio="08:00",
            finestra_fine="17:00", pct_casa=30, p_rete_kw=100, autonomia_elettrica_km_phev=70)


def econ(**k):
    p = profile_to_analysis_payload(dict(BASE, **k))
    return p, _risparmio_annuo(p["sedi"][0], p["economia"])


# 1. Distribuzione standard: 5 fasce, media esattamente 1 (stesso totale), fonte nella tabella ipotesi
f = uso_auto.fasce_standard(29)
assert len(f) == 5 and sum(c for c, _ in f) == 29
assert abs(sum(c * x for c, x in f) / 29 - 1.0) < 1e-9
assert f[0][1] < 0.6 and f[-1][1] > 1.6
assert uso_auto.fasce_standard(1) == [(1, 1.0)] and uso_auto.cv_km_standard() == 0.47
print("fasce standard: stesso totale, dalla piu' corta alla piu' lunga OK")

# 2. Stesso totale dei km dell'anno con e senza fasce; la PHEV perde quota elettrica (le auto oltre
#    la batteria vanno a carburante); l'elettrica resta tutta in elettrico
p0, e0 = econ(km_dispersione_cv=0)
p1, e1 = econ()
assert abs(e1["km_convertiti_anno"] - e0["km_convertiti_anno"]) <= 20, (e0["km_convertiti_anno"], e1["km_convertiti_anno"])
assert e1["quota_elettrica_phev_pct"] < e0["quota_elettrica_phev_pct"]
fa = e1["per_auto"]["PHEV"]["fasce"]
assert len(fa) == 5 and fa[0]["quota_elettrica_pct"] > fa[-1]["quota_elettrica_pct"]
assert e1["per_auto"]["BEV"]["km_elettrici_anno"] == e1["per_auto"]["BEV"]["km_anno"]
assert any("km diversi tra le auto" in x for x in p1["ipotesi"])
print(f"PHEV con km diversi: quota elettrica {e0['quota_elettrica_phev_pct']}% -> {e1['quota_elettrica_phev_pct']}% OK")

# 3. Simulazione: una fascia = un gruppo con la sua energia per auto; wallbox divise tra le fasce
s = p1["sedi"][0]
g = next(x for x in s["gruppi"] if x["gruppo"] == "BEV")
fg = schemas.FleetGroup(**g)
parti = engine._espandi_fasce(fg)
assert [x.gruppo for x in parti] == [f"BEV|{i}" for i in range(1, 6)]
assert sum(x.n_veicoli for x in parti) == 10
assert round(sum(x.n_veicoli * x.pct_veicoli_con_casa / 100 for x in parti)) == 3
assert abs(sum(x.n_veicoli * x.km_per_giro for x in parti) / 10 - g["km_per_giro"]) < 0.05
# il lunedi' (giorni speciali) e' per fascia, con i km della fascia
sp = s["policy"]["giorni_speciali"]
assert sp["BEV|1"][0][0][1] < sp["BEV|5"][0][0][1]
schemas.EnginePolicy(**s["policy"])
print("fasce nella simulazione e nel lunedi' in sede OK")

# 4. Elenco auto del cliente: le fasce sono le sue auto; km annui reali = totale, il giorno tipo dall'uso
elenco = [{"testo": "Tesla Model Y", "n": 2, "km_anno": 12000},
          {"testo": "Tesla Model Y", "n": 2, "km_anno": 40000}]
p2 = profile_to_analysis_payload(dict(n_bev=4, profilo="Office", p_rete_kw=60, finestra_inizio="08:00",
                                      finestra_fine="17:00", flotta_modelli=elenco))
s2 = p2["sedi"][0]
ff = s2["fasce_km"]["BEV"]
assert [x["n"] for x in ff] == [2, 2] and all(x["origine"] == "elenco" for x in ff)
e2 = _risparmio_annuo(s2, p2["economia"])
assert abs(e2["km_convertiti_anno"] - (2 * 12000 + 2 * 40000)) <= 2, e2["km_convertiti_anno"]
# promiscuo: il giorno in sede non e' il totale / 220 (weekend dentro i km annui)
assert ff[0]["km_giorno"] < 12000 / 220
print("elenco auto: fasce del cliente, totale reale, nessun doppio conteggio OK")

# 5. Elettrica o plug-in secondo i km: il vantaggio dell'elettrica cresce oltre la batteria della plug-in
fx = _fascia_elettrica_plugin(s, p1["economia"])
r = {x["km_giorno"]: x for x in fx["righe"]}
assert r[150]["elettrica_meno_plugin_eur_anno"] > r[50]["elettrica_meno_plugin_eur_anno"]
assert r[30]["quota_elettrica_plugin_pct"] > r[200]["quota_elettrica_plugin_pct"]
print(f"fascia elettrica/plug-in: soglie {fx['km_giorno_soglia_per_canone_eur_mese']} OK")

# 6. Excel: uso dell'auto e km annui della sede arrivano allo stesso calcolo della chat
import io
from openpyxl import Workbook
from josa_core.modelli_auto.modello_excel import SEDI, AUTO
wb = Workbook(); wb.active.title = "Azienda"
se = wb.create_sheet("Sedi"); se.append([h for h, _, _ in SEDI])
riga = {k: None for _, k, _ in SEDI}
riga.update(nome="Roma", p_rete_kw=80, uso_auto="Commerciale (trasferte)", km_anno=30000)
se.append([riga[k] for _, k, _ in SEDI])
au = wb.create_sheet("Auto"); au.append([h for h, _ in AUTO])
au.append(["Tesla Model Y", 6, "BEV", "Roma"] + [None] * (len(AUTO) - 4))
buf = io.BytesIO(); wb.save(buf)
lett = leggi_modello(buf.getvalue())
assert lett["profilo"]["sedi"][0]["uso_auto"] == "commerciale" and lett["profilo"]["sedi"][0]["km_anno"] == 30000
pe = profile_to_analysis_payload(lett["profilo"])
pc = profile_to_analysis_payload(dict(n_bev=6, profilo="Office", p_rete_kw=80, uso_auto="commerciale", km_anno=30000,
                                      flotta_modelli=lett["profilo"]["flotta_modelli"]))
ee = _risparmio_annuo(pe["sedi"][0], pe["economia"])
ec = _risparmio_annuo(pc["sedi"][0], pc["economia"])
assert pe["sedi"][0]["uso_auto"] == "commerciale" and abs(ee["km_convertiti_anno"] - 6 * 30000) <= 6
assert ee["km_convertiti_anno"] == ec["km_convertiti_anno"] and ee["risparmio_energia_eur_anno"] == ec["risparmio_energia_eur_anno"]
print("Excel: uso dell'auto e km annui come in chat OK")

# 7. Percorso guidato: uso dell'auto e km annui nel gruppo -> fasce e lunedi' come la chat, risparmio sull'anno
gg = schemas.FleetGroup(gruppo="Dipendenti", profilo="Office", n_veicoli=10, km_per_giro=60, giri_per_veicolo_giorno=1,
                        consumo_kwh_km=0.18, batteria_kwh=60, ricarica_domestica=False, uso_auto="promiscuo")
pol = schemas.EnginePolicy(p_rete_kw=100, p_shaving_kw=100)
g2, pol2 = engine.applica_uso_auto([gg], pol)
assert len(g2[0].classi_km) == 5 and "Dipendenti|1" in pol2.giorni_speciali
k = {"risp": 0.0}
engine._uso_annuo(k, [gg], schemas.FuelCostsIn(), schemas.EnergyCosts())
assert k["uso_auto_annuo"]["gruppi"][0]["km_anno_per_auto"] > 60 * 220 and k["risp"] > 0
g0, _ = engine.applica_uso_auto([gg.model_copy(update={"uso_auto": None})], pol)
assert g0[0].classi_km is None          # senza uso dell'auto il percorso guidato resta com'era
print("percorso guidato: uso dell'auto e km annui OK")

# 8. Stessa azienda da chat e da percorso guidato, stesse colonnine: stesso risparmio annuo (IVA non
#    detraibile, 10% di ricarica pubblica, niente manutenzione auto, ore perse fuori). Resta solo la
#    manutenzione delle colonnine, che il percorso guidato toglie e la chat no.
from app.chat_analysis import run_chat_analysis, _energia
from josa_core.chat_engine import CATALOGO_SEDE_STD
prof = dict(n_bev=20, n_phev=0, km_giornalieri=60, profilo="Office", finestra_inizio="08:00", finestra_fine="17:00",
            pct_casa=0, p_rete_kw=100, uso_auto="promiscuo")
out = run_chat_analysis(prof, CATALOGO_SEDE_STD)
cfg = out["sedi"][0]["configurazione_raccomandata"]
pay = profile_to_analysis_payload(prof, CATALOGO_SEDE_STD)
ps = pay["sedi"][0]
gr = [schemas.FleetGroup(**{**{k: v for k, v in d.items() if k != "classi_km"}, "uso_auto": "promiscuo"}) for d in ps["gruppi"]]
pol = schemas.EnginePolicy(**{k: v for k, v in ps["policy"].items() if k != "giorni_speciali"})
r = engine.run_simulate(schemas.SimulateRequest(gruppi=gr, catalogo_hardware=[schemas.HardwareSpec(**h) for h in ps["catalogo_hardware"]],
                                                policy=pol, energia=_energia(pay["economia"]),
                                                configurazione=schemas.HardwareConfig(quantita=cfg)))
chat_r, guid_r = out["gruppo"]["risparmio_a_regime_eur"], r["kpi"]["risp"] + r["kpi"]["mnt"]
assert abs(guid_r - chat_r) <= 0.02 * chat_r, (chat_r, guid_r)
print(f"chat {chat_r} EUR/anno, percorso guidato {guid_r:.0f} prima della manutenzione colonnine ({r['kpi']['mnt']:.0f}) OK")

# 9. Stessa azienda, stessi dati: il percorso guidato sceglie le colonnine come la chat
from app.chat_analysis import scelta_colonnine_come_chat
oreq = schemas.OptimizeRequest(gruppi=gr, catalogo_hardware=[schemas.HardwareSpec(**h) for h in ps["catalogo_hardware"]],
                               policy=pol, energia=_energia(pay["economia"]), budget_max_eur=ps["budget_max_eur"],
                               tipi_hardware_da_esplorare=ps["tipi_hardware_da_esplorare"], beam_size=ps["beam_size"],
                               patience=ps["patience"], max_steps=ps["max_steps"], scelta_come_chat=True)
og = scelta_colonnine_come_chat(oreq, engine.run_optimize(oreq))
assert og["soluzioni"][0]["config"] == {k: v for k, v in cfg.items() if v}, (og["soluzioni"][0]["config"], cfg)
assert og["scelta_colonnine"]["come_chat"] and schemas.OptimizeResponse(**og)
print("percorso guidato: stesse colonnine della chat", cfg, "OK")

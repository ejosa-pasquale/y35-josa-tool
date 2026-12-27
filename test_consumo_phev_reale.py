"""Consumo delle ibride plug-in coerente con il consumo reale delle auto di oggi (27/12/2026).

Quando il cliente da' la spesa di carburante (o i suoi l/100 km), le auto di oggi sono contate al
loro consumo reale. Le PHEV del piano fanno gli stessi percorsi: il loro consumo a batteria scarica
(media OBFCM 7,4 l/100 km) si scala con lo stesso rapporto reale/media delle auto di oggi.
Prima la PHEV restava alla media europea contro un'auto di oggi al consumo reale (caso C: 5,3
contro 7,4 l/100 km) e il risparmio crollava. Vale per qualsiasi azienda."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.chat_analysis import _risparmio_annuo
from josa_core.chat_engine import profile_to_analysis_payload

GIORNI = 220
BASE = dict(n_phev=20, n_bev=0, km_giornalieri=140, profilo="Office", finestra_inizio="08:30",
            finestra_fine="16:30", pct_casa=50, p_rete_kw=100, prezzo_carburante_eur_l=2.20,
            autonomia_elettrica_km_phev=105, km_dispersione_cv=0)


def caso(**k):
    p = profile_to_analysis_payload(dict(BASE, **k))
    s = p["sedi"][0]
    return s, _risparmio_annuo(s, p["economia"])


def spesa_a(l100):
    """Spesa IVA inclusa che corrisponde a l100 sui km del giorno tipo (prezzo 2,20 alla pompa)."""
    return round(20 * 140 * GIORNI * l100 / 100 * 2.20)


# 1. Senza spesa e senza consumo del cliente: nessun adattamento, PHEV alla media 7,4
s0, e0 = caso()
assert s0.get("consumo_phev_adattato") is None
assert next(g for g in s0["gruppi"] if g["gruppo"] == "PHEV")["consumo_benzina_l100km"] == 7.4
print("senza dati del cliente: PHEV alla media 7,4 l/100 km OK")

# 2. Spesa che vale 5,0 l/100 km (gasolio, media 6,9): PHEV scalata allo stesso rapporto
s1, e1 = caso(spesa_carburante_eur_anno=spesa_a(5.0))
c = s1["consumo_phev_adattato"]
assert c and c["origine"] == "spesa", c
assert abs(c["l100km_oggi_reale"] - 5.0) < 0.05, c
l100 = next(g for g in s1["gruppi"] if g["gruppo"] == "PHEV")["consumo_benzina_l100km"]
assert abs(l100 - 7.4 * c["l100km_oggi_reale"] / c["l100km_oggi_standard"]) < 0.02, l100
assert abs(e1["litri_phev_anno"] - e1["km_phev_a_carburante_anno"] * l100 / 100) <= 2
print(f"spesa a 5,0 l/100 km: PHEV a {l100} l/100 km invece di 7,4 OK")

# 3. Spesa che vale la media (6,9): PHEV alla media, nessun salto
s2, e2 = caso(spesa_carburante_eur_anno=spesa_a(6.9))
assert s2.get("consumo_phev_adattato") is None
assert next(g for g in s2["gruppi"] if g["gruppo"] == "PHEV")["consumo_benzina_l100km"] == 7.4
print("spesa alla media: PHEV alla media OK")

# 4. La PHEV non puo' sembrare peggiore dell'auto di oggi a parita' di km a carburante: litri per km
#    a carburante della PHEV / litri per km dell'auto di oggi = 7,4 / 6,9 con o senza spesa
r_media = 7.4 / 6.9
for e in (e0, e1, e2):
    l_oggi_km = e["litri_oggi_anno"] / e["km_convertiti_anno"]
    l_phev_km = e["litri_phev_anno"] / e["km_phev_a_carburante_anno"]
    assert abs(l_phev_km / l_oggi_km - r_media) < 0.03, (l_phev_km / l_oggi_km, r_media)
print("rapporto PHEV / auto di oggi uguale con e senza spesa reale OK")

# 5. Consumo indicato dal cliente per le auto di oggi: stesso adattamento
s3, _ = caso(consumo_carburante_l100km=5.5)
c3 = s3["consumo_phev_adattato"]
assert c3 and c3["origine"] == "cliente" and abs(c3["l100km_adattato"] - round(7.4 * 5.5 / 6.9, 2)) < 0.02, c3
print("consumo di oggi indicato dal cliente: PHEV adattata OK")

# 6. Consumo PHEV indicato dal cliente: non si tocca
s4, _ = caso(spesa_carburante_eur_anno=spesa_a(5.0), consumo_carburante_phev_l100km=6.2)
assert s4.get("consumo_phev_adattato") is None
assert next(g for g in s4["gruppi"] if g["gruppo"] == "PHEV")["consumo_benzina_l100km"] == 6.2
print("consumo PHEV del cliente: invariato OK")

# 7. Spesa troppo bassa (sotto il 70% della media): rapporto fermo a 0,7, si segnala
s5, _ = caso(spesa_carburante_eur_anno=spesa_a(3.0))
assert s5["spesa_km"]["esito"] == "spesa_bassa" and abs(s5["consumo_phev_adattato"]["rapporto"] - 0.7) < 1e-6
print("spesa troppo bassa: rapporto limitato a 0,7 OK")
print("TUTTI I CONTROLLI OK")
